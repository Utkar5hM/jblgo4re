# usb-parity-hid-winvol (stage0)

win8 + **host-owned volume** on both OSes. Two new edits make the USB host the
single volume authority and kill the false "max volume" beep. Offline-built and
disassembly-verified. **Never flashed by the assistant.** Reports firmware
**0.6.5.4**.

Re-derives from the STOCK stage0 (`captures/firmware0640/stage0_40000.bin`): it
re-applies every `usb-parity-hid-win8` edit (asserting each original byte) and
layers EDIT A + EDIT B below. Output (gitignored):
`captures/patch-candidates/usb-parity-hid-winvol/`.

## Why
USB-C audio enumerates and works on Windows (win8). Remaining Windows bug: the
host volume slider has no audible effect and the speaker plays a false "max"
beep.

- The stock UAC1 **Feature Unit** (bUnitID 2, `@[stage0]0x5daed`) advertises a
  host-controllable **VOLUME** (and MUTE) whose SET_CUR is a **no-op**: it stores
  into RAM table `0x20000554`, notifier `0x5a1ac`→`0x5a074` discards it, and
  nothing in the PCM/DSP path reads it. Windows **offloads** volume onto that
  dead control and does **not** software-scale → slider does nothing. Linux
  ignores the control and software-scales → Linux "just works".
- The physical Vol+/Vol- buttons drive the device-internal DSP gain (ch-0x11
  level step via `0x4f510`) **and** send HID — two volume scales that desync;
  the DSP emits a false "max" feedback tone when its own gain pins.

Fix (Plan B — host owns volume end to end):
- **A.** Clear the Feature Unit `bmaControls` so Windows stops offloading and
  software-scales the PCM like Linux.
- **B.** In USB mode the Vol+/Vol- buttons send **only** HID; the internal DSP
  gain step is skipped, so the two scales can't desync and the DSP never pins →
  no false-max beep. In BT/no-USB mode behaviour is byte-for-byte stock.

## Edit table (all asserted against STOCK)
| name | `[stage0]` addr | old → new | kind |
|---|---|---|---|
| HOOK | `0x59428` | `mov.w r0,#0xc00` → `bl 0x5e3b8` | win8 (plan-a-min plug hook) |
| CAVE0 | `0x5e3b8` | `ff`·32 → 32B cave | win8 (tail pad) |
| EDIT1 | `0x4f278` | USB-start thunk resends stored EQ | win8 |
| EDIT4 | `0x56616` | `adds r3,#0x30` → `#0x31` | win8 (3rd group '5') |
| **EDIT8** | `0x56622` | `adds r1,#0x30` → **`#0x34`** | **bump → last digit '4'** |
| BCDDEV | `0x5dab8` | bcdDevice `0x0001` → `0x0002` | win8 (cache-bust) |
| DESC | `0x5db34` | CDC block → HID iface+desc+EP+report | win8 |
| DTOT | `0x5dac0` | wTotalLength `0x00b1` → `0x008f` | win8 |
| DNIF | `0x5dac2` | bNumInterfaces `4` → `3` | win8 |
| RPTR | `0x5ac94` | literal `0x20000558` → `0x5db4f` | win8 (&report desc) |
| RGET | `0x5ac58` | GET_DESC(0x22) → return(&report,27) | win8 |
| **FUCTL** | **`0x5daf3`** | **`01 02 02` → `00 00 00`** | **EDIT A (value-only)** |
| **RHOOK** | `0x4f8d6` | `bl 0x4f510` → **`bl 0x4d768`** | **EDIT B (repointed)** |
| **VOLCAVE** | **`0x4d768`** | dead AT-parser (55B) → **gated HID cave** | **EDIT B** |
| REDIR | `0x4f974` | `bl 0x4fdc4` → `bl 0x4d71c` | win8 (bring-up thunk) |
| CAVEBU | `0x4d71c` | dead (40B) → bring-up thunk | win8 |
| FADDRFIX | `0x528ee` | `ldr.w r0,[r4,#0x104]` → `bl 0x4d744` | win7 |
| FADDRCAVE | `0x4d744` | dead (24B) → SET_ADDRESS apply thunk | win7 |
| SEHOOK | `0x52912` | SETUPEND body → `b.w 0x4d75c`+nop | win8 |
| SECAVE | `0x4d75c` | dead (12B) → SETUPEND→IDLE cave | win8 |

