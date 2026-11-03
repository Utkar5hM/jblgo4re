#!/usr/bin/env python3
"""Offline build of usb-parity-hid-winvol (stage0, STOCK base).

Layers two NEW edits on top of usb-parity-hid-win8 (every win8 edit is
re-applied from the STOCK image, asserting every original byte), to make the
USB HOST the single volume authority on both Windows and Linux:

  EDIT A (FUCTL) -- drop the UAC1 Feature-Unit host-controllable controls.
  EDIT B (VOLCAVE) -- physical Vol+-: HID-only when a USB host is configured;
                      run the internal DSP gain step only in BT/no-USB mode.

NEVER FLASHED by the assistant. Offline build + disassembly verification only.

=============================================================================
WHY
=============================================================================
USB-C audio now enumerates and works on Windows (win8). Remaining Windows bug:
the host volume slider has no audible effect and the speaker plays a false
"max volume" beep.

Root cause (static): the stock UAC1 Feature Unit (bUnitID 2, @[stage0]0x5daed)
advertises a host-controllable VOLUME control (plus MUTE) whose SET_CUR is a
no-op -- it stores into RAM table 0x20000554, notifier 0x5a1ac->0x5a074 discards
it, and nothing in the PCM/DSP path reads it. Windows OFFLOADS volume onto that
dead hardware control and does NOT software-scale, so the slider does nothing.
Linux ignores the control and software-scales, so Linux "just works". Meanwhile
the physical Vol+- buttons drive the device-internal DSP gain (ch-0x11 level
step via 0x4f510) AND send HID -- two volume scales that desync; the DSP emits a
false "max" feedback tone when its own gain pins.

Fix (Plan B -- host owns volume end to end):
  A. Clear the Feature Unit bmaControls so Windows stops offloading and
     software-scales the PCM exactly like Linux. Value-only, no length change.
  B. In USB mode the Vol+- buttons send ONLY HID; the internal DSP gain step
     (0x4f510) is skipped, so the two scales can no longer desync and the DSP
     never pins its own gain -> no false-max beep. In BT/no-USB mode behaviour
     is byte-for-byte stock (0x4f510 runs; the HID send already no-ops).

=============================================================================
EDIT A -- FUCTL @ [stage0] 0x5daf3  (value-only, inside inner CRC)
=============================================================================
Feature Unit 2 descriptor @0x5daed: 0a 24 06 02 01 01 | 01 02 02 | 00
  bLength=0x0a bType=0x24(CS_INTERFACE) bSubtype=0x06(FEATURE_UNIT)
  bUnitID=2 bSourceID=1 bControlSize=1
  bmaControls[master]=0x01 (MUTE)   @0x5daf3
  bmaControls[L]     =0x02 (VOLUME) @0x5daf4
  bmaControls[R]     =0x02 (VOLUME) @0x5daf5
  iFeature=0                        @0x5daf6
Edit: 01 02 02 -> 00 00 00 at 0x5daf3 (clear MUTE + both VOLUME).
  NOTE: the task brief's offsets were off by 4 (it named 0x5dae9/0x5daef);
  the actual descriptor begins at 0x5daed and its bmaControls at 0x5daf3.
  Verified by locating the only 0a2406 FEATURE_UNIT header in the config blob.
MUTE is cleared too: a Feature Unit with all bmaControls=0 is legal UAC1 (a unit
need not expose any control); bLength stays 0x0a so the descriptor chain still
walks to the string table, and MPS/wTotalLength are untouched -> no enumeration
risk on a standard host. There is exactly ONE Feature Unit in the config (the
other 01 02 02 at 0x5db1c is an AS FORMAT_TYPE_I body: nChan=2/subframe=2, not a
control). 0x5daf3 < 0x5e39c so it is covered by the inner-CRC recompute, and it
sits well before win8's DESC edit (0x5db34) -> no overlap.

=============================================================================
EDIT B -- VOLCAVE @ [stage0] 0x4d768  (relocated HID-send cave with gate)
=============================================================================
The Vol+- router (0x4f7c8) reaches 0x4f8ca/0x4f8d0 for events 0xf05/0xf06,
loads r0=0, r1=sub (2=up / 3=down), r2=0, then does its SOLE action on that
path: `bl 0x4f510` (@0x4f8d6, the RHOOK), then `b 0x4f9ca` (common exit). There
is NO ARM-side tone call on this path; 0x4f510's callees (0x58448/0x5b51c/
0x58462/0x5b944/0x5b4dc) are all IPC-mailbox primitives. 0x4f510 posts ch-0x11
cmd 2 (DSP level step) to core1/CoolFlux, which is what emits the false-max
feedback tone. So skipping 0x4f510 in USB mode suppresses both the second volume
scale AND the beep. [beep origin = DSP-side; static-certain that skipping the
call removes the only non-HID action on the Vol+- path.]

The HID-send cave (win8's CAVE1, 35B) no longer fits the stage0 tail pad once a
gate + flag load is added (only 1 pad byte remained before the trailer at
0x5e3fc), so it is RELOCATED into the dead AT-parser region FUN_0004d71c
(0x4d71c..0x4dd7a, zero callers). win8 already uses 0x4d71c..0x4d768 (CAVEBU,
FADDRCAVE, SECAVE); VOLCAVE takes 0x4d768..0x4d79f (55B) of the ~1.5 KB free
tail. win8's old CAVE1 slot @0x5e3d8 is left byte-identical to stock (0xFF).

VOLCAVE gates `bl 0x4f510` on the EXACT condition FUN_0005a298 uses to decide
whether the HID send transmits vs returns -5:
    transmit  iff  [0x20000598]!=0  &&  [0x20000598+0x30]!=0
(flag byte set by SET_CONFIGURATION's EP4 setup FUN_0005a004: *0x20000598=1;
+0x30 = the EP-0x83 pipe handle waited on by FUN_00059db8). Replicating BOTH
tests (not just byte[0]) guarantees the invariant with no "both/neither" gap:
    USB up  (both nonzero) -> SKIP 0x4f510, HID transmits
    BT/else (either zero)  -> RUN  0x4f510, HID no-ops (-5)

  VOLCAVE @0x4d768 (55 B):
    push {r4,r5,lr}
    mov  r4,r1            ; stash sub (2/3); r0/r1/r2 kept intact for 0x4f510
    movw r5,#0x598 ; movt r5,#0x2000      ; r5 = &0x20000598
    ldrb r3,[r5]         ; flag[0]
    cbz  r3, dostep      ; [0]==0 -> not USB -> run step
    ldr  r3,[r5,#0x30]   ; EP-0x83 pipe handle
    cbnz r3, skipstep    ; both nonzero -> USB up -> skip step
  dostep:
    bl   0x4f510         ; DSP level step (r0,r1,r2 intact)
  skipstep:
    movw r5,#0xd79c ; movt r5,#4          ; r5 = &reptbl (0x4d79c)
    adds r0,r5,r4 ; subs r0,r0,#2 ; movs r1,#1 ; bl 0x5a298   ; HID key-down
    adds r0,r5,#2       ; &reptbl[2]=release
    movs r1,#1 ; bl 0x5a298                                   ; HID key-up
    pop  {r4,r5,pc}
    reptbl: 01 02 00     ; VolInc / VolDec / release
Register care: only r3,r4,r5 touched before the step; r0/r1/r2 preserved for
0x4f510; r4 (sub) is callee-saved across both bl's. cbz/cbnz targets 0x4d77c and
0x4d780 are instruction boundaries. reptbl semantics identical to win8's CAVE1
(sub 2 -> reptbl[0]=0x01 VolInc; sub 3 -> reptbl[1]=0x02 VolDec).

RHOOK @0x4f8d6 is re-pointed: bl 0x4f510 -> bl 0x4d768 (VOLCAVE).

=============================================================================
VERSION / everything else
=============================================================================
win8 reports 0.6.5.2 (EDIT4 @0x56616 adds r3,#0x31; EDIT8 @0x56622 adds r1,#0x32).
winvol keeps EDIT4 and bumps EDIT8 -> adds r1,#0x34 => reports 0.6.5.4.
All other edits are byte-for-byte win8 (re-derived from STOCK). Full 4-partition
container; main/part2/part3 asserted byte-identical to stock. Never transmits.
"""
import struct, sys, pathlib, tempfile, hashlib, json
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from extract_fw import go4_crc32, extract
import repack_fw

