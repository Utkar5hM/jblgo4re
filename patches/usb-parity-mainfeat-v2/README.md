# usb-parity-mainfeat-v2 (stage0 + main)

Rebuild of `usb-parity-mainfeat` that **stacks on `usb-parity-hid-win8`** (not
win7) and fixes the 6 review defects. **Offline-built and disassembly-verified.
NEVER flashed by the assistant.** Reports firmware **0.6.5.3** (distinct from
win8 `0.6.5.2`).

- Container (gitignored): `captures/patch-candidates/usb-parity-mainfeat-v2/Go4_ota_all0640_mainfeat_v2.bin`
- md5 `e8ad03f8c32bceb6e44066adba4f1c0d`, size 1380461
- stage0 differs in **337** bytes (0 unexpected); main differs in **118** bytes
  (0 unexpected); part2 (id 3) + part3 (id 6) **byte-identical**; all four outer
  go4 CRCs validate on re-extract.

Build/verify: `.venv/bin/python patches/usb-parity-mainfeat-v2/build.py`

Priority per task: **main boot safety first.** Every edit is off the reset /
scatter-load / BLE paths. A no-USB boot runs stock. stage0 BLE/OTA is untouched
except the HID/EP0 path, so a misbehaving main stays re-flashable.

---

## The 6 defects — what changed and why it is now correct

### 1 (HARD BLOCKER) — scratch RAM moved off a live object
- `0x2004cb18` is the base of a 3×`0x24`-byte array written by
  `[main] FUN_0007f244` (`DAT_0007f268 = 0x2004cb18`, `str r1,[base+n*0x24+0x14]`,
  n∈{0,1,2}; `consts.tsv:13039`). Writing +0/+4/+8 corrupts object 0 → **not free.**
- New scratch = **`0x2004ccc8`**, the first word **above main's ZI/.bss limit**:
  the scatter table (`[main] 0xc7584`) has ZI entry `dst 0x20021df4 size 0x2aed4`
  ⇒ ZI top `= 0x20021df4 + 0x2aed4 = 0x2004ccc8`. `.data` = `0x20020000..0x20021df4`.
- **Unreferenced proof:** the only RAM literals above `0x2002b20c` are a small
  cluster `0x2004ca0c..0x2004cc68` (all **below** `0x2004ccc8`); build.py asserts
  **zero** word-aligned pointers to `[0x2004ccc8,0x2004ccd8)` in **either** image.
