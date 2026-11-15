#!/usr/bin/env python3
"""usb-parity-full-v2 (stage0 ONLY; main/part2/part3 byte-identical to stock).

Supersedes usb-parity-full (0.6.5.6). Same winvol/win8 stage0 base, with the two
button features redone after live failure of 0.6.5.6:

  BT triple-press  -- 0.6.5.6 hooked [main] 0x8ce2a (event 0x1c CONNECT_BACK). The
      physical BT click is stage0 key mask 0x02 type 3 -> event 0xe04 -> ch 0x12
      cmd 3 -> main event 0x03 (ENTER_PAIRING); nothing on that path posts 0x1c,
      so the cave never ran. Rapid presses do not even produce three 0xe04s: the
      stage0 gesture machine folds them into type 0x11 (triple click), which has
      no key-table entry for mask 0x02 and is dropped.
      v2 uses that native gesture: TBL @0x5d1ac re-purposes the diagnostic chord
      entry {mask 0x62, 10 s hold -> 0xa03 "App USB Transmit" (CDC, dead since
      the HID conversion)} as {mask 0x02, type 0x11 -> sentinel 0xe09}, and
      KEYHOOK @0x50a9c (the key-event post in 0x50a24) -> KEYCAVE turns the
      sentinel into stock's own USB events: 0x808 (stop: ch 0x10 cmd 3/8 to main
      + USB deinit 0x5a060) when the USB stack is open, else 0x806 (start).
      No pairing side effect, no scratch RAM, main partition NOT modified.

  Play/Pause HID   -- no static defect was found in 0.6.5.6's PLAYCAVE (0xe00 does
      reach 0x4f84e). v2 removes every difference from the live-proven Vol+- path:
      the report goes through stock FUN_0005a298 (same as VOLCAVE) and the stack is
      8-byte aligned at every call. The private sender with its busy-byte pre-check
      and 12-byte push is gone.

Reports 0.6.5.7. Offline build + verification only; never transmitted.
"""
import importlib.util, struct, sys, pathlib, tempfile, hashlib, json

HERE = pathlib.Path(__file__).resolve()
ROOT = HERE.parents[2]
spec = importlib.util.spec_from_file_location("full_v1", ROOT / "patches/usb-parity-full/build.py")
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)          # constants + helpers only (main() is guarded)
sys.path.insert(0, str(ROOT / "tools"))
from extract_fw import go4_crc32, extract
import repack_fw

BASE = b.STAGE0_BASE
OUT = ROOT / "captures/patch-candidates/usb-parity-full-v2"
NAME = "Go4_ota_all0640_usbparity_full_v2.bin"
REPORTED_VERSION = "0.6.5.7"
DEAD_LO, DEAD_HI = 0x4d71c, 0x4dd7a      # FUN_0004d71c first chunk: dead AT parser

EDIT8_NEW = bytes.fromhex("3731")        # adds r1,#0x37 -> last digit '7'

# ---- Play/Pause: stock sender, aligned stack -------------------------------
PLAYCAVE_ADDR = 0x4d7a0
PLAYCAVE_ASM = """
push {{r4,lr}}
movw r4,#{lo}
movt r4,#{hi}
mov r0,r4
movs r1,#1
bl #0x5a298
adds r0,r4,#1
movs r1,#1
bl #0x5a298
bl #0x4fa90
pop {{r4,pc}}
"""
PLAY_REPORT = bytes([0x04, 0x00])        # bit2 = usage 0xCD press, then release

# ---- BT triple-click: key table entry + key-post hook ------------------------
TBL_ADDR = 0x5d1ac
TBL_OLD  = bytes.fromhex("620000000000000bffffffffffffff00030a0000")   # Vol+ Vol- BT 10 s -> 0xa03
TBL_NEW  = bytes.fromhex("0200000000000011ffffffffffffff00090e0000")   # BT triple click -> 0xe09
SENTINEL = 0xe09
KEYHOOK_ADDR = 0x50a9c
KEYHOOK_OLD  = bytes.fromhex("01f0acfa")  # bl 0x51ff8 (post key event; r1=r2=0)
BTCAVE_ADDR  = 0x4d7c4
USBOBJ       = 0x20000598                 # +4 = USB stack open refcount (0x5a098/0x5a060)
BTCAVE_ASM = f"""
movw r3,#{SENTINEL}
cmp r0,r3
beq toggle
b.w #0x51ff8
toggle:
movw r3,#{USBOBJ & 0xffff}
movt r3,#{USBOBJ >> 16}
ldr r0,[r3,#4]
cbz r0,start
movs r0,#1
str r0,[r3,#4]
movw r0,#0x808
b.w #0x51ff8
start:
movw r0,#0x806
b.w #0x51ff8
"""


