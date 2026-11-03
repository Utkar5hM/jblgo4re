#!/usr/bin/env python3
"""Offline build of usb-parity-hid-win3 (stage0, STOCK base + ALL win2 edits +
connect-ordering fix).

GOAL: everything usb-parity-hid-win2 does (CDC->HID consumer-control host volume,
Windows bcdDevice cache-bust, and the IRQ-enable/USB-ready bring-up gate that
killed the SET_ADDRESS failures, "invalid context state", port power-cycle and
~12s re-enumeration), PLUS a fix for the RESIDUAL first-device-descriptor-read
race that still produces 2x `device descriptor read/64, error -71` (Linux retries
and succeeds; Windows gives up -> "Device Descriptor Request Failed").

RESIDUAL RACE (static trace; live Linux dmesg = 2x -71 then success):
  Normal-boot USB comes up via router FUN_0004f7c8 case 0x806, redirected (win2
  REDIR @0x4f974) into the bring-up thunk CAVEBU, which runs:
      FUN_0004f43e()   ; enable USB IRQ#7 + block until FUN_0004f4d2()>=2 (PHY ready)
      FUN_0004fdc4()   ; descriptor-ptr install + EP0/EP arm + CONNECT + stream setup
  The soft-connect / D+ pull-up is the LAST MMIO write of the shared connect
  function FUN_00059c48 (tail of FUN_0005aa3c, reached from FUN_0004fdc4 step 3
  FUN_0005a098):
      [0x40048000+0x4] &= ~0x20          (59c58)
      [0x40048000+0x24] = 0              (59c5e)
      [0x40048000+0x0]  = 0  (FADDR)     (59c60)
      [0x40048000+0xa0] |= 1             (59c62)
      [0x40048000+0x1c] = 5              (59c70)
      [0x40048000+0x10] = 1              (59c74)
      [0x40048000+0x14] = 0  (irq-mask)  (59c76)
      [0x40048000+0x4]  |= 0x40  <<== SOFT-CONNECT / D+ PULL-UP, 59c78-59c7e
  So connect is correctly last *within FUN_00059c48*, and win2 already enables
  IRQ#7 and the descriptor pointer (FUN_0005a114, 0x20000598+0x18) BEFORE it.
  BUT FUN_0004fdc4 is NOT finished when connect fires: after FUN_0005a098 it still
  runs FUN_0005a19c (install class/ctrl handler ptr at +0x14), *(DAT+0xc)=0,
  FUN_0004fd4c (IPC cmd 7 to main) and FUN_0004fe2c (IPC cmd 2 to main). And EP0's
  RAM is only fully armed by the IRQ7 ISR (FUN_000528e8 -> EP0 init FUN_0005a7e0)
  in response to the host's bus-reset that the pull-up triggers. A fast host
  (Windows xHCI) issues GET_DESCRIPTOR(Device) right after reset, before the
  device's reset-ISR has armed EP0 -> first read NAK/abort -> -71.

THE FIX (Branch b -- clean disconnect -> settle -> reconnect, thunk-local):
  The connect bit is asserted inside the SHARED FUN_00059c48, which also serves
  stock service mode (FUN_00059e32 path) and must stay byte-identical. So rather
  than split the shared function, the normal-boot thunk re-drives a FRESH connect
  edge AFTER FUN_0004fdc4 has fully returned (descriptor ptr set + EP0/EP armed +
  IRQ#7 enabled + stream IPC done). Appended to the thunk:
      ldr  r4, =0x40048000
      ldr  r1, [r4, #4]; bic r1,r1,#0x40; str r1,[r4,#4]   ; soft-DISCONNECT
      movw r0, #0x2710 ; bl 0x5b4d8                          ; ~10ms settle
      ldr  r1, [r4, #4]; orr r1,r1,#0x40; str r1,[r4,#4]     ; soft-RECONNECT
  This makes the host-OBSERVABLE connect edge happen strictly last, against a
  device whose EP0 + descriptors + interrupts are all ready, so the first
  GET_DESCRIPTOR(Device) lands on an armed EP0.
  - The toggled bit (0x40 at [0x40048000+0x4]) is exactly the bit stock asserts as
    its final connect write (59c7a `orr r1,r1,#0x40`), so this matches stock style.
  - The settle uses the SAME delay primitive f43e uses: thunk_FUN_0004a428
    (0x5b4d8); f43e loops it ~490x for its ~5s budget, so count 0x2710(10000) ~ 10ms.
  - r4 holds the base across the bl (AAPCS callee-saved; f43e/fdc4/5b4d8 preserve it).

WHY NOT (a) reorder in FUN_0005aa3c / FUN_00059c48: the connect bit lives in the
SHARED connect function also used by stock service mode; splitting it there would
either break service-mode connect or require re-adding connect in the service
caller too (extra edits on a known-good path). (c) settle-before-connect has the
same shared-function problem. (b) is thunk-local: it touches ONLY the already-
patched normal-boot path, leaves FUN_00059c48 / service mode byte-identical.

CAVE (verified-dead CDC region, extended from win2's 12B to 44B):
  The thunk lives at 0x4d71c, the prologue of the AT-command parser FUN_0004d71c.
  In the no-CDC HID build the parser is UNREACHABLE: its ONLY inbound reference in
  the whole image is `bl 0x4d71c` at 0x44076, inside the "App USB Transmit" task
  loop (0x44044) that first reads 60 bytes from the CDC EP 0x04 OUT ring via
  bl 0x4a6e4; the HID build removes the CDC interface + EP 0x04 OUT, so that read
  blocks forever and 0x44076 is never reached. A fresh full-image capstone branch
  + data-pointer scan over [0x4d71c,0x4d74c) finds exactly ONE hit: `bl 0x4d71c`
  @0x44076 to the ENTRY; nothing targets any interior byte. The 44-byte thunk
  (0x4d71c..0x4d748) is wholly inside that dead function (next real-callered fn is
  0x4d800). 0x4d71c is INSIDE the inner-metadata-CRC region [0x40000:0x5e39c), so
  the recomputed inner go4 CRC covers it (and the 0x4f974 redirect).

RECOVERY WINDOW (Q5): every changed byte is on the USB-plug / USB-enumeration path
(0x806 handler redirect, bring-up+reconnect thunk, HID descriptor + request
handler, Vol+- router) or value-only (bcdDevice, version digit, inner CRC). NONE
is on reset / scatter-load / BLE-init. A boot with NO USB cable executes stock
code -> BLE/OTA stays alive -> image stays re-flashable. The reconnect runs only
when message 0x806 is dispatched (USB host attach, posted by CAVE0's plug hook).

Edits (all asserted against the STOCK image):
  --- plan-a-min / winfix / win2 base (verbatim, except EDIT4 digit) ---
  HOOK   @0x59428 : mov.w r0,#0xc00 -> bl 0x5e3b8 (USB-plug hook)
  CAVE0  @0x5e3b8 : 32B plan-a-min cave (post 0x806 on normal-boot plug)
  EDIT1  @0x4f278 : USB-start thunk also resends stored EQ (bl 0x43184)
  EDIT4  @0x56622 : adds r1,#0x30 -> #0x36  => reports 0.6.4.6 (proof-of-apply)
  BCDDEV @0x5dab8 : bcdDevice 0x0001 -> 0x0002 (defeat Windows cache)
  DESC   @0x5db34 : CDC block (59B) -> HID interface+desc+int-IN EP + report desc
  DTOT   @0x5dac0 : config wTotalLength 0x00b1 -> 0x008f
  DNIF   @0x5dac2 : config bNumInterfaces 4 -> 3
  RPTR   @0x5ac94 : std-if handler literal 0x20000558 -> 0x5db4f (&report desc)
  RGET   @0x5ac58 : std-if GET_DESCRIPTOR(0x22) body -> return (&report desc, 27)
  RHOOK  @0x4f8d6 : Vol+- router bl 0x4f510 -> bl 0x5e3d8 (HID-send cave)
  CAVE1  @0x5e3d8 : 35B HID-send cave
  REDIR  @0x4f974 : bl 0x4fdc4 -> bl 0x4d71c (into bring-up thunk)   [win2]
  --- connect-ordering fix (win3 change) ---
  CAVEBU @0x4d71c : 44B thunk: push{r4,lr}; bl 0x4f43e; bl 0x4fdc4;
                    soft-disconnect; ~10ms settle (bl 0x5b4d8); soft-reconnect;
                    pop{r4,pc}; .word 0x40048000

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
OUT = ROOT / "captures/patch-candidates/usb-parity-hid-win3"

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

# version digit: STOCK '0' -> '6' => reports 0.6.4.6
EDIT4_ADDR = 0x56622
EDIT4_OLD  = bytes.fromhex("3031")   # adds r1,#0x30  (stock version digit '0')
EDIT4_NEW  = bytes.fromhex("3631")   # adds r1,#0x36  => reports 0.6.4.6

# ---------------- Windows cache-bust: bump bcdDevice (kept) -----------------
BCDDEV_ADDR = 0x5dab8
BCDDEV_OLD  = bytes.fromhex("0100")   # bcdDevice 0x0001
BCDDEV_NEW  = bytes.fromhex("0200")   # bcdDevice 0x0002

# ---------------- HID descriptor edits (verbatim from winfix/win2) ----------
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
#   0x4d71c  push {r4, lr}
#   0x4d71e  bl 0x4f43e            ; enable IRQ7, wait USB PHY ready (>=2)
#   0x4d722  bl 0x4fdc4            ; descriptor ptr + EP0/EP arm + connect + stream
#   0x4d726  ldr r4, [pc, #0x1c]   ; r4 = 0x40048000 (USB controller base)
#   0x4d728  ldr r1, [r4, #4]
#   0x4d72a  bic r1, r1, #0x40     ; SOFT-DISCONNECT (drop D+ pull-up)
#   0x4d72e  str r1, [r4, #4]
#   0x4d730  movw r0, #0x2710      ; 10000 ~ 10ms (same primitive/scale as f43e)
#   0x4d734  bl 0x5b4d8            ; thunk_FUN_0004a428 settle delay
#   0x4d738  ldr r1, [r4, #4]
#   0x4d73a  orr r1, r1, #0x40     ; SOFT-RECONNECT (fresh connect edge, last)
#   0x4d73e  str r1, [r4, #4]
#   0x4d740  pop {r4, pc}
#   0x4d742  0000                  ; align pad (never executed)
#   0x4d744  00800440             ; .word 0x40048000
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
    # them). REDIR (0x4f974) and CAVEBU (0x4d71c..0x4d748) are INSIDE the inner CRC
    # region (inner CRC covers them) -- intentional; both are code edits in XIP flash.
    assert (CAVE0_ADDR - BASE) >= code_len and (CAVE1_ADDR - BASE) >= code_len, "tail caves outside inner CRC"
    assert (CAVEBU_ADDR - BASE) < code_len and (REDIR_ADDR - BASE) < code_len, "bring-up edits inside inner CRC"
    assert (CAVEBU_ADDR + len(CAVEBU_NEW) - BASE) < code_len, "CAVEBU end inside inner CRC"
    new_crc = go4_crc32(img[:code_len])
    struct.pack_into("<I", img, INNER_CRC_OFF, new_crc)
    print(f"inner metadata CRC {old_crc:#010x} -> {new_crc:#010x} (go4crc over [0x40000:0x5e39c))")

    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT / "stage0_patched.bin"
    part.write_bytes(img)
    assert len(img) == STAGE0.stat().st_size

    container = OUT / "Go4_ota_all0640_hid_win3.bin"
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

    print("\npartition comparison (win3 vs stock):")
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
    print(f"\nversion digit EDIT4 @0x56622 = {vd.hex()} -> reports 0.6.4.6")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": "0.6.4.6", "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_hid_win3.bin",
           "note": "LOCAL experimental build usb-parity-hid-win3 (win2 + USB "
                   "connect-ordering / first-descriptor-read race fix: clean "
                   "soft-disconnect->settle->reconnect after bring-up). NOT an "
                   "official Harman image."}
    (OUT / "Go4_ota_all0640_hid_win3.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print("  wrote config json (version 0.6.4.6) alongside")


if __name__ == "__main__":
    main()