- **Backed/free argument:** main is XIP (see #5) so the RTOS heap is a static
  `ucHeap[]` inside `.bss` (the 135 KB unreferenced `0x2002b20c..0x2004ca0c` gap);
  tasks get their own stacks (`FUN_00080d12("AppBTTask", …, 0x2c0)`), and
  `__user_setup_stackheap` (`0x134`) is a stub. So `0x2004ccc8..0x20050000` is only
  the MSP/ISR stack, which descends from `0x20050000` — `0x3338` bytes above the
  scratch. The scratch is written **only on BT-button presses**, post-boot, when
  MSP use is bounded ISR depth. Residual: not formally bounded; if MSP/ISR ever
  descended >13 KB it would clash — a press-time fault, **reflash-recoverable,
  never a boot brick.**
- The band is **not** zero-initialised, so the cave self-inits via a 16-byte
  MAGIC-cookie block `{magic, lasttime, count, flag}` on first use.

### 2 — handled triple-press no longer fights the stock reconnect
- Stock `[main] FUN_0008cd2c` case `0x1c` (body `@0x8ce28`): `r0 = FUN_0008c124(1)`;
  if `r0 != 0` it runs the reconnect (`FUN_0002c068(CONNECTBACK)` →
  `FUN_00092038` → `FUN_00091c4c`); if `r0 == 0` it returns "handled" with no
  reconnect (`0x8ce2e beq 0x8cdc4` → `beq 0x8ce74` → `b 0x8d06e`, verified in asm).
- MAINHOOK replaces the leading `bl 0x8c124`. The cave:
  - **presses 1–2:** tail-calls the real `FUN_0008c124(1)` and returns its result ⇒
    byte-for-byte stock behaviour (reconnect iff BT-active bit set).
  - **handled 3rd press:** returns **`r0 = 0`** ⇒ the stock handler takes its
    no-op return path and **never re-enters reconnect.** No stack unwind, no
    decompiler-artifact reliance — the r0=0 path was traced at asm level.

### 3 — USB→BT now performs the real teardown
- USB→BT posts event **`0x7d`** → `[main] FUN_000928c0` case `0x7d` →
  `FUN_00092374` (the real teardown: `FUN_0009187c(1)`, `FUN_00089388`, gate
  resets, `func_0x00400b78(0,0xffff)`). No more "tone and hope".

### 4 — USB bring-up is deferred, not called from the handler
- The heavy `FUN_00092298` (~632 B stack + broad init) is **not** called from the
  button handler. Instead BT→USB posts event **`0x7c`** via **`FUN_0002c068`** —
  the exact queue the stock USB state machine `FUN_000928c0` consumes
  (`0x7c`→`FUN_00092298`, `0x7d`→`FUN_00092374`; stock posts `0x7c`/`0x7d` from
  `FUN_0002cb58`/`FUN_0002cb82`). Bring-up then runs in **its normal task/stack
  context**. `FUN_0002c068` is itself already called on the `0x1c` path by stock
  (CONNECTBACK), so the cave adds **no new stack depth or reentrancy**. The cave
  calls only leaf/shallow funcs: `0x7f238` (tick, 3 insns), `0x2c068` (post),
  `0x8c124` (gate). SET_IDLE note: HID SET_IDLE unimplemented; post-enumeration it
  does not matter for a device that already defaults to send-on-change.

### 5 — MAINCAVE executability
- Cave kept at `0xd50e8` (FF pad, outside the `[0:0xd50cc)` inner image).
  **Mapped/executable argument:** main is `0xdd000` (884 KB) but core-1 RAM is
  only ~`0x30000` (192 KB), and scatter-load copies just `.data` (`0x1df4`) and
  zeroes `.bss` — so `.text` is **XIP in place from the whole flashed partition**,
  of which `0xd50e8` is a physically-present part of the same contiguous mapped
  flash. Corroborated **live:** stage0's analogous pad caves (`0x5e3b8`/`0x5e3d8`,
  beyond its `0x5e39c` inner length) executed on the **flashed** win-series device.
  The inner-length word is a CRC bound, not a map bound.

### 6 — Play/Pause HID send can no longer block the event task
- stage0 `FUN_0005a298` waits `FUN_00059db8(h,1000)` = up to ~1 s **per report**
  (press+release = up to ~2 s). PLAYCAVE does **not** call it; it is a
  self-contained bounded sender replicating the gate (`*0x20000598 && *(+0x30)`),
  with two mitigations: (a) **fast no-op** if the HID iface is unconfigured **or**
  an earlier report is still in flight (busy byte `+2`); (b) each completion wait
  is **bounded to 100 ms** (`FUN_00059db8(h,100)`). Worst-case added block
  ≈ 200 ms, and **0 ms whenever the host is not consuming reports**.

---

## Re-examined prior `[hyp]`s (cannot be closed statically → fail-safe)
- **Physical BT button = dispatch event `0x1c`:** the `0x1c` handler is
  unambiguously the BT reconnect gesture, but the physical-key→`0x1c` map is not
  live-confirmed. A wrong map means the gesture never triggers (no-op) or triggers
  on the wrong key — **never a brick.** `[hyp, strong — live-test]`
- **Physical Play press = stage0 router event `0xe00`:** `0xe00` is key mask `0x08`
  single-press (buttons.md key table). Not live-confirmed. A wrong map ⇒ at worst a
  spurious Play/Pause to the host **only when USB-HID is configured** (the emitter
  self-gates). **Never a brick.** `[hyp, strong — live-test]`