# ---- optional variant (--btquiet): stock's BT-quiet step around USB start/stop ----
# Stock service mode runs FUN_00051424 (ch 0x10 cmd 0x0a + ch 0x12 cmd 2: main sets
# state bit 0x80 -> BLE advertising off, inquiry/page scan off) before FUN_0004fdc4,
# and FUN_0004f248 (ch 0x10 cmd 0x0b + ch 0x12 cmd 1) after the stop. Our normal-boot
# bring-up skipped both. The variant calls the same two stock functions, and stops
# USB on cable unplug so BT always comes back.
QUIET_NAME    = "Go4_ota_all0640_usbparity_full_v2_btquiet.bin"
QUIET_VERSION = "0.6.5.8"
QSTART_ADDR   = 0x4d7f0
QSTART_ASM = """
push {r4,lr}
bl #0x51424
bl #0x4fdc4
pop {r4,pc}
"""
QSTOP_ASM = """
push {r4,lr}
bl #0x4fe54
bl #0x4f248
pop {r4,pc}
"""
STOPHOOK_ADDR = 0x4f97a
STOPHOOK_OLD  = bytes.fromhex("00f06bfa")   # bl 0x4fe54 (router case 0x808)
UNPLUGHOOK_ADDR = 0x5944c
UNPLUGHOOK_OLD  = bytes.fromhex("40f60140")  # movw r0,#0xc01 (r1 = r2 = 0 already)
UNPLUG_ASM = f"""
push {{r4,lr}}
bl #0x59a14
cmp r0,#2
beq skip
movw r3,#{USBOBJ & 0xffff}
movt r3,#{USBOBJ >> 16}
ldr r0,[r3,#4]
cbz r0,skip
movs r0,#1
str r0,[r3,#4]
movw r0,#0x808
movs r1,#0
movs r2,#0
bl #0x51ff8
skip:
movs r1,#0
movs r2,#0
movw r0,#0xc01
pop {{r4,pc}}
"""


def real_insn_starts():
    """Instruction-start addresses of live stage0 code, from the Ghidra asm index.
    The base scanner decodes at every 2-byte offset, so it also 'sees' branches in
    the second half of 4-byte instructions; those are not control flow."""
    starts = set()
    for f in (ROOT / "captures/index/stage0/asm").glob("*.s"):
        for line in f.read_text().splitlines():
            if line.startswith("0x"):
                starts.add(int(line.split()[0], 16))
    return starts


def cave_check(img, name, lo, hi, want_entry, starts, own=frozenset()):
    """Live inbound refs to [lo,hi): branch sources that are real instruction starts
    outside the dead parser band (or instruction starts of our other caves, `own`),
    plus any 32-bit pointer into the range."""
    e, i, p = b.scan(img, BASE, lo, hi)
    live = lambda a: ((a in starts and not (DEAD_LO <= a < DEAD_HI))
                      or (a in own and not (lo <= a < hi)))
    entry = [a for a in e if live(a)]
    interior = [x for x in i if live(x[0])]
    print(f"  {name:10s} [{lo:#x},{hi:#x}): live-entry={[hex(a) for a in entry]} "
          f"live-interior={len(interior)} ptr={len(p)} "
          f"(raw decodes ignored: {len(e) - len(entry) + len(i) - len(interior)})")
    assert entry == want_entry and not interior and not p, (name, entry, interior, p)


