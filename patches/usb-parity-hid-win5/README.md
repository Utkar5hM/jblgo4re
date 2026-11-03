# usb-parity-hid-win5

Everything `usb-parity-hid-win4` does (CDC→HID consumer-control host volume +
Windows `bcdDevice` cache-bust + EP0 `bMaxPacketSize0` = 8 Windows `XACT_ERROR`
fix + plan-a-min plug→`0x806` + stored-EQ resend), **with the multi-second
bring-up WAIT removed** to fix a critical regression. Re-derived from **stock**
(`captures/firmware0640/stage0_40000.bin` + `captures/Go4_ota_all0640.bin`);
every original byte asserted. stage0-only; main / part2 / part3 byte-identical to
stock. Reports **0.6.4.8**. Never transmits.

## Critical regression being fixed
win2/win3/win4 routed the normal-boot USB-start (`0x806`) handler `FUN_0004f7c8`
through a bring-up thunk whose first call was `bl FUN_0004f43e`. `FUN_0004f43e`
(`[stage0] 0x4f43e`) does two things:

- **(a)** if `FUN_0004f4d2()==1`, arms USB **IRQ #7** via `FUN_000453fc(0,7,0xa)`
  (`0x4f454`–`0x4f45a`). This is what lets the EP0 ISR `FUN_000528e8` service the
  first SETUP, and it **fixed the Linux `-71`** "device not responding to setup
  address".
- **(b)** then **BLOCKS up to ~5 s**: `movw r7,#0x2710` (10000) / `mov.w r6,#0x1f4`
  (500), then a loop of `bl 0x5b4d8` (~10 ms settle) repeated until
  `FUN_0004f4d2() >= 2`, max **500×** (`0x4f462`–`0x4f482`). **This is the wedge.**

The `0x806` handler runs in the shared message-pump task that **also services the
physical buttons** (Power/BT/Vol), so (b) froze the buttons for up to ~5 s on every
cable plug in normal mode (live-confirmed: buttons dead, only BLE/OTA survived;
recovered by flashing plan-a-min, which has **no** f43e block).

**The fix: keep (a), drop (b).** The new thunk calls the IRQ-enable primitive
`FUN_000453fc(0,7,0xa)` **directly** instead of going through `FUN_0004f43e`, so
IRQ #7 is armed **without** the wait-for-ready loop. No multi-second wait, no
`FUN_0004f4d2` poll.

### `FUN_000453fc` prototype (verified from f43e's own call site)
```
[stage0] 0x4f442  movs r4,#0xa
[stage0] 0x4f454  mov  r2,r4    ; r2 = 0xa   (priority / arg3)
[stage0] 0x4f456  movs r1,#7    ; r1 = 7     (IRQ number — USB / arg2)
[stage0] 0x4f458  movs r0,#0    ; r0 = 0     (controller/unit / arg1)
[stage0] 0x4f45a  bl   0x453fc  ; FUN_000453fc(0, 7, 0xa)
```
`FUN_000453fc` (`[stage0] 0x453fc`, `push {r4..r10,lr}`) validates `r0 < 6` and
`r1 < 0x80`, indexes the per-unit NVIC/controller block, and sets the enable +
priority for IRQ `r1`; returns `r0 = 0` on success. **No wait, no delay, no
`FUN_0004f4d2`.** Calling it stand-alone arms IRQ #7 exactly as f43e's path (a)
does, so the EP0 ISR services the first SETUP and the `-71` does **not** recur.
(f43e's (a) gated the arm on `FUN_0004f4d2()==1`; arming the NVIC line
unconditionally is harmless — the ISR cannot fire until real USB bus activity
occurs, which only happens once the connect edge below asserts the D+ pull-up —
and it removes any dependency on PHY state at the instant the pump dispatches
`0x806`.)

