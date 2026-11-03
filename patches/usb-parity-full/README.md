# usb-parity-full (stage0 + main)

Combined offline candidate = **usb-parity-hid-winvol** (host-owned USB volume)
+ **usb-parity-mainfeat-v2** (Play/Pause HID sourcing + BT triple-press BT⇄USB
route switch). Everything is re-derived from STOCK (`captures/firmware0640/
{stage0_40000.bin,main_00000.bin}` + `captures/Go4_ota_all0640.bin`), asserting
every original byte. Offline build + disassembly verification only. **Never
flashed or transmitted by the assistant.**

Reports firmware **0.6.5.6**. Container (gitignored):
`captures/patch-candidates/usb-parity-full/Go4_ota_all0640_usbparity_full.bin`
md5 `5fe66baaf959fab3678c03dcfb1926db`.

## Hypothesis
The device currently runs winvol (0.6.5.4): USB-C audio with the normal DSP/EQ
chain, host-owned volume, and the Windows enumeration/volume fixes. This build
adds mainfeat-v2's two app-behaviour features (Play/Pause sourcing + a BT-button
triple-press route toggle) on top of winvol's verified stage0, so a single image
delivers full BT-parity behaviour over USB. No new reverse-engineering: both
halves are already built and verified; the work here is resolving the address
collisions so the two cave sets coexist byte-correctly.

## Edit table
`[img] addr: old → new`. All stage0 addresses load at 0x40000; main at 0x0.

### stage0 — winvol base (win8 + host-owned volume)
| name | addr | old → new | role |
|---|---|---|---|
| HOOK | 0x59428 | `4ff44060` → `04f0c6ff` | `mov.w r0,#0xc00` → `bl 0x5e3b8` (CAVE0) |
| CAVE0 | 0x5e3b8 | `FF*32` → code | USB-mode gate thunk (tail pad, outside inner CRC) |
| EDIT1 | 0x4f278 | … → … | service-mode USB setup → start path |
| EDIT4 | 0x56616 | `3033` → `3133` | `adds r3,#0x31`: version 3rd group → '5' |
| EDIT8 | 0x56622 | `3031` → `3631` | `adds r1,#0x36`: version last digit → '6' |
| BCDDEV | 0x5dab8 | `0100` → `0300` | bcdDevice 0x0001 → 0x0003 (Windows cache-bust) |
| DESC | 0x5db34 | 59B UAC blob → HID iface+EP+report | add HID interface/EP/report descriptor |
| DTOT | 0x5dac0 | `b100` → `8f00` | wTotalLength 0xb1 → 0x8f |
| DNIF | 0x5dac2 | `04` → `03` | bNumInterfaces 4 → 3 |
| RPTR | 0x5ac94 | `0x20000558` → `0x5db4f` | GET_DESCRIPTOR(report) source ptr |
| RGET | 0x5ac58 | … → … | report-descriptor GET handler |
| FUCTL | 0x5daf3 | `010202` → `000000` | UAC Feature-Unit bmaControls cleared (host SW-scales) |
| RHOOK | 0x4f8d6 | `fff71bfe` → `fdf747ff` | Vol± router: `bl 0x4f510` → `bl 0x4d768` (VOLCAVE) |
| VOLCAVE | 0x4d768 | 55B dead parser → code | Vol± gated: skip DSP step when USB up, HID-only |
| REDIR | 0x4f974 | `00f026fa` → `fdf7d2fe` | `bl 0x4fdc4` → `bl 0x4d71c` (bring-up thunk) |
| CAVEBU | 0x4d71c | 40B dead parser → code | USB bring-up (wait core1 ready, then 0x4fdc4) |
| FADDRFIX | 0x528ee | `d4f80401` → `faf729ff` | SET_ADDRESS apply: inline → `bl 0x4d744` |
| FADDRCAVE | 0x4d744 | 24B dead parser → code | deferred SET_ADDRESS apply |
| SEHOOK | 0x52912 | `8021c4f80411` → `faf723bf00bf` | SETUPEND body → `b.w 0x4d75c ; nop` |
| SECAVE | 0x4d75c | 12B dead parser → code | SETUPEND: ack + EP0 state=IDLE + back to 0x52918 |

