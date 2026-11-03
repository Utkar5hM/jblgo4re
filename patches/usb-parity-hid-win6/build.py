#!/usr/bin/env python3
"""Offline build of usb-parity-hid-win6 (stage0, STOCK base).

SPEC-CORRECT USB bring-up. Supersedes win4/win5. Re-derived from STOCK
(captures/firmware0640/stage0_40000.bin + captures/Go4_ota_all0640.bin).

RESEARCH CONCLUSION
-------------------
The Windows XACT_ERROR (xHCI code 4 / 0xC0000011) and Linux -71 (EPROTO) on the
first GET_DESCRIPTOR(Device) are a PULL-UP-BEFORE-EP0/PHY-READY RACE, not a
bMaxPacketSize0 mismatch. A static MPS mismatch cannot be cured by a time delay,
but a readiness wait DOES fix it. Therefore:

  1. EP0 bMaxPacketSize0 stays 64 (STOCK). Both Linux and Windows issue the first
     full-speed device-descriptor read as a 64-byte request; stock EP0 emits 64
     fine; MPS=8 is unnecessary. win4's three MPS edits (DMPS0 @0x5dab3,
     EP0HW @0x5a440, EP0SW @0x5a7f4) are REVERTED to stock -> OMITTED here.
  2. Keep a USB-readiness wait before the pull-up, but BOUNDED (cap ~1s) so it can
     never wedge the button/event pump for ~5s the way win2/win3's f43e did.
  3. Single clean attach: NO soft-disconnect->settle->reconnect bounce
     (win3's trick is REMOVED).
  4. Order: arm USB IRQ#7 -> wait-until-ready (bounded) -> bring up gadget
     (FUN_0004fdc4 installs descriptors, configs EP0, asserts the pull-up LAST).

BRING-UP THUNK (CAVEBU @0x4d71c, 40B, no literal pool)
------------------------------------------------------
Modelled on FUN_0004f43e @[stage0]0x4f43e, which does exactly: arm IRQ via
FUN_000453fc(0,7,0xa), then poll FUN_0004f4d2()>=2 up to ~500 iterations of ~10ms
(movw r7,#0x2710 delay count, mov.w r6,#0x1f4=500 cap). We replicate the poll but
cap it at 100 iterations (~1s), and break as soon as ready. FUN_0004f4d2 takes no
args and returns the USB engine state (0..3) in r0 (confirmed from f43e's use at
0x4f444/0x4f47c-0x4f482: `bl 0x4f4d2 ; cmp r0,#2 ; blt loop`). r4 is the loop
counter, callee-saved across the bls (push/pop).

    0x4d71c  10b5      push {r4,lr}
    0x4d71e  0020      movs r0,#0        ; FUN_000453fc arg1 (unit 0)
    0x4d720  0721      movs r1,#7        ; arg2 (USB IRQ #7)
    0x4d722  0a22      movs r2,#0xa      ; arg3 (priority 0xa) -- same as f43e
    0x4d724  f7f76afe  bl 0x453fc        ; ARM USB IRQ #7, non-blocking
    0x4d728  6424      movs r4,#0x64     ; iteration counter = 100
  loop:
    0x4d72a  01f0d2fe  bl 0x4f4d2        ; poll USB engine state
    0x4d72e  0228      cmp r0,#2
    0x4d730  05da      bge done          ; READY (>=2) -> break immediately
    0x4d732  42f21070  movw r0,#0x2710   ; 10000 ~ 10 ms (same count f43e uses)
    0x4d736  0df0cffe  bl 0x5b4d8        ; thunk_FUN_0004a428 settle delay
    0x4d73a  641e      subs r4,r4,#1
    0x4d73c  f5d1      bne loop          ; up to 100x
  done:
    0x4d73e  02f041fb  bl 0x4fdc4        ; gadget bring-up (desc+EP0+pull-up LAST)
    0x4d742  10bd      pop {r4,pc}

WORST-CASE PUMP-BLOCK TIME
--------------------------
IRQ arm O(1) + at most 100 x ~10ms readiness poll + fdc4 bring-up. On a real host
the poll returns in a few ms (f4d2 reaches >=2 as soon as the PHY/clock locks and
the ISR advances state), so the realistic block is a few ms. The ABSOLUTE cap of
the readiness loop is 100 x 0x2710 (~10ms) = ~1s, after which the thunk proceeds
to fdc4 regardless. This is the middle path: win2/win3's ~5s (500x) wait wedged
the buttons; win5 removing the wait entirely caused the Linux -71 storm; ~1s cap
cannot wedge the pump. (fdc4 itself carries a stock bounded IPC handshake present
on ANY 0x806 path, inherited, not introduced here.)

NO RECONNECT: the thunk ends `bl 0x4fdc4 ; pop {r4,pc}`. win3's
disconnect->settle->reconnect is gone -> single clean attach per spec.

CAVE (verified-dead CDC region)
-------------------------------
The thunk lives at 0x4d71c, the prologue of the AT-command parser FUN_0004d71c.
In the no-CDC HID build the parser is UNREACHABLE: a fresh full-image capstone
branch + 32-bit-word pointer scan over the USED range [0x4d71c,0x4d744) finds
EXACTLY ONE inbound hit -- `bl 0x4d71c` @0x44076 to the ENTRY, inside the dead
"App USB Transmit" CDC task (0x44044) that first blocks forever on a 60-byte read
of the removed CDC EP 0x04 OUT ring -- and ZERO branches or word pointers into any
interior byte. The 40-byte thunk is wholly inside that dead function; 0x4d71c is
INSIDE the inner-metadata-CRC region [0x40000:0x5e39c), so the recomputed inner
go4 CRC covers it.

MPS STOCK (asserted below): device desc bMaxPacketSize0 @0x5dab3 = 0x40,
EP0 config @0x5a440 = movs r1,#0x40, @0x5a7f4 = movs r0,#0x40.

Version digit EDIT4 bumped to report 0.6.4.9 (adds r1 immediate 3031 -> 3931).
Recomputes the inner metadata go4 CRC over [0x40000:0x5e39c) and repacks a full
4-partition container (outer CRCs recomputed by repack). Never transmits.
"""
import struct, sys, pathlib, tempfile, hashlib, json
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from extract_fw import go4_crc32, extract
import repack_fw