## Non-blocking bring-up thunk (CAVEBU @`0x4d71c`, 44 B code + 4 B literal = 48 B)
Reached via **REDIR** @`0x4f974` (`bl 0x4fdc4` → `bl 0x4d71c`), unchanged from win4.
Disassembled from the re-extracted container:
```
0x4d71c  10b5       push {r4, lr}
0x4d71e  0020       movs r0, #0        ; FUN_000453fc arg1 (unit 0)
0x4d720  0721       movs r1, #7        ; arg2 (USB IRQ #7)
0x4d722  0a22       movs r2, #0xa      ; arg3 (priority 0xa) — same as f43e's (0,7,0xa)
0x4d724  f7f76afe   bl 0x453fc         ; ARM USB IRQ #7, NON-BLOCKING (no f43e wait)
0x4d728  02f04cfb   bl 0x4fdc4         ; FUN_0004fdc4 USB bring-up (desc ptr + EP0/EP
                                       ;   arm + connect + stream IPC) — stock
0x4d72c  064c       ldr  r4, [pc, #0x18] ; r4 = 0x40048000 (USB controller base)
0x4d72e  6168       ldr  r1, [r4, #4]
0x4d730  21f04001   bic  r1, r1, #0x40  ; SOFT-DISCONNECT (drop D+ pull-up)
0x4d734  6160       str  r1, [r4, #4]
0x4d736  42f21070   movw r0, #0x2710    ; 10000 ≈ 10 ms
0x4d73a  0df0cdfe   bl 0x5b4d8          ; thunk_FUN_0004a428 settle delay
0x4d73e  6168       ldr  r1, [r4, #4]
0x4d740  41f04001   orr  r1, r1, #0x40  ; SOFT-RECONNECT (fresh connect edge, last)
0x4d744  6160       str  r1, [r4, #4]
0x4d746  10bd       pop  {r4, pc}
0x4d748  00800440   .word 0x40048000    ; literal pool (4-aligned)
```
All three `bl` targets (`0x453fc`, `0x4fdc4`, `0x5b4d8`) are known function
entries and land on instruction boundaries; the literal pool `.word 0x40048000`
@`0x4d748` is 4-aligned and self-contained. `r4` (base) is loaded after both
`bl`s and survives the `bl 0x5b4d8` because r4 is AAPCS callee-saved and
`FUN_0004a428` preserves it. The build asserts `bl 0x4f43e` (`01f08efe`) is absent
from the thunk.

### What I kept / dropped from win3
- **KEPT**: the clean soft-disconnect → ~10 ms settle → soft-reconnect
  single-connect edge. In win3 it was live-validated to make Linux enumerate the
  first device-descriptor read first try (removed the `-71` retry), and it costs
  only ~10 ms — one `bl 0x5b4d8` with `r0 = 0x2710`, the exact primitive and count
  f43e used **per** loop iteration (490× of which was its ~5 s budget). Kept
  because it meaningfully helps the clean connect edge and is well within the
  "tens of ms" budget. Settle ≤ ~10 ms, so it does not re-introduce a wedge.
- **DROPPED**: f43e's 500× wait-for-ready loop (the `FUN_0004f4d2() >= 2` poll) —
  the regression. The IRQ #7 arm it also did is preserved by the direct
  `bl 0x453fc`.

### Max time in the `0x806` handler (pump/button task)
- IRQ arm (`FUN_000453fc`): a handful of register writes, O(1), ~microseconds.
- `FUN_0004fdc4`: a bounded handshake — `loop FUN_0004fc88 ≤ 20×` until it returns
  0 (`0x4fdc8`–`0x4fdd6`), plus descriptor-ptr install, EP0/EP arm, connect, and
  two IPC posts to main. **This is the stock bring-up**; it is exactly what
  plan-a-min runs on `0x806` and that build did **not** wedge the buttons
  (user-confirmed healthy). When main is alive (normal boot) the IPC handshake
  acks in ~ms.
- ~10 ms settle (one `bl 0x5b4d8`, `r0 = 0x2710`).

**Patch-introduced blocking over the proven-safe plan-a-min `0x806` path is the
~10 ms settle only.** Realistic worst case = a few ms (fdc4, main alive) + ~10 ms
= **a few tens of ms**. No multi-second wait, no wait-for-ready loop. Safe for the
pump/button task.

