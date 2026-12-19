# usb-parity-full-v3 (stage0 only)

Supersedes `usb-parity-full` (`0.6.5.6`) and `usb-parity-full-v2` (`0.6.5.7`),
fixing every lifecycle, enumeration-timing, UAC1 topology, button, and power-off
defect identified in the 2026-12-18/19 audit. Reports **0.6.6.0** (flashed and
confirmed live on 2026-12-19: Rear USB-C audio, Windows speaker endpoint +
software volume slider, `Vol±`, `Play/Pause`, and BT triple-click all work).

- Build/verify: `python patches/usb-parity-full-v3/build.py`
- Emulated functional test (Unicorn, real patched caves + router + key lookup +
  `0x59e32` power-off + SP 8-byte alignment check at every call):
  `python patches/usb-parity-full-v3/emu_test.py captures/patch-candidates/usb-parity-full-v3/stage0_patched.bin` → **ALL PASS (26/26)**
- Container (gitignored): `captures/patch-candidates/usb-parity-full-v3/Go4_ota_all0640_usbparity_full_v3.bin`,
  md5 `09e1369a57f77135fc3feb7a3c4f8ade`, stage0 diff 655 bytes (full 4-partition;
  **main, part2, part3 byte-identical to stock**; all 4 outer CRCs + stage0
  inner CRC validated on round-trip extract).
- UAC1 descriptor fix (`0.6.6.0`, `bcdDevice 0x0004`): removes the empty 10-byte
  Feature Unit 2 (`bmaControls = 00 00 00` caused Windows `usbaudio.sys` to skip
  `#msft_wave`/`#msft_topo`) and wires Output Terminal 3 directly to Input
  Terminal 1 (`bSourceID = 1`, `AC wTotalLength = 0x1e`, `Config wTotalLength = 0x85`,
  `RPTR = 0x5db45`, string table unmoved at `0x5db6f`).

## What changed vs `0.6.5.6` / `0.6.5.7` (`v2`)

| Edit | Address `[stage0]` | What it fixes |
|---|---|---|
| `CAVE0` | `0x5e3b8` (from `0x59428`) | Fixes 4-byte stack misalignment (`push {lr}` → `push {r4, lr}`) and gates on **`byte0 == 1`** (normal ON) instead of `!= 2`, eliminating the `byte0 == 0` (powered-off charging) 11.36s USB attach/timeout storm (1,239× `VID_0000&PID_0002` overnight on 2026-11-11). |
| `VOLCAVE` | `0x4d768` (from `0x4f8d6`) | Fixes fall-through into `0x5a298` when USB is inactive (`dostep` now returns immediately after `bl 0x4f510` so BT `Vol±` never touches HID). |
| `PLAYCAVE` | `0x4d7a4` (from `0x4f84e`) | Gates HID Play/Pause (`04`/`00` via stock `0x5a298`, 8-byte aligned SP) on `[0x20000598+0] != 0 && [+0x30] != 0` and returns `0` when sent so stock BT AVRCP (`0x4fa38`) is skipped (no HID + AVRCP double-toggle cancellation); active calls (`0x4fae0`) still work; when USB is not active, calls stock `0x4fa90`. |
| `BTCAVE` + `TBL` | `0x4d7dc` (from `0x50a9c`), `0x5d1ac` | Native BT triple-click toggles `0x808` (clearing `configured`, **no forced refcount overwrite**) vs `0x806` (guarded by `0x540a0()` in `CAVEBU`). |
| `STOPCAVE` | `0x4d808` (from `0x4f97a`) | Underflow guard (`refcount == 0` → no-op) + always clears `[0x20000598+0]` and `[0x20003240]` before `0x4fe54`, so `VOLCAVE`/`PLAYCAVE` immediately return to BT mode on stop. |
| `UNPLUGCAVE` | `0x4d82c` (from `0x5944c`) | Plain normal-mode unplug teardown (**no `--btquiet`**): clears `[0x20000598+0]` and posts `0x808` when `byte0 == 1` and USB is open, restoring BT audio, BT `Vol±` (no 2s freeze), and clean D+ drop for replug. |
| `PWROFFCAVE` | `0x4d85c` (from `0x59e98`) | On `0x902` power-off in normal mode (`byte0 == 1`) with USB open (power button or 10s Play+BT chord while plugged in), clears session bytes and calls `0x4fe54` before main cmd 8 power-off. Mode 2 stays stock. |
| `CAVEBU` | `0x4d88c` (from `0x4f974`) | (1) Re-entry guard on `[0x20000598+4] != 0` keeps refcount strictly 0/1; (2) cable-present check (`0x540a0()`) before and after settle; (3) calls `0x453fc(0,7,10)` only when `0x4f4d2() == 1` and **aborts** on 1s timeout; (4) unconditional **180 ms settle delay** (`18 × 10 ms`) before `0x4fdc4` so USB-C D+/D− contact bounce & `SC89619D` VBUS inrush finish before D+ pull-up; (5) zeroes stale `[0x20000598+0]` (`configured`) and `[0x20003240]` (`FADDR`). |

## Recovery window
No reset vector, scatter-load, BLE, or OTA path is touched, and `main`/`part2`/`part3` are byte-identical to stock. A no-USB boot runs 100% stock code (only `KEYHOOK` is on the key-post path, passing every non-`0xe09` event straight to `0x51ff8`).
