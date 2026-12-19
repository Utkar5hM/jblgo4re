# Status board

_Lead-owned. Updated 2026-12-19._

## Current state (2026-12-19)
- **FLASHED & WORKING LIVE: `usb-parity-full-v3` (`0.6.6.0`).** Stage0-only (`main`/`part2`/`part3` byte-identical to stock). Confirmed live on Windows Rear USB-C (`6&F7C04ED&0&1`, `REV_0004`, zero `VID_0000` errors): USB audio plays through `Speakers (JBL Go 4)` with native Windows software volume scaling, physical `Vol±` and `Play/Pause` work over HID, unplug teardown restores BT, and BT triple-click toggles USB⇄BT. Fixed Windows `usbaudio.sys` missing `#msft_wave`/`#msft_topo` by removing empty Feature Unit 2 (`Input Terminal 1 → Output Terminal 3` directly). Fixed `tools/ota_sender.py` BLE `0x44` 1-byte length framing + 8-packet sliding-window `--ack` mode for reliable Windows BLE OTA. `[live]`
- **Known remaining UX quirk on `0.6.6.0`:** When BT A2DP is already actively streaming/connected and you switch to USB via BT triple-click, `[main] 0x92298` (`0x922c0: ldrb r1, [r3, #0x11]`) defers USB audio because A2DP owns the stream (`obj+0x11 == 1`). Disconnecting BT and toggling USB off→on lets USB claim the DSP stream. `[live]`/`[static]`
- **Full audit + Windows PnP forensics completed (`2026-12-18`).** Both unmodified stock `0.6.4.0` (`2026-04-24`, `2026-10-31`) AND patched `0.6.5.6` (`REV_0003`) were intermittent on Rear USB-C (`6&F7C04ED&0&1`); `usb-enum-bisect` and `--btquiet` are **retired** (`docs/findings/usb-enumeration.md` bottom). `[live]`

## Next actions (need the user, present)
1. **Optional follow-up (`0.6.6.1`):** Hand off audio cleanly from active BT A2DP → USB when switching to USB (either pause/yield A2DP before `0x4fdc4` from stage0, or allow USB preemption in `main` `0x92298`).
2. **Do NOT flash `usb-enum-bisect` (`0.6.6.1`/`0.6.6.2`) or `0.6.5.8 --btquiet`:** retired by 2026-12-18 PnP forensics.

## Open leads
- **Chord does not power off on 0.6.5.6 (user, 2026-11-16).** Key path is stock; open: was the cable in (USB stack open while main is asked to power down), and does the power key still switch off. Details: findings/usb-mode.md bottom.
- No host-vs-charger discrimination: USB starts on any cable. If `--btquiet` proves out, add it (e.g. stop USB when the host has not configured the device within a few seconds of plug).
- Plain v2 has no unplug teardown (refcount grows per replug; the triple click forces it to 1). The `--btquiet` variant stops USB on unplug.
- Closed: `[stage0] 0x4a6f8` (AT reply sender on EP `0x83`) is unreachable. Its callers are the dead AT parser `0x4d71c` and the key-diag report `0x40af4`, gated by `0x200004e8`, which only the parser writes; v2 also removes the only producer of `0xa03` (the chord that started the parser task).

