# usb-parity-hid-win3

`usb-parity-hid-win2` (CDC→HID consumer-control host volume + Windows `bcdDevice`
cache-bust + IRQ-enable/USB-ready bring-up gate) **plus a fix for the residual
first-device-descriptor-read enumeration race**. Re-derived from the **stock**
stage0 and stock container: every win2 edit is re-applied verbatim, the version
digit is bumped to **0.6.4.6** (proof-of-apply), and the bring-up thunk is
extended to re-drive a clean connect edge last. stage0-only; main / part2 / part3
stay byte-identical to stock.

## What win2 fixed, and what it left
win2 made normal-boot USB (`0x806` → router `FUN_0004f7c8` → `REDIR` @`0x4f974` →
bring-up thunk) run `FUN_0004f43e()` (enable USB IRQ #7 + block until
`FUN_0004f4d2() ≥ 2`, i.e. USB PHY ready) **before** `FUN_0004fdc4()`. Live Linux
dmesg: the `SET_ADDRESS` failures, "invalid context state", port power-cycle and
the ~12 s periodic re-enumeration are **all gone**. Residual: **2×
`device descriptor read/64, error -71`** on the first device-descriptor read
before enumeration succeeds. Linux retries and wins; **Windows gives up →
"Device Descriptor Request Failed."**

## The connect/pull-up assertion point (exact)
The USB soft-connect / D+ pull-up is the **last MMIO write** of the shared connect
function `FUN_00059c48` (stage0), which is the tail-call of `FUN_0005aa3c`
(`0x5aaae b.w 0x59c48`), itself reached from `FUN_0004fdc4` step 3
(`FUN_0005a098` → `FUN_0005aa3c`). Controller base = `0x40048000`
(`DAT_00059c88`). Stock order inside `FUN_00059c48`:

```
0x59c58  [0x40048000+0x4] &= ~0x20
0x59c5e  [0x40048000+0x24] = 0
0x59c60  [0x40048000+0x0]  = 0          ; FADDR = 0
0x59c66  [0x40048000+0xa0] |= 1
0x59c70  [0x40048000+0x1c] = 5
0x59c74  [0x40048000+0x10] = 1
0x59c76  [0x40048000+0x14] = 0          ; controller interrupt-mask clear
0x59c7a  [0x40048000+0x4]  |= 0x40      ; <== SOFT-CONNECT / D+ PULL-UP (last)
```

So the connect bit **is** already last *within* `FUN_00059c48`, and win2 already
enables IRQ #7 and installs the device-descriptor pointer (`FUN_0005a114`,
`0x20000598+0x18`) **before** it. The race is NOT "connect before descriptor
pointer / before IRQ enable".

### Where the race actually is
`FUN_0004fdc4` is **not finished** when connect fires. The call order in
`FUN_0004fdc4` is:

```
loop FUN_0004fc88            ; main handshake
FUN_0005a114(desc_ptr)       ; step 2: device-descriptor pointer install
FUN_0005a098 → FUN_0005aa3c → FUN_00059c48   ; step 3: EP0/EP arm + CONNECT fires here
FUN_0005a19c(ctrl_handler)   ; step 4: install class/ctrl handler ptr at +0x14  ← AFTER connect
*(DAT+0xc) = 0               ; step 5                                           ← AFTER connect
FUN_0004fd4c()               ; step 6: IPC cmd 7 to main                        ← AFTER connect
FUN_0004fe2c(&buf)           ; step 7: IPC cmd 2 to main                        ← AFTER connect
```

Connect is asserted in step 3, but steps 4–7 still run after it, and EP0's RAM is
only fully armed by the IRQ7 ISR (`FUN_000528e8` → EP0 init `FUN_0005a7e0`) in
response to the host bus-reset that the pull-up triggers. A fast host (Windows
xHCI) issues `GET_DESCRIPTOR(Device)` immediately after reset, before the
device's reset-ISR has armed EP0 → first transfer unanswered → **-71**.

## The fix (Branch b — clean disconnect → settle → reconnect, thunk-local)
The connect bit lives in the **shared** `FUN_00059c48`, which also serves stock
service mode (`FUN_00059e32` path) and must stay byte-identical. So instead of
splitting the shared function (which would break service-mode connect or need a
second edit on a known-good path), the **normal-boot thunk** re-drives a fresh
connect edge **after `FUN_0004fdc4` has fully returned** — i.e. after the
descriptor pointer is set, EP0/EP are armed, IRQ #7 is enabled and the stream IPC
is done. The host-observable connect edge is thus strictly last, against a
fully-ready device.

