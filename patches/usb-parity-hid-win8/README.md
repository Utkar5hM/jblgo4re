# usb-parity-hid-win8 (stage0)

win7 + the **real** fix for the Windows enumeration `XACT_ERROR`: an EP0-ISR
**SETUPEND -> IDLE** correction. Offline-built and disassembly-verified.
**Never flashed by the assistant.** Reports firmware **0.6.5.2**.

## Root cause (VERIFIED from the ETW traces + `FUN_000528e8`)
Decoded Windows xHCI TRBs (usbtrace.zip = win4 MPS=8, usbtrace2.zip = win6
MPS=64, usbtrace3.zip = win7 addr-fix) all show the identical failure on an
**AMD xHCI root port**:

1. Port reset completes, `EnableSlot` succeeds.
2. `AddressDevice` runs with **BSR=1** (`dw3=0x09002e01`, bit 9) in every attempt
   -> slot goes to Default state only, **no SET_ADDRESS on the bus**, device
   stays at **address 0**.
3. The **first `GET_DESCRIPTOR(Device, wLength=64)` at address 0** fails:
   `UsbdStatus=0xC0000011` (USB transaction error), `TransferLength=0`,
   ~1.3-2.1 ms after submit. 4 attempts/cycle, 2 cycles, then
   "Device Descriptor Request Failed" (`VID_0000&PID_0002`).

Linux (`dmesg_win6.log`) hits the SAME fault (`device descriptor read/64,
error -71` x2) but its hub driver re-resets/power-cycles far more aggressively
and eventually catches a good attempt, then enumerates `0ac8:bb91 "JBL Go 4"`.
=> device-side EP0 drop that Windows' few-retry policy exposes. **Not** MPS,
descriptors, caching, readiness timing, or win7's SET_ADDRESS apply (all
disproven: SET_ADDRESS never runs on Windows; win5..win7 are indistinguishable
on Windows).

### The dropped SETUP (`FUN_000528e8`, the EP0 ISR)
The controller is MUSB-class. CSR0 = the per-EP word `[0x40048000 + 0x104]`
(`DAT_000529f0[0x41]`), written here as `0x40` ServicedRxPktRdy, `0x48`
ServicedRxPktRdy|DataEnd, `0x80` ServicedSetupEnd. CSR0 bits: 0=RxPktRdy,
2=SentStall, 3=DataEnd, 4=SetupEnd, 7=ServicedSetupEnd.

```
0x5290e lsls r1,r0,#0x1b     ; test CSR0 bit 4 = SETUPEND
0x52910 bpl  0x52918         ; clear -> skip
0x52912 movs r1,#0x80        ; SETUPEND set:
0x52914 str.w r1,[r4,#0x104] ;   CSR0 = ServicedSetupEnd   (ack ONLY)
0x52918 ... addr-apply block (inert after win7) ...
0x52924 ldrb r1,[r6]         ; r1 = *software-EP0-state (0x2000058c)
0x5292e cmp  r1,#7 ; bhs ret
0x52932 tbb  [pc,r1]         ; switch on the STALE state
```

Switch **case 4/6** (`0x529e8`) are the previous transfer's STATUS states: they
set state=0, call `FUN_0005a70c(0x80,0)` to finish that old status, and RETURN,
**ignoring the newly-arrived SETUP** (RxPktRdy=CSR0 bit 0, count==8 at
`[r4,#0x110]`). When the host ends the previous control transfer's status and
immediately issues the next SETUP (`GET_DESCRIPTOR`), the controller coalesces
*status-done + new-SETUP* into one EP0 IRQ with SETUPEND set; the ISR acks
SETUPEND but dispatches the **stale** state 4/6 and drops the SETUP -> 0
descriptor bytes -> `XACT_ERROR`. Linux does not coalesce the same way, so it
mostly avoids this branch (and retries when it does).

win7 was wrong because it hooked around **bit 2 (SENTSTALL)**, not **bit 4
(SETUPEND)** — usbtrace3 is unchanged by it.

Per MUSB rules (`musb_g_ep0`): on SETUPEND you must abort the current transfer,
return EP0 to IDLE, and — if RxPktRdy is set — service the new SETUP.

## The fix (win8)
On the SETUPEND branch, after writing ServicedSetupEnd, also reset
`*software-EP0-state = 0` (IDLE) **before** the dispatch switch. The switch then
reads state==0 and falls into **case 0** — which is exactly the state-0 SETUP
handler and already does:

```
if ((uVar4 & 1 /*RxPktRdy*/) && count==8) {
    FUN_000571c4(0, &setupbuf, 8);         // read the 8-byte SETUP from the FIFO
    CSR0 = (wLength==0) ? 0x48 : 0x40;     // ServicedRxPktRdy (+DataEnd)
    FUN_0005a670(&setupbuf);               // dispatch the request
    FUN_000571e0(0, *(u16*)(stash+0x8c));  // arm EP0
}
```