### stage0 — Play/Pause (mainfeat-v2 F1), PLAYCAVE **relocated**
| name | addr | old → new | role |
|---|---|---|---|
| PLAYHOOK | 0x4f84e | `00f01ff9` → `fdf7a7ff` | router 0xe00 body: `bl 0x4fa90` → `bl 0x4d7a0` (PLAYCAVE) |
| PLAYCAVE | **0x4d7a0** | 88B dead parser → code | bounded HID Play/Pause (usage 0x09cd) over EP0x83, then `bl 0x4fa90` |

### main — BT triple-press route toggle (mainfeat-v2 F2)
| name | addr | old → new | role |
|---|---|---|---|
| MAINHOOK | 0x8ce2a | `fff77bf9` → `48f05df9` | 0x1c case first gate: `bl 0x8c124` → `bl 0xd50e8` (MAINCAVE) |
| MAINCAVE | 0xd50e8 | 114B `FF` pad → code | 3 BT presses/≤700 ms → post 0x7c (BT→USB) / 0x7d (USB→BT); SCRATCH @0x2004ccc8; presses 1-2 = real `0x8c124(1)` |

Plus the recomputed inner-metadata CRCs: stage0 @0x1e3a0
`0xf798464c → 0xc5e89c17`; main @0xd50d0 `0xa2b86cf1 → 0xa5dbb4cf`.

## Collision resolutions (the reason this is a merge)
1. **PLAYCAVE vs VOLCAVE both originally wanted 0x4d768.** winvol's VOLCAVE
   takes `[0x4d768, 0x4d79f)` (55 B). mainfeat-v2's PLAYCAVE (88 B) is relocated
   to sit after it and PLAYHOOK is repointed.
   **Off-by-one correction vs the task brief:** the brief said "relocate PLAYCAVE
   to 0x4d79f (immediately after VOLCAVE)". 0x4d79f is **odd**. A Thumb `BL` can
   only target a halfword-aligned (even) address — keystone silently encodes
   `bl #0x4d79f` as `bl #0x4d79e`, which lands **inside VOLCAVE's REPTBL data**
   (0x4d79c..0x4d79f) → misexecution / brick (verified: `bl #0x4d79f` →
   `fdf7a6ff` decodes to `bl #0x4d79e`). So PLAYCAVE is placed at the next even
   address **0x4d7a0**, leaving the single dead-code byte @0x4d79f (stock `0xd0`,
   inside the unreachable AT parser) untouched. The dead AT-parser region
   `FUN_0004d71c` `[0x4d71c, 0x4dd7a)` then holds, non-overlapping and in order:
   `CAVEBU[0x4d71c,0x4d744) · FADDRCAVE[0x4d744,0x4d75c) · SECAVE[0x4d75c,0x4d768)
   · VOLCAVE[0x4d768,0x4d79f) · (stock gap byte 0x4d79f) · PLAYCAVE[0x4d7a0,0x4d7f8)`
   — all inside 0x4dd7a, all stock-dead.
2. **Vol± path source of truth = winvol, not win8/mainfeat-v2.** winvol replaced
   win8's CAVE1 HID-send path: `RHOOK → VOLCAVE @0x4d768`, and win8's old CAVE1
   slot @0x5e3d8 is left byte-identical to stock (`0xFF`). This build uses
   winvol's version and does **not** apply win8/mainfeat-v2's CAVE1 edit; the
   build asserts 0x5e3d8 is stock `0xFF*35` both before and after. No dangling
   or double-applied Vol± cave.
3. **Version byte conflict** (winvol '4', mainfeat-v2 '3'). One new distinct
   value: 3rd group '5' kept @0x56616, last digit '6' @0x56622 (`adds r1,#0x36`)
   → **0.6.5.6**.
4. **bcdDevice** stays winvol's 0x0003 (the config-descriptor set is
   byte-identical to winvol's, so no further bump needed).

## Code-cave proof (why the space is free)
`FUN_0004d71c` (0x4d71c..0x4dd7a, ~1.6 KB) is the dead AT-command parser with
**zero callers**; MAINCAVE @0xd50e8 is main `0xFF` pad beyond the inner image
(len 0xd50cc). The build runs a full-image branch + byte-granular 32-bit-pointer
scan for every cave, on both stock and the final image:
- **STOCK:** each cave has no inbound branch (CAVEBU shows its own pre-existing
  hook site 0x44076) and no pointer references.
