#!/usr/bin/env python3
"""Offline build of usb-parity-hid-win5 (stage0, STOCK base).

win5 = win4 (CDC->HID consumer-control host volume + Windows bcdDevice cache-bust
+ EP0 bMaxPacketSize0 = 8 Windows XACT_ERROR fix + plan-a-min plug->0x806 + EQ
resend) **with the multi-second bring-up WAIT REMOVED** to fix a critical
regression.

CRITICAL REGRESSION FIXED
-------------------------
win2/win3/win4 routed the normal-boot USB-start (0x806) handler (FUN_0004f7c8)
through a bring-up thunk whose first call was `bl FUN_0004f43e`.  FUN_0004f43e:
  (a) if FUN_0004f4d2()==1, arms USB IRQ #7 via FUN_000453fc(0,7,10)
      (-> *(*0x20000630+0x34)+4 |= 1<<7); this is what lets the EP0 ISR
      FUN_000528e8 service the first SETUP and FIXED the Linux -71
      "device not responding to setup address"; THEN
  (b) BLOCKS up to ~5 s: `movw r7,#0x2710 (10000) ; mov.w r6,#0x1f4 (500)` then a
      loop of `bl 0x5b4d8` (~10 ms settle) until FUN_0004f4d2() >= 2, max 500x.
The 0x806 handler runs in the shared message-pump task that ALSO services the
physical buttons (Power/BT/Vol), so (b) froze the buttons for up to ~5 s on every
cable plug in normal mode (live-confirmed: buttons dead, only BLE/OTA survived;
recovered by flashing plan-a-min, which has NO f43e block).

THE FIX: keep (a), drop (b).  The new thunk calls the IRQ-enable primitive
FUN_000453fc(0,7,10) DIRECTLY (just NVIC/controller mask writes, returns at once)
instead of going through FUN_0004f43e, so IRQ #7 is armed WITHOUT the wait-for-
ready loop.  No multi-second wait, no FUN_0004f4d2 poll.

FUN_000453fc PROTOTYPE (from FUN_0004f43e's own call site @0x4f454..0x4f45a):
    0x4f454  mov r2,r4   ; r4 was movs r4,#0xa  -> r2 = 0xa  (priority/arg3)
    0x4f456  movs r1,#7                          -> r1 = 7    (IRQ number, USB)
    0x4f458  movs r0,#0                          -> r0 = 0    (controller/unit)
    0x4f45a  bl 0x453fc                          -> FUN_000453fc(0, 7, 0xa)
FUN_000453fc @[stage0]0x453fc validates r0<6 and r1<0x80, indexes the per-unit
NVIC/controller block, and sets the enable + priority for IRQ r1; returns r0=0 on
success.  No wait, no delay, no FUN_0004f4d2.  Calling it stand-alone arms IRQ #7
exactly as f43e's path (a) does, so the EP0 ISR services the first SETUP and the
-71 does NOT recur.  (The one thing f43e's (a) added was a FUN_0004f4d2()==1 gate
before arming; arming the NVIC line unconditionally is harmless -- the ISR cannot
fire until real USB bus activity occurs, which only happens once the connect edge
below asserts the pull-up -- and it removes any dependency on PHY state at the
moment the pump dispatches 0x806.)

KEPT from win3: the clean soft-disconnect -> ~10 ms settle -> soft-reconnect
single-connect edge.  It was live-validated in win3 to make Linux enumerate the
first device-descriptor read first try (removed the -71 retry), and it costs only
~10 ms (one `bl 0x5b4d8` with r0=0x2710 -- the exact primitive and count f43e used
per loop iteration, 490x of which was its ~5 s budget).  Kept because it
meaningfully helps the clean connect edge and is well within the "tens of ms"
budget.  Everything else (f43e's 500x wait) is dropped.

NON-BLOCKING BRING-UP THUNK (CAVEBU @0x4d71c, 44B code + 4B literal = 48B):
    0x4d71c  push {r4,lr}
    0x4d71e  movs r0,#0          ; FUN_000453fc arg1 (unit 0)
    0x4d720  movs r1,#7          ; arg2 (USB IRQ #7)
    0x4d722  movs r2,#0xa        ; arg3 (priority 0xa) -- same as f43e's (0,7,0xa)
    0x4d724  bl 0x453fc          ; ARM USB IRQ #7, NON-BLOCKING (no f43e wait)
    0x4d728  bl 0x4fdc4          ; FUN_0004fdc4 USB bring-up (desc ptr+EP0/EP arm+
                                 ;   connect+stream IPC) -- stock, same as plan-a-min
    0x4d72c  ldr r4,[pc,#0x18]   ; r4 = 0x40048000 (USB controller base)
    0x4d72e  ldr r1,[r4,#4]
    0x4d730  bic r1,r1,#0x40     ; SOFT-DISCONNECT (drop D+ pull-up)
    0x4d734  str r1,[r4,#4]
    0x4d736  movw r0,#0x2710     ; 10000 ~ 10 ms
    0x4d73a  bl 0x5b4d8          ; thunk_FUN_0004a428 settle delay
    0x4d73e  ldr r1,[r4,#4]
    0x4d740  orr r1,r1,#0x40     ; SOFT-RECONNECT (fresh connect edge, strictly last)
    0x4d744  str r1,[r4,#4]
    0x4d746  pop {r4,pc}
    0x4d748  .word 0x40048000    ; literal pool (4-aligned)

MAX TIME IN THE 0x806 HANDLER (pump/button task):
  - IRQ arm (FUN_000453fc): a handful of register writes, O(1), ~microseconds.
  - FUN_0004fdc4: a bounded handshake (loop FUN_0004fc88 <=20x until it returns 0)
    + descriptor-ptr install + EP0/EP arm + connect + two IPC posts to main. This
    is the STOCK bring-up; it is exactly what plan-a-min runs on 0x806 and did NOT
    wedge the buttons (user-confirmed healthy). When main is alive (normal boot)
    the IPC handshake acks in ~ms. (Worst case is a stock 5000 ms IPC receive
    timeout inside FUN_0004fc88 that only triggers if the main core never answers
    -- that is inherited stock behaviour on ANY 0x806 path, present in plan-a-min
    too, and not introduced by this patch.)
  - ~10 ms settle (one bl 0x5b4d8, r0=0x2710).
  => Patch-INTRODUCED blocking over the proven-safe plan-a-min 0x806 path is the
     ~10 ms settle only. Total realistic worst case = a few ms (fdc4, main alive)
     + ~10 ms = a few tens of ms. No multi-second wait, no wait-for-ready loop.
     SAFE for the pump/button task.

CAVE (verified-dead CDC region): the thunk lives at 0x4d71c, the prologue of the
AT-command parser FUN_0004d71c (1630 B, 0x4d71c..0x4dd7a). In the no-CDC HID build
the parser is UNREACHABLE: a fresh full-image capstone branch + 32-bit-word
pointer scan over the USED range [0x4d71c,0x4d750) finds EXACTLY ONE inbound hit
-- `bl 0x4d71c` @0x44076 to the ENTRY, inside the dead "App USB Transmit" CDC task
(0x44044) that first blocks forever on a 60-byte read of the removed CDC EP 0x04
OUT ring -- and ZERO branches or word pointers into any interior byte. The 48-byte
thunk is wholly inside that dead function; 0x4d71c is INSIDE the inner-metadata-CRC
region [0x40000:0x5e39c), so the recomputed inner go4 CRC covers it.

Version digit EDIT4 bumped to report 0.6.4.8 (adds r1 immediate 3031 -> 3831).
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
OUT = ROOT / "captures/patch-candidates/usb-parity-hid-win5"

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

# version digit: STOCK '0' -> '8' => reports 0.6.4.8
EDIT4_ADDR = 0x56622
EDIT4_OLD  = bytes.fromhex("3031")   # adds r1,#0x30  (stock version digit '0')
EDIT4_NEW  = bytes.fromhex("3831")   # adds r1,#0x38  => reports 0.6.4.8

# ---------------- Windows cache-bust: bump bcdDevice (kept) -----------------
BCDDEV_ADDR = 0x5dab8
BCDDEV_OLD  = bytes.fromhex("0100")   # bcdDevice 0x0001
BCDDEV_NEW  = bytes.fromhex("0200")   # bcdDevice 0x0002

# ---------------- EP0 bMaxPacketSize0 = 8 (Windows XACT_ERROR fix, win4) -----
DMPS0_ADDR = 0x5dab3
DMPS0_OLD  = bytes.fromhex("40")      # 64
DMPS0_NEW  = bytes.fromhex("08")      # 8

EP0HW_ADDR = 0x5a440
EP0HW_OLD  = bytes.fromhex("4021")    # movs r1,#0x40
EP0HW_NEW  = bytes.fromhex("0821")    # movs r1,#0x08

EP0SW_ADDR = 0x5a7f4
EP0SW_OLD  = bytes.fromhex("4020")    # movs r0,#0x40
EP0SW_NEW  = bytes.fromhex("0820")    # movs r0,#0x08

# ---------------- HID descriptor edits (verbatim from win4) -----------------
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

# ---------------- NON-BLOCKING bring-up thunk (win5, 48B) -------------------
# Assembled by keystone below and cross-checked against this literal.
CAVEBU_ADDR = 0x4d71c
CAVEBU_OLD  = bytes.fromhex(
    "2de9fc5f0746e7a10cf016f9002878d0e7a138460cf010f9"
    "4ff00709002871d0e6a138460cf008f96ff02f0b00286ad0")   # 48B stock parser bytes
CAVEBU_ASM = """
push {r4,lr}
movs r0,#0
movs r1,#7
movs r2,#0xa
bl #0x453fc
bl #0x4fdc4
ldr r4,[pc,#0x18]
ldr r1,[r4,#4]
bic r1,r1,#0x40
str r1,[r4,#4]
movw r0,#0x2710
bl #0x5b4d8
ldr r1,[r4,#4]
orr r1,r1,#0x40
str r1,[r4,#4]
pop {r4,pc}
"""


def assemble_thunk():
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code, _ = ks.asm(CAVEBU_ASM, CAVEBU_ADDR)
    code = bytes(code)
    assert len(code) == 44, len(code)
    lit_addr = CAVEBU_ADDR + len(code)
    assert lit_addr % 4 == 0, hex(lit_addr)       # literal must be 4-aligned
    return code + struct.pack("<I", 0x40048000)


CAVEBU_NEW = bytes.fromhex(
    "10b5002007210a22f7f76afe02f04cfb064c616821f04001616042f210700df0cdfe"
    "616841f04001616010bd00800440")
assert len(CAVEBU_NEW) == len(CAVEBU_OLD) == 48, (len(CAVEBU_NEW), len(CAVEBU_OLD))

EDITS = [
    ("HOOK",   HOOK_ADDR,   HOOK_OLD,   HOOK_NEW),
    ("CAVE0",  CAVE0_ADDR,  CAVE0_OLD,  CAVE0_NEW),
    ("EDIT1",  EDIT1_ADDR,  EDIT1_OLD,  EDIT1_NEW),
    ("EDIT4",  EDIT4_ADDR,  EDIT4_OLD,  EDIT4_NEW),
    ("BCDDEV", BCDDEV_ADDR, BCDDEV_OLD, BCDDEV_NEW),
    ("DMPS0",  DMPS0_ADDR,  DMPS0_OLD,  DMPS0_NEW),
    ("EP0HW",  EP0HW_ADDR,  EP0HW_OLD,  EP0HW_NEW),
    ("EP0SW",  EP0SW_ADDR,  EP0SW_OLD,  EP0SW_NEW),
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

USED_LO, USED_HI = CAVEBU_ADDR, CAVEBU_ADDR + len(CAVEBU_NEW)   # [0x4d71c,0x4d74c)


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
    # cave safety proof on the STOCK image (before edits)
    entry, interior, ptr = cave_scan(bytearray(stock))
    print(f"cave scan [0x{USED_LO:x},0x{USED_HI:x}): entry-hits={len(entry)} "
          f"{[hex(a) for a in entry]} interior-hits={len(interior)} ptr-hits={len(ptr)}")
    assert entry == [0x44076] and not interior and not ptr, (entry, interior, ptr)

    img = bytearray(stock)
    for name, addr, old, new in EDITS:
        apply(img, name, addr, old, new)

    code_len, old_crc = struct.unpack_from("<II", img, INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c, hex(code_len)
    # CAVE0/CAVE1 live in the tail pad AFTER the inner CRC region (outer CRC covers
    # them). Every code/value edit (REDIR, CAVEBU, DMPS0, EP0HW, EP0SW, descriptor
    # bytes, version digit) is INSIDE the inner CRC region -- intentional.
    assert (CAVE0_ADDR - BASE) >= code_len and (CAVE1_ADDR - BASE) >= code_len, "tail caves outside inner CRC"
    for nm, ad in (("CAVEBU", CAVEBU_ADDR), ("REDIR", REDIR_ADDR),
                   ("DMPS0", DMPS0_ADDR), ("EP0HW", EP0HW_ADDR), ("EP0SW", EP0SW_ADDR)):
        assert (ad - BASE) < code_len, f"{nm} must be inside inner CRC region"
    assert (CAVEBU_ADDR + len(CAVEBU_NEW) - BASE) <= code_len, "CAVEBU end inside inner CRC"
    new_crc = go4_crc32(img[:code_len])
    struct.pack_into("<I", img, INNER_CRC_OFF, new_crc)
    print(f"inner metadata CRC {old_crc:#010x} -> {new_crc:#010x} (go4crc over [0x40000:0x5e39c))")

    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT / "stage0_patched.bin"
    part.write_bytes(img)
    assert len(img) == STAGE0.stat().st_size

    container = OUT / "Go4_ota_all0640_hid_win5.bin"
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

    print("\npartition comparison (win5 vs stock):")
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

    print("\nNON-BLOCKING bring-up thunk CAVEBU @0x4d71c full disassembly:")
    code = data[CAVEBU_ADDR - BASE: CAVEBU_ADDR - BASE + 44]   # 44B code (literal after)
    for ins in md.disasm(code, CAVEBU_ADDR):
        tgt = ""
        if ins.mnemonic == "bl":
            tgt = "  <- branch target (function entry / instruction boundary)"
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{tgt}")
    lit = struct.unpack_from("<I", data, 0x4d748 - BASE)[0]
    print(f"    literal @0x4d748 = {lit:#010x} (USB controller base; must be 0x40048000)")
    assert lit == 0x40048000
    # confirm the wedge (bl 0x4f43e) and any FUN_0004f4d2 poll are GONE from the thunk
    assert b"\x01\xf0\x8e\xfe" not in code, "old bl 0x4f43e still present!"
    print("    confirmed: bl 0x4f43e (the ~5s wait path) is REMOVED; IRQ#7 armed via "
          "direct bl 0x453fc; no FUN_0004f4d2 poll")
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
    print(f"\nversion digit EDIT4 @0x56622 = {vd.hex()} -> reports 0.6.4.8")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": "0.6.4.8", "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_hid_win5.bin",
           "note": "LOCAL experimental build usb-parity-hid-win5 (win4 feature set "
                   "with the multi-second FUN_0004f43e bring-up wait REMOVED: 0x806 "
                   "handler now arms USB IRQ#7 directly via FUN_000453fc and never "
                   "blocks the pump/button task). NOT an official Harman image."}
    (OUT / "Go4_ota_all0640_hid_win5.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print("  wrote config json (version 0.6.4.8) alongside")


if __name__ == "__main__":
    main()