---

## Edit table (all asserted against stock; see build.py for full win8 set)

### stage0 (id 1) — new/changed vs win8
| id | addr | old → new | meaning |
|---|---|---|---|
| PLAYHOOK | `0x4f84e` | `00f01ff9` → `fdf78bff` | `bl 0x4fa90` → `bl 0x4d768` (router 0xe00 → PLAYCAVE) |
| PLAYCAVE | `0x4d768` | 88 B dead-parser → 88 B | bounded Play/Pause HID emit + `04 00` report table |
| VER4 | `0x56622` | `3031` → `3331` | last version digit `'0'`→`'3'` (→ 0.6.5.3) |
| (inner CRC) | `0x1e3a0` | `0xf798464c` → `0xdf129a3c` | go4 over `[0x40000:0x5e39c)` |

All other stage0 edits (HOOK, CAVE0, EDIT1, VER3@0x56616, BCDDEV, DESC, DTOT,
DNIF, RPTR, RGET, RHOOK, CAVE1, REDIR, CAVEBU, FADDRFIX, FADDRCAVE, SEHOOK,
SECAVE) are byte-for-byte **win8**, re-derived from STOCK. PLAYCAVE sits at
`0x4d768`, immediately after win8's SECAVE (`0x4d75c..0x4d768`), inside the dead
AT-parser `FUN_0004d71c` (zero callers). MPS stays stock 64.

### main (id 2) — Feature 2
| id | addr | old → new | meaning |
|---|---|---|---|
| MAINHOOK | `0x8ce2a` | `fff77bf9` → `48f05df9` | `bl 0x8c124` → `bl 0xd50e8` (0x1c case → MAINCAVE) |
| MAINCAVE | `0xd50e8` | 114 B of `0xFF` → 114 B | triple-press detector + route-event poster |
| (inner CRC) | `0xd50d0` | `0xa2b86cf1` → `0xa5dbb4cf` | go4 over `[0x0:0xd50cc)` |

Main inner-metadata: self-referential length word `@0xd50cc == 0xd50cc`, CRC
`@0xd50d0`. MAINHOOK is inside that region (CRC recomputed); MAINCAVE is in the FF
pad outside it. The 20-byte trailer `@0xd50d4` and the partition tail word
`@0xdcffc` (`0x3200054b`) are left byte-identical to stock.

---

## Cave stubs (disassembled from the round-tripped container)

### MAINCAVE `@0xd50e8` (114 B) — reached only via the 0x1c hook
```
push {r4,r5,lr}
bl 0x7f238                 ; r0 = free-running tick (leaf)
mov r4,r0
movw/movt r5,#0x2004ccc8    ; r5 = &scratch {magic,lasttime,count,flag}
ldr r0,[r5] ; movw/movt r1,#0x3b7e1c4d ; cmp r0,r1 ; beq have_magic
  str r1,[r5] ; str r4,[r5,#4] ; count=1 ; flag=0 ; b presses12   ; one-time init -> press 1
have_magic:
  ldr r2,[r5,#4] ; subs r2,r4,r2 ; str r4,[r5,#4] ; cmp.w r2,#0x2bc ; bhi reset_count
  ldr r3,[r5,#8] ; adds r3,#1 ; b have_count
reset_count: movs r3,#1
have_count: str r3,[r5,#8] ; cmp r3,#3 ; blt presses12
  movs r3,#0 ; str r3,[r5,#8]                 ; 3rd press: reset count
  ldr r0,[r5,#0xc] ; eor r0,#1 ; str r0,[r5,#0xc] ; flip route flag
  cbz r0,to_bt
  movs r0,#0x7c ; movs r1,#0 ; bl 0x2c068      ; POST USB bring-up event ; b handled
to_bt: movs r0,#0x7d ; movs r1,#0 ; bl 0x2c068 ; POST USB teardown event
handled: movs r0,#0 ; pop {r4,r5,pc}           ; r0=0 -> stock handler skips reconnect
presses12: movs r0,#1 ; bl 0x8c124 ; pop {r4,r5,pc}  ; stock FUN_0008c124(1) result
```

