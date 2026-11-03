# usb-parity-hid-win7 (stage0)

win6 + an **EP0-ISR SET_ADDRESS apply fix** for the Windows enumeration
XACT_ERROR. Offline-built and disassembly-verified. **Never flashed by the
assistant.**

## Hypothesis (new in win7)
Windows fails the first `GET_DESCRIPTOR(Device)` IN right after `SET_ADDRESS`
with xHCI `XACT_ERROR` (0xC0000011), 0 bytes; Linux (which reads the descriptor
at address 0 first) works. Root cause, traced in the EP0 ISR `FUN_000528e8`
([stage0] 0x528e8):

- `SET_ADDRESS` (dispatcher case 5 → `FUN_0005a8e8` @0x5a8e8) does **not** write
  the new address to the controller. It only **stashes** the new address as a
  byte at RAM **0x20003240** and writes `FADDR=0` only for addr==0. Confirmed:
  `0x5a8e8 cbnz r0,.. ; ldr r2,[0x5a8f8] ; movs r1,#0 ; str r1,[r2] ;
  ldr r1,[0x5a8fc=0x20003240] ; strb r0,[r1]`.
- The non-zero address is applied **later**, in the EP0 ISR, by an apply block
  at **0x52918**: `ldr r5,[0x529f8=0x20003240] ; ldrb r1,[r5] ; cbz r1,skip ;
  ldrb r1,[r5] ; str r1,[r4] ; strb r3,[r5]` where `r4=0x40048000` (FADDR base,
  lit 0x529f0) and `r3=0`. Spec-correct "apply on the status-complete IRQ" — it
  runs on the **next EP0 IRQ after the stash**.
- **BUG:** the apply block sits **after** an early-return guard at **0x528f4**:
  `lsls r1,r0,#0x1d` (tests EP0-status **bit 2** of r0) → `bpl` → `bic #4` →
  `*state=0` → `pop {..,pc}` at 0x5290a. If the `SET_ADDRESS` status-complete
  IRQ also has bit 2 set (Windows issues the next SETUP back-to-back), the ISR
  **returns early** and the stashed address is **never written to FADDR** → the
  controller keeps address 0 → the first IN at the new address = `XACT_ERROR`.
  Linux's intervening addr-0 transfer separates the two IRQs, so the coincidence
  never happens.