```
0x4d71c  push {r4, lr}
0x4d71e  bl 0x4f43e          ; FUN_0004f43e: enable IRQ7 + wait USB PHY ready (≥2)
0x4d722  bl 0x4fdc4          ; FUN_0004fdc4: desc ptr + EP0/EP arm + connect + stream
0x4d726  ldr r4, [pc,#0x1c]  ; r4 = 0x40048000
0x4d728  ldr r1, [r4, #4]
0x4d72a  bic r1, r1, #0x40   ; SOFT-DISCONNECT (drop D+ pull-up)
0x4d72e  str r1, [r4, #4]
0x4d730  movw r0, #0x2710    ; 10000 ≈ 10 ms
0x4d734  bl 0x5b4d8          ; thunk_FUN_0004a428: settle delay (same primitive f43e uses)
0x4d738  ldr r1, [r4, #4]
0x4d73a  orr r1, r1, #0x40   ; SOFT-RECONNECT (fresh connect edge, strictly last)
0x4d73e  str r1, [r4, #4]
0x4d740  pop {r4, pc}
0x4d742  0000               ; align pad (never executed; pop returns at 0x4d740)
0x4d744  .word 0x40048000
```

Rationale for the choices:
- **Bit 0x40 at `[0x40048000+0x4]`** is exactly the bit stock asserts as its own
  final connect write (`0x59c7a orr r1,r1,#0x40`); clearing then re-setting it is
  stock's connect idiom re-driven, matching stock style.
- **Settle** uses the same delay primitive f43e uses (`thunk_FUN_0004a428` =
  `0x5b4d8`). f43e loops it ~490× for its ~5 s budget, so count `0x2710` (10000) ≈
  10 ms — long enough for the host to see the disconnect and re-attach.
- **r4** holds the base across the `bl` (AAPCS callee-saved; `f43e`/`fdc4`/`5b4d8`
  all preserve r4), so no literal reload is needed after the delay.

This touches **only** the already-patched normal-boot path. `FUN_00059c48`,
`FUN_0005aa3c`, `FUN_0004fdc4` and the whole service-mode (`FUN_00059e32`) path
are byte-identical to stock.

## Cave: verified-dead CDC region (win2's cave, extended 12 B → 44 B)
The thunk lives at `0x4d71c`, the prologue of the AT-command parser
`FUN_0004d71c`. In the no-CDC HID build the parser is **unreachable**: its only
inbound reference anywhere in the image is `bl 0x4d71c` at `0x44076`, inside the
"App USB Transmit" task loop (`0x44044`) that first reads 60 bytes from the CDC
EP `0x04` OUT ring via `bl 0x4a6e4`; the HID build removes the CDC interface + EP
`0x04` OUT, so that read blocks forever and `0x44076` is never reached. A fresh
full-image capstone branch + data-pointer scan over `[0x4d71c, 0x4d74c)` returns
**exactly one** hit — `bl 0x4d71c` @`0x44076` to the **entry** — and nothing
targets any interior byte. The 44-byte thunk (`0x4d71c..0x4d748`) is wholly inside
that dead function; the next real-callered function begins at `0x4d800`. `0x4d71c`
is inside the inner-metadata-CRC region `[0x40000:0x5e39c)`, so the recomputed
inner go4 CRC covers it (and the `0x4f974` redirect).