### PLAYCAVE `@0x4d768` (88 B incl. `04 00` table) — reached only via the 0xe00 hook
```
push {r6,lr}
movw/movt r6,#0x4d7be          ; &report table
mov r0,r6 ; bl send            ; send press  (0x04)
adds r0,r6,#1 ; bl send        ; send release (0x00)
bl 0x4fa90                     ; DISPLACED original 0xe00 logic
pop {r6,pc}
send(r0=dataptr):
  push {r4,r5,lr} ; mov r5,r0 ; movw/movt r4,#0x20000598
  ldrb r0,[r4] ; cbz sret            ; iface not configured -> no-op
  ldr r0,[r4,#0x30] ; cbz sret       ; no EP handle -> no-op
  ldrb r0,[r4,#2] ; cbnz sret        ; prior report in flight -> no-op (DEFECT 6)
  movs r0,#1 ; strb r0,[r4,#2]       ; busy=1
  movs r2,#1 ; mov r1,r5 ; movs r0,#0x83 ; bl 0x5a5a4   ; submit on EP0x83
  cbnz r0,sfail
  ldr r0,[r4,#0x30] ; movs r1,#100 ; bl 0x59db8          ; BOUNDED 100 ms wait
  cmp r0,#0 ; beq sret
sfail: movs r0,#0 ; strb r0,[r4,#2] ; busy=0
sret: pop {r4,r5,pc}
.byte 0x04, 0x00               ; usage 0x00CD Play/Pause press / release
```

---

## Code-cave proofs (build.py, STOCK + final)
- **PLAYCAVE `[0x4d768,0x4d7c0)`:** STOCK = 0 entry/interior/ptr; final = exactly
  one external entry (`0x4f84e`), interior branches self-contained, 0 aligned ptr.
- **MAINCAVE `[0xd50e8,0xd515a)`:** STOCK = all `0xFF`, 0 inbound; final = exactly
  one external entry (`0x8ce2a`), interior self-contained, 0 aligned ptr.
- Independent capstone pass: every PC-relative branch target in both caves lands
  on a decoded-instruction boundary; external calls only to the intended funcs.

---

## Honest per-feature confidence
**Feature 1 (Play/Pause HID) — MEDIUM-HIGH / safe.** Emit path + gate mirror the
flashed win-series Vol± cave; now bounded (defect 6). Static-safe (fails to a
no-op). Live-test: that the physical Play press is router `0xe00`, and that the
host acts on usage `0x00CD`.

**Feature 2 (BT⇄USB route toggle) — SAFE but EFFICACY UNPROVEN.** Defects 1–5 are
corrected and the cave cannot brick boot (button-press path only; posts via the
stock queue; r0=0 skips reconnect; proven cave). **But** the audible route
actuator is unmapped even for BT (buttons.md: no route writer touches DSP gain
directly), event `0x7c`/`0x7d` processing is gated by `FUN_00013f8c()` (mode byte
`*+0x17c`, writer unmapped), and `0x7c`'s stock arg is a 12-byte config while this
patch posts arg 0 (default bring-up). So the toggle may be a **silent no-op**
rather than an audible BT⇄USB switch. This is an efficacy gap, not a safety gap.
`FUN_0007f238` units (→ 700 ms window) are also `[hyp]`.

**Live-test-only items:** physical BT=`0x1c` and Play=`0xe00`; whether posting
`0x7c`/`0x7d` audibly switches the route; `0x2004ccc8` is genuinely free; the tick
window feels right; host acts on the HID report.

## Artifacts (gitignored)
`captures/patch-candidates/usb-parity-mainfeat-v2/`:
`Go4_ota_all0640_mainfeat_v2.bin` (+ `.json`), `stage0_patched.bin`,
`main_patched.bin`, `extract/`.