BASE = 0x40000
STAGE0 = ROOT / "captures/firmware0640/stage0_40000.bin"
CONTAINER = ROOT / "captures/Go4_ota_all0640.bin"
OUT = ROOT / "captures/patch-candidates/usb-parity-hid-win6"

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

# version digit: STOCK '0' -> '9' => reports 0.6.4.9
EDIT4_ADDR = 0x56622
EDIT4_OLD  = bytes.fromhex("3031")   # adds r1,#0x30  (stock version digit '0')
EDIT4_NEW  = bytes.fromhex("3931")   # adds r1,#0x39  => reports 0.6.4.9

# ---------------- Windows cache-bust: bump bcdDevice (kept, 0x0002) ---------
BCDDEV_ADDR = 0x5dab8
BCDDEV_OLD  = bytes.fromhex("0100")   # bcdDevice 0x0001
BCDDEV_NEW  = bytes.fromhex("0200")   # bcdDevice 0x0002

# NOTE: win4's MPS edits (DMPS0 @0x5dab3, EP0HW @0x5a440, EP0SW @0x5a7f4) are
# DELIBERATELY OMITTED. EP0 bMaxPacketSize0 stays STOCK 64. Asserted stock in main().

# ---------------- HID descriptor edits (verbatim from win5) -----------------
REPORT_DESC = bytes.fromhex(
    "050c"      # Usage Page (Consumer)
    "0901"      # Usage (Consumer Control)
    "a101"      # Collection (Application)
    "1500"      # Logical Minimum (0)
    "2501"      # Logical Maximum (1)
    "7501"      # Report Size (1)
    "9503"      # Report Count (3)
    "09e9"      # Usage (Volume Increment)
    "09ea"      # Usage (Volume Decrement)
    "09cd"      # Usage (Play/Pause)  -- present, never sourced by stage0
    "8102"      # Input (Data,Var,Abs)
    "9505"      # Report Count (5)
    "8101"      # Input (Const,Array,Abs) -- 5-bit pad
    "c0"        # End Collection
)
assert len(REPORT_DESC) == 27, len(REPORT_DESC)
REPORT_DESC_ADDR = 0x5db4f

DESC_ADDR = 0x5db34
DESC_OLD  = bytes.fromhex(
    "080b02020202010009040200000202010005240010010524010003042402020524060203"
    "09040300020a0000000705040240000007058302400000")
DESC_NEW  = (bytes.fromhex("090402000103000000")        # HID interface
             + bytes.fromhex("092111010001221b00")       # HID descriptor (len 27)
             + bytes.fromhex("0705830308000a")            # EP 0x83 int IN
             + bytes.fromhex("22ff")                      # filler header (bLength 34)
             + REPORT_DESC                                # report descriptor @ 0x5db4f
             + b"\xff" * 5)                               # pad to fill filler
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

