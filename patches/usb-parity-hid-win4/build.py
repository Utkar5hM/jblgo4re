#!/usr/bin/env python3
"""Offline build of usb-parity-hid-win4 (stage0, STOCK base + ALL win3 edits +
EP0 bMaxPacketSize0 = 8 fix for the Windows first-GET_DESCRIPTOR XACT_ERROR).

GOAL: everything usb-parity-hid-win3 does (CDC->HID consumer-control host volume,
Windows bcdDevice cache-bust, IRQ-enable/USB-ready bring-up gate, and the clean
soft-disconnect -> settle -> soft-reconnect connect-ordering fix that removed the
Linux first-descriptor-read -71), PLUS a fix for the Windows enumeration failure
seen on an xHCI root port at full-speed.

ROOT CAUSE (Windows USB ETW trace, high confidence):
  Windows fails the FIRST GET_DESCRIPTOR(Device) (64-byte IN on EP0) with
  USBD_STATUS_XACT_ERROR (0xC0000011) on every attempt, 0 bytes read. xHCI
  Enable-Slot + Address-Device SUCCEED first (addressing is fine); it is NOT a
  timeout/STALL/NAK, NOT a disconnect, NOT SDEV. The device is full-speed on an
  xHCI root port. Linux enumerates cleanly. Classic cause: EP0 bMaxPacketSize0 =
  0x40 (64) in the device descriptor / hardware mismatches the 8-byte EP0 pipe
  that Windows' xHCI uses for the initial full-speed read -> the device's data
  packet overruns the host pipe -> transaction error. Fix = make EP0 MPS = 8
  consistently (descriptor byte AND the hardware/software EP0 config AND the
  data-stage packetizer).

EP0 MPS TRACE (stage0, full-speed control endpoint, purely software-packetized):
  * Device descriptor bMaxPacketSize0 lives at [stage0] 0x5dab3 (device descriptor
    base 0x5daac, offset +7). Stock = 0x40.
  * EP0 is armed by FUN_0005a7e0: it builds a 4-byte EP-config struct on the stack
    {+0: EP addr (0x80 IN / 0x00 OUT), +1: 0, +2: MPS halfword} and calls the
    generic EP-config FUN_0005a418 twice (IN then OUT). The struct MPS halfword is
    set once by `movs r0,#0x40` at 0x5a7f4 and reused for both calls.
  * FUN_0005a418 has an EP0-SPECIFIC branch (beq 0x5a43e, taken when EP#==0) that
    IGNORES the struct MPS and HARDCODES the EP0 MPS with `movs r1,#0x40` at
    0x5a440, writing it to the per-EP software RAM (base 0x20003240) at:
        [0x200032cc]  (0x20003240+0x8c)  -- EP0 IN  MPS mirror
        [0x20003268]  (0x20003240+0x28)  -- EP0 OUT MPS mirror
    The EP0 branch writes NO controller MMIO (0x40048000) MPS register: EP0 on this
    controller is a software-FIFO control endpoint, so the per-EP RAM MPS IS the
    hardware packet size for EP0.
  * THE PACKETIZER reads MPS from that per-EP RAM, it does NOT hardcode 64:
      - submit FUN_0005a5a4 caps each chunk r7 = min([r8+0x28], len) where
        r8 = 0x20003240 + EP#*0x14, i.e. [0x20003268] for EP0, then writes exactly
        r7 bytes to the FIFO via FUN_00057204 (0x5a606..0x5a616).
      - first descriptor IN packet: FUN_0005a670 @0x5a6e6 `bl 0x5a5a4` (MPS-capped).
      - IN continuation: ISR FUN_000528e8 @0x52972 reads MPS from [r5+0x28]
        (r5=0x20003240 -> 0x20003268), advances the offset by MPS, and re-submits
        via FUN_0005a70c -> b.w 0x5a5a4 (MPS-capped again).
      - OUT continuation: ISR @0x529be reads MPS from [r5+0x8c] -> 0x200032cc.
    The ISR's `cmp r0,#0x8` / `movs r2,#0x8` (0x5294a/0x52950) are the SETUP-packet
    length (SETUP is always 8 bytes irrespective of MPS) and are left untouched.
  CONCLUSION: the packetizer derives the packet size from the EP0 config, so
  setting the EP0 config MPS to 8 (EP0HW) makes every EP0 data packet 8 bytes.
  NO separate packetizer edit is required.

MPS EDITS (all three inside the inner-metadata-CRC region [0x40000:0x5e39c)):
  DMPS0 @0x5dab3 : device descriptor bMaxPacketSize0  0x40 -> 0x08
  EP0HW @0x5a440 : FUN_0005a418 EP0 branch movs r1,#0x40 -> #0x08
                   (sets per-EP RAM EP0 MPS at 0x20003268 + 0x200032cc = 8; drives
                    the submit/ISR packetizer) -- THE EFFECTIVE hardware MPS write
  EP0SW @0x5a7f4 : FUN_0005a7e0 struct MPS movs r0,#0x40 -> #0x08
                   (the struct MPS is IGNORED by FUN_0005a418's EP0 branch, so this
                    is defensive/consistency only; kept so the struct self-describes
                    MPS=8 for any future reader)

RECOVERY WINDOW (Q5): EP0 MPS is used on EVERY USB enumeration, including stock
service mode (which enumerates EP0 the same way) -- that is fine and desired (same
Windows fix applies there). It only affects USB enumeration; it does NOT touch
reset / scatter-load / BLE / the EP config of any non-zero endpoint. A boot with NO
USB cable executes exactly stock code -> BLE/OTA stays alive -> image stays
re-flashable. The change is safe on Linux (Linux already drives EP0 MPS=8 for the
first FS read and then re-reads at the real MPS; returning 8 is spec-correct).

Keeps EVERY win3 edit verbatim (every winfix+HID edit, the REDIR/CAVEBU bring-up
gate + disconnect->settle->reconnect) re-derived from STOCK. The MPS fix is
orthogonal to the reconnect: the reconnect fixed the Linux -71 race, the MPS fix
fixes the Windows XACT_ERROR; both are kept.

Version digit EDIT4 bumped to report 0.6.4.7 (adds r1 immediate 3031 -> 3731).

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
OUT = ROOT / "captures/patch-candidates/usb-parity-hid-win4"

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

# version digit: STOCK '0' -> '7' => reports 0.6.4.7
EDIT4_ADDR = 0x56622
EDIT4_OLD  = bytes.fromhex("3031")   # adds r1,#0x30  (stock version digit '0')
EDIT4_NEW  = bytes.fromhex("3731")   # adds r1,#0x37  => reports 0.6.4.7

# ---------------- Windows cache-bust: bump bcdDevice (kept) -----------------
BCDDEV_ADDR = 0x5dab8
BCDDEV_OLD  = bytes.fromhex("0100")   # bcdDevice 0x0001
BCDDEV_NEW  = bytes.fromhex("0200")   # bcdDevice 0x0002

# ---------------- EP0 bMaxPacketSize0 = 8 (Windows XACT_ERROR fix) ----------
# Device descriptor bMaxPacketSize0 (device desc base 0x5daac, offset +7).
DMPS0_ADDR = 0x5dab3
DMPS0_OLD  = bytes.fromhex("40")      # 64
DMPS0_NEW  = bytes.fromhex("08")      # 8

# FUN_0005a418 EP0 branch: movs r1,#0x40 -> #0x08. Writes per-EP RAM EP0 MPS at
# 0x20003268 (IN-submit + IN-continuation) and 0x200032cc (OUT-continuation).
# EP0-specific (beq 0x5a43e taken only when EP#==0); no other EP is affected.
EP0HW_ADDR = 0x5a440
EP0HW_OLD  = bytes.fromhex("4021")    # movs r1,#0x40
EP0HW_NEW  = bytes.fromhex("0821")    # movs r1,#0x08

# FUN_0005a7e0 struct MPS: movs r0,#0x40 -> #0x08 (struct value, ignored by the
# EP0 branch of FUN_0005a418; defensive/consistency only).
EP0SW_ADDR = 0x5a7f4
EP0SW_OLD  = bytes.fromhex("4020")    # movs r0,#0x40
EP0SW_NEW  = bytes.fromhex("0820")    # movs r0,#0x08

# ---------------- HID descriptor edits (verbatim from win3) -----------------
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
REPORT_DESC_ADDR = 0x5db4f                  # must match literal written at RPTR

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

# ---------------- win2 REDIR (verbatim) -------------------------------------
REDIR_ADDR = 0x4f974
REDIR_OLD  = bytes.fromhex("00f026fa")   # bl 0x4fdc4
REDIR_NEW  = bytes.fromhex("fdf7d2fe")   # bl 0x4d71c  (keystone-verified)

# ---------------- bring-up + connect-ordering thunk (win3, 44B) -------------
CAVEBU_ADDR = 0x4d71c
CAVEBU_OLD  = bytes.fromhex(
    "2de9fc5f0746e7a10cf016f9002878d0e7a138460cf010f9"
    "4ff00709002871d0e6a138460cf008f96ff02f0b")        # 44B stock parser prologue
CAVEBU_NEW  = bytes.fromhex(
    "10b501f08efe02f04ffb074c616821f040016160"
    "42f210700df0d0fe616841f04001616010bd000000800440")  # keystone-verified
assert len(CAVEBU_NEW) == len(CAVEBU_OLD) == 44, (len(CAVEBU_NEW), len(CAVEBU_OLD))

EDITS = [
    ("HOOK",   HOOK_ADDR,   HOOK_OLD,   HOOK_NEW),
    ("CAVE0",  CAVE0_ADDR,  CAVE0_OLD,  CAVE0_NEW),
    ("EDIT1",  EDIT1_ADDR,  EDIT1_OLD,  EDIT1_NEW),
    ("EDIT4",  EDIT4_ADDR,  EDIT4_OLD,  EDIT4_NEW),
    ("BCDDEV", BCDDEV_ADDR, BCDDEV_OLD, BCDDEV_NEW),
    ("DMPS0",  DMPS0_ADDR,  DMPS0_OLD,  DMPS0_NEW),   # EP0 MPS -- descriptor byte
    ("EP0HW",  EP0HW_ADDR,  EP0HW_OLD,  EP0HW_NEW),   # EP0 MPS -- effective hw/RAM
    ("EP0SW",  EP0SW_ADDR,  EP0SW_OLD,  EP0SW_NEW),   # EP0 MPS -- struct (defensive)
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


def apply(buf, name, addr, old, new):
    off = addr - BASE
    assert len(old) == len(new), (name, len(old), len(new))
    cur = bytes(buf[off:off + len(old)])
    if cur != old:
        raise SystemExit(f"{name} @{addr:#x}: expected {old.hex()} found {cur.hex()}")
    buf[off:off + len(new)] = new


def main():
    img = bytearray(STAGE0.read_bytes())
    for name, addr, old, new in EDITS:
        apply(img, name, addr, old, new)

    code_len, old_crc = struct.unpack_from("<II", img, INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c, hex(code_len)
    # CAVE0/CAVE1 are in the tail pad AFTER the inner CRC region (outer CRC covers
    # them). All code/value edits (REDIR, CAVEBU, DMPS0, EP0HW, EP0SW, descriptor
    # bytes, version digit) are INSIDE the inner CRC region -- intentional.
    assert (CAVE0_ADDR - BASE) >= code_len and (CAVE1_ADDR - BASE) >= code_len, "tail caves outside inner CRC"
    for nm, ad in (("CAVEBU", CAVEBU_ADDR), ("REDIR", REDIR_ADDR),
                   ("DMPS0", DMPS0_ADDR), ("EP0HW", EP0HW_ADDR), ("EP0SW", EP0SW_ADDR)):
        assert (ad - BASE) < code_len, f"{nm} must be inside inner CRC region"
    assert (CAVEBU_ADDR + len(CAVEBU_NEW) - BASE) < code_len, "CAVEBU end inside inner CRC"
    new_crc = go4_crc32(img[:code_len])
    struct.pack_into("<I", img, INNER_CRC_OFF, new_crc)
    print(f"inner metadata CRC {old_crc:#010x} -> {new_crc:#010x} (go4crc over [0x40000:0x5e39c))")

    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT / "stage0_patched.bin"
    part.write_bytes(img)
    assert len(img) == STAGE0.stat().st_size

    container = OUT / "Go4_ota_all0640_hid_win4.bin"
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

    print("\npartition comparison (win4 vs stock):")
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
        if name in ("CAVE0", "DESC", "DTOT", "DNIF", "RPTR", "CAVEBU", "DMPS0"):
            print(f"  {name} @{addr:#x}: {code.hex()}  (data/mixed; see dedicated dump)")
            continue
        print(f"  {name} @{addr:#x}:")
        for ins in md.disasm(code, addr):
            print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    print("\nEP0 MPS edits (disassembled in context):")
    for name, addr in (("EP0HW", EP0HW_ADDR), ("EP0SW", EP0SW_ADDR)):
        code = data[addr - BASE: addr - BASE + 2]
        for ins in md.disasm(code, addr):
            print(f"  {name} @{addr:#x}: {ins.bytes.hex()} {ins.mnemonic} {ins.op_str}")
    print(f"  DMPS0 @0x5dab3: bMaxPacketSize0 = {data[0x5dab3-BASE]:#04x} (device desc +7)")
    dd = data[0x5daac-BASE:0x5daac-BASE+18]
    print(f"  device descriptor now: {dd.hex()}")
    assert dd[7] == 0x08, dd[7]

    print("\nbring-up+reconnect thunk CAVEBU @0x4d71c full disassembly:")
    code = data[CAVEBU_ADDR - BASE: CAVEBU_ADDR - BASE + 40]   # 38B code + align
    for ins in md.disasm(code, CAVEBU_ADDR):
        tgt = ""
        if ins.mnemonic == "bl":
            tgt = "  <- branch target (must be instruction boundary)"
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{tgt}")
    lit = struct.unpack_from("<I", data, 0x4d744 - BASE)[0]
    print(f"    literal @0x4d744 = {lit:#010x} (USB controller base; must be 0x40048000)")
    assert lit == 0x40048000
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

    # version digit check
    vd = data[EDIT4_ADDR-BASE:EDIT4_ADDR-BASE+2]
    assert vd == EDIT4_NEW
    print(f"\nversion digit EDIT4 @0x56622 = {vd.hex()} -> reports 0.6.4.7")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": "0.6.4.7", "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_hid_win4.bin",
           "note": "LOCAL experimental build usb-parity-hid-win4 (win3 + EP0 "
                   "bMaxPacketSize0 = 8 fix for the Windows first-GET_DESCRIPTOR "
                   "XACT_ERROR on an xHCI full-speed port). NOT an official Harman "
                   "image."}
    (OUT / "Go4_ota_all0640_hid_win4.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print("  wrote config json (version 0.6.4.7) alongside")


if __name__ == "__main__":
    main()
