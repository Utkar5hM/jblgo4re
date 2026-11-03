# usb-parity-mainfeat (stage0 + main) — FIRST main-partition edit

Stacks on `usb-parity-hid-win7` (every win7 stage0 edit re-applied from STOCK)
and adds two features. **Offline-built and disassembly-verified. NEVER flashed
by the assistant.** Reports firmware **0.6.5.1**.

- Container (gitignored): `captures/patch-candidates/usb-parity-mainfeat/Go4_ota_all0640_mainfeat.bin`
- md5 `cff8b98384cede02172368e23a74a86c`, size 1380461
- stage0 differs in **275** bytes (0 unexpected); main differs in **104** bytes
  (0 unexpected); part2 (id 3) and part3 (id 6) **byte-identical** to stock; all
  four outer go4 CRCs validate on re-extract.

Build/verify: `.venv/bin/python patches/usb-parity-mainfeat/build.py`

---

## Resolved static questions (the three the task flagged)

### 1. Is the play-state struct truly one shared physical object? NO.
- stage0 reads play-state via ptr `[stage0] 0x20000074` → **core-0 RAM (0x2000xxxx)**.
- the two "main side" pointers are **two different core-1 structs (0x2002xxxx)**:
  - `[main] 0x200217a8` = app/AVRCP media struct — written by `FUN_0000575c`
    (play-state `+7`, volume `+0x4b`); used by `FUN_0008daea`/`0x8d9e0` etc.
  - `[main] 0x20028674` = connection/route state bitfield — this is `*DAT_0008c134`,
    the field read by `FUN_0008c124(mask)`.
- core-0 RAM `0x2000xxxx` and core-1 RAM `0x2002xxxx` are **different address
  spaces**; the only shared window is `0x20010000` ("shar"). **A main write to
  `0x200217a8+7` does NOT reach stage0's read of `0x20000074+7`.** The task's
  Feature-1 design ("main toggles +7 → stage0 poller fires 0x300") therefore
  **cannot work**, and the IPC/doorbell alternative is unnecessary — see Feature 1.
  `[static]`

### 2. Is the BT button main event 0x1c? YES (handler semantics).
- `[main] FUN_0008cd2c` case `0x1c` (body @`0x8ce28`): `FUN_0008c124(1)` gate →
  cable/0x40000/0x80/`FUN_0008c104` checks → `FUN_0002c068(DAT_0008d08c,0)`
  (CONNECTBACK post) → `FUN_00092038()` + `FUN_00091c4c()` (reconnect). This is
  unambiguously the **BT-button reconnect** handler. `[static]`
- That the **physical** BT button maps to dispatch event `0x1c` (vs another code)
  is **not live-confirmed** — `[hyp, strong]`, same caveat buttons.md already
  carries for physical key identity.

### 3. Does a main-side 0x806/0x808 post reach stage0's router? NOT NEEDED (neither branch A nor B).
- stage0 router `FUN_0004f7c8` case `0x806` → `FUN_0004fdc4` (USB stream start)
  with **no mode gate**; win7's `CAVE0` already posts `0x806` on a normal-boot USB
  plug (`HOOK` @`0x59428`). So **whenever a USB host is attached in a normal boot,
  stage0's USB PCM stream is already up** independent of main. The BT⇄USB route is
  then controlled entirely **main-side** by the A2DP DSP gate (`STRUCT+0x11`), so
  Feature 2 needs **no new cross-core message**. The stage0 event broker
  (`FUN_00051ff8`→`FUN_000570d0`) is core-local; I did not rely on it crossing
  cores. `[static]`

---

## Feature 1 — Play/Pause button → USB HID (stage0 only)

**Mechanism (no main edit, no shared struct):** the play/pause button
single-press is **stage0 router event `0xe00`** (`FUN_0004f7c8`; the 0xe00 body
@`0x4f84e` is reached only for `r1==0x4f8`, i.e. `param-0x908`, i.e. event
0xe00, and runs the play/pause toggle logic `FUN_0004fb88/0x4fa04/0x4fa38`).
I hook the body entry and emit a HID consumer-control report, exactly mirroring
win7's Vol± `CAVE1`.