win8's old HID cave slot `@0x5e3d8` is **left stock (0xFF)** — the HID cave was
relocated (below). Inner metadata go4 CRC recomputed over `[0x40000:0x5e39c)`
(`0xf798464c → 0xfc921240`). Total stage0 diff **280 bytes, 0 unexpected**.

## EDIT A — Feature Unit `bmaControls` → 0
Feature Unit 2 `@0x5daed`: `0a 24 06 02 01 01 | 01 02 02 | 00`
(bLength 0x0a, CS_INTERFACE, FEATURE_UNIT, ID 2, src 1, ctlSize 1,
`bmaControls[master/L/R]`, iFeature 0). Change the three control bytes at
`0x5daf3` from `01 02 02` (MUTE | VOLUME | VOLUME) to `00 00 00`.

- **MUTE is cleared too** (host-owned software mute). A Feature Unit with all
  `bmaControls = 0` is legal UAC1 — a unit need not expose any control — so there
  is no concrete enumeration risk on a standard host.
- Value-only: `bLength` stays `0x0a`, `wTotalLength`/MPS unchanged, descriptor
  chain still walks to the string table (verified: terminates at `0x5dbaf`).
- There is exactly **one** Feature Unit in the config; the other `01 02 02` at
  `0x5db1c` is an AS `FORMAT_TYPE_I` body (nChannels 2 / subframe 2), not a
  control.
- `0x5daf3 < 0x5e39c` → covered by the inner-CRC recompute; well before win8's
  DESC edit (`0x5db34`) → no overlap.
- **NB:** the task brief's offsets were off by 4 (it named `0x5dae9`/`0x5daef`);
  the real descriptor starts at `0x5daed`, controls at `0x5daf3`. The byte
  sequence and intent in the brief are exact.

## EDIT B — buttons HID-only in USB mode
The Vol+/Vol- router (`0x4f7c8`) reaches `0x4f8ca`/`0x4f8d0` for events
`0xf05`/`0xf06`, sets `r0=0, r1=sub (2=up / 3=down), r2=0`, then its **sole
action** on that path is `bl 0x4f510` (`@0x4f8d6`, the RHOOK) → `b 0x4f9ca`
(common exit). There is **no ARM-side tone call** on this path; `0x4f510`'s
callees are all IPC-mailbox primitives. `0x4f510` posts ch-0x11 cmd 2 (DSP level
step) to core1/CoolFlux, which is what emits the false-max tone. So skipping
`0x4f510` in USB mode suppresses both the second volume scale **and** the beep.

The win8 HID cave (35B) no longer fits the stage0 tail pad once a gate + flag
load is added (only **1** pad byte remained before the trailer at `0x5e3fc`), so
it is **relocated** into the dead AT-parser `FUN_0004d71c` (`0x4d71c..0x4dd7a`,
zero callers). win8 already uses `0x4d71c..0x4d768`; VOLCAVE takes
`0x4d768..0x4d79f` (55B) of the ~1.5 KB free tail.

VOLCAVE gates `bl 0x4f510` on the **exact** condition `FUN_0005a298` uses to
decide whether the HID send transmits vs returns −5:

```
transmit iff  [0x20000598] != 0  &&  [0x20000598 + 0x30] != 0
```

(`[0]` set by SET_CONFIGURATION's EP4 setup `FUN_0005a004`: `*0x20000598 = 1`;
`+0x30` = the EP-0x83 pipe handle `FUN_00059db8` waits on.) Replicating **both**
tests (not just byte `[0]`) guarantees the invariant with no "both/neither" gap:

```
USB up  (both nonzero) -> SKIP 0x4f510, HID transmits
BT/else (either zero)  -> RUN  0x4f510, HID no-ops (-5)
```