So the coalesced SETUP is serviced immediately; if RxPktRdy is **not** set (plain
early abort, no new SETUP) case 0 just breaks and EP0 is left IDLE. This reuses
the existing, proven case-0 path rather than duplicating it, and is the
MUSB-correct behaviour.

The 6-byte SETUPEND body at `0x52912` (`movs r1,#0x80 ; str.w r1,[r4,#0x104]`)
has no room for the extra 2-byte `strb r3,[r6]`, so it is replaced with
`b.w 0x4d75c` + `nop` into a 12-byte cave that re-does the ack, resets the state,
and returns to `0x52918`:

```
                 SECAVE @0x4d75c (12 B)
0x4d75c  movs r1,#0x80            ; (re-done) ack
0x4d75e  str.w r1,[r4,#0x104]     ; CSR0 = ServicedSetupEnd
0x4d762  strb r3,[r6]             ; *software-EP0-state = 0   (r3==0, r6=&state)
0x4d764  b.w 0x52918              ; back to addr-apply block + switch (state now 0)
```

**Register contract.** `r1` is scratch here (re-derived downstream); `r3==0`
(set at `0x528f6 mov.w r3,#0`, untouched through the hook); `r4=0x40048000`
(CSR base); `r6=&state` (`0x2000058c`, loaded at `0x528f2`). `r0` (CSR0, used by
case 0's RxPktRdy test) is **not** touched by the hook or cave. All preserved.

**The `nop` at `0x52916` is dead.** `0x52910 bpl 0x52918` reaches `0x52918`
directly when bit 4 is clear; when bit 4 is set, `0x52912` is the `b.w`. Nothing
falls into or branches to `0x52916`.

## Edit table (`[stage0]`, all asserted against stock; NEW rows in bold)
| id | addr | old -> new | meaning |
|---|---|---|---|
| HOOK | 0x59428 | `4ff44060` -> `04f0c6ff` | plan-a-min USB-plug hook `bl 0x5e3b8` |
| CAVE0 | 0x5e3b8 | `ff`x32 -> 32B | plan-a-min: post `0x806` on normal-boot plug |
| EDIT1 | 0x4f278 | 18B -> 18B | USB-start thunk resends stored EQ (`bl 0x43184`) |
| EDIT4 | 0x56616 | `3033` -> `3133` | `adds r3,#0x30`->`#0x31`: version 3rd group `'4'`->`'5'` |
| **EDIT8** | **0x56622** | **`3031` -> `3231`** | **`adds r1,#0x30`->`#0x32`: last digit `'0'`->`'2'` => 0.6.5.2** |
| BCDDEV | 0x5dab8 | `0100` -> `0200` | bcdDevice 0x0001->0x0002 (cache-bust) |
| DESC | 0x5db34 | CDC block (59B) -> HID if+desc+int-IN EP + report desc | |
| DTOT | 0x5dac0 | `b100` -> `8f00` | config `wTotalLength` |
| DNIF | 0x5dac2 | `04` -> `03` | config `bNumInterfaces` 4->3 |
| RPTR | 0x5ac94 | `&0x20000558` -> `&0x5db4f` | std-if handler literal -> &report desc |
| RGET | 0x5ac58 | 10B -> 10B | std-if `GET_DESCRIPTOR(0x22)` returns (&report desc, 27) |
| RHOOK | 0x4f8d6 | `fff71bfe` -> `0ef07ffd` | Vol+- router -> HID-send cave |
| CAVE1 | 0x5e3d8 | `ff`x35 -> 35B | HID-send cave + report table |
| REDIR | 0x4f974 | `00f026fa` -> `fdf7d2fe` | `bl 0x4fdc4` -> `bl 0x4d71c` (bring-up thunk) |
| CAVEBU | 0x4d71c | 40B dead parser -> 40B thunk | spec-correct bring-up thunk |
| FADDRFIX | 0x528ee | `d4f80401` -> `faf729ff` | win7 EP0-ISR addr-apply trampoline |
| FADDRCAVE | 0x4d744 | 24B dead parser -> 24B | win7 flush stashed addr before guard |
| **SEHOOK** | **0x52912** | **`8021c4f80411` -> `faf723bf00bf`** | **`movs/str.w` -> `b.w 0x4d75c ; nop` (SETUPEND hook)** |
| **SECAVE** | **0x4d75c** | **`0cf0faf8dff8a0830d250a26` -> `8021c4f80411337005f0d8b8`** | **ack SETUPEND + state=IDLE + `b.w 0x52918`** |
| (CRC) | 0x5e3a0 | inner go4 CRC `0xf798464c` -> `0xba7427fe` | recomputed over [0x40000:0x5e39c) |

**Changed from win7:** added SEHOOK + SECAVE (the SETUPEND->IDLE fix) and EDIT8
(version last digit). All other edits are byte-identical to win7.

## Why the space is free (code-cave proof)
SECAVE at **0x4d75c..0x4d768** sits immediately after win7's FADDRCAVE
(0x4d744..0x4d75c), inside the dead AT-command parser `FUN_0004d71c` (size 1630,
0x4d71c..0x4dd7a, **zero callers**). A full-image capstone branch + 32-bit-word
pointer scan over [0x4d75c,0x4d768):
- **STOCK** image: zero entry/interior/pointer hits.
- **final** image: exactly one entry = the 0x52912 SEHOOK `b.w`, zero
  interior/pointer.

Both SEHOOK (0x52912) and SECAVE (0x4d75c) are inside the inner-metadata-CRC
region [0x40000:0x5e39c), so the recomputed inner go4 CRC covers them.

## MPS stays STOCK 64
Device-desc `bMaxPacketSize0 = 0x40` @0x5dab3; EP0 config `movs #0x40` @0x5a440 /
@0x5a7f4 — all asserted unchanged before and after the edits. The traces
disproved MPS as the cause; keep 64.

## Recovery window
Every changed byte is on a USB-plug / USB-enumeration / EP0-handling /
value-only path. SEHOOK/SECAVE affect **only** the EP0 ISR (USB enumeration),
which runs in every mode but **never on a no-USB boot**. Reset vector
(`0x00040071`) and initial SP (`0x20010000`) are byte-identical to stock in the
rebuilt container; reset/scatter-load and BLE init are untouched. A no-USB boot
executes stock behaviour -> BLE/OTA stays alive -> image stays re-flashable.

## Expected observable result
On Windows: the first `GET_DESCRIPTOR(Device)` after reset is no longer dropped
when the controller coalesces it with the previous status completion, so
enumeration completes instead of `XACT_ERROR`/"Device Descriptor Request
Failed". On Linux: unchanged (its clean path never hits the aborted-status
branch; the fix only adds state=0 on SETUPEND, a no-op for cleanly-completed
transfers). Plus all win7 behaviour (bounded bring-up, HID consumer-control
Vol+-, stored EQ resend). Reports firmware **0.6.5.2**.