## Edit table (stage0; all OLD bytes asserted against stock)
| id | addr | old → new | kind |
|----|------|-----------|------|
| HOOK | `0x59428` | `4ff44060` → `04f0c6ff` (`mov.w r0,#0xc00` → `bl 0x5e3b8`) | win2 |
| CAVE0 | `0x5e3b8` | 32B `0xFF` → plug hook | win2 (tail pad) |
| EDIT1 | `0x4f278` | USB-start thunk also `bl 0x43184` (EQ resend) | win2 |
| EDIT4 | `0x56622` | `3031` → `3631` (`adds r1,#0x30` → `#0x36`) → **0.6.4.6** | value |
| BCDDEV | `0x5dab8` | `0100` → `0200` (`bcdDevice` 0x0001 → 0x0002) | value |
| DESC | `0x5db34` | 59B CDC block → HID if + HID desc + EP + report desc | win2 (data) |
| DTOT | `0x5dac0` | `b100` → `8f00` (wTotalLength) | win2 (data) |
| DNIF | `0x5dac2` | `04` → `03` (bNumInterfaces) | win2 (data) |
| RPTR | `0x5ac94` | `58050020` → `4fdb0500` (→ &report desc 0x5db4f) | win2 (data) |
| RGET | `0x5ac58` | `09e0027f424506d14169` → `28601b202060012003e0` | win2 |
| RHOOK | `0x4f8d6` | `fff71bfe` → `0ef07ffd` (`bl 0x4f510` → `bl 0x5e3d8`) | win2 |
| CAVE1 | `0x5e3d8` | 35B `0xFF` → HID-send cave | win2 (tail pad) |
| REDIR | `0x4f974` | `00f026fa` → `fdf7d2fe` (`bl 0x4fdc4` → `bl 0x4d71c`) | win2 |
| **CAVEBU** | **`0x4d71c`** | **44B stock parser prologue → bring-up + reconnect thunk** | **win3 (dead CDC)** |
| INNER CRC | `0x5e3a0` | recomputed go4 CRC over `[0x40000:0x5e39c)` | derived |

`CAVEBU` OLD = `2de9fc5f0746e7a10cf016f9002878d0e7a138460cf010f94ff00709002871d0e6a138460cf008f96ff02f0b`
(44 B); NEW = `10b501f08efe02f04ffb074c616821f04001616042f210700df0d0fe616841f04001616010bd000000800440`.

All branch encodings are keystone-assembled and re-disassembled from the
round-tripped container; all targets (`0x4f43e`, `0x4fdc4`, `0x5b4d8`, `0x4d71c`)
are known function entries and land on instruction boundaries. The thunk's
literal pool (`.word 0x40048000` @`0x4d744`, `ldr r4,[pc,#0x1c]`) is self-contained
and 4-aligned.

## Recovery window (Q5)
Every changed byte is on a **USB-plug / USB-enumeration** path (`0x806` handler
redirect, bring-up + reconnect thunk, HID descriptor + request handler, Vol±
router) or **value-only** (`bcdDevice`, version digit, inner CRC). **None** is on
reset / scatter-load / BLE-init. The re-extracted manifest confirms the stage0
reset vector (`0x00040071`) and initial SP (`0x20010000`) are unchanged. A boot
with **no USB cable** executes exactly stock code → BLE/OTA stays alive → the
image stays re-flashable. The reconnect runs only when message `0x806` is
dispatched (USB host attach, posted by `CAVE0`'s plug hook).

## Build / verify (all pass)
`.venv/bin/python patches/usb-parity-hid-win3/build.py` → container + `.json`
under the gitignored `captures/patch-candidates/usb-parity-hid-win3/`.
- inner metadata go4 CRC recomputed `0xf798464c → 0x959d3c58` over `[0x40000:0x5e39c)`;
- full 4-partition repack, all four outer CRCs re-validated by re-extract;
- **stage0 = 212 bytes differ, exactly the edits + inner CRC, zero unexpected offsets**
  (`cmp -l` = 212; 23 contiguous regions, all in the edit set);
- main / part2 / part3 **byte-identical** to stock;
- every code edit re-disassembled from the re-extracted stage0; CAVEBU thunk
  disassembles clean, literal = `0x40048000`.
- container md5 `ab58bee95066e604e2753d5c122fb83a`; reports **0.6.4.6**.
Never transmits (`guard.sh` blocks the sender; flashing is the user's call).

## Honest assessment
This is a **timing race**, and reordering the host-observable connect to fire
strictly last — after EP0 is armed, the descriptor pointer is set, IRQ #7 is
enabled and the stream IPC is done — is the textbook mitigation. The clean
soft-disconnect → ~10 ms settle → soft-reconnect forces the host to begin
enumeration against a fully-ready device, which *should* eliminate the first-read
`-71`. But the residual fault partly lives inside the controller's reset→EP0-arm
handshake (ISR-driven), which software can only give more settle time, not
serialize perfectly. **Whether this removes the 2× `-71` is live-test-only**
(Linux dmesg + a Windows attach). Low-risk fallback if it doesn't: increase the
settle count, or move to splitting the connect out of `FUN_00059c48` with a
second service-mode edit (not done here to keep the known-good service path
byte-identical).