```
                 VOLCAVE @0x4d768 (55 B)
0x4d768  push {r4,r5,lr}
0x4d76a  mov  r4,r1            ; stash sub; r0/r1/r2 kept intact for 0x4f510
0x4d76c  movw r5,#0x598
0x4d770  movt r5,#0x2000       ; r5 = &0x20000598
0x4d774  ldrb r3,[r5]          ; flag[0]
0x4d776  cbz  r3, 0x4d77c      ; [0]==0 -> not USB -> run step
0x4d778  ldr  r3,[r5,#0x30]    ; EP-0x83 pipe handle
0x4d77a  cbnz r3, 0x4d780      ; both nonzero -> USB up -> skip step
0x4d77c  bl   0x4f510          ; (dostep) DSP level step, r0/r1/r2 intact
0x4d780  movw r5,#0xd79c
0x4d784  movt r5,#4            ; (skipstep) r5 = &reptbl (0x4d79c)
0x4d788  adds r0,r5,r4
0x4d78a  subs r0,r0,#2         ; &reptbl[sub-2]
0x4d78c  movs r1,#1
0x4d78e  bl   0x5a298          ; HID key-down (no-op in BT)
0x4d792  adds r0,r5,#2         ; &reptbl[2] = release
0x4d794  movs r1,#1
0x4d796  bl   0x5a298          ; HID key-up
0x4d79a  pop  {r4,r5,pc}
0x4d79c  reptbl: 01 02 00      ; VolInc / VolDec / release
```

RHOOK `@0x4f8d6`: `bl 0x4f510` → `bl 0x4d768`.

**Register contract.** Only `r3,r4,r5` are touched before the step; `r0/r1/r2`
are preserved for `0x4f510`; `r4` (sub) is callee-saved across both `bl`s. The
`cbz`/`cbnz` targets `0x4d77c`/`0x4d780` and both `bl` targets land on
instruction boundaries. reptbl semantics are identical to win8's CAVE1
(sub 2 → `reptbl[0]=0x01` VolInc; sub 3 → `reptbl[1]=0x02` VolDec).

**Beep source finding.** The false-max feedback tone is generated **DSP-side**
(core1/CoolFlux) in response to the ch-0x11 level-step; there is no ARM-side
tone on the Vol± path, so suppressing the step (EDIT B) is both necessary and
sufficient to silence it in USB mode. The DSP origin is `[hyp]` (CoolFlux ISA
undecoded) but the suppression is `[static]`-certain: the step is the **only**
non-HID action the Vol± router takes.

## Version / proof-of-apply
win8 was 0.6.5.2 (EDIT4 `adds r3,#0x31`, EDIT8 `adds r1,#0x32`). winvol keeps
EDIT4 and bumps EDIT8 → `adds r1,#0x34` → reports **0.6.5.4**.

## Recovery-window argument (Q5)
- A boot with **no USB cable** is byte-for-byte stock on these paths. EDIT A is a
  USB-enumeration descriptor value (read only when a host enumerates). EDIT B
  changes only the USB-event path: with no USB, `[0x20000598]==0` → the cave runs
  `0x4f510` exactly as stock and the HID send no-ops. Neither touches reset /
  scatter-load / BLE-init, so BLE/OTA stays alive and re-flashable.
- Full 4-partition container; **main/part2/part3 byte-identical to stock**
  (asserted). MPS stays stock 64; descriptor `bLength` chain still terminates at
  the string table.

## Verification (from the build)
- keystone cross-check OK for every hand-encoded cave/trampoline (VOLCAVE 55B,
  RHOOK `bl 0x4d768`, EDIT8 `adds r1,#0x34`, plus all win8 items).
- Cave-safety scan — VOLCAVE `[0x4d768,0x4d79f)`: **stock** entry/interior/ptr =
  0/0/0; **final** entry=`[0x4f8d6]`, interior 0, ptr 0. (CAVEBU/FADDRCAVE/SECAVE
  likewise exactly one hook entry each.)
- Re-extract validates all 4 outer CRCs; `main`/`part2`/`part3` **IDENTICAL**;
  stage0 diff = **280 bytes, 0 unexpected**.
- Feature Unit after: `0a 24 06 02 01 01 00 00 00 00` (`bmaControls=000000`,
  bLength 0x0a); descriptor chain terminates at `0x5dbaf`.
- Reported version **0.6.5.4**. Container md5 `2422e9a6946094c26530567504067e99`.

## Residual risk / live-only checks
- That Windows actually **software-scales** once the control is removed (and that
  it does not refuse a zero-control Feature Unit) is `[hyp]` until tested live.
- That the DSP tone is fully gone (its generation is DSP-internal) is `[hyp]`
  until heard on device.
- `[0x20000598+0x30]` being the EP-0x83 handle is `[static]` from `FUN_0005a298`;
  the gate mirrors that function's own test verbatim, so it is correct by
  construction regardless of the field's exact meaning.
