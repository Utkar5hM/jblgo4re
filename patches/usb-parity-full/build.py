#!/usr/bin/env python3
"""Offline build of usb-parity-full (stage0 + main, STOCK base).

Combined candidate = usb-parity-hid-winvol (host-owned USB volume, stage0)
                   + usb-parity-mainfeat-v2 (Play/Pause HID + BT triple-press
                     BT<->USB route switch, stage0 F1 + main F2).

Everything is re-derived from STOCK (captures/firmware0640/{stage0_40000.bin,
main_00000.bin} + container Go4_ota_all0640.bin), asserting every original byte.
NEVER FLASHED by the assistant. Offline build + disassembly verification only.

=============================================================================
WHAT THE COMBINED IMAGE CONTAINS
=============================================================================
stage0 (from winvol = win8 base + winvol additions, re-derived from STOCK):
  win8 base: HOOK/CAVE0/EDIT1, HID descriptor block (DESC/DTOT/DNIF/RPTR/RGET),
             USB bring-up (REDIR/CAVEBU), SET_ADDRESS apply fix
             (FADDRFIX/FADDRCAVE), SETUPEND->IDLE fix (SEHOOK/SECAVE).
  winvol additions:
     FUCTL  @0x5daf3  01 02 02 -> 00 00 00   (clear UAC Feature-Unit controls;
                                               host software-scales volume)
     VOLCAVE @0x4d768 (55 B) + RHOOK @0x4f8d6 bl 0x4f510 -> bl 0x4d768
                      (Vol+- buttons: internal DSP gain step only when USB is
                       NOT the configured host; HID-only when USB is up)
     BCDDEV @0x5dab8  -> 0x0003
  Play/Pause (mainfeat-v2 F1, stage0):
     PLAYHOOK @0x4f84e bl 0x4fa90 -> bl PLAYCAVE
     PLAYCAVE @0x4d7a0 (88 B) bounded HID Play/Pause (usage 0x09cd) emitter

main (mainfeat-v2 F2):
     MAINHOOK @0x8ce2a bl 0x8c124 -> bl MAINCAVE
     MAINCAVE @0xd50e8 (114 B) BT triple-press -> post event 0x7c (BT->USB) /
              0x7d (USB->BT); SCRATCH state @0x2004ccc8 (above ZI top)

=============================================================================
COLLISION RESOLUTIONS (the reason this is a merge, not a concat)
=============================================================================
1. PLAYCAVE vs VOLCAVE both originally wanted 0x4d768.
   winvol's VOLCAVE occupies [0x4d768, 0x4d79f) (55 B). mainfeat-v2's PLAYCAVE
   (88 B) is RELOCATED to sit after VOLCAVE and PLAYHOOK is repointed to it.
   *** OFF-BY-ONE CORRECTION vs the task brief ***
   The brief said "relocate PLAYCAVE to 0x4d79f (immediately after VOLCAVE)".
   0x4d79f is ODD. A Thumb BL can only target a halfword (even) address: keystone
   silently encodes `bl #0x4d79f` as `bl #0x4d79e`, which lands INSIDE VOLCAVE's
   REPTBL data (0x4d79c..0x4d79f) -> misexecution / brick. So PLAYCAVE is placed
   at the next EVEN address 0x4d7a0, leaving the single dead-code byte @0x4d79f
   (stock 0xd0, inside the unreachable AT parser) untouched. The dead AT-parser
   region FUN_0004d71c [0x4d71c, 0x4dd7a) then holds, non-overlapping and in
   order:
       CAVEBU    [0x4d71c, 0x4d744)
       FADDRCAVE [0x4d744, 0x4d75c)
       SECAVE    [0x4d75c, 0x4d768)
       VOLCAVE   [0x4d768, 0x4d79f)
       (stock gap byte @0x4d79f, untouched)
       PLAYCAVE  [0x4d7a0, 0x4d7f8)
   all inside 0x4dd7a, all stock-dead. The branch/pointer cave scan proves each
   cave has exactly ONE inbound entry (its hook) and zero interior/pointer refs
   on both stock and final.

2. Vol+- path source of truth = winvol, NOT win8/mainfeat-v2.
   winvol REPLACED win8's CAVE1 HID-send path: RHOOK -> VOLCAVE @0x4d768, and
   win8's old CAVE1 slot @0x5e3d8 is left byte-identical to STOCK (0xFF). This
   build uses winvol's version (VOLCAVE + RHOOK->0x4d768) and does NOT apply
   win8/mainfeat-v2's CAVE1 edit. 0x5e3d8 stays stock 0xFF (asserted).

3. Version byte conflict (winvol wrote '4', mainfeat-v2 wrote '3'). Use ONE new
   distinct value: 3rd group '5' kept @0x56616 (3033->3133), last digit '6'
   @0x56622 (3031->3631, adds r1,#0x36) => reports 0.6.5.6.

4. bcdDevice: keep winvol's 0x0003 (the config descriptor set is byte-identical
   to winvol's, so no further bump is needed).

=============================================================================
CRCs
=============================================================================
stage0 inner metadata go4 CRC (len @0x1e39c == 0x1e39c) recomputed over
[0x40000:0x5e39c); main inner metadata go4 CRC (len @0xd50cc == 0xd50cc)
recomputed over [0x0:0xd50cc); main 20-byte trailer @0xd50d4 (0x5f110008) and
tail word @0xdcffc (0x3200054b) asserted stock; all 4 outer per-partition go4
CRCs recomputed by repack_fw. part2 / part3 byte-identical to stock.
"""
import struct, sys, pathlib, tempfile, hashlib, json
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from extract_fw import go4_crc32, extract
import repack_fw