Honest caveat: `FUN_0004fc88` arms a stock IPC-receive with a **5000 ms** timeout
(`movw r2,#0x1388` @`0x4fc9c`, `bl 0x5b944`) that would only elapse if the main
core never answers the stream-setup IPC. That is **inherited stock behaviour on
any `0x806` path** (present in plan-a-min, which did not wedge), not introduced by
this patch, and does not occur when main is alive. win5 adds no new wait of its
own beyond the ~10 ms settle.

## Cave: verified-dead CDC region
The thunk lives at `0x4d71c`, the prologue of the AT-command parser
`FUN_0004d71c` (1630 B, `0x4d71c`–`0x4dd7a`). In the no-CDC HID build the parser
is **unreachable**. A fresh full-image capstone branch + 32-bit-word pointer scan
over the **used** range `[0x4d71c, 0x4d74c)` (run inside `build.py`) finds
**exactly one** inbound hit — `bl 0x4d71c` @`0x44076` to the **entry**, inside the
dead "App USB Transmit" CDC task (`0x44044`) that first blocks forever on a
60-byte read of the removed CDC EP `0x04` OUT ring — and **zero** branches or word
pointers into any interior byte. The 48-byte thunk is wholly inside that dead
function. `0x4d71c` is inside the inner-metadata-CRC region `[0x40000:0x5e39c)`,
so the recomputed inner go4 CRC covers it (and the `0x4f974` redirect).

## Edit table (stage0; all OLD bytes asserted against stock)
| id | addr | old → new | kind |
|----|------|-----------|------|
| HOOK | `0x59428` | `4ff44060` → `04f0c6ff` (`mov.w r0,#0xc00` → `bl 0x5e3b8`) | plan-a-min plug hook |
| CAVE0 | `0x5e3b8` | 32 B `0xFF` → post-`0x806` cave | plan-a-min (tail pad) |
| EDIT1 | `0x4f278` | USB-start thunk also `bl 0x43184` (stored-EQ resend) | EQ parity |
| EDIT4 | `0x56622` | `3031` → `3831` (`adds r1,#0x30` → `#0x38`) → **0.6.4.8** | value |
| BCDDEV | `0x5dab8` | `0100` → `0200` (`bcdDevice` 0x0001 → 0x0002) | value |
| DMPS0 | `0x5dab3` | `40` → `08` (device-desc `bMaxPacketSize0` 64 → 8) | win4 MPS |
| EP0HW | `0x5a440` | `4021` → `0821` (`movs r1,#0x40` → `#8`) EP0 RAM MPS | win4 MPS |
| EP0SW | `0x5a7f4` | `4020` → `0820` (`movs r0,#0x40` → `#8`) struct MPS (defensive) | win4 MPS |
| DESC | `0x5db34` | 59 B CDC block → HID if + HID desc + int-IN EP + report desc | HID |
| DTOT | `0x5dac0` | `b100` → `8f00` (config `wTotalLength`) | HID |
| DNIF | `0x5dac2` | `04` → `03` (`bNumInterfaces`) | HID |
| RPTR | `0x5ac94` | `58050020` → `4fdb0500` (→ &report desc `0x5db4f`) | HID |
| RGET | `0x5ac58` | `09e0027f424506d14169` → `28601b202060012003e0` | HID (std-if GET_DESCRIPTOR 0x22) |
| RHOOK | `0x4f8d6` | `fff71bfe` → `0ef07ffd` (`bl 0x4f510` → `bl 0x5e3d8`) | HID Vol± router |
| CAVE1 | `0x5e3d8` | 35 B `0xFF` → HID-send cave + report table | HID (tail pad) |
| REDIR | `0x4f974` | `00f026fa` → `fdf7d2fe` (`bl 0x4fdc4` → `bl 0x4d71c`) | `0x806` → thunk |
| **CAVEBU** | **`0x4d71c`** | **48 B stock AT-parser bytes → non-blocking bring-up thunk** | **win5 (dead CDC)** |
| INNER CRC | `0x5e3a0` | recomputed go4 CRC over `[0x40000:0x5e39c)` | derived |