BASE = 0x40000
STAGE0 = ROOT / "captures/firmware0640/stage0_40000.bin"
CONTAINER = ROOT / "captures/Go4_ota_all0640.bin"
OUT = ROOT / "captures/patch-candidates/usb-parity-hid-winvol"

REPORTED_VERSION = "0.6.5.4"

# ---------------- plan-a-min base edits (stock base) ------------------------
HOOK_ADDR = 0x59428
HOOK_OLD  = bytes.fromhex("4ff44060")   # mov.w r0,#0xc00
HOOK_NEW  = bytes.fromhex("04f0c6ff")   # bl 0x5e3b8

CAVE0_ADDR = 0x5e3b8
CAVE0_OLD  = b"\xff" * 32
CAVE0_NEW  = bytes.fromhex("00b5fbf72bfb022805d00021002240f60600f3f715fe0021002240f6004000bd")

EDIT1_ADDR = 0x4f278
EDIT1_OLD  = bytes.fromhex("10b5" "0124" "2022" "2146" "0020" "00f045f9" "2046" "10bd" "0000")
EDIT1_NEW  = bytes.fromhex("10b5" "2022" "0121" "0020" "00f046f9" "f3f77eff" "0120" "10bd")

# version digit: win7/win8 bump the THIRD group '4'->'5' => 0.6.5.x
EDIT4_ADDR = 0x56616
EDIT4_OLD  = bytes.fromhex("3033")   # adds r3,#0x30  (stock third-group digit -> '4')
EDIT4_NEW  = bytes.fromhex("3133")   # adds r3,#0x31  => third-group digit -> '5'