STAGE0_BASE = 0x40000
MAIN_BASE = 0x0
STAGE0 = ROOT / "captures/firmware0640/stage0_40000.bin"
MAIN = ROOT / "captures/firmware0640/main_00000.bin"
CONTAINER = ROOT / "captures/Go4_ota_all0640.bin"
OUT = ROOT / "captures/patch-candidates/usb-parity-full"

REPORTED_VERSION = "0.6.5.6"


def assemble(asm, addr, want=None):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code, _ = ks.asm(asm, addr)
    code = bytes(code)
    if want is not None:
        assert code == want, (code.hex(), want.hex())
    return code


# ===========================================================================
# STAGE0 -- win8 base (verbatim from STOCK)
# ===========================================================================
HOOK_ADDR = 0x59428
HOOK_OLD  = bytes.fromhex("4ff44060")   # mov.w r0,#0xc00
HOOK_NEW  = bytes.fromhex("04f0c6ff")   # bl 0x5e3b8

CAVE0_ADDR = 0x5e3b8
CAVE0_OLD  = b"\xff" * 32
CAVE0_NEW  = bytes.fromhex("00b5fbf72bfb022805d00021002240f60600f3f715fe0021002240f6004000bd")

EDIT1_ADDR = 0x4f278
EDIT1_OLD  = bytes.fromhex("10b5" "0124" "2022" "2146" "0020" "00f045f9" "2046" "10bd" "0000")
EDIT1_NEW  = bytes.fromhex("10b5" "2022" "0121" "0020" "00f046f9" "f3f77eff" "0120" "10bd")

# version: 3rd group '5' kept (3033->3133); last digit '6' (3031->3631)  => 0.6.5.6
EDIT4_ADDR = 0x56616
EDIT4_OLD  = bytes.fromhex("3033")   # adds r3,#0x30  -> stock '4'
EDIT4_NEW  = bytes.fromhex("3133")   # adds r3,#0x31  -> '5'
EDIT8_ADDR = 0x56622
EDIT8_OLD  = bytes.fromhex("3031")   # adds r1,#0x30  -> stock '0'
EDIT8_NEW  = bytes.fromhex("3631")   # adds r1,#0x36  -> '6'

# winvol bcdDevice 0x0003
BCDDEV_ADDR = 0x5dab8
BCDDEV_OLD  = bytes.fromhex("0100")
BCDDEV_NEW  = bytes.fromhex("0300")

# HID descriptor block (verbatim from win8/winvol)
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

# winvol EDIT A: Feature Unit bmaControls -> 0
FUCTL_ADDR = 0x5daf3
FUCTL_OLD  = bytes.fromhex("010202")   # MUTE | VOLUME | VOLUME
FUCTL_NEW  = bytes.fromhex("000000")

# winvol EDIT B: Vol+- router hook -> VOLCAVE @0x4d768
RHOOK_ADDR = 0x4f8d6
RHOOK_OLD  = bytes.fromhex("fff71bfe")   # bl 0x4f510
RHOOK_NEW  = None                        # bl 0x4d768, keystone-filled

VOLCAVE_ADDR = 0x4d768
VOLCAVE_OLD  = bytes.fromhex(
    "08f13c04002872d0e5a138460cf0eef800286dd0e5a138460cf0e8f8002868d0"
    "e6a138460cf0e2f800287dd0e7a138460cf0dcf8002878")
assert len(VOLCAVE_OLD) == 55, len(VOLCAVE_OLD)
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
REPTBL_ADDR = VOLCAVE_ADDR + 52
assert REPTBL_ADDR == 0x4d79c, hex(REPTBL_ADDR)
VOLCAVE_NEW  = None                     # keystone-filled

# win8 USB bring-up redirect + thunk
REDIR_ADDR = 0x4f974
REDIR_OLD  = bytes.fromhex("00f026fa")   # bl 0x4fdc4
REDIR_NEW  = bytes.fromhex("fdf7d2fe")   # bl 0x4d71c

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
assert len(CAVEBU_NEW) == len(CAVEBU_OLD) == 40

# win7 SET_ADDRESS apply fix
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
assert len(FADDRCAVE_NEW) == len(FADDRCAVE_OLD) == 24

# win8 SETUPEND -> IDLE fix
SEHOOK_ADDR = 0x52912
SEHOOK_OLD  = bytes.fromhex("8021c4f80411")   # movs r1,#0x80 ; str.w r1,[r4,#0x104]
SECAVE_ADDR = 0x4d75c
SEHOOK_NEW  = None   # keystone-filled
SECAVE_OLD  = bytes.fromhex("0cf0faf8dff8a0830d250a26")   # 12B dead-parser body
SECAVE_ASM  = """
movs r1, #0x80
str.w r1, [r4, #0x104]
strb r3, [r6]
b.w #0x52918
"""
SECAVE_NEW  = None   # keystone-filled
assert len(SECAVE_OLD) == 12

