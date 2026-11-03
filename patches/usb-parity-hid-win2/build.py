#!/usr/bin/env python3
"""Offline build of usb-parity-hid-win2 (stage0, STOCK base + winfix + bring-up fix).

GOAL: everything usb-parity-hid-winfix does (CDC->HID consumer-control so the
physical Vol+/Vol- move the HOST system volume; bcdDevice bump to defeat the
Windows descriptor cache), PLUS a fix for a USB enumeration race.

ROOT CAUSE (confirmed static + live Linux dmesg):
  Normal-boot USB brings the device up via router FUN_0004f7c8 case 0x806, which
  calls FUN_0004fdc4() BARE. Stock SERVICE mode handles the same 0x806 in
  FUN_00059e32 as: FUN_0004f43e(); FUN_00051424(); FUN_0004fdc4(); FUN_0004f278();
  The skipped FUN_0004f43e() enables USB IRQ #7 (FUN_000453fc(0,7,0xa)) and then
  blocks up to ~5 s until the USB engine is ready (FUN_0004f4d2() state >= 2).
  Without it the device connects before EP0's IRQ7-driven ISR (FUN_000528e8) is
  live, so the host's first SETUP / GET_DESCRIPTOR(Device) / SET_ADDRESS goes
  unanswered -> Linux retries (error -71) and Windows gives up.

THE FIX (Branch A, minimal/surgical):
  Redirect the lone `bl FUN_0004fdc4` in the 0x806 handler (at [stage0] 0x4f974)
  to a 12-byte cave thunk:
      push {lr}; bl FUN_0004f43e; bl FUN_0004fdc4; pop {pc}
  i.e. run the IRQ-enable + USB-ready gate BEFORE the stream/descriptor setup.

  51424 and 4f278 are DELIBERATELY NOT included (see "Inclusion decision" below).

CONTEXT TOLERATES THE ~5 s BLOCK:
  FUN_0004f7c8 is NOT an ISR. It is registered as the handler for message
  id 0x110001 in the software dispatch table at [stage0] 0x5e138 (entry
  {link 0x5d254, id 0x110001, handler 0x4f7c9}); it runs in the message-pump
  task, the same context in which stock FUN_00059e32 already runs the identical
  blocking FUN_0004f43e for the same 0x806 event. The USB state that f43e polls
  (FUN_0004f4d2 >= 2) is advanced by the IRQ7 ISR f43e just enabled, which runs
  in interrupt context independent of the blocked task -> no deadlock.

CAVE (verified-dead CDC region, option 2 -- option 1 did not fit):
  The stage0 tail 0xFF pad is full: 0x5e3a4..0x5e3b8 (option 1) is occupied by
  trailer metadata (NOT 0xFF), and 0x5e3b8..0x5e3fc is consumed by winfix CAVE0
  (32B) + CAVE1 (35B), leaving only ~1 byte. So the 12-byte thunk goes into the
  prologue of the AT-command parser FUN_0004d71c at 0x4d71c, a VERIFIED-DEAD
  region in the no-CDC HID build:
    * FUN_0004d71c's ONLY inbound branch anywhere in the image is `bl 0x4d71c`
      at 0x44076 (full-image capstone branch scan; no data pointer to it exists;
      Ghidra never recognised 0x44044 as a function, which is why the index
      shows "0 callers").
    * 0x44076 lives in the "App USB Transmit" task loop at 0x44044: it memsets a
      60-byte buffer, reads 60 bytes ONE AT A TIME from the CDC EP 0x04 OUT ring
      via bl 0x4a6e4 (0x44062 loop), and only then calls the parser at 0x44076.
    * The HID build removes the CDC interface and EP 0x04 OUT from the config
      descriptor, so the host can never feed that ring; the read blocks forever
      and 0x44076 is never reached -> FUN_0004d71c is never entered.
    * No branch targets any address in [0x4d71c,0x4d800) except the entry 0x4d71c
      itself, so overwriting the 12-byte prologue cannot split a live path.
  0x4d71c is INSIDE the inner-metadata-CRC region [0x40000:0x5e39c), so the inner
  go4 CRC (recomputed below) covers it.

RECOVERY WINDOW (Q5): every changed byte is on a USB-plug / USB-enumeration path
(the 0x806 handler redirect, the bring-up thunk, the HID descriptor + request
handler, the Vol+- router) or value-only (bcdDevice, version digit, inner CRC).
NONE is on reset / scatter-load / BLE-init. A boot with NO USB cable executes
exactly stock code -> BLE/OTA stays alive -> image stays re-flashable. The
bring-up thunk only runs when message 0x806 is dispatched, which only happens on
USB host attach (posted by winfix CAVE0's plug hook).

Edits (all asserted against the STOCK image):
  --- plan-a-min / winfix base (verbatim, except EDIT4 digit) ---
  HOOK   @0x59428 : mov.w r0,#0xc00 -> bl 0x5e3b8 (USB-plug hook)
  CAVE0  @0x5e3b8 : 32B plan-a-min cave (post 0x806 on normal-boot plug)
  EDIT1  @0x4f278 : USB-start thunk also resends stored EQ (bl 0x43184)
  EDIT4  @0x56622 : adds r1,#0x30 -> #0x35  => reports 0.6.4.5 (proof-of-apply)
  BCDDEV @0x5dab8 : bcdDevice 0x0001 -> 0x0002 (defeat Windows cache)
  DESC   @0x5db34 : CDC block (59B) -> HID interface+desc+int-IN EP + report desc
  DTOT   @0x5dac0 : config wTotalLength 0x00b1 -> 0x008f
  DNIF   @0x5dac2 : config bNumInterfaces 4 -> 3
  RPTR   @0x5ac94 : std-if handler literal 0x20000558 -> 0x5db4f (&report desc)
  RGET   @0x5ac58 : std-if GET_DESCRIPTOR(0x22) body -> return (&report desc, 27)
  RHOOK  @0x4f8d6 : Vol+- router bl 0x4f510 -> bl 0x5e3d8 (HID-send cave)
  CAVE1  @0x5e3d8 : 35B HID-send cave
  --- bring-up race fix (new) ---
  REDIR  @0x4f974 : bl 0x4fdc4 -> bl 0x4d71c (into bring-up thunk)
  CAVEBU @0x4d71c : 12B thunk push{lr};bl 0x4f43e;bl 0x4fdc4;pop{pc}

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
OUT = ROOT / "captures/patch-candidates/usb-parity-hid-win2"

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

EDIT4_ADDR = 0x56622
EDIT4_OLD  = bytes.fromhex("3031")   # adds r1,#0x30  (stock version digit '0')
EDIT4_NEW  = bytes.fromhex("3531")   # adds r1,#0x35  => reports 0.6.4.5

# ---------------- Windows cache-bust: bump bcdDevice (kept) -----------------
BCDDEV_ADDR = 0x5dab8
BCDDEV_OLD  = bytes.fromhex("0100")   # bcdDevice 0x0001
BCDDEV_NEW  = bytes.fromhex("0200")   # bcdDevice 0x0002

# ---------------- HID descriptor edits (verbatim from winfix) ---------------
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

# ---------------- bring-up race fix (NEW) -----------------------------------
# Redirect the lone `bl 0x4fdc4` in the 0x806 handler to the bring-up thunk.
REDIR_ADDR = 0x4f974
REDIR_OLD  = bytes.fromhex("00f026fa")   # bl 0x4fdc4
REDIR_NEW  = bytes.fromhex("fdf7d2fe")   # bl 0x4d71c  (keystone-verified)

# 12-byte thunk in the dead AT-parser prologue at 0x4d71c:
#   push {lr}; bl 0x4f43e; bl 0x4fdc4; pop {pc}
CAVEBU_ADDR = 0x4d71c
CAVEBU_OLD  = bytes.fromhex("2de9fc5f0746e7a10cf016f9")   # parser push.w + mov + adr + bl
CAVEBU_NEW  = bytes.fromhex("00b501f08efe02f04ffb00bd")    # keystone-verified
assert len(CAVEBU_NEW) == len(CAVEBU_OLD) == 12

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
    # them). REDIR (0x4f974) and CAVEBU (0x4d71c) are INSIDE the inner CRC region
    # (inner CRC covers them) -- intentional; both are code edits in XIP flash.
    assert (CAVE0_ADDR - BASE) >= code_len and (CAVE1_ADDR - BASE) >= code_len, "tail caves outside inner CRC"
    assert (CAVEBU_ADDR - BASE) < code_len and (REDIR_ADDR - BASE) < code_len, "bring-up edits inside inner CRC"
    new_crc = go4_crc32(img[:code_len])
    struct.pack_into("<I", img, INNER_CRC_OFF, new_crc)
    print(f"inner metadata CRC {old_crc:#010x} -> {new_crc:#010x} (go4crc over [0x40000:0x5e39c))")

    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT / "stage0_patched.bin"
    part.write_bytes(img)
    assert len(img) == STAGE0.stat().st_size

    container = OUT / "Go4_ota_all0640_hid_win2.bin"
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

    print("\npartition comparison (win2 vs stock):")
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
        if name in ("CAVE0", "DESC", "DTOT", "DNIF", "RPTR"):
            print(f"  {name} @{addr:#x}: {code.hex()}  (data; not disassembled)")
            continue
        print(f"  {name} @{addr:#x}:")
        for ins in md.disasm(code, addr):
            print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    print("\nbring-up thunk CAVEBU @0x4d71c branch targets (must land on existing code):")
    for ins in md.disasm(data[CAVEBU_ADDR-BASE:CAVEBU_ADDR-BASE+12], CAVEBU_ADDR):
        if ins.mnemonic == "bl":
            print(f"    {ins.address:#07x} -> {ins.op_str}")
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
    print(f"\nversion digit EDIT4 @0x56622 = {vd.hex()} -> reports 0.6.4.5")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": "0.6.4.5", "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_hid_win2.bin",
           "note": "LOCAL experimental build usb-parity-hid-win2 (winfix + USB "
                   "enumeration bring-up race fix). NOT an official Harman image."}
    (OUT / "Go4_ota_all0640_hid_win2.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print("  wrote config json (version 0.6.4.5) alongside")


if __name__ == "__main__":
    main()