## The fix
Make the apply **unconditional and early**: flush the stashed non-zero address
to FADDR at the **top** of the EP0 ISR, **before** the guard. A 4-byte
trampoline replaces the ISR's `ldr.w r0,[r4,#0x104]` at 0x528ee (`r4 =
0x40048000` is already loaded by `ldr r4,[0x529f0]` at 0x528ec) with
`bl 0x4d744` into a 24-byte cave that does the apply, then runs the displaced
`ldr.w r0,[r4,#0x104]` and returns.

```
                     cave @0x4d744 (FADDRCAVE)
0x4d744  movw r5,#0x3240 ; movt r5,#0x2000   ; r5 = &stash (0x20003240)
0x4d74c  ldrb r1,[r5]    ; cbz r1,0x4d756    ; stash==0 -> nothing to apply
0x4d750  str  r1,[r4]                        ; FADDR (word @0x40048000) = addr
0x4d752  movs r3,#0 ; strb r3,[r5]           ; clear stash exactly once
0x4d756  ldr.w r0,[r4,#0x104]                ; DISPLACED original instruction
0x4d75a  bx lr                               ; return to 0x528f2
```

- `lr = 0x528f2` (the insn after the `bl`), so control resumes at
  `ldr r6,[0x529f4]` and the guard `lsls r1,r0,#0x1d` runs next with `r0` = the
  status word set by the displaced `ldr`.
- **Register liveness preserved.** The guard needs `r0` (EP0 status) — the cave
  does **not** clobber `r0` (it sets it via the displaced `ldr` at the end). The
  cave uses only `r1`/`r3`/`r5` (all re-derived downstream: `r1` by the guard,
  `r3` by `mov.w r3,#0` @0x528f6, `r5` by `ldr r5,[0x529f8]` @0x52918; none of
  the three is live at 0x528f2) and reads `r4` (FADDR base, unchanged).
- **Apply is unconditional** — it no longer sits behind the bit-2 guard, so a
  bit-2-set status IRQ can't skip it.
- **Correctly timed** — the cave runs at the top of every EP0 IRQ. On the
  SETUP-received IRQ the stash is still 0 (SET_ADDRESS is stashed later in that
  same IRQ by the `FUN_0005a670` dispatch, after the apply point), so the cave
  no-ops; on the next EP0 IRQ the stash is non-zero and the cave flushes it —
  the **same IRQ** stock applied on, just earlier within it and no longer gated.
- **Stash cleared exactly once.** The cave clears `0x20003240` on flush. The
  original apply block at 0x52918 is **left in place and becomes inert**: its own
  `cbz r1,skip` sees `stash==0` (already cleared by the cave) and skips the
  `str`/`strb`, so the address is never applied or cleared twice.
- **Address-0 path unchanged (Linux's path).** `SET_ADDRESS(0)` still writes
  `FADDR=0` directly in `FUN_0005a8e8` and stashes 0; the cave's `cbz` then
  skips — a pure no-op for addr 0. No regression to the path Linux already uses.

## Edit table (`[stage0]`, all asserted against stock)
| id | addr | old → new | meaning |
|---|---|---|---|
| HOOK | 0x59428 | `4ff44060` → `04f0c6ff` | `mov.w r0,#0xc00` → `bl 0x5e3b8` (USB-plug hook) |
| CAVE0 | 0x5e3b8 | `ff`×32 → (32B) | plan-a-min: post `0x806` on normal-boot plug |
| EDIT1 | 0x4f278 | (18B) → (18B) | USB-start thunk also resends stored EQ (`bl 0x43184`) |
| **EDIT4** | **0x56616** | **`3033` → `3133`** | **`adds r3,#0x30`→`#0x31`: version 3rd group `'4'`→`'5'` ⇒ reports 0.6.5.0** |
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
| **FADDRFIX** | **0x528ee** | **`d4f80401` → `faf729ff`** | **`ldr.w r0,[r4,#0x104]` → `bl 0x4d744` (EP0-ISR apply trampoline)** |
| **FADDRCAVE** | **0x4d744** | 24B stock parser body → 24B apply thunk | **flush stashed addr to FADDR before the guard** |
| (CRC) | 0x5e3a0 | inner metadata go4 CRC `0xf798464c` → `0xe38a3e5e` | recomputed over [0x40000:0x5e39c) |

**Changed from win6:** added FADDRFIX + FADDRCAVE (the EP0-ISR address-apply
fix); the version edit moved from win6's 0x56622 (last digit `'0'`→`'9'`,
exhausted) to **0x56616** (third group `'4'`→`'5'`), so win7 reports **0.6.5.0**
and 0x56622 stays stock. All other edits are byte-identical to win6.

## BEFORE / AFTER — FUN_000528e8 (apply now runs before the guard)
BEFORE (stock): `ldr r4 ; ldr.w r0,[r4,#0x104] ; ldr r6 ; lsls r1,r0,#0x1d
(GUARD) ; bpl ; <early return> ; ... ; 0x52918 APPLY`.
AFTER: `ldr r4 ; bl 0x4d744 (apply → displaced ldr r0 → return) ; ldr r6 ;
lsls r1,r0,#0x1d (GUARD, now harmless) ; ... ; 0x52918 APPLY (now inert)`.
Full BEFORE/AFTER listings are printed by `build.py`; both land on instruction
boundaries (`bl`→0x4d744 4B-aligned, `cbz`→0x4d756, `bx lr`→0x528f2).

## Why the space is free (code-cave proof)
FADDRCAVE at **0x4d744..0x4d75c** sits immediately after win6's CAVEBU thunk
(0x4d71c..0x4d744), inside the dead AT-command parser `FUN_0004d71c` (size 1630,
0x4d71c..0x4dd7a). A full-image capstone branch + 32-bit-word pointer scan over
[0x4d744,0x4d75c):
- on the **STOCK** image: **zero** entry/interior/pointer hits (nothing in the
  live or dead image references this range — the parser body's own branches all
  target addresses past 0x4d75c, and the prologue only fell through, which is
  now the CAVEBU thunk that ends in `pop {r4,pc}` and never reaches here);
- on the **final** image: **exactly one** entry hit = the 0x528ee trampoline
  `bl`, zero interior, zero pointer.

Both FADDRFIX (0x528ee) and FADDRCAVE (0x4d744) are inside the inner-metadata-CRC
region [0x40000:0x5e39c), so the recomputed inner go4 CRC covers them.

## Data-toggle note (secondary, inspected, not changed)
The EP0 IN data-toggle writes go to `[r4,#0x104]` (0x40048104): `0x48` = DATA1,
`0x40` = DATA0 (bit 3 = toggle). Case 0 (first IN data stage, incl. the first
`GET_DESCRIPTOR` after `SET_ADDRESS`) selects `0x48` (DATA1) when `*(u16*)(stash
+0x26)==0`, else `0x40`. DATA1 is the correct first toggle for a control-IN data
phase, so this looks correct — **no obvious defect, left unchanged.**

## Recovery window
Every changed byte is on a USB-plug / USB-enumeration / EP0-handling / value-only
path. The new FADDRFIX/FADDRCAVE affect **only** EP0 handling (USB enumeration),
which runs in every mode including stock service mode (fine). They are **not** on
reset, scatter-load, or BLE init; the stage0 reset vector (`0x00040071`) and
initial stack (`0x20010000`) are byte-identical to stock in the rebuilt
container. **A no-USB boot never runs EP0 enumeration**, so it executes stock
behaviour → BLE/OTA stays alive → image stays re-flashable.

## Expected observable result
Clean first-try `GET_DESCRIPTOR(Device)` after `SET_ADDRESS` on Windows (the
assigned address is now always honored), no `XACT_ERROR`; Linux unchanged (its
addr-0 path and the addr-0 no-op are untouched). Plus all win6 behaviour
(bounded USB-readiness bring-up, HID consumer-control Vol±, stored EQ resend).
Reports firmware **0.6.5.0**.

## Verification (offline — all asserted in build.py)
- keystone cross-check: CAVEBU(40B), **FADDRCAVE(24B)**, **FADDRFIX `bl`**,
  **EDIT4 `adds r3,#0x31`** all == hardcoded bytes.
- MPS stays STOCK 64 (device desc @0x5dab3=0x40, EP0 `movs #0x40` @0x5a440 /
  @0x5a7f4) before and after all edits.
- cave scans: CAVEBU entry=[0x44076]; FADDRCAVE stock=∅, final=[0x528ee] only.
- repack + re-extract validates all 4 outer CRCs; **stage0 differs in exactly
  236 bytes (0 unexpected); main/part2/part3 byte-identical to stock.**
- FUN_000528e8 BEFORE/AFTER, FADDRCAVE, and every edit disassemble correctly from
  the round-tripped container; descriptor bLength chain still terminates; 0x56622
  verified still stock.
- inner metadata go4 CRC recomputed `0xf798464c` → `0xe38a3e5e`.

## Live-test-only (honest notes)
- That the early unconditional apply actually clears the Windows `XACT_ERROR` is
  the central hypothesis and can only be confirmed on hardware.
- The fix must not regress the addr-0 path Linux already uses; by construction it
  is a no-op for addr 0 (stash==0 → `cbz` skips), but confirm on device.
- All win6 live-status items (bring-up timing, HID host-volume, EQ resend) carry
  over unchanged.

## Artifacts (gitignored)
`captures/patch-candidates/usb-parity-hid-win7/`
- `Go4_ota_all0640_hid_win7.bin` — full 4-partition container, md5
  `ec9ebc2adb39f4df139ea30f961d84c0`
- `Go4_ota_all0640_hid_win7.bin.json` — version 0.6.5.0, targetPID 20e4
- `stage0_patched.bin`, `stage0.bin`, `extract/`
