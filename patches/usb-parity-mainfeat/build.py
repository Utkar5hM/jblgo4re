#!/usr/bin/env python3
"""Offline build of usb-parity-mainfeat (stage0 + main, STOCK base).

FIRST main-partition edit. Stacks on usb-parity-hid-win7 (ALL its stage0 edits
re-applied from STOCK) and adds TWO features:

  Feature 1 (stage0): physical Play/Pause button -> USB HID consumer-control
    Play/Pause (usage 0x00CD, report value 0x04) over EP0x83 in a normal boot
    with a USB host. Hooks the stage0 event router FUN_0004f7c8 in its 0xe00
    case (play/pause button single-press reaches the router directly in a
    normal boot) and emits the report via FUN_0005a298, exactly mirroring
    win7's Vol+- CAVE1. Self-gates on the HID-configured flag inside
    FUN_0005a298, so BT-only boots stay silent. No main edit, no dependence on
    any cross-core "shared" play-state struct (see README: that struct is NOT
    shared).

  Feature 2 (main): 3 presses of the BT button (main dispatch event 0x1c)
    within ~700 ms toggle an audio-route flag BT<->USB with a tone cue; presses
    1-2 keep stock reconnect. A 98-byte cave stub in main's 0xFF pad
    (0xd50e8) does the triple-press detection (tick FUN_0007f238 + a 12-byte
    RAM scratch) and, on the 3rd press, flips the flag, (to-USB, gated on an
    activity bit) releases the A2DP DSP gate FUN_0008b3a0 and runs main USB
    bring-up FUN_00092298, and plays the tone cue FUN_0009138c. Hooked by
    replacing the displaced `bl FUN_0008c124` at the top of the 0x1c case body.

NEVER FLASHED by the assistant. Offline build + disassembly verification only.

Integrity:
  * stage0 inner metadata go4 CRC (len@0x1e39c, crc@0x1e3a0, region
    [0x40000:0x5e39c)) recomputed (as win7).
  * main inner metadata go4 CRC discovered: self-referential length word
    @file 0xd50cc == 0xd50cc, crc@0xd50d0 == go4(main[:0xd50cc]). MAINHOOK is
    inside that region; the cave at 0xd50e8 is OUTSIDE it (in the FF pad, like
    stage0's tail caves). Recomputed. The 4-byte partition tail word @0xdcffc
    is NOT a pad CRC (win7 changed stage0's analogous pad without touching its
    tail word c7849ed1 and the flashed device accepted/booted) -> left stock.
  * outer per-partition go4 CRCs recomputed by repack_fw for IDs 1 and 2.
  * part2 (id 3) and part3 (id 6) stay byte-identical to stock.

Version: reports 0.6.5.1 (win7's 3rd-group '4'->'5' at 0x56616 PLUS last-digit
'0'->'1' at 0x56622).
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
OUT = ROOT / "captures/patch-candidates/usb-parity-mainfeat"

REPORTED_VERSION = "0.6.5.1"

# ===========================================================================
# STAGE0 EDITS -- all win7 edits, verbatim, re-derived from STOCK
# ===========================================================================
S_EDITS = []  # (name, addr, old, new)

S_EDITS += [("HOOK", 0x59428, bytes.fromhex("4ff44060"), bytes.fromhex("04f0c6ff"))]
S_EDITS += [("CAVE0", 0x5e3b8, b"\xff" * 32,
    bytes.fromhex("00b5fbf72bfb022805d00021002240f60600f3f715fe0021002240f6004000bd"))]
S_EDITS += [("EDIT1", 0x4f278,
    bytes.fromhex("10b5" "0124" "2022" "2146" "0020" "00f045f9" "2046" "10bd" "0000"),
    bytes.fromhex("10b5" "2022" "0121" "0020" "00f046f9" "f3f77eff" "0120" "10bd"))]
# version: win7 3rd-group '4'->'5'
S_EDITS += [("VER3", 0x56616, bytes.fromhex("3033"), bytes.fromhex("3133"))]
# NEW: last-digit '0'->'1' so this build reports 0.6.5.1 (distinct from win7 0.6.5.0)
S_EDITS += [("VER4", 0x56622, bytes.fromhex("3031"), bytes.fromhex("3131"))]
S_EDITS += [("BCDDEV", 0x5dab8, bytes.fromhex("0100"), bytes.fromhex("0200"))]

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
S_EDITS += [("DESC", 0x5db34, DESC_OLD, DESC_NEW)]
S_EDITS += [("DTOT", 0x5dac0, bytes.fromhex("b100"), bytes.fromhex("8f00"))]
S_EDITS += [("DNIF", 0x5dac2, bytes.fromhex("04"), bytes.fromhex("03"))]
S_EDITS += [("RPTR", 0x5ac94, struct.pack("<I", 0x20000558), struct.pack("<I", REPORT_DESC_ADDR))]
S_EDITS += [("RGET", 0x5ac58, bytes.fromhex("09e0027f424506d14169"),
    bytes.fromhex("28601b202060012003e0"))]
S_EDITS += [("RHOOK", 0x4f8d6, bytes.fromhex("fff71bfe"), bytes.fromhex("0ef07ffd"))]
S_EDITS += [("CAVE1", 0x5e3d8, b"\xff" * 35,
    bytes.fromhex("30b50c46f1f798f805a52819801e0121fbf756ffa81c0121fbf752ff30bd" "ffff" "010200"))]
S_EDITS += [("REDIR", 0x4f974, bytes.fromhex("00f026fa"), bytes.fromhex("fdf7d2fe"))]
S_EDITS += [("CAVEBU", 0x4d71c,
    bytes.fromhex("2de9fc5f0746e7a10cf016f9002878d0e7a138460cf010f9"
                  "4ff00709002871d0e6a138460cf008f9"),
    bytes.fromhex("10b5002007210a22f7f76afe642401f0d2fe022805da42f210700df0cffe641ef5d102f041fb10bd"))]
S_EDITS += [("FADDRFIX", 0x528ee, bytes.fromhex("d4f80401"), bytes.fromhex("faf729ff"))]
S_EDITS += [("FADDRCAVE", 0x4d744,
    bytes.fromhex("6ff02f0b00286ad0e6a138460cf000f900287dd0e7a13846"),
    bytes.fromhex("43f24025c2f20005297811b1216000232b70d4f804017047"))]

# --------------------- NEW stage0: Feature 1 (Play/Pause HID) --------------
# Hook the router 0xe00 body entry @0x4f84e (`bl 0x4fa90`) into PLAYCAVE.
PLAYHOOK_ADDR = 0x4f84e
PLAYHOOK_OLD = bytes.fromhex("00f01ff9")        # bl 0x4fa90
PLAYHOOK_NEW = bytes.fromhex("fdf785ff")        # bl 0x4d75c  (keystone-verified)

# PLAYCAVE in the dead AT-parser pad, right after win7's FADDRCAVE (0x4d75c).
PLAYCAVE_ADDR = 0x4d75c
PLAYCAVE_OLD = bytes.fromhex(
    "0cf0faf8dff8a0830d250a2608f13c04002872d0e5a138460cf0eef800286dd0e5a13846")[:34]
PLAYCAVE_ASM = """
push {r4,lr}
movw r4,#0xd77c
movt r4,#4
mov r0,r4
movs r1,#1
bl #0x5a298
adds r0,r4,#1
movs r1,#1
bl #0x5a298
bl #0x4fa90
pop {r4,pc}
"""
# 32B code + 2B report table (0x04 press, 0x00 release) @0x4d77c
PLAYCAVE_NEW = bytes.fromhex(
    "10b54df27c74c0f20404204601210cf095fd601c01210cf091fd02f08bf910bd") + bytes([0x04, 0x00])
assert len(PLAYCAVE_NEW) == len(PLAYCAVE_OLD) == 34, (len(PLAYCAVE_NEW), len(PLAYCAVE_OLD))
S_EDITS += [("PLAYHOOK", PLAYHOOK_ADDR, PLAYHOOK_OLD, PLAYHOOK_NEW)]
S_EDITS += [("PLAYCAVE", PLAYCAVE_ADDR, PLAYCAVE_OLD, PLAYCAVE_NEW)]

S_INNER_CRC_LEN_OFF = 0x1e39c
S_INNER_CRC_OFF = 0x1e3a0

MPS_STOCK = [
    ("DMPS0", 0x5dab3, bytes.fromhex("40")),
    ("EP0HW", 0x5a440, bytes.fromhex("4021")),
    ("EP0SW", 0x5a7f4, bytes.fromhex("4020")),
]

# ===========================================================================
# MAIN EDITS -- Feature 2 (first main edit)
# ===========================================================================
M_EDITS = []

# Hook: top of the 0x1c (BT button) case body @0x8ce2a replaces the displaced
# `bl 0x8c124` with `bl 0xd50e8` (MAINCAVE). r0 preserved/re-established.
MAINHOOK_ADDR = 0x8ce2a
MAINHOOK_OLD = bytes.fromhex("fff77bf9")         # bl 0x8c124
MAINHOOK_NEW = bytes.fromhex("48f05df9")         # bl 0xd50e8  (keystone-verified)

MAINCAVE_ADDR = 0xd50e8
MAINCAVE_OLD = b"\xff" * 98
SCRATCH = 0x2004cb18     # 12B RAM: +0 lasttime, +4 count, +8 route flag  [hyp: unproven-free]
WINDOW_MS = 700          # triple-press window  [hyp: FUN_0007f238 units = ms]
CABLE_BIT = 1            # activity gate for to-USB  [hyp: exact USB-cable bit unconfirmed]
TONE_USB = 0x6a          # tone id  [hyp: exact sound unconfirmed; known-valid id]
TONE_BT = 3              # tone id  [hyp]
MAINCAVE_ASM = f"""
push {{r4,lr}}
bl #0x7f238
mov r4,r0
movw r1,#{SCRATCH & 0xffff}
movt r1,#{SCRATCH >> 16}
ldr r2,[r1,#0]
subs r2,r4,r2
cmp.w r2,#{WINDOW_MS}
bhi reset
ldr r3,[r1,#4]
b inc
reset:
movs r3,#0
inc:
adds r3,r3,#1
str r4,[r1,#0]
cmp r3,#3
blt store_count
movs r3,#0
str r3,[r1,#4]
ldrb r0,[r1,#8]
movs r2,#1
eors r0,r0,r2
strb r0,[r1,#8]
cbz r0,toBT
movs r0,#{CABLE_BIT}
bl #0x8c124
cbz r0,skipact
bl #0x8b3a0
movs r0,#0
bl #0x92298
skipact:
movs r0,#{TONE_USB}
bl #0x9138c
b finish
toBT:
movs r0,#{TONE_BT}
bl #0x9138c
b finish
store_count:
str r3,[r1,#4]
finish:
movs r0,#1
bl #0x8c124
pop {{r4,pc}}
"""
MAINCAVE_NEW = bytes.fromhex(
    "10b5aaf7a5f804464cf61831c2f204010a68a21ab2f52f7f01d84b6800e000235b1c0c60032b17db"
    "00234b60087a01225040087260b10120b7f700f820b1b6f73bf90020bdf7b4f86a20bcf72bf904e0"
    "0320bcf727f900e04b600120b6f7eeff10bd")
assert len(MAINCAVE_NEW) == 98, len(MAINCAVE_NEW)
M_EDITS += [("MAINHOOK", MAINHOOK_ADDR, MAINHOOK_OLD, MAINHOOK_NEW)]
M_EDITS += [("MAINCAVE", MAINCAVE_ADDR, MAINCAVE_OLD, MAINCAVE_NEW)]

# main inner metadata CRC
M_INNER_CRC_LEN_OFF = 0xd50cc
M_INNER_CRC_OFF = 0xd50d0


# ---------------------------------------------------------------------------
def assemble(asm, addr, want):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code, _ = ks.asm(asm, addr)
    code = bytes(code)
    assert code == want, (code.hex(), want.hex())
    return code


def apply(buf, base, name, addr, old, new):
    off = addr - base
    assert len(old) == len(new), (name, len(old), len(new))
    cur = bytes(buf[off:off + len(old)])
    if cur != old:
        raise SystemExit(f"{name} @{addr:#x}: expected {old.hex()} found {cur.hex()}")
    buf[off:off + len(new)] = new


def scan(img, base, lo, hi):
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


def dis(md, label, data, base, addr, length, notes=None):
    notes = notes or {}
    print(f"\n{label} @{addr:#x}:")
    for ins in md.disasm(bytes(data[addr - base:addr - base + length]), addr):
        n = notes.get(ins.address, "")
        print(f"    {ins.address:#08x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}  {n}")


def main():
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)

    # ---- keystone cross-check of every hand-encoded blob ----
    assemble(PLAYCAVE_ASM, PLAYCAVE_ADDR, PLAYCAVE_NEW[:32])
    assemble(f"bl #{PLAYCAVE_ADDR:#x}", PLAYHOOK_ADDR, PLAYHOOK_NEW)
    assemble(MAINCAVE_ASM, MAINCAVE_ADDR, MAINCAVE_NEW)
    assemble(f"bl #{MAINCAVE_ADDR:#x}", MAINHOOK_ADDR, MAINHOOK_NEW)
    assemble("adds r3,#0x31", 0x56616, bytes.fromhex("3133"))
    assemble("adds r1,#0x31", 0x56622, bytes.fromhex("3131"))
    print("keystone cross-check OK: PLAYCAVE, PLAYHOOK, MAINCAVE(98B), MAINHOOK, VER3, VER4")

    stock_s = STAGE0.read_bytes()
    stock_m = MAIN.read_bytes()

    # MPS stays stock 64
    for nm, ad, want in MPS_STOCK:
        assert stock_s[ad - STAGE0_BASE:ad - STAGE0_BASE + len(want)] == want, nm
    print("MPS stock check: EP0 bMaxPacketSize0 = 64 (unchanged)")

    # ---- cave-safety proofs on STOCK ----
    e, i, p = scan(bytearray(stock_s), STAGE0_BASE, PLAYCAVE_ADDR, PLAYCAVE_ADDR + len(PLAYCAVE_NEW))
    print(f"PLAYCAVE stock scan [{PLAYCAVE_ADDR:#x},{PLAYCAVE_ADDR+len(PLAYCAVE_NEW):#x}): "
          f"entry={[hex(a) for a in e]} interior={len(i)} ptr={len(p)}")
    assert not e and not i and not p
    e, i, p = scan(bytearray(stock_m), MAIN_BASE, MAINCAVE_ADDR, MAINCAVE_ADDR + len(MAINCAVE_NEW))
    print(f"MAINCAVE stock scan [{MAINCAVE_ADDR:#x},{MAINCAVE_ADDR+len(MAINCAVE_NEW):#x}): "
          f"entry={[hex(a) for a in e]} interior={len(i)} ptr={len(p)}")
    assert not e and not i and not p
    assert set(stock_m[MAINCAVE_ADDR:MAINCAVE_ADDR + len(MAINCAVE_NEW)]) == {0xff}, "main cave not all-FF"

    # BEFORE: stock 0x1c case body
    print("\n========== [main] FUN_0008cd2c 0x1c case BEFORE (stock) ==========")
    for ins in md.disasm(stock_m[0x8ce28:0x8ce50], 0x8ce28):
        print(f"    {ins.address:#08x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    # ================= apply STAGE0 =================
    img_s = bytearray(stock_s)
    for nm, ad, old, new in S_EDITS:
        apply(img_s, STAGE0_BASE, nm, ad, old, new)
    for nm, ad, want in MPS_STOCK:
        assert bytes(img_s[ad - STAGE0_BASE:ad - STAGE0_BASE + len(want)]) == want, nm
    # PLAYCAVE: exactly one inbound entry (PLAYHOOK) on final image
    e, i, p = scan(img_s, STAGE0_BASE, PLAYCAVE_ADDR, PLAYCAVE_ADDR + len(PLAYCAVE_NEW))
    print(f"PLAYCAVE final scan: entry={[hex(a) for a in e]} interior={len(i)} ptr={len(p)}")
    assert e == [PLAYHOOK_ADDR] and not i and not p, (e, i, p)

    # stage0 inner CRC
    code_len, old_crc = struct.unpack_from("<II", img_s, S_INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c, hex(code_len)
    for nm, ad, ln in (("PLAYHOOK", PLAYHOOK_ADDR, 4), ("PLAYCAVE", PLAYCAVE_ADDR, 34),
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
    lo_m, hi_m = MAINCAVE_ADDR, MAINCAVE_ADDR + len(MAINCAVE_NEW)
    e, i, p = scan(img_m, MAIN_BASE, lo_m, hi_m)
    ext_in = [x for x in i if not (lo_m <= x[0] < hi_m)]   # interior branches from OUTSIDE the cave
    print(f"MAINCAVE final scan: entry={[hex(a) for a in e]} interior={len(i)} "
          f"(self-contained; external-in={len(ext_in)}) ptr={len(p)}")
    assert e == [MAINHOOK_ADDR] and not ext_in and not p, (e, ext_in, p)

    # main inner CRC
    m_len, m_old_crc = struct.unpack_from("<II", img_m, M_INNER_CRC_LEN_OFF)
    assert m_len == 0xd50cc, hex(m_len)
    # MAINHOOK inside inner-CRC region; MAINCAVE outside (in FF pad)
    assert (MAINHOOK_ADDR) < m_len and (MAINHOOK_ADDR + 4) <= m_len, "MAINHOOK must be inside inner CRC"
    assert MAINCAVE_ADDR >= m_len, "MAINCAVE must be outside inner CRC (FF pad)"
    m_new_crc = go4_crc32(img_m[:m_len])
    struct.pack_into("<I", img_m, M_INNER_CRC_OFF, m_new_crc)
    print(f"main inner CRC   {m_old_crc:#010x} -> {m_new_crc:#010x} (go4 over [0x0:0xd50cc))")
    # tail word @0xdcffc left stock
    assert struct.unpack_from("<I", img_m, 0xdcffc)[0] == 0x3200054b, "main tail word must stay stock"

    # ================= repack both partitions =================
    OUT.mkdir(parents=True, exist_ok=True)
    part_s = OUT / "stage0_patched.bin"
    part_m = OUT / "main_patched.bin"
    part_s.write_bytes(img_s)
    part_m.write_bytes(img_m)
    assert len(img_s) == STAGE0.stat().st_size and len(img_m) == MAIN.stat().st_size

    tmp = OUT / "_tmp_stage0.bin"
    container = OUT / "Go4_ota_all0640_mainfeat.bin"
    repack_fw.repack(CONTAINER, 1, part_s, tmp)
    repack_fw.repack(tmp, 2, part_m, container)
    tmp.unlink()
    print(f"repacked (ids 1 + 2) -> {container}")

    # ================= re-extract & validate =================
    rex = OUT / "extract"
    extract(container, rex)                        # validates all 4 outer CRCs
    stock_rex = pathlib.Path(tempfile.mkdtemp()) / "stock"
    extract(CONTAINER, stock_rex)
    man = json.loads((rex / "manifest.json").read_text())

    exp_s = {S_INNER_CRC_OFF + k for k in range(4)}
    for nm, ad, old, new in S_EDITS:
        for k in range(len(new)):
            if old[k] != new[k]:
                exp_s.add(ad - STAGE0_BASE + k)
    exp_m = {M_INNER_CRC_OFF + k for k in range(4)}
    for nm, ad, old, new in M_EDITS:
        for k in range(len(new)):
            if old[k] != new[k]:
                exp_m.add(ad - MAIN_BASE + k)

    print("\npartition comparison (mainfeat vs stock):")
    for pp in man["partitions"]:
        nb = (rex / f"{pp['name']}.bin").read_bytes()
        sb = (stock_rex / f"{pp['name']}.bin").read_bytes()
        diff = {k for k, (a, b) in enumerate(zip(nb, sb)) if a != b}
        pid = pp["partition_id"]
        if pid == 1:
            unexp = diff - exp_s
            print(f"  {pp['name']} (id 1 stage0): {len(diff)} differ; expected {len(exp_s)}; unexpected {sorted(hex(x) for x in unexp)}")
            assert diff == exp_s, (len(diff), len(exp_s))
        elif pid == 2:
            unexp = diff - exp_m
            print(f"  {pp['name']} (id 2 main):   {len(diff)} differ; expected {len(exp_m)}; unexpected {sorted(hex(x) for x in unexp)}")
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

    # ================= disassembly from the round-tripped container =========
    print("\n========== [main] FUN_0008cd2c 0x1c case AFTER (patched) ==========")
    for ins in md.disasm(data_m[0x8ce28:0x8ce50], 0x8ce28):
        note = "  <-- MAINHOOK: bl MAINCAVE (displaced bl 0x8c124)" if ins.address == MAINHOOK_ADDR else ""
        print(f"    {ins.address:#08x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{note}")
    dis(md, "MAINCAVE (triple-press detector + route toggle)", data_m, MAIN_BASE, MAINCAVE_ADDR, 98)
    print("    branch targets land inside the cave; calls -> 0x7f238(tick) 0x8c124(state) "
          "0x8b3a0(A2DP gate release) 0x92298(USB bring-up) 0x9138c(tone); "
          "tail `bl 0x8c124` + pop{r4,pc} returns to 0x8ce2e with r0=state(1).")

    print("\n========== [stage0] router 0xe00 case + PLAYCAVE ==========")
    dis(md, "PLAYHOOK region @0x4f84e", data_s, STAGE0_BASE, 0x4f84e, 8,
        {0x4f84e: "<-- PLAYHOOK: bl PLAYCAVE (displaced bl 0x4fa90)"})
    dis(md, "PLAYCAVE (Play/Pause HID emit)", data_s, STAGE0_BASE, PLAYCAVE_ADDR, 32)
    print(f"    report table @0x{PLAYCAVE_ADDR+32:x}: {data_s[PLAYCAVE_ADDR+32-STAGE0_BASE:PLAYCAVE_ADDR+34-STAGE0_BASE].hex()} "
          "(0x04 = usage 0x00CD Play/Pause press, 0x00 = release); emit self-gates in FUN_0005a298.")

    print("\nversion bytes: 0x56616 =", data_s[0x56616 - STAGE0_BASE:0x56616 - STAGE0_BASE + 2].hex(),
          " 0x56622 =", data_s[0x56622 - STAGE0_BASE:0x56622 - STAGE0_BASE + 2].hex(),
          f"=> reports {REPORTED_VERSION}")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": REPORTED_VERSION, "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_mainfeat.bin",
           "note": "LOCAL experimental build usb-parity-mainfeat (win7 + Play/Pause HID "
                   "+ BT triple-press BT/USB route toggle). FIRST main edit. NOT official."}
    (OUT / "Go4_ota_all0640_mainfeat.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print(f"  stage0 diff: {len(exp_s)} bytes (0 unexpected)")
    print(f"  main   diff: {len(exp_m)} bytes (0 unexpected)")
    print(f"  part2/part3: IDENTICAL to stock")
    print(f"  reported version: {REPORTED_VERSION}")


if __name__ == "__main__":
    main()