# winvol: bump the LAST-group digit adder => 0.6.5.4 (win8 was #0x32 => .2)
EDIT8_ADDR = 0x56622
EDIT8_OLD  = bytes.fromhex("3031")   # adds r1,#0x30  (stock last digit -> '0')
EDIT8_NEW  = bytes.fromhex("3431")   # adds r1,#0x34  => last digit -> '4'

# ---------------- Windows cache-bust: bump bcdDevice to 0x0003 --------------
# winvol changes the config descriptor (Feature Unit bmaControls), so it must
# NOT reuse win8's cached descriptor set (0x0002) on Windows -- bump to 0x0003
# so Windows treats it as a new device and re-reads the (now control-less)
# Feature Unit instead of serving the cached one with the dead volume control.
BCDDEV_ADDR = 0x5dab8
BCDDEV_OLD  = bytes.fromhex("0100")   # bcdDevice 0x0001 (stock)
BCDDEV_NEW  = bytes.fromhex("0300")   # bcdDevice 0x0003

# ---------------- HID descriptor edits (verbatim from win8) -----------------
REPORT_DESC = bytes.fromhex(
    "050c" "0901" "a101" "1500" "2501" "7501" "9503"
    "09e9" "09ea" "09cd" "8102" "9505" "8101" "c0")
assert len(REPORT_DESC) == 27, len(REPORT_DESC)
REPORT_DESC_ADDR = 0x5db4f

DESC_ADDR = 0x5db34
DESC_OLD  = bytes.fromhex(
    "080b02020202010009040200000202010005240010010524010003042402020524060203"
    "09040300020a0000000705040240000007058302400000")
DESC_NEW  = (bytes.fromhex("090402000103000000")
             + bytes.fromhex("092111010001221b00")
             + bytes.fromhex("0705830308000a")
             + bytes.fromhex("22ff")
             + REPORT_DESC
             + b"\xff" * 5)
assert len(DESC_NEW) == len(DESC_OLD) == 59, (len(DESC_NEW), len(DESC_OLD))
assert DESC_ADDR + 9 + 9 + 7 + 2 == REPORT_DESC_ADDR

DTOT_ADDR = 0x5dac0
DTOT_OLD  = bytes.fromhex("b100")
DTOT_NEW  = bytes.fromhex("8f00")

DNIF_ADDR = 0x5dac2
DNIF_OLD  = bytes.fromhex("04")
DNIF_NEW  = bytes.fromhex("03")

RPTR_ADDR = 0x5ac94
RPTR_OLD  = struct.pack("<I", 0x20000558)
RPTR_NEW  = struct.pack("<I", REPORT_DESC_ADDR)

RGET_ADDR = 0x5ac58
RGET_OLD  = bytes.fromhex("09e0027f424506d14169")
RGET_NEW  = bytes.fromhex("28601b202060012003e0")

# ---------------- NEW A: Feature Unit bmaControls -> 0 ----------------------
FUCTL_ADDR = 0x5daf3
FUCTL_OLD  = bytes.fromhex("010202")   # MUTE | VOLUME | VOLUME
FUCTL_NEW  = bytes.fromhex("000000")   # host owns mute + volume in software

# ---------------- NEW B: Vol+- router hook -> relocated VOLCAVE -------------
RHOOK_ADDR = 0x4f8d6
RHOOK_OLD  = bytes.fromhex("fff71bfe")   # bl 0x4f510
RHOOK_NEW  = None                        # bl 0x4d768, filled by keystone