RHOOK_ADDR = 0x4f8d6
RHOOK_OLD  = bytes.fromhex("fff71bfe")   # bl 0x4f510
RHOOK_NEW  = bytes.fromhex("0ef07ffd")   # bl 0x5e3d8

CAVE1_ADDR = 0x5e3d8
CAVE1_OLD  = b"\xff" * 35
CAVE1_NEW  = bytes.fromhex("30b50c46f1f798f805a52819801e0121fbf756ffa81c0121fbf752ff30bd"
                           "ffff" "010200")
assert len(CAVE1_NEW) == 35

# ---------------- REDIR (verbatim: 0x806 handler -> bring-up thunk) ----------
REDIR_ADDR = 0x4f974
REDIR_OLD  = bytes.fromhex("00f026fa")   # bl 0x4fdc4
REDIR_NEW  = bytes.fromhex("fdf7d2fe")   # bl 0x4d71c  (keystone-verified)

# ---------------- SPEC-CORRECT bring-up thunk (win6, 40B, no literal) -------
CAVEBU_ADDR = 0x4d71c
CAVEBU_OLD  = bytes.fromhex(
    "2de9fc5f0746e7a10cf016f9002878d0e7a138460cf010f9"
    "4ff00709002871d0e6a138460cf008f9")                # 40B stock parser prologue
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


def assemble_thunk():
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code, _ = ks.asm(CAVEBU_ASM, CAVEBU_ADDR)
    code = bytes(code)
    assert len(code) == 40, len(code)
    return code


CAVEBU_NEW = bytes.fromhex(
    "10b5002007210a22f7f76afe642401f0d2fe022805da42f210700df0cffe641ef5d102f041fb10bd")
assert len(CAVEBU_NEW) == len(CAVEBU_OLD) == 40, (len(CAVEBU_NEW), len(CAVEBU_OLD))

EDITS = [
    ("HOOK",   HOOK_ADDR,   HOOK_OLD,   HOOK_NEW),
    ("CAVE0",  CAVE0_ADDR,  CAVE0_OLD,  CAVE0_NEW),
    ("EDIT1",  EDIT1_ADDR,  EDIT1_OLD,  EDIT1_NEW),
    ("EDIT4",  EDIT4_ADDR,  EDIT4_OLD,  EDIT4_NEW),
    ("BCDDEV", BCDDEV_ADDR, BCDDEV_OLD, BCDDEV_NEW),
    ("DESC",   DESC_ADDR,   DESC_OLD,   DESC_NEW),
    ("DTOT",   DTOT_ADDR,   DTOT_OLD,   DTOT_NEW),
    ("DNIF",   DNIF_ADDR,   DNIF_OLD,   DNIF_NEW),
    ("RPTR",   RPTR_ADDR,   RPTR_OLD,   RPTR_NEW),
    ("RGET",   RGET_ADDR,   RGET_OLD,   RGET_NEW),
    ("RHOOK",  RHOOK_ADDR,  RHOOK_OLD,  RHOOK_NEW),
    ("CAVE1",  CAVE1_ADDR,  CAVE1_OLD,  CAVE1_NEW),
    ("REDIR",  REDIR_ADDR,  REDIR_OLD,  REDIR_NEW),
    ("CAVEBU", CAVEBU_ADDR, CAVEBU_OLD, CAVEBU_NEW),
]
INNER_CRC_LEN_OFF = 0x1e39c
INNER_CRC_OFF     = 0x1e3a0

# MPS must read STOCK 64 (these are NOT edited; asserted in main()).
MPS_STOCK = [
    ("DMPS0 (device desc bMaxPacketSize0)", 0x5dab3, bytes.fromhex("40")),
    ("EP0HW (FUN_0005a418 movs r1,#0x40)",  0x5a440, bytes.fromhex("4021")),
    ("EP0SW (FUN_0005a7e0 movs r0,#0x40)",  0x5a7f4, bytes.fromhex("4020")),
]

USED_LO, USED_HI = CAVEBU_ADDR, CAVEBU_ADDR + len(CAVEBU_NEW)   # [0x4d71c,0x4d744)


def apply(buf, name, addr, old, new):
    off = addr - BASE
    assert len(old) == len(new), (name, len(old), len(new))
    cur = bytes(buf[off:off + len(old)])
    if cur != old:
        raise SystemExit(f"{name} @{addr:#x}: expected {old.hex()} found {cur.hex()}")
    buf[off:off + len(new)] = new