## Verification (offline — all asserted in build.py)
- keystone cross-check: CAVEBU(40B), FADDRCAVE(24B), FADDRFIX `bl`, EDIT4, EDIT8,
  **SEHOOK `b.w`+`nop`**, **SECAVE(12B)** all == hardcoded bytes.
- MPS stays STOCK 64 before/after all edits.
- cave scans: CAVEBU entry=[0x44076]; FADDRCAVE stock=none, final=[0x528ee];
  **SECAVE stock=none, final=[0x52912]** only.
- repack + re-extract validates all 4 outer CRCs; **stage0 differs in exactly
  254 bytes (0 unexpected); main/part2/part3 byte-identical to stock.**
- `FUN_000528e8` BEFORE/AFTER, SECAVE, and every edit disassemble correctly from
  the round-tripped container; descriptor bLength chain still terminates.
- inner metadata go4 CRC recomputed `0xf798464c` -> `0xba7427fe`.

## Live-test-only (honest notes)
- **Central hypothesis, hardware-only to confirm.** The traces prove the failing
  transaction (first address-0 `GET_DESCRIPTOR`, `XACT_ERROR`, 0 bytes) and
  disprove MPS/descriptor/win7 theories, but they are host-side only and cannot
  observe the device's CSR0/EP0 state. That the drop is specifically the
  SETUPEND-coalesced-SETUP case is the strongest firmware-consistent mechanism
  (and matches the `FUN_000528e8` logic), but it is inferred, not directly
  observed. Only a device test can confirm the `XACT_ERROR` clears.
- **Residual risk it is partly host-side.** `XACT_ERROR` is a transaction-level
  error; if any part of the fault is electrical/PHY timing on this AMD root port
  (not the dropped SETUP), this fix may not fully resolve it. The decisive
  unrun test remains: does **STOCK** JBL USB service mode enumerate on this same
  Windows PC/port? stock-fails => host-side; stock-works => firmware, and this
  fix is the target.
- The fix is a no-op for cleanly-completed control transfers and for the
  address-0 path Linux already uses, so the Linux regression risk is low — but
  confirm on device.

## Artifacts (gitignored)
`captures/patch-candidates/usb-parity-hid-win8/`
- `Go4_ota_all0640_hid_win8.bin` — full 4-partition container, md5
  `2d7b8a1c4035104351dda44cf90bd0bf`
- `Go4_ota_all0640_hid_win8.bin.json` — version 0.6.5.2, targetPID 20e4
- `stage0_patched.bin`, `stage0.bin`, `extract/`