`CAVEBU` OLD (48 B) =
`2de9fc5f0746e7a10cf016f9002878d0e7a138460cf010f94ff00709002871d0e6a138460cf008f96ff02f0b00286ad0`
NEW (48 B) =
`10b5002007210a22f7f76afe02f04cfb064c616821f04001616042f210700df0cdfe616841f04001616010bd00800440`

The thunk encoding is keystone-assembled in `build.py` and asserted equal to the
hardcoded `CAVEBU_NEW`; every edit is re-disassembled from the round-tripped
container.

## MPS=8 and HID intact (confirmed from the re-extracted stage0)
- `EP0HW` = `movs r1,#8`, `EP0SW` = `movs r0,#8`; device descriptor now
  `12010002ef020108c80a91bb020001020001` → `bMaxPacketSize0 = 0x08` at `+7`.
- HID interface + HID descriptor + int-IN EP `0x83` present; report descriptor
  `050c0901a101150025017501950309e909ea09cd810295058101c0` @`0x5db4f`; descriptor
  `bLength` chain still terminates at `0x5dbaf` (string table intact); HID-send
  cave + report table `010200` (VolInc=01 VolDec=02 release=00) @`0x5e3f8` intact.

## Recovery window (Q5)
Every changed byte is on a **USB-plug / USB-enumeration / value-only** path: the
`0x806` handler redirect, the non-blocking bring-up thunk, HID descriptor +
request handler, Vol± router, EP0 MPS, `bcdDevice`, version digit, inner CRC.
**None** is on reset / scatter-load / BLE-init. The re-extracted manifest confirms
the stage0 reset vector (`0x00040071`) and initial SP (`0x20010000`) are
unchanged. A boot with **no USB cable** executes exactly stock code → BLE/OTA
stays alive → the image stays re-flashable. The thunk runs only when message
`0x806` is dispatched (USB host attach, posted by `CAVE0`'s plug hook) — and it is
now non-blocking, so even a USB plug cannot wedge the button/event task.

## Build / verify (all pass)
`.venv/bin/python patches/usb-parity-hid-win5/build.py` → container + `.json`
under the gitignored `captures/patch-candidates/usb-parity-hid-win5/`.
- keystone thunk == hardcoded `CAVEBU_NEW` (48 B): OK
- cave scan `[0x4d71c, 0x4d74c)`: entry-hits=1 (`0x44076`), interior=0, ptr=0
- inner metadata go4 CRC recomputed `0xf798464c → 0xb7306649` over `[0x40000:0x5e39c)`
- full 4-partition repack; all four outer CRCs re-validated by re-extract
- **stage0 = 217 bytes differ** (independent `cmp -l` = 217), exactly the edit set
  + inner CRC, **zero unexpected offsets**
- main / part2 / part3 **byte-identical** to stock (`cmp -l` = 0 each)
- every code edit re-disassembled from the re-extracted stage0; the non-blocking
  thunk disassembles clean, `bl 0x4f43e` confirmed absent, literal `0x40048000`
- container md5 `0538c06faad11061672da4b059474f60`; reports **0.6.4.8**

Never transmits (`guard.sh` blocks the sender; flashing is the user's call).

## Honest / live-test-only notes
- The non-blocking change is purely about **timing/ordering**; the IRQ-arm and
  bring-up/connect semantics are unchanged from win4 except that the wait loop is
  gone. Whether the EP0 ISR reliably services the first SETUP **without** f43e's
  `FUN_0004f4d2 >= 2` gate is live-test-only (expected OK: arming NVIC IRQ #7 is
  the sole thing path (a) did, and the ISR only fires after the connect edge; but
  confirm no `-71` on Linux attach and that Windows still enumerates with MPS=8).
- The ~10 ms settle keeping Linux first-try enumeration is carried over from
  win3's live result; re-confirm on attach.
- The stock 5000 ms IPC-receive timeout inside `FUN_0004fdc4`→`FUN_0004fc88` is
  not exercised when main is alive (normal boot) and is not introduced by this
  patch; it is the only theoretical multi-second path and is inherited stock
  behaviour shared with the healthy plan-a-min build.
- Button survival after plug is now structurally guaranteed by removing the only
  multi-second blocker in the `0x806` handler, but the end-to-end "buttons stay
  live after USB plug" observation remains a live test.