VOLCAVE_ADDR = 0x4d768
VOLCAVE_OLD  = bytes.fromhex(
    "08f13c04002872d0e5a138460cf0eef800286dd0e5a138460cf0e8f8002868d0"
    "e6a138460cf0e2f800287dd0e7a138460cf0dcf8002878")
assert len(VOLCAVE_OLD) == 55, len(VOLCAVE_OLD)
# NOTE: push 4 registers (16B, 8-byte aligned) not 3 (12B) so SP stays
# AAPCS 8-byte aligned at every `bl` -- restores the exact alignment 0x4f510
# and 0x5a298 are normally called with. r3 is scratch (clobbered below for the
# flag loads; not an argument to 0x4f510, which takes r0-r2), pushed only to
# realign; its saved value is irrelevant.
VOLCAVE_ASM = """
push {r3,r4,r5,lr}
mov r4,r1
movw r5,#0x598
movt r5,#0x2000
ldrb r3,[r5]
cbz r3, dostep
ldr r3,[r5,#0x30]
cbnz r3, skipstep
dostep:
bl #0x4f510
skipstep:
movw r5,#0xd79c
movt r5,#0x0004
adds r0,r5,r4
subs r0,r0,#2
movs r1,#1
bl #0x5a298
adds r0,r5,#2
movs r1,#1
bl #0x5a298
pop {r3,r4,r5,pc}
"""
REPTBL = bytes.fromhex("010200")        # VolInc / VolDec / release
REPTBL_ADDR = VOLCAVE_ADDR + 52         # must equal the movw #0xd79c literal above
assert REPTBL_ADDR == 0x4d79c, hex(REPTBL_ADDR)
VOLCAVE_NEW  = None                     # filled by keystone in main()

# ---------------- REDIR (0x806 handler -> bring-up thunk) -------------------
REDIR_ADDR = 0x4f974
REDIR_OLD  = bytes.fromhex("00f026fa")   # bl 0x4fdc4
REDIR_NEW  = bytes.fromhex("fdf7d2fe")   # bl 0x4d71c

# ---------------- bring-up thunk (win6, 40B, no literal) --------------------
CAVEBU_ADDR = 0x4d71c
CAVEBU_OLD  = bytes.fromhex(
    "2de9fc5f0746e7a10cf016f9002878d0e7a138460cf010f9"
    "4ff00709002871d0e6a138460cf008f9")
CAVEBU_ASM = """
push {r4,lr}
movs r0,#0
movs r1,#7
movs r2,#0xa
bl #0x453fc
movs r4,#0x64
loop:
bl #0x4f4d2
cmp r0,#2
bge done
movw r0,#0x2710
bl #0x5b4d8
subs r4,r4,#1
bne loop
done:
bl #0x4fdc4
pop {r4,pc}
"""
CAVEBU_NEW = bytes.fromhex(
    "10b5002007210a22f7f76afe642401f0d2fe022805da42f210700df0cffe641ef5d102f041fb10bd")
assert len(CAVEBU_NEW) == len(CAVEBU_OLD) == 40, (len(CAVEBU_NEW), len(CAVEBU_OLD))

# ---------------- win7: EP0-ISR SET_ADDRESS apply fix (kept verbatim) -------
FADDRFIX_ADDR = 0x528ee
FADDRFIX_OLD  = bytes.fromhex("d4f80401")   # ldr.w r0,[r4,#0x104]
FADDRFIX_NEW  = bytes.fromhex("faf729ff")   # bl 0x4d744

FADDRCAVE_ADDR = 0x4d744
FADDRCAVE_OLD  = bytes.fromhex("6ff02f0b00286ad0e6a138460cf000f900287dd0e7a13846")
FADDRCAVE_ASM = """
movw r5, #0x3240
movt r5, #0x2000
ldrb r1, [r5]
cbz  r1, skip
str  r1, [r4]
movs r3, #0
strb r3, [r5]
skip:
ldr.w r0, [r4, #0x104]
bx lr
"""
FADDRCAVE_NEW = bytes.fromhex("43f24025c2f20005297811b1216000232b70d4f804017047")
assert len(FADDRCAVE_NEW) == len(FADDRCAVE_OLD) == 24, (len(FADDRCAVE_NEW), len(FADDRCAVE_OLD))

