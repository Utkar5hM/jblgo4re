# usb-parity-hid-win6 (stage0)

Spec-correct USB bring-up. Supersedes win4/win5. Offline-built and
disassembly-verified. **Never flashed by the assistant.**

## Hypothesis
The Windows XACT_ERROR (xHCI code 4 / 0xC0000011) and Linux -71 (EPROTO) on the
first `GET_DESCRIPTOR(Device)` are a **pull-up-before-EP0/PHY-ready race, not a
`bMaxPacketSize0` mismatch**. A static MPS mismatch cannot be cured by a time
delay, but a readiness wait does fix it. So:

1. **EP0 `bMaxPacketSize0` stays STOCK 64.** Both OSes issue the first full-speed
   device-descriptor read as a 64-byte request; stock EP0 emits 64 fine. win4's
   three MPS→8 edits are **reverted** (omitted here).
2. Keep a USB-readiness wait before the pull-up, but **bounded** (~1s cap) so it
   can never wedge the button/event pump for ~5s like win2/win3 did.
3. **Single clean attach** — no disconnect→reconnect bounce (win3's trick is
   removed).
4. Order: arm USB IRQ#7 → wait-until-ready (bounded) → gadget bring-up
   (`FUN_0004fdc4` installs descriptors, configures EP0, asserts the pull-up
   last).

This is the middle path: win2/win3's ~5s (500×) wait wedged the buttons; win5
removing the wait entirely caused the Linux -71 storm; the ~1s-capped wait gates
the pull-up on PHY/clock lock yet cannot wedge the pump.

## Edit table (`[stage0]`, all asserted against stock)
| id | addr | old → new | meaning |
|---|---|---|---|
| HOOK | 0x59428 | `4ff44060` → `04f0c6ff` | `mov.w r0,#0xc00` → `bl 0x5e3b8` (USB-plug hook) |
| CAVE0 | 0x5e3b8 | `ff`×32 → (32B) | plan-a-min: post `0x806` on normal-boot plug |
| EDIT1 | 0x4f278 | (18B) → (18B) | USB-start thunk also resends stored EQ (`bl 0x43184`) |
| EDIT4 | 0x56622 | `3031` → `3931` | version digit `'0'`→`'9'` ⇒ reports **0.6.4.9** |
| BCDDEV | 0x5dab8 | `0100` → `0200` | bcdDevice 0x0001→0x0002 (Windows cache-bust) |
| DESC | 0x5db34 | CDC block (59B) → HID if+desc+int-IN EP + report desc | |
| DTOT | 0x5dac0 | `b100` → `8f00` | config `wTotalLength` 0xb1→0x8f |
| DNIF | 0x5dac2 | `04` → `03` | config `bNumInterfaces` 4→3 |
| RPTR | 0x5ac94 | `&0x20000558` → `&0x5db4f` | std-if handler literal → &report desc |
| RGET | 0x5ac58 | (10B) → (10B) | std-if `GET_DESCRIPTOR(0x22)` returns (&report desc, 27) |
| RHOOK | 0x4f8d6 | `fff71bfe` → `0ef07ffd` | Vol+- router `bl 0x4f510` → `bl 0x5e3d8` (HID-send cave) |
| CAVE1 | 0x5e3d8 | `ff`×35 → (35B) | HID-send cave + report table |
| REDIR | 0x4f974 | `00f026fa` → `fdf7d2fe` | `bl 0x4fdc4` → `bl 0x4d71c` (bring-up thunk) |
| CAVEBU | 0x4d71c | 40B stock parser prologue → 40B thunk | spec-correct bring-up thunk |
| (CRC) | 0x5e3a0 | inner metadata go4 CRC `0xf798464c` → `0xa8ecdd02` | recomputed over [0x40000:0x5e39c) |

**Changed from win5:** win4's MPS edits DMPS0 @0x5dab3, EP0HW @0x5a440,
EP0SW @0x5a7f4 are **omitted** (EP0 MPS stays stock 64); the CAVEBU thunk is
rewritten (arm IRQ → bounded wait → fdc4 → return, no reconnect); EDIT4 bumped to
0.6.4.9.

## CAVEBU bring-up thunk (@0x4d71c, 40B, no literal pool)
```
0x4d71c  10b5      push {r4,lr}
0x4d71e  0020      movs r0,#0        ; FUN_000453fc arg1 (unit 0)
0x4d720  0721      movs r1,#7        ; arg2 (USB IRQ #7)
0x4d722  0a22      movs r2,#0xa      ; arg3 (priority 0xa) -- same as f43e
0x4d724  f7f76afe  bl 0x453fc        ; ARM USB IRQ #7, non-blocking
0x4d728  6424      movs r4,#0x64     ; iteration counter = 100
loop:
0x4d72a  01f0d2fe  bl 0x4f4d2        ; poll USB engine state (returns 0..3 in r0)
0x4d72e  0228      cmp r0,#2
0x4d730  05da      bge 0x4d73e       ; READY (>=2) -> break immediately
0x4d732  42f21070  movw r0,#0x2710   ; 10000 ~ 10 ms (same count f43e uses)
0x4d736  0df0cffe  bl 0x5b4d8        ; thunk_FUN_0004a428 settle delay
0x4d73a  641e      subs r4,r4,#1
0x4d73c  f5d1      bne 0x4d72a       ; up to 100x
done:
0x4d73e  02f041fb  bl 0x4fdc4        ; gadget bring-up (desc+EP0+pull-up LAST)
0x4d742  10bd      pop {r4,pc}
```
- Modelled on `FUN_0004f43e` @0x4f43e: arm IRQ via `FUN_000453fc(0,7,0xa)`, then
  poll `FUN_0004f4d2()>=2`. Stock f43e loops up to 500× ~10ms (~5s); this caps at
  100× (~1s) and breaks as soon as ready.
