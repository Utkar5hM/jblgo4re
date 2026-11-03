#!/usr/bin/env python3
"""Offline build of usb-parity-mainfeat-v2 (stage0 + main, STOCK base).

Rebuild of usb-parity-mainfeat that STACKS ON usb-parity-hid-win8 (NOT win7)
and fixes the 6 review defects. NEVER FLASHED by the assistant. Offline build +
disassembly verification only.

Base: re-derive from STOCK (captures/firmware0640/{stage0_40000.bin,
main_00000.bin} + container Go4_ota_all0640.bin); re-apply ALL win8 stage0 edits
verbatim; then the corrected feature edits.

Two features:
  F1 (stage0): physical Play/Pause single-press -> USB-HID consumer Play/Pause
     (usage 0x00CD) over EP0x83, only when USB-HID is configured. Hooks the
     stage0 router 0xe00 body entry @0x4f84e. DEFECT 6 FIX: the emitter no longer
     calls FUN_0005a298 (hard-coded 1000 ms wait x2 = up to ~2 s); PLAYCAVE is a
     self-contained bounded sender: it (a) fast-no-ops when the HID iface is not
     configured OR an earlier report is still in flight (busy flag), and
     (b) bounds each completion wait to 100 ms (FUN_00059db8(h,100)). Worst-case
     added block = ~200 ms, and 0 ms whenever the host is not consuming reports.

  F2 (main): 3 presses of the BT button (dispatch event 0x1c) within ~700 ms
     toggle a BT<->USB route flag by POSTING the stock USB start/stop events;
     presses 1-2 keep stock reconnect.
     - DEFECT 1 FIX: triple-press state moved OFF the live 0x2004cb18 object
       (base of a 3x0x24 array, FUN_0007f244) to 0x2004ccc8 -- the first word
       ABOVE main's ZI/.bss limit (scatter ZI = 0x20021df4 + 0x2aed4 = 0x2004ccc8).
       Nothing in either image references 0x2004ccc8.. (proved below). A 16-byte
       MAGIC-cookie block self-initialises (the band is NOT zero-filled).
     - DEFECT 2 FIX: on a HANDLED 3rd press the cave returns r0=0, so the stock
       0x1c handler takes its no-op return (0x8ce2e beq 0x8cdc4 -> beq 0x8ce74 ->
       b 0x8d06e, "return 2"), NEVER re-entering the reconnect (FUN_00092038/
       FUN_00091c4c). Presses 1-2 return the real FUN_0008c124(1) => stock
       reconnect exactly as before.
     - DEFECT 3 FIX: USB->BT posts event 0x7d => FUN_00092374 (the real USB
       teardown), not just a tone.
     - DEFECT 4 FIX: the heavy USB bring-up FUN_00092298 (~632 B stack, broad
       init) is NOT called from the button handler. Instead the cave POSTS event
       0x7c (bring-up) / 0x7d (teardown) via FUN_0002c068 -- the same queue the
       stock USB state machine FUN_000928c0 consumes (cases 0x7c/0x7d). FUN_0002c068
       is already called on this very 0x1c path by stock (CONNECTBACK), so it adds
       no new stack depth or reentrancy; bring-up then runs in its normal task
       context. Cave calls only leaf/shallow funcs (0x7f238 tick, 0x2c068 post,
       0x8c124 gate).
     - DEFECT 5: MAINCAVE stays at 0xd50e8 (main FF pad, outside inner image) and
       its executability is argued from XIP necessity (main is 0xdd000 bytes but
       core-1 RAM is only ~0x30000, so .text runs in place from the whole flashed
       partition; scatter only copies .data 0x1df4 and zeroes .bss) PLUS the live
       precedent that stage0's analogous pad caves (0x5e3b8/0x5e3d8, beyond its
       0x5e39c inner length) executed on the FLASHED win-series device.

CRCs: stage0 inner metadata go4 CRC (len@0x1e39c, region [0x40000:0x5e39c))
recomputed; main inner metadata go4 CRC (len word @0xd50cc == 0xd50cc,
crc @0xd50d0 == go4(main[:0xd50cc])) recomputed; the 20-byte trailer @0xd50d4 and
the 4-byte partition tail @0xdcffc left byte-identical to stock; all 4 outer
per-partition go4 CRCs recomputed by repack_fw. part2/part3 byte-identical.

Version: reports 0.6.5.3 (win8's 3rd-group '5' kept @0x56616; last digit bumped
'2'->'3' @0x56622), distinct from win8 (0.6.5.2) and win7 (0.6.5.0).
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
OUT = ROOT / "captures/patch-candidates/usb-parity-mainfeat-v2"

REPORTED_VERSION = "0.6.5.3"


def assemble(asm, addr, want=None):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code, _ = ks.asm(asm, addr)
    code = bytes(code)
    if want is not None:
        assert code == want, (code.hex(), want.hex())
    return code


# ===========================================================================
# STAGE0 EDITS -- ALL win8 edits, verbatim from STOCK, + F1 + version
# ===========================================================================
REPORT_DESC = bytes.fromhex(
    "050c" "0901" "a101" "1500" "2501" "7501" "9503"
    "09e9" "09ea" "09cd" "8102" "9505" "8101" "c0")
assert len(REPORT_DESC) == 27
REPORT_DESC_ADDR = 0x5db4f
DESC_OLD = bytes.fromhex(
    "080b02020202010009040200000202010005240010010524010003042402020524060203"
    "09040300020a0000000705040240000007058302400000")
DESC_NEW = (bytes.fromhex("090402000103000000")
            + bytes.fromhex("092111010001221b00")
            + bytes.fromhex("0705830308000a")
            + bytes.fromhex("22ff")
            + REPORT_DESC
            + b"\xff" * 5)
assert len(DESC_NEW) == len(DESC_OLD) == 59

# win8 EP0-ISR SETUPEND->IDLE fix (SECAVE at 0x4d75c, 12 B)
SEHOOK_ADDR = 0x52912
SEHOOK_OLD = bytes.fromhex("8021c4f80411")
SECAVE_ADDR = 0x4d75c
SECAVE_OLD = bytes.fromhex("0cf0faf8dff8a0830d250a26")
SECAVE_ASM = "movs r1,#0x80\nstr.w r1,[r4,#0x104]\nstrb r3,[r6]\nb.w #0x52918\n"

# win8 FADDR apply fix (FADDRCAVE at 0x4d744, 24 B)
FADDRCAVE_ASM = """
movw r5,#0x3240
movt r5,#0x2000
ldrb r1,[r5]
cbz r1,skip
str r1,[r4]
movs r3,#0
strb r3,[r5]
skip:
ldr.w r0,[r4,#0x104]
bx lr
"""
FADDRCAVE_NEW = bytes.fromhex("43f24025c2f20005297811b1216000232b70d4f804017047")

# win8 USB bring-up thunk (CAVEBU at 0x4d71c, 40 B)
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

# ---- Feature 1: bounded Play/Pause HID emitter -------------------------------
PLAYHOOK_ADDR = 0x4f84e
PLAYHOOK_OLD = bytes.fromhex("00f01ff9")      # bl 0x4fa90 (0xe00 body logic)
PLAYCAVE_ADDR = 0x4d768                       # right after win8 SECAVE (0x4d75c..0x4d768)
STATE = 0x20000598                            # DAT_0005a2d4 (HID iface state)
WAIT_MS = 100                                 # DEFECT 6: bounded completion wait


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
        movw r4,#{STATE & 0xffff}
        movt r4,#{STATE >> 16}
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
        movs r1,#{WAIT_MS}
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


S_INNER_CRC_LEN_OFF = 0x1e39c
S_INNER_CRC_OFF = 0x1e3a0
MPS_STOCK = [("DMPS0", 0x5dab3, b"\x40"),
             ("EP0HW", 0x5a440, bytes.fromhex("4021")),
             ("EP0SW", 0x5a7f4, bytes.fromhex("4020"))]

# ===========================================================================
# MAIN EDITS -- Feature 2 (corrected)
# ===========================================================================
MAINHOOK_ADDR = 0x8ce2a
MAINHOOK_OLD = bytes.fromhex("fff77bf9")      # bl 0x8c124 (first gate of 0x1c case)
MAINCAVE_ADDR = 0xd50e8
SCRATCH = 0x2004ccc8      # DEFECT 1: first word above ZI top; unreferenced
WINDOW_MS = 700           # [hyp units] triple-press window (FUN_0007f238 counter)
MAGIC = 0x3b7e1c4d        # one-time-init cookie (band is not zero-filled)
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
M_INNER_CRC_LEN_OFF = 0xd50cc
M_INNER_CRC_OFF = 0xd50d0


def apply(buf, base, name, addr, old, new):
    off = addr - base
    assert len(old) == len(new), (name, len(old), len(new))
    cur = bytes(buf[off:off + len(old)])
    if cur != old:
        raise SystemExit(f"{name} @{addr:#x}: expected {old.hex()} found {cur.hex()}")
    buf[off:off + len(new)] = new


def scan(img, base, lo, hi):
    """Return (entry, interior, ptr): branch targets ==lo, in (lo,hi), and
    WORD-ALIGNED 32-bit words whose value lands in [lo,hi) (literal-pool ptr)."""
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
    for off in range(0, len(img) - 3, 4):
        w = struct.unpack_from("<I", img, off)[0]
        if lo <= w < hi:
            ptr.append((base + off, w))
    return entry, interior, ptr


def dis(md, label, data, base, addr, length, notes=None):
    notes = notes or {}
    print(f"\n{label} @{addr:#x}:")
    for ins in md.disasm(bytes(data[addr - base:addr - base + length]), addr):
        n = notes.get(ins.address, "")
        print(f"    {ins.address:#08x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}  {n}")


def main():
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)

    # ---------- assemble / keystone cross-check ----------
    PLAYCAVE_NEW, report_addr = playcave_bytes()
    PLAYHOOK_NEW = assemble(f"bl #{PLAYCAVE_ADDR:#x}", PLAYHOOK_ADDR)
    MAINCAVE_NEW = assemble(MAINCAVE_ASM, MAINCAVE_ADDR)
    MAINHOOK_NEW = assemble(f"bl #{MAINCAVE_ADDR:#x}", MAINHOOK_ADDR)
    SECAVE_NEW = assemble(SECAVE_ASM, SECAVE_ADDR)
    SEHOOK_NEW = assemble(f"b.w #{SECAVE_ADDR:#x}", SEHOOK_ADDR) + bytes.fromhex("00bf")
    assemble(CAVEBU_ASM, 0x4d71c, CAVEBU_NEW)
    assemble(FADDRCAVE_ASM, 0x4d744, FADDRCAVE_NEW)
    assemble("adds r3,#0x31", 0x56616, bytes.fromhex("3133"))
    assemble("adds r1,#0x33", 0x56622, bytes.fromhex("3331"))
    assert len(SEHOOK_NEW) == len(SEHOOK_OLD) == 6
    assert len(SECAVE_NEW) == len(SECAVE_OLD) == 12
    print("keystone OK: PLAYCAVE(%dB) PLAYHOOK MAINCAVE(%dB) MAINHOOK SECAVE SEHOOK "
          "CAVEBU FADDRCAVE VER3 VER4" % (len(PLAYCAVE_NEW), len(MAINCAVE_NEW)))
    print(f"  PLAYCAVE report table @ {report_addr:#x}")

    # ---------- STAGE0 edit list (ALL win8, verbatim) + F1 + version ----------
    S_EDITS = [
        ("HOOK",      0x59428, bytes.fromhex("4ff44060"), bytes.fromhex("04f0c6ff")),
        ("CAVE0",     0x5e3b8, b"\xff" * 32,
         bytes.fromhex("00b5fbf72bfb022805d00021002240f60600f3f715fe0021002240f6004000bd")),
        ("EDIT1",     0x4f278,
         bytes.fromhex("10b5" "0124" "2022" "2146" "0020" "00f045f9" "2046" "10bd" "0000"),
         bytes.fromhex("10b5" "2022" "0121" "0020" "00f046f9" "f3f77eff" "0120" "10bd")),
        ("VER3",      0x56616, bytes.fromhex("3033"), bytes.fromhex("3133")),  # 3rd grp '5'
        ("VER4",      0x56622, bytes.fromhex("3031"), bytes.fromhex("3331")),  # last digit '3'
        ("BCDDEV",    0x5dab8, bytes.fromhex("0100"), bytes.fromhex("0200")),
        ("DESC",      0x5db34, DESC_OLD, DESC_NEW),
        ("DTOT",      0x5dac0, bytes.fromhex("b100"), bytes.fromhex("8f00")),
        ("DNIF",      0x5dac2, bytes.fromhex("04"), bytes.fromhex("03")),
        ("RPTR",      0x5ac94, struct.pack("<I", 0x20000558), struct.pack("<I", REPORT_DESC_ADDR)),
        ("RGET",      0x5ac58, bytes.fromhex("09e0027f424506d14169"),
         bytes.fromhex("28601b202060012003e0")),
        ("RHOOK",     0x4f8d6, bytes.fromhex("fff71bfe"), bytes.fromhex("0ef07ffd")),
        ("CAVE1",     0x5e3d8, b"\xff" * 35,
         bytes.fromhex("30b50c46f1f798f805a52819801e0121fbf756ffa81c0121fbf752ff30bd" "ffff" "010200")),
        ("REDIR",     0x4f974, bytes.fromhex("00f026fa"), bytes.fromhex("fdf7d2fe")),
        ("CAVEBU",    0x4d71c,
         bytes.fromhex("2de9fc5f0746e7a10cf016f9002878d0e7a138460cf010f9"
                       "4ff00709002871d0e6a138460cf008f9"), CAVEBU_NEW),
        ("FADDRFIX",  0x528ee, bytes.fromhex("d4f80401"), bytes.fromhex("faf729ff")),
        ("FADDRCAVE", 0x4d744, bytes.fromhex("6ff02f0b00286ad0e6a138460cf000f900287dd0e7a13846"),
         FADDRCAVE_NEW),
        ("SEHOOK",    SEHOOK_ADDR, SEHOOK_OLD, SEHOOK_NEW),
        ("SECAVE",    SECAVE_ADDR, SECAVE_OLD, SECAVE_NEW),
        # ---- Feature 1 (new) ----
        ("PLAYHOOK",  PLAYHOOK_ADDR, PLAYHOOK_OLD, PLAYHOOK_NEW),
        ("PLAYCAVE",  PLAYCAVE_ADDR,
         bytes.fromhex("08f13c04002872d0e5a138460cf0eef800286dd0e5a138460cf0e8f8002868d0"
                       "e6a138460cf0e2f800287dd0e7a138460cf0dcf8002878d0e7a138460cf0d6f8"
                       "002873d0e7a138460cf0d0f800286ed0e7a138460cf0caf8"),
         PLAYCAVE_NEW),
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

    # ---------- cave-dead proofs on STOCK ----------
    lo_s, hi_s = PLAYCAVE_ADDR, PLAYCAVE_ADDR + len(PLAYCAVE_NEW)
    e, i, p = scan(bytearray(stock_s), STAGE0_BASE, lo_s, hi_s)
    print(f"PLAYCAVE stock scan [{lo_s:#x},{hi_s:#x}): entry={[hex(a) for a in e]} "
          f"interior={len(i)} ptr={len(p)}")
    assert not e and not i and not p
    lo_m, hi_m = MAINCAVE_ADDR, MAINCAVE_ADDR + len(MAINCAVE_NEW)
    e, i, p = scan(bytearray(stock_m), MAIN_BASE, lo_m, hi_m)
    print(f"MAINCAVE stock scan [{lo_m:#x},{hi_m:#x}): entry={[hex(a) for a in e]} "
          f"interior={len(i)} ptr={len(p)}")
    assert not e and not i and not p
    assert set(stock_m[lo_m:hi_m]) == {0xff}, "main cave not all-FF"
    # DEFECT 1 proof: nothing references SCRATCH band (consts-level done offline; here
    # assert no literal-pool word in EITHER image points at [SCRATCH, SCRATCH+16))
    for nm, img, base in (("stage0", stock_s, STAGE0_BASE), ("main", stock_m, MAIN_BASE)):
        hits = [off for off in range(0, len(img) - 3, 4)
                if SCRATCH <= struct.unpack_from("<I", img, off)[0] < SCRATCH + 16]
        print(f"SCRATCH {SCRATCH:#x}..{SCRATCH+16:#x} aligned-word refs in {nm}: {len(hits)}")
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
    e, i, p = scan(img_s, STAGE0_BASE, lo_s, hi_s)
    ext = [x for x in i if not (lo_s <= x[0] < hi_s)]
    print(f"PLAYCAVE final scan: entry={[hex(a) for a in e]} interior={len(i)} "
          f"(external-in={len(ext)}) ptr={len(p)}")
    assert e == [PLAYHOOK_ADDR] and not ext and not p, (e, ext, p)

    code_len, old_crc = struct.unpack_from("<II", img_s, S_INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c, hex(code_len)
    for nm, ad, ln in (("PLAYHOOK", PLAYHOOK_ADDR, 4), ("PLAYCAVE", PLAYCAVE_ADDR, len(PLAYCAVE_NEW)),
                       ("SEHOOK", SEHOOK_ADDR, 6), ("SECAVE", SECAVE_ADDR, 12),
                       ("VER3", 0x56616, 2), ("VER4", 0x56622, 2)):
        assert (ad - STAGE0_BASE) < code_len and (ad + ln - STAGE0_BASE) <= code_len, nm
    assert (0x5e3b8 - STAGE0_BASE) >= code_len and (0x5e3d8 - STAGE0_BASE) >= code_len, "tail caves outside inner CRC"
    new_crc = go4_crc32(img_s[:code_len])
    struct.pack_into("<I", img_s, S_INNER_CRC_OFF, new_crc)
    print(f"\nstage0 inner CRC {old_crc:#010x} -> {new_crc:#010x} (go4 over [0x40000:0x5e39c))")

    # ================= apply MAIN =================
    img_m = bytearray(stock_m)
    for nm, ad, old, new in M_EDITS:
        apply(img_m, MAIN_BASE, nm, ad, old, new)
    e, i, p = scan(img_m, MAIN_BASE, lo_m, hi_m)
    ext = [x for x in i if not (lo_m <= x[0] < hi_m)]
    print(f"MAINCAVE final scan: entry={[hex(a) for a in e]} interior={len(i)} "
          f"(external-in={len(ext)}) ptr={len(p)}")
    assert e == [MAINHOOK_ADDR] and not ext and not p, (e, ext, p)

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
    container = OUT / "Go4_ota_all0640_mainfeat_v2.bin"
    repack_fw.repack(CONTAINER, 1, part_s, tmp)
    repack_fw.repack(tmp, 2, part_m, container)
    tmp.unlink()
    print(f"repacked (ids 1 + 2) -> {container}")

    # ================= re-extract & validate =================
    rex = OUT / "extract"
    extract(container, rex)
    stock_rex = pathlib.Path(tempfile.mkdtemp()) / "stock"
    extract(CONTAINER, stock_rex)
    man = json.loads((rex / "manifest.json").read_text())

    exp_s = {S_INNER_CRC_OFF + k for k in range(4)}
    for nm, ad, old, new in S_EDITS:
        exp_s |= {ad - STAGE0_BASE + k for k in range(len(new)) if old[k] != new[k]}
    exp_m = {M_INNER_CRC_OFF + k for k in range(4)}
    for nm, ad, old, new in M_EDITS:
        exp_m |= {ad - MAIN_BASE + k for k in range(len(new)) if old[k] != new[k]}

    print("\npartition comparison (v2 vs stock):")
    for pp in man["partitions"]:
        nb = (rex / f"{pp['name']}.bin").read_bytes()
        sb = (stock_rex / f"{pp['name']}.bin").read_bytes()
        diff = {k for k, (a, b) in enumerate(zip(nb, sb)) if a != b}
        pid = pp["partition_id"]
        if pid == 1:
            print(f"  {pp['name']} (id 1 stage0): {len(diff)} differ; expected {len(exp_s)}; "
                  f"unexpected {sorted(hex(x) for x in diff - exp_s)}")
            assert diff == exp_s, (len(diff), len(exp_s))
        elif pid == 2:
            print(f"  {pp['name']} (id 2 main):   {len(diff)} differ; expected {len(exp_m)}; "
                  f"unexpected {sorted(hex(x) for x in diff - exp_m)}")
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
    print("\n===== [main] 0x1c case AFTER (patched) =====")
    for ins in md.disasm(data_m[0x8ce28:0x8ce46], 0x8ce28):
        note = "  <-- MAINHOOK: bl MAINCAVE (was bl 0x8c124)" if ins.address == MAINHOOK_ADDR else ""
        print(f"    {ins.address:#08x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{note}")
    dis(md, "MAINCAVE (triple-press -> post 0x7c/0x7d; r0=0 skips reconnect)",
        data_m, MAIN_BASE, MAINCAVE_ADDR, len(MAINCAVE_NEW))
    print("    calls: 0x7f238 tick(leaf), 0x2c068 event-post(shallow, already on 0x1c path), "
          "0x8c124 gate(leaf). handled -> r0=0 -> 0x8ce2e beq 0x8cdc4 -> beq 0x8ce74 -> b 0x8d06e (return 2).")

    print("\n===== [stage0] router 0xe00 hook + PLAYCAVE =====")
    dis(md, "PLAYHOOK region @0x4f84e", data_s, STAGE0_BASE, 0x4f84e, 8,
        {0x4f84e: "<-- PLAYHOOK: bl PLAYCAVE (was bl 0x4fa90)"})
    dis(md, "PLAYCAVE (bounded HID Play/Pause emit)", data_s, STAGE0_BASE, PLAYCAVE_ADDR,
        len(PLAYCAVE_NEW) - 2)
    print(f"    report table @0x{report_addr:x}: "
          f"{data_s[report_addr - STAGE0_BASE:report_addr - STAGE0_BASE + 2].hex()} (press 0x04, release 0x00)")
    print(f"    bounded wait = FUN_00059db8(h,{WAIT_MS}) each; busy/config fast-no-op; no 1000 ms block.")

    print("\nversion bytes: 0x56616 =", data_s[0x56616 - STAGE0_BASE:0x56616 - STAGE0_BASE + 2].hex(),
          " 0x56622 =", data_s[0x56622 - STAGE0_BASE:0x56622 - STAGE0_BASE + 2].hex(),
          f"=> reports {REPORTED_VERSION}")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": REPORTED_VERSION, "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_mainfeat_v2.bin",
           "note": "LOCAL experimental usb-parity-mainfeat-v2 (win8 + bounded Play/Pause HID "
                   "+ corrected BT triple-press BT/USB route toggle). NOT official."}
    (OUT / "Go4_ota_all0640_mainfeat_v2.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print(f"  stage0 diff: {len(exp_s)} bytes (0 unexpected)")
    print(f"  main   diff: {len(exp_m)} bytes (0 unexpected)")
    print(f"  part2/part3: IDENTICAL to stock")
    print(f"  reported version: {REPORTED_VERSION}")


if __name__ == "__main__":
    main()
