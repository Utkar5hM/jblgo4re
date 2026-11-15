# usb-parity-full-v2 (stage0 only)

Supersedes `usb-parity-full` (0.6.5.6), whose Play/Pause and BT triple-press did
nothing live. Reports **0.6.5.7**. Offline-built and verified; never transmitted.

- Build/verify: `.venv/bin/python patches/usb-parity-full-v2/build.py`
- Emulated functional test (Unicorn, runs the patched image's real key lookup, router
  and caves with stubbed leaf calls): `.venv/bin/python patches/usb-parity-full-v2/emu_test.py
  captures/patch-candidates/usb-parity-full-v2/stage0_patched.bin` → ALL PASS.
- Experimental variant: `build.py --btquiet` (see bottom).
- Container (gitignored): `captures/patch-candidates/usb-parity-full-v2/Go4_ota_all0640_usbparity_full_v2.bin`,
  md5 `2723fe6f4e032e3b7f619f6861134f9e`, full 4-partition.
- stage0: 369 bytes differ from stock, 0 unexpected. **main, part2, part3 byte-identical to stock**
  (0.6.5.6's main edit is dropped). All four outer CRCs validate on re-extract.

## What changed vs usb-parity-full
The winvol/win8 base (HOOK, CAVE0, EDIT1, descriptors, RHOOK/VOLCAVE, REDIR/CAVEBU,
FADDRFIX, SEHOOK, bcdDevice 0x0003) is byte-for-byte the same, imported from
`patches/usb-parity-full/build.py`.

| name | addr `[stage0]` | old → new | role |
|---|---|---|---|
| TBL | `0x5d1ac` | `{mask 0x62, type 0x0b, ev 0xa03}` → `{mask 0x02, type 0x11, ev 0xe09}` | key-table entry: BT triple click → sentinel |
| KEYHOOK | `0x50a9c` | `bl 0x51ff8` → `bl 0x4d7c4` | key-event post in `0x50a24` → BTCAVE |
| BTCAVE | `0x4d7c4` | 44 B dead AT parser → code | sentinel `0xe09` → post `0x808` if USB stack open (`[0x20000598+4]`≠0, forced to 1 first) else `0x806`; any other event tail-calls `0x51ff8` |
| PLAYHOOK | `0x4f84e` | `bl 0x4fa90` → `bl 0x4d7a0` | unchanged from 0.6.5.6 |
| PLAYCAVE | `0x4d7a0` | 34 B dead AT parser → code | press `04` + release `00` through stock `0x5a298` (the sender VOLCAVE uses), then `bl 0x4fa90` |
| EDIT8 | `0x56622` | `adds r1,#0x30` → `#0x37` | version last digit |

Removed: MAINHOOK/MAINCAVE (main), the private PLAYCAVE sender, scratch RAM.

## Why
- BT triple-press: root cause and design in `docs/findings/buttons.md` (round 7).
  The repurposed table entry was the Vol+ + Vol− + BT 10 s chord → `0xa03`
  (starts the CDC "App USB Transmit" task; CDC no longer exists in this line).
- Play/Pause: no static defect found in 0.6.5.6. v2 removes the two differences
  from the live-proven Vol± path (private sender with busy-byte pre-check; 12-byte
  push leaving SP 4-misaligned at calls). Cost: `0x5a298` waits up to 1 s per
  report if the host has configured HID but is not polling (2 s worst case per
  Play press, same exposure VOLCAVE already has).

## Verified offline
- Emulation (`emu_test.py`): all 19 key-table entries post their stock event except the
  re-purposed one; BT triple click posts `0x806` with the stack closed and `0x808`
  (refcount forced to 1) with it open; BT single click / 5 s hold unchanged; a Play
  click sends `04` then `00` (length 1, SP 8-aligned) and then runs the stock `0xe00`
  logic; Vol± reports unchanged; the stock sender returns at once when the stack is closed.
- Stop → start is symmetric in stock code (`docs/findings/buttons.md` round 8): the
  teardown frees and zeroes everything the init allocates, resets the interface list
  head and counter, drops the pull-up (host sees a disconnect) and frees the HID
  semaphore, so Vol± fall back to the speaker's own gain step and never block.

## Expected behaviour (`[hyp]` until tested live)
- Triple-click BT with USB audio up → USB audio device disappears from the host,
  speaker returns to plain BT. Triple-click again → USB audio comes back.
  No pairing-mode side effect (a triple click emits no single-click event).
- Play click → host Play/Pause ~300 ms after release (stock multi-click window).
- Stock itself never runs a full stop followed by a start in one boot, so the
  restart is statically clean but not live-proven. Failure mode is "USB does not
  come back until reboot".

## Recovery window
No reset, scatter-load, BLE or OTA path touched. New code runs only on a key
event (KEYHOOK is on every key post, 3 instructions before the stock tail call)
or Play click. main is stock again.

## Variant: `--btquiet` (0.6.5.8, experimental, for the Windows root-port problem)
Container: `captures/patch-candidates/usb-parity-full-v2-btquiet/Go4_ota_all0640_usbparity_full_v2_btquiet.bin`,
md5 `99047e47071fdb69ed3e8261d5c15a62`; stage0 448 bytes differ, main/part2/part3 identical.
Everything in v2, plus the one start/stop step stock service mode has and our
normal-boot path lacked (`docs/findings/usb-enumeration.md`, bottom):

| name | addr `[stage0]` | change | role |
|---|---|---|---|
| CAVEBU tail | `0x4d73e` | `bl 0x4fdc4` → `bl 0x4d7f0` | start goes through QSTART |
| QSTART | `0x4d7f0` | 12 B | `0x51424` (stock: main turns BLE advertising and BT scans off) then `0x4fdc4` |
| STOPHOOK | `0x4f97a` | `bl 0x4fe54` → `bl 0x4d7fc` | router case `0x808` |
| QSTOP | `0x4d7fc` | 12 B | `0x4fe54` then `0x4f248` (stock undo: ch `0x10` cmd `0x0b`, ch `0x12` cmd 1) |
| UNPLUGHOOK | `0x5944c` | `movw r0,#0xc01` → `bl 0x4d808` | cable-unplug event post |
| UNPLUGCAVE | `0x4d808` | 48 B | not service mode and stack open → refcount = 1, post `0x808`; returns `0xc01` |

Consequences to know before flashing it:
- While a cable is plugged the speaker is in "USB mode" like stock service mode:
  not connectable/discoverable over BT and **no BLE advertising (no app, no BLE OTA)**
  until a BT triple click or unplugging. This includes a wall charger, because there is
  still no host-vs-charger detection. Re-flashing needs the cable out (or a triple click).
- Whether this cures the Windows rear-port failure is `[hyp]`; run the zero-flash
  service-mode test first (STATUS.md), it says whether this variant can help at all.