def main():
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    global OUT, NAME, REPORTED_VERSION
    quiet = "--btquiet" in sys.argv[1:]
    if quiet:
        OUT = ROOT / "captures/patch-candidates/usb-parity-full-v2-btquiet"
        NAME, REPORTED_VERSION = QUIET_NAME, QUIET_VERSION
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    stock_s = b.STAGE0.read_bytes()
    stock_m = b.MAIN.read_bytes()

    def stock(addr, n):
        return stock_s[addr - BASE:addr - BASE + n]

    # ---- base (winvol/win8) pieces, assembled exactly as in usb-parity-full ----
    b.assemble(b.CAVEBU_ASM, b.CAVEBU_ADDR, b.CAVEBU_NEW)
    b.assemble(b.FADDRCAVE_ASM, b.FADDRCAVE_ADDR, b.FADDRCAVE_NEW)
    sehook = b.assemble(f"b.w #{b.SECAVE_ADDR:#x}", b.SEHOOK_ADDR) + bytes.fromhex("00bf")
    secave = b.assemble(b.SECAVE_ASM, b.SECAVE_ADDR)
    volcave = b.assemble(b.VOLCAVE_ASM, b.VOLCAVE_ADDR) + b.REPTBL
    assert len(volcave) == 55
    rhook = b.assemble(f"bl #{b.VOLCAVE_ADDR:#x}", b.RHOOK_ADDR)
    assert b.assemble("adds r1,#0x37", b.EDIT8_ADDR) == EDIT8_NEW
    edit8 = b.assemble("adds r1,#0x38", b.EDIT8_ADDR) if quiet else EDIT8_NEW
    cavebu = b.CAVEBU_NEW

    # ---- new pieces ----
    def play(addr):
        return b.assemble(PLAYCAVE_ASM.format(lo=addr & 0xffff, hi=addr >> 16), PLAYCAVE_ADDR)
    plen = len(play(PLAYCAVE_ADDR))
    play_report_addr = PLAYCAVE_ADDR + plen
    playcave = play(play_report_addr) + PLAY_REPORT
    assert len(playcave) == plen + 2 and PLAYCAVE_ADDR + len(playcave) <= BTCAVE_ADDR
    playhook = b.assemble(f"bl #{PLAYCAVE_ADDR:#x}", b.PLAYHOOK_ADDR)
    btcave = b.assemble(BTCAVE_ASM, BTCAVE_ADDR)
    keyhook = b.assemble(f"bl #{BTCAVE_ADDR:#x}", KEYHOOK_ADDR)
    assert BTCAVE_ADDR % 2 == 0 and BTCAVE_ADDR + len(btcave) <= DEAD_HI
    # sentinel event id is unused: not in the key table, no immediate anywhere
    tbl = stock(0x5d080, 19 * 20)
    assert all(struct.unpack_from("<H", tbl, i * 20 + 16)[0] != SENTINEL for i in range(19))
    assert (TBL_ADDR - 0x5d080) % 20 == 0
    assert stock(0x5a0ac, 4) == struct.pack("<I", USBOBJ)       # refcount object literal

    S_EDITS = [
        ("HOOK",      b.HOOK_ADDR,      b.HOOK_OLD,      b.HOOK_NEW),
        ("CAVE0",     b.CAVE0_ADDR,     b.CAVE0_OLD,     b.CAVE0_NEW),
        ("EDIT1",     b.EDIT1_ADDR,     b.EDIT1_OLD,     b.EDIT1_NEW),
        ("EDIT4",     b.EDIT4_ADDR,     b.EDIT4_OLD,     b.EDIT4_NEW),
        ("EDIT8",     b.EDIT8_ADDR,     b.EDIT8_OLD,     edit8),
        ("BCDDEV",    b.BCDDEV_ADDR,    b.BCDDEV_OLD,    b.BCDDEV_NEW),
        ("DESC",      b.DESC_ADDR,      b.DESC_OLD,      b.DESC_NEW),
        ("DTOT",      b.DTOT_ADDR,      b.DTOT_OLD,      b.DTOT_NEW),
        ("DNIF",      b.DNIF_ADDR,      b.DNIF_OLD,      b.DNIF_NEW),
        ("RPTR",      b.RPTR_ADDR,      b.RPTR_OLD,      b.RPTR_NEW),
        ("RGET",      b.RGET_ADDR,      b.RGET_OLD,      b.RGET_NEW),
        ("FUCTL",     b.FUCTL_ADDR,     b.FUCTL_OLD,     b.FUCTL_NEW),
        ("RHOOK",     b.RHOOK_ADDR,     b.RHOOK_OLD,     rhook),
        ("VOLCAVE",   b.VOLCAVE_ADDR,   b.VOLCAVE_OLD,   volcave),
        ("REDIR",     b.REDIR_ADDR,     b.REDIR_OLD,     b.REDIR_NEW),
        ("CAVEBU",    b.CAVEBU_ADDR,    b.CAVEBU_OLD,    cavebu),
        ("FADDRFIX",  b.FADDRFIX_ADDR,  b.FADDRFIX_OLD,  b.FADDRFIX_NEW),
        ("FADDRCAVE", b.FADDRCAVE_ADDR, b.FADDRCAVE_OLD, b.FADDRCAVE_NEW),
        ("SEHOOK",    b.SEHOOK_ADDR,    b.SEHOOK_OLD,    sehook),
        ("SECAVE",    b.SECAVE_ADDR,    b.SECAVE_OLD,    secave),
        ("PLAYHOOK",  b.PLAYHOOK_ADDR,  b.PLAYHOOK_OLD,  playhook),
        ("PLAYCAVE",  PLAYCAVE_ADDR,    stock(PLAYCAVE_ADDR, len(playcave)), playcave),
        ("TBL",       TBL_ADDR,         TBL_OLD,         TBL_NEW),
        ("KEYHOOK",   KEYHOOK_ADDR,     KEYHOOK_OLD,     keyhook),
        ("BTCAVE",    BTCAVE_ADDR,      stock(BTCAVE_ADDR, len(btcave)), btcave),
    ]
    new_caves = [("PLAYCAVE", PLAYCAVE_ADDR, len(playcave), b.PLAYHOOK_ADDR),
                 ("BTCAVE", BTCAVE_ADDR, len(btcave), KEYHOOK_ADDR)]
    if quiet:
        qstart = b.assemble(QSTART_ASM, QSTART_ADDR)
        qstop_addr = QSTART_ADDR + len(qstart)
        qstop = b.assemble(QSTOP_ASM, qstop_addr)
        unplug_addr = qstop_addr + len(qstop)
        unplug = b.assemble(UNPLUG_ASM, unplug_addr)
        assert BTCAVE_ADDR + len(btcave) <= QSTART_ADDR and unplug_addr + len(unplug) <= DEAD_HI
        assert all(a % 4 == 0 or a % 2 == 0 for a in (QSTART_ADDR, qstop_addr, unplug_addr))
        cavebu = b.assemble(b.CAVEBU_ASM.replace("bl #0x4fdc4", f"bl #{QSTART_ADDR:#x}"), b.CAVEBU_ADDR)
        assert len(cavebu) == len(b.CAVEBU_NEW) and cavebu[:-6] == b.CAVEBU_NEW[:-6]
        S_EDITS[[e[0] for e in S_EDITS].index("CAVEBU")] = ("CAVEBU", b.CAVEBU_ADDR, b.CAVEBU_OLD, cavebu)
        S_EDITS += [
            ("QSTART",     QSTART_ADDR,     stock(QSTART_ADDR, len(qstart)), qstart),
            ("QSTOP",      qstop_addr,      stock(qstop_addr, len(qstop)), qstop),
            ("UNPLUGCAVE", unplug_addr,     stock(unplug_addr, len(unplug)), unplug),
            ("STOPHOOK",   STOPHOOK_ADDR,   STOPHOOK_OLD, b.assemble(f"bl #{qstop_addr:#x}", STOPHOOK_ADDR)),
            ("UNPLUGHOOK", UNPLUGHOOK_ADDR, UNPLUGHOOK_OLD, b.assemble(f"bl #{unplug_addr:#x}", UNPLUGHOOK_ADDR)),
        ]
        new_caves += [("QSTART", QSTART_ADDR, len(qstart), b.CAVEBU_ADDR + 0x22),
                      ("QSTOP", qstop_addr, len(qstop), STOPHOOK_ADDR),
                      ("UNPLUGCAVE", unplug_addr, len(unplug), UNPLUGHOOK_ADDR)]
    # no two edits overlap
    spans = sorted((ad, ad + len(new), nm) for nm, ad, old, new in S_EDITS)
    for (a0, a1, n0), (c0, c1, n1) in zip(spans, spans[1:]):
        assert a1 <= c0, (n0, n1)

    # ---- dead-code proof for the two new caves on STOCK ----
    starts = real_insn_starts()
    # 0x50a24 (key lookup/post, reached only via pointer 0x50a25) is not a Ghidra
    # function; add its linearly-disassembled instruction starts.
    for ins in md.disasm(stock(0x50a24, 0x8e), 0x50a24):
        starts.add(ins.address)
    assert {KEYHOOK_ADDR, b.PLAYHOOK_ADDR, b.RHOOK_ADDR, b.FADDRFIX_ADDR, b.SEHOOK_ADDR} <= starts
    print("cave scans (STOCK): no inbound refs from live code")
    for nm, ad, ln, hook in new_caves:
        cave_check(bytearray(stock_s), nm, ad, ad + ln, [], starts)

    img = bytearray(stock_s)
    for nm, ad, old, new in S_EDITS:
        b.apply(img, BASE, nm, ad, old, new)
    for nm, ad, want in b.MPS_STOCK:
        assert bytes(img[ad - BASE:ad - BASE + len(want)]) == want, nm

    # instruction starts of every cave we placed in the dead band (code bytes only)
    own = set()
    for ad, ln in ((b.CAVEBU_ADDR, 40), (b.FADDRCAVE_ADDR, 24), (b.SECAVE_ADDR, 12),
                   (b.VOLCAVE_ADDR, 52), (PLAYCAVE_ADDR, plen)) + tuple(
                       (a, l) for n, a, l, h in new_caves if n != "PLAYCAVE"):
        got = [ins for ins in md.disasm(bytes(img[ad - BASE:ad - BASE + ln]), ad)]
        assert sum(ins.size for ins in got) == ln, (hex(ad), "cave does not disassemble cleanly")
        own |= {ins.address for ins in got}
    print("cave scans (FINAL): exactly one live entry each")
    for nm, ad, ln, hook in (("FADDRCAVE", b.FADDRCAVE_ADDR, 24, b.FADDRFIX_ADDR),
                             ("SECAVE", b.SECAVE_ADDR, 12, b.SEHOOK_ADDR),
                             ("VOLCAVE", b.VOLCAVE_ADDR, 55, b.RHOOK_ADDR)) + tuple(new_caves):
        cave_check(img, nm, ad, ad + ln, [hook], starts, own)

    code_len, old_crc = struct.unpack_from("<II", img, b.S_INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c
    new_crc = go4_crc32(img[:code_len])
    struct.pack_into("<I", img, b.S_INNER_CRC_OFF, new_crc)
    print(f"stage0 inner CRC {old_crc:#010x} -> {new_crc:#010x}")

    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT / "stage0_patched.bin"
    part.write_bytes(img)
    container = OUT / NAME
    repack_fw.repack(b.CONTAINER, 1, part, container)

    rex = OUT / "extract"
    extract(container, rex)                              # validates all 4 outer CRCs
    stock_rex = pathlib.Path(tempfile.mkdtemp()) / "stock"
    extract(b.CONTAINER, stock_rex)
    man = json.loads((rex / "manifest.json").read_text())
    exp = {b.S_INNER_CRC_OFF + k for k in range(4)}
    for nm, ad, old, new in S_EDITS:
        exp |= {ad - BASE + k for k in range(len(new)) if old[k] != new[k]}
    print("\npartition comparison vs stock:")
    for pp in man["partitions"]:
        nb = (rex / f"{pp['name']}.bin").read_bytes()
        sb = (stock_rex / f"{pp['name']}.bin").read_bytes()
        if pp["partition_id"] == 1:
            diff = {k for k, (x, y) in enumerate(zip(nb, sb)) if x != y}
            print(f"  {pp['name']} (id 1): {len(diff)} bytes differ, "
                  f"unexpected {sorted(hex(x) for x in diff - exp)}")
            assert diff == exp and len(nb) == len(sb)
        else:
            assert nb == sb, pp["name"]
            print(f"  {pp['name']} (id {pp['partition_id']}): IDENTICAL")
    assert (rex / "main_00000.bin").read_bytes() == stock_m

    data = (rex / "stage0_40000.bin").read_bytes()
    b.dis(md, "key-event post in 0x50a24", data, BASE, 0x50a96, 0xa,
          {KEYHOOK_ADDR: "<-- KEYHOOK (was bl 0x51ff8)"})
    print(f"    key table entry @{TBL_ADDR:#x}: {data[TBL_ADDR - BASE:TBL_ADDR - BASE + 20].hex()}")
    b.dis(md, "BTCAVE", data, BASE, BTCAVE_ADDR, len(btcave))
    b.dis(md, "router case 0xe00 (Play click)", data, BASE, 0x4f84e, 8,
          {b.PLAYHOOK_ADDR: "<-- PLAYHOOK (was bl 0x4fa90)"})
    b.dis(md, "PLAYCAVE", data, BASE, PLAYCAVE_ADDR, plen)
    print(f"    report table @{play_report_addr:#x}: "
          f"{data[play_report_addr - BASE:play_report_addr - BASE + 2].hex()}")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    (OUT / (NAME + ".json")).write_text(json.dumps({
        "version": REPORTED_VERSION, "targetPID": "20e4", "md5": md5,
        "binUrl": "local/" + NAME,
        "note": "LOCAL experimental usb-parity-full-v2: stage0-only; BT triple-press "
                "click in stage0 (0x806/0x808 toggle), Play/Pause via stock HID sender. "
                "NOT an official Harman image."}, indent=2))
    print(f"\ncontainer: {container}\n  size {len(blob)}  md5 {md5}\n"
          f"  stage0 diff {len(exp)} bytes; main/part2/part3 identical; reports {REPORTED_VERSION}")


if __name__ == "__main__":
    main()