# ---------------- win8: EP0-ISR SETUPEND -> IDLE fix (kept verbatim) --------
SEHOOK_ADDR = 0x52912
SEHOOK_OLD  = bytes.fromhex("8021c4f80411")   # movs r1,#0x80 ; str.w r1,[r4,#0x104]
SECAVE_ADDR = 0x4d75c
SEHOOK_NEW  = None   # filled by keystone in main()
SECAVE_OLD  = bytes.fromhex("0cf0faf8dff8a0830d250a26")   # 12B dead-parser body
SECAVE_ASM  = """
movs r1, #0x80
str.w r1, [r4, #0x104]
strb r3, [r6]
b.w #0x52918
"""
SECAVE_NEW  = None   # filled by keystone in main()
assert len(SECAVE_OLD) == 12

EDITS = None  # built in main()

INNER_CRC_LEN_OFF = 0x1e39c
INNER_CRC_OFF     = 0x1e3a0

MPS_STOCK = [
    ("DMPS0 (device desc bMaxPacketSize0)", 0x5dab3, bytes.fromhex("40")),
    ("EP0HW (FUN_0005a418 movs r1,#0x40)",  0x5a440, bytes.fromhex("4021")),
    ("EP0SW (FUN_0005a7e0 movs r0,#0x40)",  0x5a7f4, bytes.fromhex("4020")),
]

CAVEBU_LO, CAVEBU_HI   = CAVEBU_ADDR, CAVEBU_ADDR + len(CAVEBU_NEW)      # [0x4d71c,0x4d744)
FCAVE_LO,  FCAVE_HI    = FADDRCAVE_ADDR, FADDRCAVE_ADDR + len(FADDRCAVE_NEW)  # [0x4d744,0x4d75c)
SCAVE_LO,  SCAVE_HI    = SECAVE_ADDR, SECAVE_ADDR + len(SECAVE_OLD)      # [0x4d75c,0x4d768)
VCAVE_LO,  VCAVE_HI    = VOLCAVE_ADDR, VOLCAVE_ADDR + len(VOLCAVE_OLD)   # [0x4d768,0x4d79f)


def assemble(asm, addr, want=None):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code, _ = ks.asm(asm, addr)
    code = bytes(code)
    if want is not None:
        assert code == want, (code.hex(), want.hex())
    return code


def apply(buf, name, addr, old, new):
    off = addr - BASE
    assert len(old) == len(new), (name, len(old), len(new))
    cur = bytes(buf[off:off + len(old)])
    if cur != old:
        raise SystemExit(f"{name} @{addr:#x}: expected {old.hex()} found {cur.hex()}")
    buf[off:off + len(new)] = new


def branch_ptr_scan(img, lo, hi):
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    entry, interior, ptr = [], [], []
    for off in range(0, len(img) - 1, 2):
        for ins in md.disasm(bytes(img[off:off + 4]), BASE + off):
            if ins.mnemonic.startswith("b") and ins.op_str.startswith("#"):
                try:
                    t = int(ins.op_str.lstrip("#"), 0)
                except ValueError:
                    break
                if t == lo:
                    entry.append(ins.address)
                elif lo < t < hi:
                    interior.append((ins.address, ins.mnemonic, t))
            break
    for off in range(0, len(img) - 3):
        w = struct.unpack_from("<I", img, off)[0]
        if lo <= w < hi:
            ptr.append((BASE + off, w))
    return entry, interior, ptr


def dump(md, label, data, addr, length):
    print(f"\n{label} @{addr:#x}:")
    for ins in md.disasm(bytes(data[addr - BASE: addr - BASE + length]), addr):
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")