- **FINAL:** each cave has exactly one live inbound entry — its hook —
  (FADDRCAVE←0x528ee, SECAVE←0x52912, VOLCAVE←0x4f8d6, PLAYCAVE←0x4f84e,
  MAINCAVE←0x8ce2a) and zero external interior/pointer refs.

The scan reports a few "in-band spurious" decodes (e.g. a `beq` at 0x4d79e from
VOLCAVE's `00` REPTBL tail + the `d0` gap byte decoding as a branch into
PLAYCAVE, and PLAYCAVE/MAINCAVE's own intra-cave branches). These are filtered
because their *source* is itself inside the dead/unreachable cave band — they are
not real control flow. All real branch targets (VOLCAVE cbz→0x4d77c /
cbnz→0x4d780; PLAYCAVE cbz/cbnz/beq→0x4d7f4, cbnz→0x4d7f0, internal `send`
0x4d7bc; MAINCAVE's branches) land on instruction boundaries; literal pools /
alignment intact; MPS stays stock 64; descriptor bLength chain still terminates
at 0x5dbaf.

## Verification (all pass)
- stage0 inner go4 CRC recomputed over `[0x40000:0x5e39c)`; main inner go4 CRC
  over `[0x0:0xd50cc)` with the 20-byte trailer @0xd50d4 (`0x5f110008`) and tail
  word @0xdcffc (`0x3200054b`) asserted stock.
- Full 4-partition repack; re-extract validates all 4 outer CRCs.
- **part2 (id 3) and part3 (id 6) byte-IDENTICAL to stock** (sha256 asserted).
- **stage0 diff = 372 bytes, 0 unexpected** (= union of its edits + 4 CRC bytes).
- **main diff = 118 bytes, 0 unexpected** (= MAINHOOK + MAINCAVE + 4 CRC bytes).
- SCRATCH 0x2004ccc8..+16 reference scan = 0 in both images (stock and final).
- Full disassembly of every code edit from the round-tripped container, incl.
  the relocated PLAYCAVE at 0x4d7a0, VOLCAVE, MAINCAVE, and the three hooks'
  `bl` targets (PLAYHOOK→0x4d7a0, RHOOK→0x4d768, MAINHOOK→0xd50e8).

## Recovery-window argument
No reset vector, scatter-load, or BLE-init path is touched (manifest reset
vectors unchanged: stage0 0x40071, main 0x71). All edits sit in the dead AT
parser, the tail pad, descriptor data, the version adders, the EP0 ISR fixes, or
the two router hooks — none on a no-USB boot path. A no-USB boot behaves exactly
like stock/winvol: PLAYCAVE fast-no-ops when the HID interface is not configured;
MAINCAVE's presses 1-2 still run the real `0x8c124(1)` reconnect. The winvol
base this stacks on is the currently-flashed, device-healthy line, so the
recovery window is as intact as winvol's. The decision to flash remains the
user's, on present hardware in normal BT mode, via `tools/ota_sender.py`.

## Per-feature confidence
- **Host-owned volume (winvol FUCTL + VOLCAVE + RHOOK + BCDDEV):** sound by
  construction; carried byte-identical from winvol. Live-confirmed pending.
- **Play/Pause HID sourcing (F1):** medium-high and safe. Bounded (≤~200 ms,
  0 ms when the host isn't consuming reports), fast-no-ops when HID isn't
  configured or a report is in flight.
- **BT triple-press BT⇄USB route switch (F2):** safe but efficacy **unproven** —
  it posts events 0x7c/0x7d to the stock USB state machine's own queue; whether
  that queue actually performs a live route teardown/bring-up is untested and may
  be a silent no-op. It never adds stack depth/reentrancy to the 0x1c path and
  presses 1-2 keep stock reconnect, so a no-op failure mode is harmless.

## Residual risks
- F2 route switch may be a silent no-op (above).
- CRC-valid-but-behaviourally-wrong stage0 remains the only brick vector
  (Q5, ROM-only rollback, unprovable) — same class as every build in this line.
- SCRATCH @0x2004ccc8 is argued above main's ZI top with a self-initialising
  MAGIC cookie; if a future main revision extends ZI past it, state would need
  re-siting (not a concern for 0.6.4.0).