## Where we are (background, 2026-11-02/03)
- Stock service mode lives in **stage0**: `0x901` → `0x806` → USB setup `[stage0] 0x4fdc4` (IPC ch `0x10`, 48 kHz/16-bit, `0xc0`-byte blocks), then `[stage0] 0x4f278` = `0x4f510(0, 1, 0x20)`. The EQ config sender `[stage0] 0x43184` (ch **`0x0a`** via `0x4f588`, handle `0x20000518`) is **not** called on this path. `[static]`
- **Ch `0x11` cmd 2 is a DSP level/volume command, not a route switch.** Its only sender is `[stage0] 0x4f510(_, sub, val)`. sub 1 = set level: USB start sends 32, `0x59dd8` restores a saved level on `0x906`, the CDC `AT+HMDevVOL=` sends 0..16, and the ramp `0x578b0` steps toward `0x20000258[0]`. sub 2/3 = step up/down, from events `0xf05`/`0xf06` in `0x4f7c8`. `[static]` What sub 1 = 32 means on the DSP scale (above the AT range of 16) is unknown. `[hyp]`
- So stage0 already has a volume-control primitive. Restoring Vol± in USB mode may only need key events → `0xf05`/`0xf06` (or `0x4f510(…,2|3,0)`). `[hyp]`
- In service mode: no button action, CDC silent (including with the KIN diag gate on), no BLE advertising, and UAC volume is a dummy RAM table. `[live]`
- Codex's offline candidate (`patches/go4-0640-usb-controls`) is **not adopted**. It patches stage0, drops `0x4d6fc`'s body, and sends keys to the host instead of the speaker. Rationale: findings/usb-mode.md.
- Normal-mode volume path is mapped in main (`0x928c0` → `0x8cd2c` → `0x8e128`/`0x8deb4`), but the final gain consumer is unknown. `[static]`
- Offline OTA rebuild works (custom CRC). **Host-side OTA handshake is now mapped (Q6): setup `0x43` → seq-counted `0x44` chunks into the inactive bank → device readback-CRCs each partition and reports status → host-gated `0x4d` apply (flip+reset is unconditional).** A setup+data dry-run that never sends `0x4d` is reversible and safe. Recovery of a *bad-but-valid* stage0 still unproven (Q5).
- **Flash is A/B banked.** OTA IDs 1 (stage0), 2 (main) and 3 (DSP) live in slots {0,1,2} or {4,5,6}. ID 6 (part3) is a fixed slot. The bank selector at flash `0x3000` holds magic `0x5aa5`, two u16 sequence counters and a flag byte `+3`. OTA writes to the inactive bank, checks the CRC per partition, and only on apply (opcode `0x4d` → `0x597a0` → `0x40fb8`) bumps the counter, sets `+3 = 1` and resets. `[static]`
- **No boot-time image verification exists in stage0 or main.** Bank choice and any rollback must be done by an unseen mask ROM at `0x400000` (main's NMI handler lives there). Nothing in either image clears flag `+3`, so it may be a ROM "trial boot" flag, but that's unproven. `[hyp]`
- **Rule: only ever send a full 4-partition container** with unchanged stage0, DSP and part3. A main-only OTA would flip to a bank holding stale or blank stage0/DSP. `[static]`+`[hyp]`
- CDC has no firmware-write command, so it can't be a recovery channel. The full AT list is in `docs/findings/cdc-at-commands.md`. `[static]`
- **Dual core, concurrent:** stage0 = core 0 (USB, power, button scanner, OTA, DSP level/EQ requests), main = core 1 (BT stack in mask ROM, app, DSP mailbox). The IPC channels (ch `0x0a` EQ, `0x10` USB stream, `0x11` level, `0x12` power/mode) go core0→core1, **so main sits on the far end of the USB audio path too.** Main stays alive in service mode. `[static]` Details: findings/firmware-images.md.
- **USB audio is a separate boot mode.** The Play+BT chord toggles the persisted flag `cfg[4]` and powers off. The next boot sets PowerOffStatus byte0=2, and 25 stage0 checks of `0x59a14()==2` then strip features. In that mode the key filter (`[stage0] 0x4d682`) passes only `0xa01`/`0x600`, so Vol± are dropped. `[static]` Details: findings/usb-mode.md.
- **Main already handles USB like A2DP** (same EQ preset copy, alg init, gain). The audible gap is the stored app EQ: stage0 sends it over ch `0x0a` (main forwards it raw to the DSP) only on BT/settings events, **never at USB start**. Vol± from stage0 `0xf05`/`0xf06` already reaches main's volume handler. `[static]` Details: findings/dsp-eq.md.
- Buttons: stage0 scanner → key table → filter `0x4d674` → events. Masks `0x20`/`0x40` → `0xf05`/`0xf06` → ch-`0x11` level step (probably Vol±). **Root cause of dead Vol± in service mode (Q4 closed): the scanner never starts — `0x4cd38` posts scan-start msg `0x700` only if gate byte `[0x200010b8+9]`≠0, and that byte is the power-key GPIO read at boot (`0x4d3e4`←`0x4d398`); the byte0==2 reboot holds no key so it stays 0. Everything downstream (gesture, `0x50a24` post, pre-filter `0x529fc`, router `0x4f7c8`, ch-`0x11` step) is mode-clean. `usb-parity-v2` = v1 + `0x4cd80 08d0→00bf` (NOP the gate) forces the scanner on.** `[static]`/[hyp byte=0] Details: findings/buttons.md.

## Strategy
**Goal (user, 2026-11-02): USB mode should behave exactly like Bluetooth mode, just over USB** (same DSP chain/EQ, buttons, volume).
Q1 shows both cores keep running, and Q4b shows USB mode is a stripped boot mode (byte0==2). **Preferred plan (A'):** keep a normal boot (byte0≠2, so BT app, keys and EQ all intact) and start the existing USB audio path (`0x806` → `0x4fdc4`) when a USB host is attached, relaxing the `byte0==2` condition in `[stage0] 0x59e32`. Then make sure main routes that stream through the A2DP-equivalent DSP chain (Q3). Fallback (B): stay in the boot mode and whitelist keys plus resend EQ. Earlier framing: make main treat the USB stream like an A2DP source (same DSP setup and EQ), and make the stage0 key filter pass keys in USB mode. Both are probably small, targeted patches. Original framing:
- **A. USB in normal mode**: keep the main app running (buttons, EQ policy) and start the existing USB audio path (`0x806` setup) from normal operation, so PCM flows into the processed route. Preferred if service mode turns out to stop or bypass main.
- **B. Upgrade service mode**: after `0x806`, also send the EQ profile (`0x43184`, ch `0x0a`) and let keys through the stage0 filter so Vol± reaches `0xf05`/`0xf06` → ch-`0x11` steps on the speaker itself. This is now folded into the plan above.

Either way, a patch should touch as little as possible and should leave the recovery path (Q5) intact.

## Open questions
| # | Question | Start from | Owner |
|---|---|---|---|
| ~~Q1~~ | Answered: dual core, concurrent, IPC via shared RAM `0x20010000` + doorbell. Main stays alive in service mode `[hyp, strong]` | — | — |
| ~~Q2~~ | Answered: ch `0x11` cmd 2 = level set/step (see above). Follow-ups: who posts `0xf05`/`0xf06`; ramp target writer `0x20000258[0]`; `0x59550` and gate `*DAT_43248+10` inside `0x43184` | `[stage0] 0x4f7c8`, `0x578b0`, `0x43184` | — |
| ~~Q3~~ | Answered (see Where we are). Open: DSP path of `0x4097ac(2)` vs `0x60100`; `0x8e740` mode values. Old: **Main side of the USB stream:** which main handler serves IPC ch `0x10` (cmds 7/2/3/8) and how does it feed the DSP? How does that differ from A2DP stream start (DSP route, EQ/effects setup, ch `0x0a` handling)? | `[main]` IPC table `0xb1f05`, DSP mailbox `0x157b0`/`0xb0970`/`0x7d4fc`, App Task DSP `0x76028` | tracer (round 2) |
| ~~Q4~~ | Answered (gate = `0x4d682` whitelist in byte0==2 mode). Old row: Pipeline mapped. Still open: which filter condition or scanner gate kills keys in service mode? Who writes runs +0/+9/+0xd (`[main] 0x2c644`) and the filter bytes, and what are their values after the Play+BT chord? | `[stage0] 0x4d674`, `0x4cd8c`; `[main] 0x2c644` | tracer (round 2) |
| ~~Q8~~ | Answered: the sole normal-boot gate is `[stage0] 0x59e6e`; v2 draft in findings/usb-mode.md | — | — |
| Q9 | What checks the per-partition metadata CRC (`[stage0] 0x5e3a0`) and the unidentified 4-byte trailers at boot? (mask ROM?) Is part3 key/signature material? | findings/ota.md | — |
| ~~Q5~~ | **Answered (verdict in findings/ota.md).** OTA receiver is stage0-only; BLE OTA works in normal mode (needs main ready, `0x4f4d2`∈{2,3}) but is blocked in service mode. No watchdog (`0x4a154`=SYSRESETREQ). No ARM-side rollback/trial-boot/boot-validity check (status record `0x3ff100` read only inside apply; reset vector is plain scatter-load; `+3` write-only; no boot counter). Selector commit non-atomic. **A bad stage0 = potential brick; rollback is ROM-only and unprovable. Do not flash until recovery is proven.** | — | — |
| ~~Q6~~ | **CLOSED (findings/ota.md).** Host protocol confirmed from JBL Portable 6.9.33 APK. Opcodes 0x4a/0x43/0x44/0x45/0x47/0x4d; setup 12B = crc(wordswap)+len(BE)+ver(3)+flag; whole-file setup CRC = `DfuCRC` (MSB-first, init 0, data‖0xFF·4, no final XOR) in `tools/setup_crc.py`; chunk = MTU−7, data frame = `[pkgIndex]+chunk`. Device self-verifies each partition (`0x53b50`→`0x41470`→`0x43d4e`, go4 CRC) and reports status; app aborts on any error, so `0x4d` is only reached after a clean transfer. Sender built: `tools/ota_sender.py` (plan/transmit/commit). Residual risk = CRC-valid-but-bad stage0 (Q5). | done | — |
| Q7 | CoolFlux P-section ISA; where EQ (`setAdjustGain`, `VDSP_SetAlgParam*`) is applied in `player` | `captures/coolflux0640/` | — |
| P1 | (secondary) Which reason-6 power-off fires on the plugged-in shutdown? | `[stage0] 0x59328`, `0x50d30` | — |

## Next round
**`usb-parity-v1`: BUILT and offline-verified 2026-11-02 (not flashed).** Stage0 only, in place, no cave; inner metadata CRC recomputed, trailer kept. Resends the stored EQ (`0x43184`) at USB start and whitelists `0xf05`/`0xf06` (+`0x600`/`0xa01`) in the boot-mode key filter. `patches/usb-parity-v1/{build.py,README.md}`; container in gitignored `captures/patch-candidates/usb-parity-v1/`. Verification: all 4 outer CRCs validate, only stage0 changed, both edits disassemble from the round-tripped container, replaced ranges self-contained. Play/Pause to the host needs a USB HID interface (v2).

**v2 (no-chord auto-start on plug): deferred, not built.** Analysis done (findings/usb-mode.md): normal boot already dispatches `0x806`→`0x4f7c8`→start / `0x808`→stop with no mode gate, so v2 only needs to post `0x806` on host-attach. **Blocker:** stage0 has no data-host-vs-charger discriminator, so auto-start-on-plug would fire on wall chargers (pointless USB enable + DSP level clobbered to 32). Clean trigger = the USB controller's own enumeration event (untraced open lead). **Decision: v1 is preferred** — the Play+BT chord is an unambiguous "enter USB mode" signal and already delivers EQ + Vol±; v2 is deferred until the enumeration trigger is traced.

**BLOCKER FOR BOTH — recovery (Q5, answered): a bad stage0 is a potential brick, rollback is mask-ROM-only and unprovable.** Options: SoC datasheet/SDK (Zgmicro, not public), a sacrificial 2nd unit to test ROM rollback, or finding a ROM UART/USB download mode (needs live, user-present work). **The decision to flash is the user's.** NOTE: the corruption/transfer-bug brick vector is now removed (Q6 closed) — the device re-CRCs each partition and the sender aborts before apply on any error. The only remaining brick risk is that the usb-parity-v1 stage0, though CRC-valid, is behaviorally wrong at boot. v1 is a 42-byte, in-place, disassembly-verified stage0 patch that leaves reset/scatter-load and all other code paths intact, which makes that risk low but not zero.

## FLASHED 2026-11-02 — usb-parity-v1 applied; device healthy
usb-parity-v1 was streamed over BLE and applied (`0x4d`). The Go 4 flipped bank, rebooted, and is responsive (fw 0.6.4.0, PID 0x20e4, control service OK). **Not bricked.** Keys to success + the working `tools/ota_sender.py` recipe are in findings/ota.md ("Q6 FLASHED"). Remaining: user behavioral test that EQ + Vol± now work in the Play+BT USB service mode.

## Flashing (recipe — user-driven, present)
All build/verify is done; sending is the user's call on present hardware in NORMAL BT mode.
1. Dry-run plan (safe, no device): `.venv/bin/python tools/ota_sender.py captures/patch-candidates/usb-parity-v1/Go4_ota_all0640_usbparity.bin`
2. Transmit without applying (writes inactive bank only, reversible, never sends 0x4d): add `--transmit`. Confirm it streams to 100% with every chunk acked.
3. Apply (irreversible): add `--transmit --commit`; it re-verifies a clean transfer, prompts for a typed `FLASH`, then sends 0x4d. Keep the speaker powered and in range.
`guard.sh` blocks the assistant from running the sender; the user runs it (prefix `!`). `tools/setup_crc.py` prints the setup CRC/len for any container.

Q7 (DSP ISA) is deferred unless the ARM side can't explain the EQ gap. P1 stays separate. Don't touch charging or battery cutoff logic.