- `PLAYHOOK` @`0x4f84e`: `bl 0x4fa90` → `bl 0x4d75c` (into `PLAYCAVE`). The
  displaced `bl 0x4fa90` is executed inside the cave, so the stock 0xe00 logic
  still runs.
- `PLAYCAVE` @`0x4d75c` (dead AT-parser pad, immediately after win7's FADDRCAVE):
```
0x4d75c push {r4,lr}
0x4d75e movw r4,#0xd77c ; movt r4,#4   ; r4 = &report table (0x4d77c)
0x4d766 mov r0,r4 ; movs r1,#1 ; bl 0x5a298   ; send byte 0x04 (Play/Pause press)
0x4d76e adds r0,r4,#1 ; movs r1,#1 ; bl 0x5a298 ; send byte 0x00 (release)
0x4d776 bl 0x4fa90                      ; DISPLACED original; r0 = its result
0x4d77a pop {r4,pc}                     ; return to 0x4f852 (saved lr), r0 intact
0x4d77c .byte 0x04, 0x00                ; report table
```
- The report byte `0x04` sets bit 2 of win7's 1-byte consumer report, whose bit 2
  is **usage 0x00CD (Play/Pause)** (report descriptor already carries `09cd`). EP
  = `0x83` (hard-coded in `FUN_0005a298`→`FUN_0005a5a4(0x83,...)`).
- **HID-active self-gate:** `FUN_0005a298` returns `-5` unless `*DAT_0005a2d4!=0 &&
  *(+0x30)!=0` (the HID/CDC interface configured). So in a BT-only boot with no
  USB host, `PLAYCAVE` is a silent no-op and only the stock AVRCP logic runs.
- `r0` liveness: `r4` at `0x4f84e` is dead (reassigned by `mov r4,r0` at `0x4f852`);
  the HID sends run before the displaced `bl 0x4fa90`, so `r0` returned to the
  body is `0x4fa90`'s result as in stock. `[static]`

## Feature 2 — BT triple-press → BT⇄USB route toggle (main, first main edit)

**Hook** `MAINHOOK` @`0x8ce2a`: replaces the displaced `bl 0x8c124` at the top of
the `0x1c` case body with `bl 0xd50e8` (`MAINCAVE`). Presses 1–2 fall through to
the stock reconnect; on the 3rd press within the window the cave toggles the route
and plays a cue, then still executes the displaced `FUN_0008c124(1)` so stock
reconnect continues (harmless, and correct when switching back to BT).

**`MAINCAVE` @`0xd50e8`** (main's `0xFF` pad, 98 bytes):
```
push {r4,lr}
bl 0x7f238                 ; r0 = tick counter
mov r4,r0
movw/movt r1,#0x2004cb18    ; r1 = &scratch (lasttime/count/flag)
ldr r2,[r1] ; subs r2,r4,r2 ; cmp.w r2,#0x2bc (700) ; bhi reset
ldr r3,[r1,#4] ; b inc
reset: movs r3,#0
inc:   adds r3,#1 ; str r4,[r1]        ; count++, lasttime=now
       cmp r3,#3 ; blt store_count     ; <3 -> just store count
       movs r3,#0 ; str r3,[r1,#4]     ; 3rd press: reset count
       ldrb r0,[r1,#8] ; eor bit0 ; strb r0,[r1,#8]  ; flip route flag
       cbz r0,toBT
       movs r0,#1 ; bl 0x8c124 ; cbz r0,skipact   ; to-USB: activity gate
       bl 0x8b3a0                       ; release A2DP DSP gate (+0x11=0)
       movs r0,#0 ; bl 0x92298          ; main USB bring-up
skipact: movs r0,#0x6a ; bl 0x9138c     ; tone cue (USB)
         b finish
toBT:  movs r0,#3 ; bl 0x9138c          ; tone cue (BT); A2DP resumes via reconnect
       b finish
store_count: str r3,[r1,#4]
finish: movs r0,#1 ; bl 0x8c124         ; displaced original FUN_0008c124(1)
        pop {r4,pc}                     ; return to 0x8ce2e, r0 = state(1)
```

### Chosen values
| thing | value | rationale / confidence |
|---|---|---|
| route-flag RAM byte | `0x2004cb18+8` | in a 0xe8-byte literal-reference gap in main .bss, below the stack region. `[hyp: unproven-free]` |
| counter / lasttime RAM | `0x2004cb18+0 / +4` | same scratch block (12 B total) `[hyp: unproven-free]` |
| triple-press window | 700 ms (`0x2bc`) | `FUN_0007f238` returns `*(DAT+0x234)`, "ms-ish" per prior traces `[hyp: units]` |
| activity gate (to-USB) | `FUN_0008c124(1)` | avoids muting when nothing is active; bit 0x1 is the 0x1c handler's own first gate `[hyp: exact USB-cable bit unconfirmed]` |
| tone id (USB / BT) | `0x6a` / `0x3` | both are ids passed to `FUN_0009138c` by stock callers (so recognized) `[hyp: exact sounds]` |

---

## Edit table (all asserted against stock)

### stage0 (id 1) — new vs win7
| id | addr | old → new | meaning |
|---|---|---|---|
| PLAYHOOK | `[stage0] 0x4f84e` | `00f01ff9` → `fdf785ff` | `bl 0x4fa90` → `bl 0x4d75c` (router 0xe00 → PLAYCAVE) |
| PLAYCAVE | `[stage0] 0x4d75c` | 34 B dead-parser → 34 B | Play/Pause HID emit + report table `04 00` |
| VER4 | `[stage0] 0x56622` | `3031` → `3131` | `adds r1,#0x30`→`#0x31`: version last digit `'0'`→`'1'` |
| (CRC) | `[stage0] 0x1e3a0` | `0xf798464c` → `0x84799699` | stage0 inner go4 CRC over `[0x40000:0x5e39c)` |

All other stage0 edits (HOOK, CAVE0, EDIT1, VER3@0x56616, BCDDEV, DESC, DTOT,
DNIF, RPTR, RGET, RHOOK, CAVE1, REDIR, CAVEBU, FADDRFIX, FADDRCAVE) are byte-for-byte
win7, re-derived from STOCK. MPS stays stock 64.

### main (id 2) — FIRST main edit
| id | addr | old → new | meaning |
|---|---|---|---|
| MAINHOOK | `[main] 0x8ce2a` | `fff77bf9` → `48f05df9` | `bl 0x8c124` → `bl 0xd50e8` (0x1c case → MAINCAVE) |
| MAINCAVE | `[main] 0xd50e8` | 98 B of `0xFF` → 98 B | triple-press detector + route toggle (above) |
| (CRC) | `[main] 0xd50d0` | `0xa2b86cf1` → `0xa5dbb4cf` | main inner go4 CRC over `[0x0:0xd50cc)` |

---

## main integrity structure (resolved)
- main has the same inner-metadata layout as stage0: a **self-referential length
  word @`0xd50cc` == `0xd50cc`**, followed by **CRC @`0xd50d0` == go4(main[:0xd50cc])**
  (verified: stock `0xa2b86cf1`). `MAINHOOK` (0x8ce2a) is inside that region →
  CRC recomputed. `MAINCAVE` (0xd50e8) is in the `0xFF` pad **outside** it (like
  stage0's tail caves), so the inner CRC does not cover the cave.
- the 4-byte partition tail word @`0xdcffc` (`0x3200054b`) is **not a pad CRC**:
  win7 wrote caves into stage0's analogous `0xFF` pad and left stage0's tail word
  `c7849ed1` stock, and the **flashed** device accepted and booted (STATUS
  2026-11-02). Left byte-identical to stock here too.
- outer per-partition go4 CRCs for ids 1 and 2 recomputed by `repack_fw`
  (repacked in two passes: id 1 then id 2). part2/part3 untouched. Re-extract
  validates all four.

## Code-cave proofs
- `PLAYCAVE` `[0x4d75c,0x4d77e)`: full-image branch + 32-bit-pointer scan on STOCK
  = **zero** entry/interior/pointer hits; on the final image = **exactly one**
  entry (the `0x4f84e` PLAYHOOK). Inside the dead AT-parser `FUN_0004d71c` (no
  callers), right after win7's FADDRCAVE.
- `MAINCAVE` `[0xd50e8,0xd514a)`: STOCK = all `0xFF`, zero inbound refs; final =
  exactly one external entry (the `0x8ce2a` MAINHOOK); the 5 interior branches are
  the cave's **own** self-contained branches. Pad is the single `0xFF` run
  `0xd50e8..0xdcffc`.

## Recovery analysis (main boot safety)
- `MAINHOOK` is on the **button-dispatch** path (`FUN_0008cd2c` case 0x1c), **not**
  on main's reset vector (`0x00000071`), scatter-load, or any boot init. The cave
  only ever runs on a **physical BT-button press**, long after boot. A logic bug
  in `MAINCAVE` (e.g. a wrong-RAM scratch or a bad call) can misbehave button/route
  handling or at worst fault **in that handler**, but **cannot prevent main from
  booting**.
- BLE/OTA live in **stage0**, which is untouched outside the USB/HID/EP0 paths; a
  no-USB boot runs stock stage0. So even a misbehaving main leaves the device
  re-flashable (same recovery posture as the already-flashed win-series).
- The RAM scratch (`0x2004cb18`) is the one unprovable item: if it overlaps a live
  main global, the overlap is corrupted **only on BT-button presses** → recoverable
  by re-flashing, never a boot/brick. Validate it against a real RAM map or on
  device before trusting the feature.

## Honest per-[hyp] risk list
Static-confirmed:
- Play/Pause = stage0 router 0xe00, reaches `FUN_0004f7c8` directly; HID emit path
  and self-gate identical to the flashed win7 Vol± cave. `[static]`
- BT reconnect = main event 0x1c handler. `[static]`
- stage0 USB stream auto-starts on normal-boot plug via win7 CAVE0; router 0x806
  path ungated. `[static]`
- both inner CRCs and all four outer CRCs; part2/part3 unchanged; every edit
  disassembles from the round-tripped container; branches on instruction
  boundaries; keystone == hand-encoded bytes. `[static, verified in build.py]`

Live-test-only (must validate on hardware):
- that pressing the **physical** play/pause button produces event 0xe00 in a
  normal USB boot (button identity). `[hyp, strong]`
- that the host actually receives/acts on the Play/Pause HID report (end-to-end,
  as with win7's Vol± result). `[live]`
- that the **physical** BT button is event 0x1c. `[hyp, strong]`
- that `FUN_0007f238` is ~ms so 700 is a sane triple-press window. `[hyp]`
- that `0x2004cb18` is genuinely free RAM. `[hyp — recoverable if wrong]`
- that `FUN_0008b3a0` + `FUN_00092298` audibly switch BT→USB routing, and that
  BT resumes on toggle-back — the DSP route actuator is **unmapped even for BT**
  (buttons.md round 5), so the audible switch is **unverified**. `[hyp]`
- that `0x6a`/`0x3` produce suitable tones and that the activity gate (bit 0x1)
  is a good proxy for "USB host present". `[hyp]`

## Artifacts (gitignored)
`captures/patch-candidates/usb-parity-mainfeat/`: `Go4_ota_all0640_mainfeat.bin`
(+ `.json`), `stage0_patched.bin`, `main_patched.bin`, `extract/`.