- `FUN_0004f4d2` takes no args and returns the USB engine state in r0
  (confirmed from f43e @0x4f444 and @0x4f47c–0x4f482: `bl 0x4f4d2 ; cmp r0,#2 ;
  blt loop`). r4 is the loop counter, callee-saved across the bls (push/pop).
- No literal pool; all branch targets verified on instruction boundaries:
  `bge`→0x4d73e (`bl 0x4fdc4` start), `bne`→0x4d72a (`bl 0x4f4d2` start),
  bls to 0x453fc / 0x4f4d2 / 0x5b4d8 / 0x4fdc4 function entries.
- **No reconnect:** thunk ends `bl 0x4fdc4 ; pop {r4,pc}`. win3's
  disconnect→settle→reconnect and the 0x40048000 controller-base literal are
  gone — single clean attach.

## Why the space is free (code-cave proof)
The thunk overlays the prologue of the AT-command parser `FUN_0004d71c`, dead in
the no-CDC HID build. A full-image capstone branch + 32-bit-word pointer scan over
the used range [0x4d71c, 0x4d744) finds **exactly one** inbound hit: `bl 0x4d71c`
@0x44076 to the ENTRY, inside the dead "App USB Transmit" CDC task (0x44044) that
first blocks forever on a 60-byte read of the removed CDC EP 0x04 OUT ring. **Zero**
branches or word pointers target any interior byte, so overwriting the prologue
cannot split a live path. 0x4d71c is inside the inner-metadata-CRC region
[0x40000:0x5e39c), so the recomputed inner go4 CRC covers it.

## Worst-case pump-block time
`FUN_0004f7c8`'s 0x806 handler runs in the shared message-pump/button task. The
patch-introduced block is: IRQ arm O(1) + readiness poll + fdc4. The readiness
loop is bounded at **100 × ~10ms = ~1s absolute**, and breaks early (a few ms) as
soon as `FUN_0004f4d2()>=2` on a real host. `FUN_0004fdc4` carries a stock bounded
IPC handshake present on **any** 0x806 path (inherited, not introduced). No
multi-second wait; the buttons can never wedge for ~5s.

## Recovery window
Every changed byte is on a USB-plug / USB-enumeration / value-only path (0x806
redirect, bring-up thunk, HID descriptor + request handler, Vol+- router,
bcdDevice, version digit, inner CRC). None touches reset, scatter-load, or BLE
init. A no-USB boot executes stock code → BLE/OTA stays alive → image stays
re-flashable.

## Expected observable result
Clean first-try USB enumeration on both Linux and Windows (the readiness wait
gates the host-visible pull-up on PHY/clock lock), a single clean attach, HID
consumer-control so the physical Vol± move host volume, stored EQ resent at USB
start, and buttons that never wedge. Reports firmware **0.6.4.9**.

## Verification (offline)
- keystone-assembled thunk == hardcoded bytes (40B).
- MPS stock check: device desc byte @0x5dab3 = 0x40, EP0 config @0x5a440 =
  `movs r1,#0x40`, @0x5a7f4 = `movs r0,#0x40` (both before and after all edits).
- Cave scan: entry-hits=1 (`0x44076`), interior-hits=0, ptr-hits=0.
- Repack + re-extract validates all 4 outer CRCs; **stage0 differs in exactly 209
  bytes (0 unexpected); main/part2/part3 byte-identical to stock.**
- Thunk, REDIR, HID descriptor, report descriptor, string-table chain, version
  digit all disassemble/parse correctly from the round-tripped container.
- Inner metadata go4 CRC recomputed `0xf798464c` → `0xa8ecdd02`.

## Live-test-only (honest notes)
- That the bounded readiness wait actually produces clean first-try enum on both
  OSes is the central hypothesis and can only be confirmed on hardware.
- Whether `FUN_0004f4d2` reaches ≥2 within the ~1s cap on this USB controller is
  unverified live; if it never does, the thunk still proceeds to `fdc4` after ~1s
  (degrades to the win5 no-wait behaviour, not a wedge).
- HID host-volume and EQ-resend behaviour inherit prior builds' live status.

## Artifacts (gitignored)
`captures/patch-candidates/usb-parity-hid-win6/`
- `Go4_ota_all0640_hid_win6.bin` — full 4-partition container, md5
  `15d982954c8d63d35c3ef6fe098d88fd`
- `Go4_ota_all0640_hid_win6.bin.json` — version 0.6.4.9, targetPID 20e4
- `stage0_patched.bin`, `stage0.bin`, `extract/`