# ---- Feature 1 (mainfeat-v2 F1, stage0): bounded Play/Pause HID emitter ----
PLAYHOOK_ADDR = 0x4f84e
PLAYHOOK_OLD  = bytes.fromhex("00f01ff9")      # bl 0x4fa90 (0xe00 body logic)
PLAYHOOK_NEW  = None                           # keystone-filled
# RELOCATED to 0x4d7a0 (even), one byte past VOLCAVE's end (0x4d79f, odd).
PLAYCAVE_ADDR = 0x4d7a0
# stock bytes of the dead AT parser at the relocated slot (never executed)
PLAYCAVE_OLD  = bytes.fromhex(
    "e7a138460cf0d6f8002873d0e7a138460cf0d0f800286ed0e7a138460cf0caf8"
    "002869d0e7a138460cf0c4f800287dd0e8a138460cf0bef8002878d0e9a13846"
    "0cf0b8f8002873d0eba138460cf0b2f8dff8b0a300286cd0")
assert len(PLAYCAVE_OLD) == 88, len(PLAYCAVE_OLD)
PLAYSTATE = 0x20000598                         # HID iface state (DAT_0005a2d4)
PLAY_WAIT_MS = 100                             # bounded completion wait
PLAYCAVE_NEW = None                            # built in main()
PLAY_REPORT_ADDR = None


def playcave_bytes():
    def build(report_addr):
        s = f"""
        push {{r6,lr}}
        movw r6,#{report_addr & 0xffff}
        movt r6,#{report_addr >> 16}
        mov r0,r6
        bl send
        adds r0,r6,#1
        bl send
        bl #0x4fa90
        pop {{r6,pc}}
        send:
        push {{r4,r5,lr}}
        mov r5,r0
        movw r4,#{PLAYSTATE & 0xffff}
        movt r4,#{PLAYSTATE >> 16}
        ldrb r0,[r4,#0]
        cbz r0,sret
        ldr r0,[r4,#0x30]
        cbz r0,sret
        ldrb r0,[r4,#2]
        cbnz r0,sret
        movs r0,#1
        strb r0,[r4,#2]
        movs r2,#1
        mov r1,r5
        movs r0,#0x83
        bl #0x5a5a4
        cbnz r0,sfail
        ldr r0,[r4,#0x30]
        movs r1,#{PLAY_WAIT_MS}
        bl #0x59db8
        cmp r0,#0
        beq sret
        sfail:
        movs r0,#0
        strb r0,[r4,#2]
        sret:
        pop {{r4,r5,pc}}
        """
        return assemble(s, PLAYCAVE_ADDR)
    b1 = build(PLAYCAVE_ADDR)
    report_addr = PLAYCAVE_ADDR + len(b1)
    code = build(report_addr)
    assert len(code) == len(b1)
    return code + bytes([0x04, 0x00]), report_addr


# ===========================================================================
# MAIN -- Feature 2 (mainfeat-v2 F2): BT triple-press route toggle
# ===========================================================================
MAINHOOK_ADDR = 0x8ce2a
MAINHOOK_OLD  = bytes.fromhex("fff77bf9")      # bl 0x8c124 (first gate of 0x1c case)
MAINHOOK_NEW  = None                           # keystone-filled
MAINCAVE_ADDR = 0xd50e8
SCRATCH = 0x2004ccc8      # first word above main ZI top; unreferenced
WINDOW_MS = 700           # triple-press window
MAGIC = 0x3b7e1c4d        # one-time-init cookie
MAINCAVE_ASM = f"""
push {{r4,r5,lr}}
bl #0x7f238
mov r4,r0
movw r5,#{SCRATCH & 0xffff}
movt r5,#{SCRATCH >> 16}
ldr r0,[r5,#0]
movw r1,#{MAGIC & 0xffff}
movt r1,#{MAGIC >> 16}
cmp r0,r1
beq have_magic
str r1,[r5,#0]
str r4,[r5,#4]
movs r0,#1
str r0,[r5,#8]
movs r0,#0
str r0,[r5,#0xc]
b presses12
have_magic:
ldr r2,[r5,#4]
subs r2,r4,r2
str r4,[r5,#4]
cmp r2,#{WINDOW_MS}
bhi reset_count
ldr r3,[r5,#8]
adds r3,r3,#1
b have_count
reset_count:
movs r3,#1
have_count:
str r3,[r5,#8]
cmp r3,#3
blt presses12
movs r3,#0
str r3,[r5,#8]
ldr r0,[r5,#0xc]
eor r0,r0,#1
str r0,[r5,#0xc]
cbz r0,to_bt
movs r0,#0x7c
movs r1,#0
bl #0x2c068
b handled
to_bt:
movs r0,#0x7d
movs r1,#0
bl #0x2c068
handled:
movs r0,#0
pop {{r4,r5,pc}}
presses12:
movs r0,#1
bl #0x8c124
pop {{r4,r5,pc}}
"""
MAINCAVE_NEW = None   # built in main()

S_INNER_CRC_LEN_OFF = 0x1e39c
S_INNER_CRC_OFF     = 0x1e3a0
M_INNER_CRC_LEN_OFF = 0xd50cc
M_INNER_CRC_OFF     = 0xd50d0