def cave_scan(img):
    """Full-image branch + 32-bit-word pointer scan over the USED cave range.
    Must find exactly one inbound branch (to the ENTRY) and zero interior hits."""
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
                if t == USED_LO:
                    entry.append(ins.address)
                elif USED_LO < t < USED_HI:
                    interior.append((ins.address, ins.mnemonic, t))
            break
    for off in range(0, len(img) - 3):
        w = struct.unpack_from("<I", img, off)[0]
        if USED_LO <= w < USED_HI:
            ptr.append((BASE + off, w))
    return entry, interior, ptr


def main():
    # keystone cross-check of the hand-encoded thunk
    ks_blob = assemble_thunk()
    assert ks_blob == CAVEBU_NEW, (ks_blob.hex(), CAVEBU_NEW.hex())
    print(f"keystone thunk == hardcoded CAVEBU_NEW ({len(CAVEBU_NEW)}B): OK")

    stock = STAGE0.read_bytes()
    # MPS must be stock 64 before any edit
    for nm, ad, want in MPS_STOCK:
        got = stock[ad - BASE: ad - BASE + len(want)]
        assert got == want, (nm, got.hex(), want.hex())
    print("MPS stock check (pre-edit): device desc=0x40, EP0 config movs #0x40: OK")

    # cave safety proof on the STOCK image (before edits)
    entry, interior, ptr = cave_scan(bytearray(stock))
    print(f"cave scan [0x{USED_LO:x},0x{USED_HI:x}): entry-hits={len(entry)} "
          f"{[hex(a) for a in entry]} interior-hits={len(interior)} ptr-hits={len(ptr)}")
    assert entry == [0x44076] and not interior and not ptr, (entry, interior, ptr)

    img = bytearray(stock)
    for name, addr, old, new in EDITS:
        apply(img, name, addr, old, new)

    # MPS must STILL be stock 64 after all edits (we never touch it)
    for nm, ad, want in MPS_STOCK:
        got = bytes(img[ad - BASE: ad - BASE + len(want)])
        assert got == want, (nm, got.hex(), want.hex())

    code_len, old_crc = struct.unpack_from("<II", img, INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c, hex(code_len)
    # CAVE0/CAVE1 live in the tail pad AFTER the inner CRC region (outer CRC covers
    # them). REDIR, CAVEBU, descriptor bytes, version digit are INSIDE the inner CRC.
    assert (CAVE0_ADDR - BASE) >= code_len and (CAVE1_ADDR - BASE) >= code_len, "tail caves outside inner CRC"
    for nm, ad in (("CAVEBU", CAVEBU_ADDR), ("REDIR", REDIR_ADDR)):
        assert (ad - BASE) < code_len, f"{nm} must be inside inner CRC region"
    assert (CAVEBU_ADDR + len(CAVEBU_NEW) - BASE) <= code_len, "CAVEBU end inside inner CRC"
    new_crc = go4_crc32(img[:code_len])
    struct.pack_into("<I", img, INNER_CRC_OFF, new_crc)
    print(f"inner metadata CRC {old_crc:#010x} -> {new_crc:#010x} (go4crc over [0x40000:0x5e39c))")

    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT / "stage0_patched.bin"
    part.write_bytes(img)
    assert len(img) == STAGE0.stat().st_size

    container = OUT / "Go4_ota_all0640_hid_win6.bin"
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
        for i in range(len(new)):
            if old[i] != new[i]:
                expected.add(addr - BASE + i)
    for i in range(4):
        expected.add(INNER_CRC_OFF + i)

    print("\npartition comparison (win6 vs stock):")
    for p in new_man["partitions"]:
        nb = (rex / f"{p['name']}.bin").read_bytes()
        sb = (stock_rex / f"{p['name']}.bin").read_bytes()
        diff_off = {i for i, (a, b) in enumerate(zip(nb, sb)) if a != b}
        if p["partition_id"] == 1:
            unexpected = diff_off - expected
            print(f"  {p['name']} (id 1): {len(diff_off)} differ; expected {len(expected)}; "
                  f"unexpected {sorted(hex(x) for x in unexpected)}")
            assert not unexpected and diff_off == expected, \
                (sorted(map(hex, diff_off)), sorted(map(hex, expected)))
        else:
            same = hashlib.sha256(nb).hexdigest() == hashlib.sha256(sb).hexdigest()
            print(f"  {p['name']} (id {p['partition_id']}): {'IDENTICAL' if same else 'CHANGED!'}")
            assert same, p["name"]

    print("\ndisassembly of code edits from re-extracted stage0:")
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    data = (OUT / "stage0.bin").read_bytes()
    for name, addr, old, new in EDITS:
        code = data[addr - BASE: addr - BASE + len(new)]
        assert code == new, (name, code.hex(), new.hex())
        if name in ("CAVE0", "DESC", "DTOT", "DNIF", "RPTR", "CAVEBU"):
            print(f"  {name} @{addr:#x}: {code.hex()}  (data/mixed; see dedicated dump)")
            continue
        print(f"  {name} @{addr:#x}:")
        for ins in md.disasm(code, addr):
            print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    print("\nMPS is STOCK 64 (unchanged):")
    for name, addr in (("EP0HW", 0x5a440), ("EP0SW", 0x5a7f4)):
        code = data[addr - BASE: addr - BASE + 2]
        for ins in md.disasm(code, addr):
            print(f"  {name} @{addr:#x}: {ins.bytes.hex()} {ins.mnemonic} {ins.op_str}")
    print(f"  DMPS0 @0x5dab3: bMaxPacketSize0 = {data[0x5dab3-BASE]:#04x} (device desc +7)")
    dd = data[0x5daac-BASE:0x5daac-BASE+18]
    print(f"  device descriptor now: {dd.hex()}")
    assert dd[7] == 0x40, dd[7]
    assert data[0x5a440-BASE:0x5a440-BASE+2] == bytes.fromhex("4021")
    assert data[0x5a7f4-BASE:0x5a7f4-BASE+2] == bytes.fromhex("4020")

    print("\nSPEC-CORRECT bring-up thunk CAVEBU @0x4d71c full disassembly "
          "(arm IRQ -> bounded wait -> fdc4 -> return; NO reconnect):")
    code = data[CAVEBU_ADDR - BASE: CAVEBU_ADDR - BASE + len(CAVEBU_NEW)]
    for ins in md.disasm(code, CAVEBU_ADDR):
        tgt = ""
        if ins.mnemonic in ("bl", "bge", "bne"):
            tgt = "  <- target"
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{tgt}")
    print("    readiness loop: 100 iterations max, ~10ms/iter (movw #0x2710 -> bl 0x5b4d8)")
    print("    => worst-case pump-block from the bounded wait: 100 x ~10ms = ~1s "
          "(breaks early on FUN_0004f4d2()>=2)")
    # Confirm the old ~5s wait path (bl 0x4f43e) and the win3 reconnect are GONE.
    assert b"\x01\xf0\x8e\xfe" not in code, "old bl 0x4f43e still present!"
    assert 0x40048000 not in struct.unpack_from("<%dI" % (len(code)//4), code, 0), \
        "USB controller base literal present -> reconnect not removed!"
    assert b"\x16\x61" not in code and b"\x60\x61" not in code, "reconnect str still present!"
    print("    confirmed: no bl 0x4f43e (~5s wait), no 0x40048000 literal, "
          "no disconnect/reconnect (single clean attach)")
    for ins in md.disasm(data[REDIR_ADDR-BASE:REDIR_ADDR-BASE+4], REDIR_ADDR):
        print(f"    REDIR {ins.address:#07x} -> {ins.op_str}")

    print("\nCAVE1 (HID send) full disassembly + rep_table:")
    c1 = data[CAVE1_ADDR - BASE: CAVE1_ADDR - BASE + 30]
    for ins in md.disasm(c1, CAVE1_ADDR):
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")
    print(f"    rep_table @0x5e3f8 = {data[0x5e3f8-BASE:0x5e3f8-BASE+3].hex()} (VolInc=01 VolDec=02 release=00)")

    print("\nnew HID descriptor block (0x5db34):")
    print("   ", data[DESC_ADDR-BASE:DESC_ADDR-BASE+25].hex(), "(HID if + HID desc + EP)")
    print("    report desc @0x5db4f:", data[REPORT_DESC_ADDR-BASE:REPORT_DESC_ADDR-BASE+27].hex())
    p = 0x5daac - BASE
    while data[p] != 0:
        p += data[p]
    assert p == 0x5dbaf - BASE, hex(p + BASE)
    print(f"    descriptor bLength chain terminates correctly at {hex(p+BASE)} (string table intact)")

    vd = data[EDIT4_ADDR-BASE:EDIT4_ADDR-BASE+2]
    assert vd == EDIT4_NEW
    print(f"\nversion digit EDIT4 @0x56622 = {vd.hex()} -> reports 0.6.4.9")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": "0.6.4.9", "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_hid_win6.bin",
           "note": "LOCAL experimental build usb-parity-hid-win6 (spec-correct USB "
                   "bring-up: EP0 MPS reverted to STOCK 64; bounded ~1s USB-readiness "
                   "wait before the pull-up; single clean attach, no reconnect). NOT "
                   "an official Harman image."}
    (OUT / "Go4_ota_all0640_hid_win6.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print("  wrote config json (version 0.6.4.9) alongside")


if __name__ == "__main__":
    main()