def main():
    global SEHOOK_NEW, SECAVE_NEW, RHOOK_NEW, VOLCAVE_NEW, EDITS
    # keystone cross-check of the hand-encoded thunks/caves/trampolines
    assemble(CAVEBU_ASM, CAVEBU_ADDR, CAVEBU_NEW)
    assemble(FADDRCAVE_ASM, FADDRCAVE_ADDR, FADDRCAVE_NEW)
    assemble(f"bl #{FADDRCAVE_ADDR:#x}", FADDRFIX_ADDR, FADDRFIX_NEW)
    assemble("adds r3,#0x31", EDIT4_ADDR, EDIT4_NEW)
    assemble("adds r1,#0x34", EDIT8_ADDR, EDIT8_NEW)

    bw = assemble(f"b.w #{SECAVE_ADDR:#x}", SEHOOK_ADDR)
    assert len(bw) == 4, bw.hex()
    SEHOOK_NEW = bw + bytes.fromhex("00bf")           # b.w 0x4d75c ; nop
    assert len(SEHOOK_NEW) == len(SEHOOK_OLD) == 6
    SECAVE_NEW = assemble(SECAVE_ASM, SECAVE_ADDR)
    assert len(SECAVE_NEW) == len(SECAVE_OLD) == 12, (len(SECAVE_NEW),)

    # NEW B: VOLCAVE (gated HID-send cave) + its RHOOK trampoline
    code = assemble(VOLCAVE_ASM, VOLCAVE_ADDR)
    assert len(code) == 52, len(code)            # reptbl must land at 0x4d79c
    VOLCAVE_NEW = code + REPTBL
    assert len(VOLCAVE_NEW) == len(VOLCAVE_OLD) == 55, (len(VOLCAVE_NEW),)
    RHOOK_NEW = assemble(f"bl #{VOLCAVE_ADDR:#x}", RHOOK_ADDR)
    assert len(RHOOK_NEW) == len(RHOOK_OLD) == 4

    print("keystone cross-check OK: CAVEBU(40), FADDRCAVE(24), FADDRFIX, EDIT4, "
          "EDIT8(adds r1,#0x34), SEHOOK(b.w+nop), SECAVE(12), VOLCAVE(55), RHOOK bl")
    print(f"  RHOOK_NEW   = {RHOOK_NEW.hex()}  (bl 0x4d768)")
    print(f"  VOLCAVE_NEW = {VOLCAVE_NEW.hex()}")

    EDITS = [
        ("HOOK",      HOOK_ADDR,      HOOK_OLD,      HOOK_NEW),
        ("CAVE0",     CAVE0_ADDR,     CAVE0_OLD,     CAVE0_NEW),
        ("EDIT1",     EDIT1_ADDR,     EDIT1_OLD,     EDIT1_NEW),
        ("EDIT4",     EDIT4_ADDR,     EDIT4_OLD,     EDIT4_NEW),
        ("EDIT8",     EDIT8_ADDR,     EDIT8_OLD,     EDIT8_NEW),
        ("BCDDEV",    BCDDEV_ADDR,    BCDDEV_OLD,    BCDDEV_NEW),
        ("DESC",      DESC_ADDR,      DESC_OLD,      DESC_NEW),
        ("DTOT",      DTOT_ADDR,      DTOT_OLD,      DTOT_NEW),
        ("DNIF",      DNIF_ADDR,      DNIF_OLD,      DNIF_NEW),
        ("RPTR",      RPTR_ADDR,      RPTR_OLD,      RPTR_NEW),
        ("RGET",      RGET_ADDR,      RGET_OLD,      RGET_NEW),
        ("FUCTL",     FUCTL_ADDR,     FUCTL_OLD,     FUCTL_NEW),     # NEW A
        ("RHOOK",     RHOOK_ADDR,     RHOOK_OLD,     RHOOK_NEW),     # repointed
        ("VOLCAVE",   VOLCAVE_ADDR,   VOLCAVE_OLD,   VOLCAVE_NEW),   # NEW B
        ("REDIR",     REDIR_ADDR,     REDIR_OLD,     REDIR_NEW),
        ("CAVEBU",    CAVEBU_ADDR,    CAVEBU_OLD,    CAVEBU_NEW),
        ("FADDRFIX",  FADDRFIX_ADDR,  FADDRFIX_OLD,  FADDRFIX_NEW),
        ("FADDRCAVE", FADDRCAVE_ADDR, FADDRCAVE_OLD, FADDRCAVE_NEW),
        ("SEHOOK",    SEHOOK_ADDR,    SEHOOK_OLD,    SEHOOK_NEW),
        ("SECAVE",    SECAVE_ADDR,    SECAVE_OLD,    SECAVE_NEW),
    ]

    stock = STAGE0.read_bytes()
    for nm, ad, want in MPS_STOCK:
        got = stock[ad - BASE: ad - BASE + len(want)]
        assert got == want, (nm, got.hex(), want.hex())
    print("MPS stock check (pre-edit): device desc=0x40, EP0 config movs #0x40: OK")

    # win8's old CAVE1 slot must be left untouched (stock 0xFF)
    assert stock[0x5e3d8 - BASE:0x5e3d8 - BASE + 35] == b"\xff" * 35
    print("win8 CAVE1 slot @0x5e3d8 is stock 0xFF (left untouched; HID cave relocated)")

    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)

    # cave-safety proof on the STOCK image for ALL FOUR AT-parser caves
    for nm, lo, hi, want_stock in (("CAVEBU", CAVEBU_LO, CAVEBU_HI, [0x44076]),
                                   ("FADDRCAVE", FCAVE_LO, FCAVE_HI, []),
                                   ("SECAVE", SCAVE_LO, SCAVE_HI, []),
                                   ("VOLCAVE", VCAVE_LO, VCAVE_HI, [])):
        e, i, p = branch_ptr_scan(bytearray(stock), lo, hi)
        print(f"{nm} scan [0x{lo:x},0x{hi:x}) stock: entry={[hex(a) for a in e]} "
              f"interior={len(i)} ptr={len(p)}")
        assert e == want_stock and not i and not p, (nm, e, i, p)

    img = bytearray(stock)
    for name, addr, old, new in EDITS:
        apply(img, name, addr, old, new)

    for nm, ad, want in MPS_STOCK:
        got = bytes(img[ad - BASE: ad - BASE + len(want)])
        assert got == want, (nm, got.hex(), want.hex())

    # cave scans on FINAL image: FADDRCAVE/SECAVE/VOLCAVE each exactly one hook entry
    for nm, lo, hi, entry in (("FADDRCAVE", FCAVE_LO, FCAVE_HI, FADDRFIX_ADDR),
                              ("SECAVE", SCAVE_LO, SCAVE_HI, SEHOOK_ADDR),
                              ("VOLCAVE", VCAVE_LO, VCAVE_HI, RHOOK_ADDR)):
        e, i, p = branch_ptr_scan(img, lo, hi)
        print(f"{nm} scan final: entry={[hex(a) for a in e]} interior={len(i)} ptr={len(p)}")
        assert e == [entry] and not i and not p, (nm, e, i, p)

    code_len, old_crc = struct.unpack_from("<II", img, INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c, hex(code_len)
    assert (CAVE0_ADDR - BASE) >= code_len, "tail cave CAVE0 outside inner CRC"
    for nm, ad, ln in (("CAVEBU", CAVEBU_ADDR, len(CAVEBU_NEW)),
                       ("REDIR", REDIR_ADDR, 4),
                       ("FADDRFIX", FADDRFIX_ADDR, 4),
                       ("FADDRCAVE", FADDRCAVE_ADDR, len(FADDRCAVE_NEW)),
                       ("SEHOOK", SEHOOK_ADDR, len(SEHOOK_NEW)),
                       ("SECAVE", SECAVE_ADDR, len(SECAVE_NEW)),
                       ("VOLCAVE", VOLCAVE_ADDR, len(VOLCAVE_NEW)),
                       ("RHOOK", RHOOK_ADDR, 4),
                       ("FUCTL", FUCTL_ADDR, 3),
                       ("EDIT4", EDIT4_ADDR, 2),
                       ("EDIT8", EDIT8_ADDR, 2)):
        assert (ad - BASE) < code_len and (ad + ln - BASE) <= code_len, f"{nm} must be inside inner CRC"
    new_crc = go4_crc32(img[:code_len])
    struct.pack_into("<I", img, INNER_CRC_OFF, new_crc)
    print(f"\ninner metadata CRC {old_crc:#010x} -> {new_crc:#010x} (go4crc over [0x40000:0x5e39c))")

    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT / "stage0_patched.bin"
    part.write_bytes(img)
    assert len(img) == STAGE0.stat().st_size

    container = OUT / "Go4_ota_all0640_hid_winvol.bin"
    repack_fw.repack(CONTAINER, 1, part, container)
    print(f"repacked -> {container}")

    rex = OUT / "extract"
    extract(container, rex)                       # validates all 4 outer CRCs
    stock_rex = pathlib.Path(tempfile.mkdtemp()) / "stock"
    extract(CONTAINER, stock_rex)

    new_man = json.loads((rex / "manifest.json").read_text())
    (OUT / "stage0.bin").write_bytes((rex / f"{new_man['partitions'][0]['name']}.bin").read_bytes())

    expected = set()
    for name, addr, old, new in EDITS:
        for k in range(len(new)):
            if old[k] != new[k]:
                expected.add(addr - BASE + k)
    for k in range(4):
        expected.add(INNER_CRC_OFF + k)

    print("\npartition comparison (winvol vs stock):")
    for pp in new_man["partitions"]:
        nb = (rex / f"{pp['name']}.bin").read_bytes()
        sb = (stock_rex / f"{pp['name']}.bin").read_bytes()
        diff_off = {k for k, (a, b) in enumerate(zip(nb, sb)) if a != b}
        if pp["partition_id"] == 1:
            unexpected = diff_off - expected
            print(f"  {pp['name']} (id 1): {len(diff_off)} differ; expected {len(expected)}; "
                  f"unexpected {sorted(hex(x) for x in unexpected)}")
            assert not unexpected and diff_off == expected, \
                (sorted(map(hex, diff_off)), sorted(map(hex, expected)))
        else:
            same = hashlib.sha256(nb).hexdigest() == hashlib.sha256(sb).hexdigest()
            print(f"  {pp['name']} (id {pp['partition_id']}): {'IDENTICAL' if same else 'CHANGED!'}")
            assert same, pp["name"]

    data = (OUT / "stage0.bin").read_bytes()
    for name, addr, old, new in EDITS:
        assert data[addr - BASE: addr - BASE + len(new)] == new, name

    # ---- AFTER: disassembly of the key regions from the round-tripped image ----
    print("\n================ Vol+- router tail (0x4f8ca..0x4f8dc) AFTER ================")
    for ins in md.disasm(data[0x4f8ca - BASE:0x4f8dc - BASE], 0x4f8ca):
        note = "   <-- RHOOK: bl 0x4f510 -> bl VOLCAVE" if ins.address == RHOOK_ADDR else ""
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{note}")
    dump(md, "VOLCAVE (gated HID send: skip DSP step when USB up)", data, VOLCAVE_ADDR, 52)
    print(f"    reptbl @0x{REPTBL_ADDR:x} = {data[REPTBL_ADDR-BASE:REPTBL_ADDR-BASE+3].hex()} "
          f"(VolInc=01 VolDec=02 release=00)")
    print("    gate: cbz->0x4d77c / cbnz->0x4d780 land on instruction boundaries;"
          " bl targets 0x4f510, 0x5a298 are outside the cave")

    print("\n================ Feature Unit 2 (0x5daed) AFTER ================")
    fu = data[0x5daed - BASE:0x5daed - BASE + 10]
    print(f"    {fu.hex()}  (bLength=0x{fu[0]:02x} subtype=0x{fu[2]:02x} ID={fu[3]} "
          f"src={fu[4]} ctlsz={fu[5]} bmaControls={fu[6:9].hex()} iFeature={fu[9]})")
    assert fu[6:9] == b"\x00\x00\x00" and fu[0] == 0x0a

    print("\ncode edits (disassembly) from re-extracted stage0:")
    for name, addr, old, new in EDITS:
        if name in ("CAVE0", "DESC", "DTOT", "DNIF", "RPTR", "FUCTL", "CAVEBU",
                    "FADDRCAVE", "SECAVE", "VOLCAVE"):
            print(f"  {name} @{addr:#x}: {new.hex()}  (data/mixed or dumped above)")
            continue
        print(f"  {name} @{addr:#x}:")
        for ins in md.disasm(new, addr):
            print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    print("\nMPS is STOCK 64 (unchanged):")
    assert data[0x5dab3 - BASE] == 0x40
    assert data[0x5a440 - BASE:0x5a440 - BASE + 2] == bytes.fromhex("4021")
    assert data[0x5a7f4 - BASE:0x5a7f4 - BASE + 2] == bytes.fromhex("4020")
    print(f"  DMPS0 @0x5dab3: bMaxPacketSize0 = {data[0x5dab3 - BASE]:#04x}")

    # descriptor chain still terminates at the string table (len unchanged by FUCTL)
    pcur = 0x5daac - BASE
    while data[pcur] != 0:
        pcur += data[pcur]
    assert pcur == 0x5dbaf - BASE, hex(pcur + BASE)
    print(f"  descriptor bLength chain terminates correctly at {hex(pcur + BASE)}")

    vd3 = data[EDIT4_ADDR - BASE:EDIT4_ADDR - BASE + 2]
    vd4 = data[EDIT8_ADDR - BASE:EDIT8_ADDR - BASE + 2]
    print(f"\nversion EDIT4 @0x56616 = {vd3.hex()} (adds r3,#0x31, third group '5'); "
          f"EDIT8 @0x56622 = {vd4.hex()} (adds r1,#0x34, last digit '4')")
    print(f"  => reported version {REPORTED_VERSION}")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": REPORTED_VERSION, "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_hid_winvol.bin",
           "note": "LOCAL experimental build usb-parity-hid-winvol (win8 + host-owned "
                   "volume: UAC Feature-Unit bmaControls cleared so the host software-"
                   "scales, and the physical Vol+- buttons are HID-only when USB is up "
                   "so the internal DSP gain step + false-max beep are suppressed). "
                   "NOT an official Harman image."}
    (OUT / "Go4_ota_all0640_hid_winvol.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print(f"  stage0 diff: {len(expected)} bytes (0 unexpected)")
    print(f"  reported version: {REPORTED_VERSION}")


if __name__ == "__main__":
    main()