MPS_STOCK = [
    ("DMPS0 (device desc bMaxPacketSize0)", 0x5dab3, bytes.fromhex("40")),
    ("EP0HW (FUN_0005a418 movs r1,#0x40)",  0x5a440, bytes.fromhex("4021")),
    ("EP0SW (FUN_0005a7e0 movs r0,#0x40)",  0x5a7f4, bytes.fromhex("4020")),
]


def apply(buf, base, name, addr, old, new):
    off = addr - base
    assert len(old) == len(new), (name, len(old), len(new))
    cur = bytes(buf[off:off + len(old)])
    if cur != old:
        raise SystemExit(f"{name} @{addr:#x}: expected {old.hex()} found {cur.hex()}")
    buf[off:off + len(new)] = new


def scan(img, base, lo, hi):
    """Return (entry, interior, ptr): #-form branch targets ==lo; branch targets
    strictly in (lo,hi); and 32-bit words (BYTE-granular, strictest) whose value
    lands in [lo,hi). cbz/cbnz are not counted (mnemonic starts 'c')."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    entry, interior, ptr = [], [], []
    for off in range(0, len(img) - 1, 2):
        for ins in md.disasm(bytes(img[off:off + 4]), base + off):
            if ins.mnemonic.startswith("b") and ins.op_str.startswith("#"):
                try:
                    t = int(ins.op_str.lstrip("#"), 0)
                except ValueError:
                    break
                if t == lo:
                    entry.append(base + off)
                elif lo < t < hi:
                    interior.append((base + off, ins.mnemonic, t))
            break
    for off in range(0, len(img) - 3):
        w = struct.unpack_from("<I", img, off)[0]
        if lo <= w < hi:
            ptr.append((base + off, w))
    return entry, interior, ptr


# The whole contiguous dead AT-parser cave band (CAVEBU..PLAYCAVE). FUN_0004d71c
# [0x4d71c,0x4dd7a) has ZERO callers; every byte in this band is reached ONLY via
# a cave's own hook, so any branch *decoded* with a source inside it is not real
# control flow (it is either a cave's own intra-cave branch or a spurious decode
# straddling a code/data boundary, e.g. VOLCAVE's REPTBL tail + gap byte @0x4d79e).
DEAD_LO = 0x4d71c
DEAD_HI = 0x4d7f8


def cave_scan_report(img, base, name, lo, hi, want_entry, dead_band=None):
    """entry/interior refs whose SOURCE lies in the dead cave band are spurious
    (unreachable region). Real inbound refs come from live code OUTSIDE it.
    A real inbound entry == want_entry; nothing else may land in [lo,hi)."""
    e, i, p = scan(img, base, lo, hi)
    if dead_band is None:
        live_entry = e
        ext = [x for x in i if not (lo <= x[0] < hi)]
    else:
        dlo, dhi = dead_band
        live_entry = [a for a in e if not (dlo <= a < dhi)]
        spurious_e = [a for a in e if dlo <= a < dhi]
        ext = [x for x in i if not (dlo <= x[0] < dhi)]
        spurious_i = [x for x in i if dlo <= x[0] < dhi]
        extra = ""
        if spurious_e or spurious_i:
            extra = (f" [in-band spurious: entries={[hex(a) for a in spurious_e]} "
                     f"interior-src={[hex(x[0]) for x in spurious_i]} -> not real, dead region]")
        print(f"  {name:10s} [{lo:#x},{hi:#x}): live-entry={[hex(a) for a in live_entry]} "
              f"interior={len(i)} (external-in={len(ext)}) ptr={len(p)}{extra}")
        assert live_entry == want_entry and not ext and not p, (name, live_entry, ext, p)
        return
    print(f"  {name:10s} [{lo:#x},{hi:#x}): entry={[hex(a) for a in e]} "
          f"interior={len(i)} (external-in={len(ext)}) ptr={len(p)}")
    assert live_entry == want_entry and not ext and not p, (name, live_entry, ext, p)


def dis(md, label, data, base, addr, length, notes=None):
    notes = notes or {}
    print(f"\n{label} @{addr:#x}:")
    for ins in md.disasm(bytes(data[addr - base:addr - base + length]), addr):
        n = notes.get(ins.address, "")
        print(f"    {ins.address:#08x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}  {n}")


def main():
    global SEHOOK_NEW, SECAVE_NEW, RHOOK_NEW, VOLCAVE_NEW
    global PLAYCAVE_NEW, PLAY_REPORT_ADDR, PLAYHOOK_NEW, MAINCAVE_NEW, MAINHOOK_NEW
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)

    # ---------- assemble / keystone cross-check ----------
    assemble(CAVEBU_ASM, CAVEBU_ADDR, CAVEBU_NEW)
    assemble(FADDRCAVE_ASM, FADDRCAVE_ADDR, FADDRCAVE_NEW)
    assemble(f"bl #{FADDRCAVE_ADDR:#x}", FADDRFIX_ADDR, FADDRFIX_NEW)
    assemble("adds r3,#0x31", EDIT4_ADDR, EDIT4_NEW)
    assemble("adds r1,#0x36", EDIT8_ADDR, EDIT8_NEW)

    bw = assemble(f"b.w #{SECAVE_ADDR:#x}", SEHOOK_ADDR)
    assert len(bw) == 4, bw.hex()
    SEHOOK_NEW = bw + bytes.fromhex("00bf")                     # b.w 0x4d75c ; nop
    assert len(SEHOOK_NEW) == len(SEHOOK_OLD) == 6
    SECAVE_NEW = assemble(SECAVE_ASM, SECAVE_ADDR)
    assert len(SECAVE_NEW) == len(SECAVE_OLD) == 12

    # VOLCAVE (winvol) + RHOOK
    vcode = assemble(VOLCAVE_ASM, VOLCAVE_ADDR)
    assert len(vcode) == 52, len(vcode)
    VOLCAVE_NEW = vcode + REPTBL
    assert len(VOLCAVE_NEW) == len(VOLCAVE_OLD) == 55
    RHOOK_NEW = assemble(f"bl #{VOLCAVE_ADDR:#x}", RHOOK_ADDR)
    assert len(RHOOK_NEW) == len(RHOOK_OLD) == 4

    # PLAYCAVE (relocated, even address) + PLAYHOOK
    PLAYCAVE_NEW, PLAY_REPORT_ADDR = playcave_bytes()
    assert len(PLAYCAVE_NEW) == len(PLAYCAVE_OLD) == 88
    assert PLAYCAVE_ADDR % 2 == 0, "PLAYCAVE must be halfword aligned for BL"
    assert PLAYCAVE_ADDR == VOLCAVE_ADDR + 56, "one stock pad byte @0x4d79f between VOLCAVE and PLAYCAVE"
    PLAYHOOK_NEW = assemble(f"bl #{PLAYCAVE_ADDR:#x}", PLAYHOOK_ADDR)
    assert len(PLAYHOOK_NEW) == len(PLAYHOOK_OLD) == 4

    # MAINCAVE + MAINHOOK
    MAINCAVE_NEW = assemble(MAINCAVE_ASM, MAINCAVE_ADDR)
    assert len(MAINCAVE_NEW) == 114, len(MAINCAVE_NEW)
    MAINHOOK_NEW = assemble(f"bl #{MAINCAVE_ADDR:#x}", MAINHOOK_ADDR)
    assert len(MAINHOOK_NEW) == len(MAINHOOK_OLD) == 4

    print("keystone cross-check OK:")
    print(f"  RHOOK   = {RHOOK_NEW.hex()}  (bl 0x4d768)")
    print(f"  VOLCAVE = {VOLCAVE_NEW.hex()}  (55B)")
    print(f"  PLAYHOOK= {PLAYHOOK_NEW.hex()}  (bl 0x4d7a0)")
    print(f"  PLAYCAVE= {PLAYCAVE_NEW.hex()}  (88B, report@{PLAY_REPORT_ADDR:#x})")
    print(f"  MAINHOOK= {MAINHOOK_NEW.hex()}  (bl 0xd50e8)")
    print(f"  SEHOOK  = {SEHOOK_NEW.hex()}  SECAVE={SECAVE_NEW.hex()}")

    S_EDITS = [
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
        ("FUCTL",     FUCTL_ADDR,     FUCTL_OLD,     FUCTL_NEW),     # winvol A
        ("RHOOK",     RHOOK_ADDR,     RHOOK_OLD,     RHOOK_NEW),     # winvol B
        ("VOLCAVE",   VOLCAVE_ADDR,   VOLCAVE_OLD,   VOLCAVE_NEW),   # winvol B
        ("REDIR",     REDIR_ADDR,     REDIR_OLD,     REDIR_NEW),
        ("CAVEBU",    CAVEBU_ADDR,    CAVEBU_OLD,    CAVEBU_NEW),
        ("FADDRFIX",  FADDRFIX_ADDR,  FADDRFIX_OLD,  FADDRFIX_NEW),
        ("FADDRCAVE", FADDRCAVE_ADDR, FADDRCAVE_OLD, FADDRCAVE_NEW),
        ("SEHOOK",    SEHOOK_ADDR,    SEHOOK_OLD,    SEHOOK_NEW),
        ("SECAVE",    SECAVE_ADDR,    SECAVE_OLD,    SECAVE_NEW),
        ("PLAYHOOK",  PLAYHOOK_ADDR,  PLAYHOOK_OLD,  PLAYHOOK_NEW), # mainfeat F1
        ("PLAYCAVE",  PLAYCAVE_ADDR,  PLAYCAVE_OLD,  PLAYCAVE_NEW), # mainfeat F1 (relocated)
    ]
    M_EDITS = [
        ("MAINHOOK", MAINHOOK_ADDR, MAINHOOK_OLD, MAINHOOK_NEW),
        ("MAINCAVE", MAINCAVE_ADDR, b"\xff" * len(MAINCAVE_NEW), MAINCAVE_NEW),
    ]

    stock_s = STAGE0.read_bytes()
    stock_m = MAIN.read_bytes()
    for nm, ad, want in MPS_STOCK:
        assert stock_s[ad - STAGE0_BASE:ad - STAGE0_BASE + len(want)] == want, nm
    print("MPS stock: EP0 bMaxPacketSize0 = 64 (unchanged)")

    # win8's CAVE1 slot must stay stock 0xFF (HID path relocated to VOLCAVE)
    assert stock_s[0x5e3d8 - STAGE0_BASE:0x5e3d8 - STAGE0_BASE + 35] == b"\xff" * 35
    print("win8 CAVE1 slot @0x5e3d8 is stock 0xFF (NOT applied; Vol+- = winvol VOLCAVE)")

    # ---------- cave-dead proofs on STOCK ----------
    DB = (DEAD_LO, DEAD_HI)
    print("\nstage0 cave scans (STOCK): each dead, no inbound refs")
    cave_scan_report(bytearray(stock_s), STAGE0_BASE, "CAVEBU",
                     CAVEBU_ADDR, CAVEBU_ADDR + 40, [0x44076], DB)
    cave_scan_report(bytearray(stock_s), STAGE0_BASE, "FADDRCAVE",
                     FADDRCAVE_ADDR, FADDRCAVE_ADDR + 24, [], DB)
    cave_scan_report(bytearray(stock_s), STAGE0_BASE, "SECAVE",
                     SECAVE_ADDR, SECAVE_ADDR + 12, [], DB)
    cave_scan_report(bytearray(stock_s), STAGE0_BASE, "VOLCAVE",
                     VOLCAVE_ADDR, VOLCAVE_ADDR + 55, [], DB)
    cave_scan_report(bytearray(stock_s), STAGE0_BASE, "PLAYCAVE",
                     PLAYCAVE_ADDR, PLAYCAVE_ADDR + 88, [], DB)
    print("main cave scan (STOCK):")
    cave_scan_report(bytearray(stock_m), MAIN_BASE, "MAINCAVE",
                     MAINCAVE_ADDR, MAINCAVE_ADDR + 114, [],
                     (MAINCAVE_ADDR, MAINCAVE_ADDR + 114))
    assert set(stock_m[MAINCAVE_ADDR:MAINCAVE_ADDR + 114]) == {0xff}, "main cave not all-FF"

    # SCRATCH band unreferenced in BOTH images (byte-granular aligned-word scan)
    for nm, img in (("stage0", stock_s), ("main", stock_m)):
        hits = [off for off in range(0, len(img) - 3, 4)
                if SCRATCH <= struct.unpack_from("<I", img, off)[0] < SCRATCH + 16]
        print(f"SCRATCH {SCRATCH:#x}..{SCRATCH + 16:#x} aligned-word refs in {nm}: {len(hits)}")
        assert not hits, (nm, hits)

    print("\n===== [main] 0x1c case BEFORE (stock) =====")
    for ins in md.disasm(stock_m[0x8ce28:0x8ce46], 0x8ce28):
        print(f"    {ins.address:#08x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    # ================= apply STAGE0 =================
    img_s = bytearray(stock_s)
    for nm, ad, old, new in S_EDITS:
        apply(img_s, STAGE0_BASE, nm, ad, old, new)
    for nm, ad, want in MPS_STOCK:
        assert bytes(img_s[ad - STAGE0_BASE:ad - STAGE0_BASE + len(want)]) == want, nm
    # win8 CAVE1 slot still stock after edits
    assert img_s[0x5e3d8 - STAGE0_BASE:0x5e3d8 - STAGE0_BASE + 35] == b"\xff" * 35
    # dead gap byte between VOLCAVE and PLAYCAVE untouched
    assert img_s[0x4d79f - STAGE0_BASE] == 0xd0, "gap byte @0x4d79f must stay stock"

    print("\nstage0 cave scans (FINAL): each exactly one hook entry")
    cave_scan_report(img_s, STAGE0_BASE, "FADDRCAVE",
                     FADDRCAVE_ADDR, FADDRCAVE_ADDR + 24, [FADDRFIX_ADDR], DB)
    cave_scan_report(img_s, STAGE0_BASE, "SECAVE",
                     SECAVE_ADDR, SECAVE_ADDR + 12, [SEHOOK_ADDR], DB)
    cave_scan_report(img_s, STAGE0_BASE, "VOLCAVE",
                     VOLCAVE_ADDR, VOLCAVE_ADDR + 55, [RHOOK_ADDR], DB)
    cave_scan_report(img_s, STAGE0_BASE, "PLAYCAVE",
                     PLAYCAVE_ADDR, PLAYCAVE_ADDR + 88, [PLAYHOOK_ADDR], DB)

    code_len, old_crc = struct.unpack_from("<II", img_s, S_INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c, hex(code_len)
    assert (CAVE0_ADDR - STAGE0_BASE) >= code_len, "tail cave CAVE0 outside inner CRC"
    for nm, ad, ln in (("CAVEBU", CAVEBU_ADDR, 40), ("REDIR", REDIR_ADDR, 4),
                       ("FADDRFIX", FADDRFIX_ADDR, 4), ("FADDRCAVE", FADDRCAVE_ADDR, 24),
                       ("SEHOOK", SEHOOK_ADDR, 6), ("SECAVE", SECAVE_ADDR, 12),
                       ("VOLCAVE", VOLCAVE_ADDR, 55), ("RHOOK", RHOOK_ADDR, 4),
                       ("PLAYHOOK", PLAYHOOK_ADDR, 4), ("PLAYCAVE", PLAYCAVE_ADDR, 88),
                       ("FUCTL", FUCTL_ADDR, 3), ("EDIT4", EDIT4_ADDR, 2),
                       ("EDIT8", EDIT8_ADDR, 2)):
        assert (ad - STAGE0_BASE) < code_len and (ad + ln - STAGE0_BASE) <= code_len, nm
    new_crc = go4_crc32(img_s[:code_len])
    struct.pack_into("<I", img_s, S_INNER_CRC_OFF, new_crc)
    print(f"\nstage0 inner CRC {old_crc:#010x} -> {new_crc:#010x} (go4 over [0x40000:0x5e39c))")

    # ================= apply MAIN =================
    img_m = bytearray(stock_m)
    for nm, ad, old, new in M_EDITS:
        apply(img_m, MAIN_BASE, nm, ad, old, new)
    print("main cave scan (FINAL):")
    cave_scan_report(img_m, MAIN_BASE, "MAINCAVE",
                     MAINCAVE_ADDR, MAINCAVE_ADDR + 114, [MAINHOOK_ADDR],
                     (MAINCAVE_ADDR, MAINCAVE_ADDR + 114))

    m_len, m_old_crc = struct.unpack_from("<II", img_m, M_INNER_CRC_LEN_OFF)
    assert m_len == 0xd50cc, hex(m_len)
    assert MAINHOOK_ADDR < m_len and MAINHOOK_ADDR + 4 <= m_len, "MAINHOOK inside inner CRC"
    assert MAINCAVE_ADDR >= m_len, "MAINCAVE outside inner CRC (FF pad)"
    m_new_crc = go4_crc32(img_m[:m_len])
    struct.pack_into("<I", img_m, M_INNER_CRC_OFF, m_new_crc)
    print(f"main inner CRC   {m_old_crc:#010x} -> {m_new_crc:#010x} (go4 over [0x0:0xd50cc))")
    assert struct.unpack_from("<I", img_m, 0xd50d4)[0] == 0x5f110008, "main 20B trailer stock"
    assert struct.unpack_from("<I", img_m, 0xdcffc)[0] == 0x3200054b, "main tail word stock"

    # ================= repack =================
    OUT.mkdir(parents=True, exist_ok=True)
    part_s = OUT / "stage0_patched.bin"
    part_m = OUT / "main_patched.bin"
    part_s.write_bytes(img_s)
    part_m.write_bytes(img_m)
    assert len(img_s) == STAGE0.stat().st_size and len(img_m) == MAIN.stat().st_size
    tmp = OUT / "_tmp_stage0.bin"
    container = OUT / "Go4_ota_all0640_usbparity_full.bin"
    repack_fw.repack(CONTAINER, 1, part_s, tmp)
    repack_fw.repack(tmp, 2, part_m, container)
    tmp.unlink()
    print(f"\nrepacked (ids 1 + 2) -> {container}")

    # ================= re-extract & validate =================
    rex = OUT / "extract"
    extract(container, rex)                       # validates all 4 outer CRCs
    stock_rex = pathlib.Path(tempfile.mkdtemp()) / "stock"
    extract(CONTAINER, stock_rex)
    man = json.loads((rex / "manifest.json").read_text())

    exp_s = {S_INNER_CRC_OFF + k for k in range(4)}
    for nm, ad, old, new in S_EDITS:
        exp_s |= {ad - STAGE0_BASE + k for k in range(len(new)) if old[k] != new[k]}
    exp_m = {M_INNER_CRC_OFF + k for k in range(4)}
    for nm, ad, old, new in M_EDITS:
        exp_m |= {ad - MAIN_BASE + k for k in range(len(new)) if old[k] != new[k]}

    print("\npartition comparison (usb-parity-full vs stock):")
    for pp in man["partitions"]:
        nb = (rex / f"{pp['name']}.bin").read_bytes()
        sb = (stock_rex / f"{pp['name']}.bin").read_bytes()
        diff = {k for k, (a, b) in enumerate(zip(nb, sb)) if a != b}
        pid = pp["partition_id"]
        if pid == 1:
            unexpected = sorted(hex(x) for x in diff - exp_s)
            print(f"  {pp['name']} (id 1 stage0): {len(diff)} differ; expected {len(exp_s)}; "
                  f"unexpected {unexpected}")
            assert diff == exp_s, (len(diff), len(exp_s))
        elif pid == 2:
            unexpected = sorted(hex(x) for x in diff - exp_m)
            print(f"  {pp['name']} (id 2 main):   {len(diff)} differ; expected {len(exp_m)}; "
                  f"unexpected {unexpected}")
            assert diff == exp_m, (len(diff), len(exp_m))
        else:
            same = hashlib.sha256(nb).hexdigest() == hashlib.sha256(sb).hexdigest()
            print(f"  {pp['name']} (id {pid}): {'IDENTICAL' if same else 'CHANGED!'}")
            assert same, pp["name"]

    data_s = (rex / "stage0_40000.bin").read_bytes()
    data_m = (rex / "main_00000.bin").read_bytes()
    for nm, ad, old, new in S_EDITS:
        assert data_s[ad - STAGE0_BASE:ad - STAGE0_BASE + len(new)] == new, nm
    for nm, ad, old, new in M_EDITS:
        assert data_m[ad - MAIN_BASE:ad - MAIN_BASE + len(new)] == new, nm

    # ================= disassembly from round-tripped container =========
    print("\n================ [stage0] Vol+- router tail (0x4f8ca..0x4f8dc) AFTER ============")
    for ins in md.disasm(data_s[0x4f8ca - STAGE0_BASE:0x4f8dc - STAGE0_BASE], 0x4f8ca):
        note = "   <-- RHOOK: bl 0x4f510 -> bl VOLCAVE(0x4d768)" if ins.address == RHOOK_ADDR else ""
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{note}")
    dis(md, "VOLCAVE (gated: skip DSP step when USB up; else HID-only)",
        data_s, STAGE0_BASE, VOLCAVE_ADDR, 52)
    print(f"    reptbl @0x{REPTBL_ADDR:x} = "
          f"{data_s[REPTBL_ADDR - STAGE0_BASE:REPTBL_ADDR - STAGE0_BASE + 3].hex()} "
          f"(VolInc=01 VolDec=02 release=00)")

    print("\n================ [stage0] router 0xe00 hook + PLAYCAVE (relocated) ============")
    dis(md, "PLAYHOOK region @0x4f84e", data_s, STAGE0_BASE, 0x4f84e, 8,
        {0x4f84e: "<-- PLAYHOOK: bl PLAYCAVE(0x4d7a0) (was bl 0x4fa90)"})
    dis(md, "PLAYCAVE (bounded HID Play/Pause emit)", data_s, STAGE0_BASE,
        PLAYCAVE_ADDR, len(PLAYCAVE_NEW) - 2)
    print(f"    report table @0x{PLAY_REPORT_ADDR:x}: "
          f"{data_s[PLAY_REPORT_ADDR - STAGE0_BASE:PLAY_REPORT_ADDR - STAGE0_BASE + 2].hex()} "
          f"(press 0x04, release 0x00)")

    print("\n================ [stage0] Feature Unit 2 (0x5daed) AFTER ============")
    fu = data_s[0x5daed - STAGE0_BASE:0x5daed - STAGE0_BASE + 10]
    print(f"    {fu.hex()}  (bLength=0x{fu[0]:02x} subtype=0x{fu[2]:02x} ID={fu[3]} "
          f"src={fu[4]} ctlsz={fu[5]} bmaControls={fu[6:9].hex()} iFeature={fu[9]})")
    assert fu[6:9] == b"\x00\x00\x00" and fu[0] == 0x0a

    print("\n================ [main] 0x1c case AFTER + MAINCAVE ============")
    for ins in md.disasm(data_m[0x8ce28:0x8ce46], 0x8ce28):
        note = "  <-- MAINHOOK: bl MAINCAVE(0xd50e8) (was bl 0x8c124)" if ins.address == MAINHOOK_ADDR else ""
        print(f"    {ins.address:#08x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{note}")
    dis(md, "MAINCAVE (triple-press -> post 0x7c/0x7d; r0=0 skips reconnect)",
        data_m, MAIN_BASE, MAINCAVE_ADDR, len(MAINCAVE_NEW))

    # MPS still stock 64 + descriptor chain terminates at the string table
    assert data_s[0x5dab3 - STAGE0_BASE] == 0x40
    assert data_s[0x5a440 - STAGE0_BASE:0x5a440 - STAGE0_BASE + 2] == bytes.fromhex("4021")
    assert data_s[0x5a7f4 - STAGE0_BASE:0x5a7f4 - STAGE0_BASE + 2] == bytes.fromhex("4020")
    pcur = 0x5daac - STAGE0_BASE
    while data_s[pcur] != 0:
        pcur += data_s[pcur]
    assert pcur == 0x5dbaf - STAGE0_BASE, hex(pcur + STAGE0_BASE)
    print(f"\nMPS stock 64; descriptor bLength chain terminates at {hex(pcur + STAGE0_BASE)}")

    # SCRATCH unreferenced in round-tripped images too
    for nm, img in (("stage0", data_s), ("main", data_m)):
        hits = [off for off in range(0, len(img) - 3, 4)
                if SCRATCH <= struct.unpack_from("<I", img, off)[0] < SCRATCH + 16]
        assert not hits, (nm, hits)
    print(f"SCRATCH {SCRATCH:#x}..+16 reference scan = 0 in both images (final)")

    vd3 = data_s[EDIT4_ADDR - STAGE0_BASE:EDIT4_ADDR - STAGE0_BASE + 2]
    vd4 = data_s[EDIT8_ADDR - STAGE0_BASE:EDIT8_ADDR - STAGE0_BASE + 2]
    print(f"version EDIT4 @0x56616 = {vd3.hex()} (adds r3,#0x31 '5'); "
          f"EDIT8 @0x56622 = {vd4.hex()} (adds r1,#0x36 '6') => {REPORTED_VERSION}")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": REPORTED_VERSION, "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_usbparity_full.bin",
           "note": "LOCAL experimental usb-parity-full = winvol (host-owned USB "
                   "volume) + mainfeat-v2 (Play/Pause HID + BT triple-press BT<->USB "
                   "route switch). PLAYCAVE relocated to 0x4d7a0 after VOLCAVE. "
                   "NOT an official Harman image."}
    (OUT / "Go4_ota_all0640_usbparity_full.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print(f"  stage0 diff: {len(exp_s)} bytes (0 unexpected)")
    print(f"  main   diff: {len(exp_m)} bytes (0 unexpected)")
    print(f"  part2/part3: IDENTICAL to stock")
    print(f"  reported version: {REPORTED_VERSION}")


if __name__ == "__main__":
    main()
