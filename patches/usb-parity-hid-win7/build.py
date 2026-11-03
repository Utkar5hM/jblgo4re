#!/usr/bin/env python3
"""Offline build of usb-parity-hid-win7 (stage0, STOCK base).

Stacks on usb-parity-hid-win6 (all its edits re-applied from STOCK) PLUS an
EP0-ISR address-apply fix for the Windows enumeration XACT_ERROR.

NEVER FLASHED by the assistant. Offline build + disassembly verification only.

=============================================================================
NEW IN win7: EP0-ISR SET_ADDRESS apply fix (FADDRFIX + FADDRCAVE)
=============================================================================
ROOT CAUSE (traced in FUN_000528e8 @[stage0]0x528e8, the EP0 ISR):
  * SET_ADDRESS (dispatcher case 5 -> FUN_0005a8e8 @0x5a8e8) does NOT write the
    new non-zero address to the controller. It only STASHES it as a byte at
    RAM 0x20003240 (str/strb via lit 0x5a8fc), and writes FADDR=0 only for
    addr==0. Confirmed: 0x5a8e8 `cbnz r0,.. ; ldr r2,[0x5a8f8] ; movs r1,#0 ;
    str r1,[r2] ; ldr r1,[0x5a8fc=0x20003240] ; strb r0,[r1]`.
  * The non-zero address is applied LATER, inside the EP0 ISR, by an apply block
    at 0x52918: `ldr r5,[lit 0x529f8=0x20003240]; ldrb r1,[r5]; cbz r1,skip;
    ldrb r1,[r5]; str r1,[r4]; strb r3,[r5]` where r4=0x40048000 (FADDR base,
    lit 0x529f0) and r3=0. Spec-correct "apply after the SET_ADDRESS status
    stage" -> it runs on the NEXT EP0 IRQ after the stash.
  * BUG: that apply block sits AFTER an early-return guard at 0x528f4:
        0x528f4  lsls r1,r0,#0x1d     ; test EP0-status bit 2 of r0 (status reg)
        0x528f6  mov.w r3,#0
        0x528fa  bpl  0x5290e         ; bit2 clear -> continue
        0x528fc  ldr.w r0,[r4,#0x104] ; bit2 SET -> clear it, *state=0, RETURN
        ...
        0x5290a  pop  {...,pc}
    If the SET_ADDRESS status-complete IRQ also has bit 2 set (Windows issues
    the next SETUP back-to-back), the ISR returns early -> the stashed address
    is NEVER written to FADDR -> controller keeps address 0 -> the first IN at
    the new address = XACT_ERROR (0xC0000011). Linux reads the descriptor at
    address 0 first, so an intervening transfer separates the IRQs and the
    coincidence does not happen.

FIX (make the apply UNCONDITIONAL and EARLY, before the guard):
  A 4-byte trampoline replaces the ISR's `ldr.w r0,[r4,#0x104]` at 0x528ee
  (r4 = 0x40048000 is already loaded by the preceding `ldr r4,[0x529f0]` at
  0x528ec) with `bl 0x4d744` into a 24-byte cave. The cave:
      movw r5,#0x3240 ; movt r5,#0x2000   ; r5 = &stash (0x20003240)
      ldrb r1,[r5] ; cbz r1,skip          ; if stash==0, nothing to apply
      str  r1,[r4]                        ; FADDR (word @0x40048000) = addr
      movs r3,#0 ; strb r3,[r5]            ; clear stash exactly once
    skip:
      ldr.w r0,[r4,#0x104]                ; the DISPLACED original instruction
      bx lr                               ; return to 0x528f2
  lr = 0x528f2 (insn after the bl), so control resumes at `ldr r6,[0x529f4]`
  and the guard `lsls r1,r0,#0x1d` runs next with r0 = status (set by the
  displaced ldr). r0 is NOT clobbered by the cave; the cave only uses r1/r3/r5
  (all re-derived downstream) and reads r4. Register liveness preserved.

  The ORIGINAL apply block at 0x52918 is LEFT IN PLACE and becomes inert: the
  cave already cleared the stash at the top of every EP0 IRQ, so the block's
  own `cbz r1,skip` (stash==0) always skips. The stash is therefore flushed and
  cleared EXACTLY ONCE per IRQ (in the cave), with the same timing as stock
  (the next EP0 IRQ after the stash) -- only the guard's skip is removed.

  Address-0 path (which Linux already exercises) is unchanged: SET_ADDRESS(0)
  still writes FADDR=0 directly in FUN_0005a8e8 and stashes 0; the cave's
  `cbz` then skips, so the cave is a pure no-op for addr 0.

CAVE SAFETY: the cave at 0x4d744..0x4d75c sits immediately after win6's CAVEBU
thunk (0x4d71c..0x4d744), inside the dead AT-command parser FUN_0004d71c
(size 1630, 0x4d71c..0x4dd7a). A full-image capstone branch + 32-bit-word scan
over [0x4d744,0x4d75c) finds ZERO inbound references on the STOCK image and,
after all edits, EXACTLY ONE entry (the 0x528ee trampoline bl) and zero
interior/pointer hits. Both the trampoline (0x528ee) and the cave (0x4d744) are
INSIDE the inner-metadata-CRC region [0x40000:0x5e39c), so the recomputed inner
go4 CRC covers them.

VERSION: win6 reported 0.6.4.9 by bumping the last-digit adder at 0x56622
(adds r1,#0x30 -> #0x39). The last-digit formatter is exhausted at 9. win7
instead bumps the THIRD-group digit: @0x56616 `adds r3,#0x30` -> `adds r3,#0x31`
(the stage0 version formatter emits digits via `udiv/mls` then `+0x30`; the
third group's digit is produced at out[5] from high/10 at 0x56616). Stock third
group = '4' -> '5', last digit kept '0'. => reports 0.6.5.0. (win6's 0x56622
edit is NOT applied in win7; that byte stays stock.)

All other edits are byte-for-byte identical to win6 (re-derived from STOCK).
Never transmits.
"""
import struct, sys, pathlib, tempfile, hashlib, json
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from extract_fw import go4_crc32, extract
import repack_fw

BASE = 0x40000
STAGE0 = ROOT / "captures/firmware0640/stage0_40000.bin"
CONTAINER = ROOT / "captures/Go4_ota_all0640.bin"
OUT = ROOT / "captures/patch-candidates/usb-parity-hid-win7"

REPORTED_VERSION = "0.6.5.0"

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

# version digit: win7 bumps the THIRD group '4'->'5' => reports 0.6.5.0
# (win6 edited 0x56622 last digit; win7 leaves 0x56622 STOCK and edits 0x56616)
EDIT4_ADDR = 0x56616
EDIT4_OLD  = bytes.fromhex("3033")   # adds r3,#0x30  (stock third-group digit -> '4')
EDIT4_NEW  = bytes.fromhex("3133")   # adds r3,#0x31  => third-group digit -> '5'

# ---------------- Windows cache-bust: bump bcdDevice (kept, 0x0002) ---------
BCDDEV_ADDR = 0x5dab8
BCDDEV_OLD  = bytes.fromhex("0100")   # bcdDevice 0x0001
BCDDEV_NEW  = bytes.fromhex("0200")   # bcdDevice 0x0002

# NOTE: win4's MPS edits (DMPS0 @0x5dab3, EP0HW @0x5a440, EP0SW @0x5a7f4) are
# DELIBERATELY OMITTED. EP0 bMaxPacketSize0 stays STOCK 64. Asserted stock in main().

# ---------------- HID descriptor edits (verbatim from win5/win6) -----------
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

RHOOK_ADDR = 0x4f8d6
RHOOK_OLD  = bytes.fromhex("fff71bfe")   # bl 0x4f510
RHOOK_NEW  = bytes.fromhex("0ef07ffd")   # bl 0x5e3d8

CAVE1_ADDR = 0x5e3d8
CAVE1_OLD  = b"\xff" * 35
CAVE1_NEW  = bytes.fromhex("30b50c46f1f798f805a52819801e0121fbf756ffa81c0121fbf752ff30bd"
                           "ffff" "010200")
assert len(CAVE1_NEW) == 35

# ---------------- REDIR (0x806 handler -> bring-up thunk) ----------
REDIR_ADDR = 0x4f974
REDIR_OLD  = bytes.fromhex("00f026fa")   # bl 0x4fdc4
REDIR_NEW  = bytes.fromhex("fdf7d2fe")   # bl 0x4d71c  (keystone-verified)

# ---------------- bring-up thunk (win6, 40B, no literal) -------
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
CAVEBU_NEW = bytes.fromhex(
    "10b5002007210a22f7f76afe642401f0d2fe022805da42f210700df0cffe641ef5d102f041fb10bd")
assert len(CAVEBU_NEW) == len(CAVEBU_OLD) == 40, (len(CAVEBU_NEW), len(CAVEBU_OLD))

# ---------------- NEW: EP0-ISR SET_ADDRESS apply fix ------------------------
# Trampoline: replace `ldr.w r0,[r4,#0x104]` @0x528ee with `bl 0x4d744`.
FADDRFIX_ADDR = 0x528ee
FADDRFIX_OLD  = bytes.fromhex("d4f80401")   # ldr.w r0,[r4,#0x104]
FADDRFIX_NEW  = bytes.fromhex("faf729ff")   # bl 0x4d744 (keystone-verified)

# Cave @0x4d744 (24B, right after CAVEBU 0x4d71c..0x4d744, in the dead AT parser)
FADDRCAVE_ADDR = 0x4d744
FADDRCAVE_OLD  = bytes.fromhex("6ff02f0b00286ad0e6a138460cf000f900287dd0e7a13846")  # dead parser body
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

EDITS = [
    ("HOOK",      HOOK_ADDR,      HOOK_OLD,      HOOK_NEW),
    ("CAVE0",     CAVE0_ADDR,     CAVE0_OLD,     CAVE0_NEW),
    ("EDIT1",     EDIT1_ADDR,     EDIT1_OLD,     EDIT1_NEW),
    ("EDIT4",     EDIT4_ADDR,     EDIT4_OLD,     EDIT4_NEW),
    ("BCDDEV",    BCDDEV_ADDR,    BCDDEV_OLD,    BCDDEV_NEW),
    ("DESC",      DESC_ADDR,      DESC_OLD,      DESC_NEW),
    ("DTOT",      DTOT_ADDR,      DTOT_OLD,      DTOT_NEW),
    ("DNIF",      DNIF_ADDR,      DNIF_OLD,      DNIF_NEW),
    ("RPTR",      RPTR_ADDR,      RPTR_OLD,      RPTR_NEW),
    ("RGET",      RGET_ADDR,      RGET_OLD,      RGET_NEW),
    ("RHOOK",     RHOOK_ADDR,     RHOOK_OLD,     RHOOK_NEW),
    ("CAVE1",     CAVE1_ADDR,     CAVE1_OLD,     CAVE1_NEW),
    ("REDIR",     REDIR_ADDR,     REDIR_OLD,     REDIR_NEW),
    ("CAVEBU",    CAVEBU_ADDR,    CAVEBU_OLD,    CAVEBU_NEW),
    ("FADDRFIX",  FADDRFIX_ADDR,  FADDRFIX_OLD,  FADDRFIX_NEW),
    ("FADDRCAVE", FADDRCAVE_ADDR, FADDRCAVE_OLD, FADDRCAVE_NEW),
]
INNER_CRC_LEN_OFF = 0x1e39c
INNER_CRC_OFF     = 0x1e3a0

MPS_STOCK = [
    ("DMPS0 (device desc bMaxPacketSize0)", 0x5dab3, bytes.fromhex("40")),
    ("EP0HW (FUN_0005a418 movs r1,#0x40)",  0x5a440, bytes.fromhex("4021")),
    ("EP0SW (FUN_0005a7e0 movs r0,#0x40)",  0x5a7f4, bytes.fromhex("4020")),
]

CAVEBU_LO, CAVEBU_HI = CAVEBU_ADDR, CAVEBU_ADDR + len(CAVEBU_NEW)       # [0x4d71c,0x4d744)
FCAVE_LO,  FCAVE_HI  = FADDRCAVE_ADDR, FADDRCAVE_ADDR + len(FADDRCAVE_NEW)  # [0x4d744,0x4d75c)


def assemble(asm, addr, want):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code, _ = ks.asm(asm, addr)
    code = bytes(code)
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
    """Full-image branch + 32-bit-word pointer scan into [lo,hi)."""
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
    # keystone cross-check of the hand-encoded thunk + new cave + trampoline
    assemble(CAVEBU_ASM, CAVEBU_ADDR, CAVEBU_NEW)
    assemble(FADDRCAVE_ASM, FADDRCAVE_ADDR, FADDRCAVE_NEW)
    assemble(f"bl #{FADDRCAVE_ADDR:#x}", FADDRFIX_ADDR, FADDRFIX_NEW)
    assemble("adds r3,#0x31", EDIT4_ADDR, EDIT4_NEW)
    print("keystone cross-check OK: CAVEBU(40B), FADDRCAVE(24B), FADDRFIX bl, EDIT4")

    stock = STAGE0.read_bytes()
    for nm, ad, want in MPS_STOCK:
        got = stock[ad - BASE: ad - BASE + len(want)]
        assert got == want, (nm, got.hex(), want.hex())
    print("MPS stock check (pre-edit): device desc=0x40, EP0 config movs #0x40: OK")

    # BEFORE: full modified-region disassembly of the EP0 ISR, stock
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    print("\n================ FUN_000528e8 BEFORE (stock) ================")
    for ins in md.disasm(stock[0x528e8 - BASE:0x52932 - BASE], 0x528e8):
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    # cave-safety proof on the STOCK image (before edits) for BOTH caves
    e, i, p = branch_ptr_scan(bytearray(stock), CAVEBU_LO, CAVEBU_HI)
    print(f"\nCAVEBU scan [0x{CAVEBU_LO:x},0x{CAVEBU_HI:x}) stock: entry={[hex(a) for a in e]} "
          f"interior={len(i)} ptr={len(p)}")
    assert e == [0x44076] and not i and not p, (e, i, p)
    e, i, p = branch_ptr_scan(bytearray(stock), FCAVE_LO, FCAVE_HI)
    print(f"FADDRCAVE scan [0x{FCAVE_LO:x},0x{FCAVE_HI:x}) stock: entry={[hex(a) for a in e]} "
          f"interior={len(i)} ptr={len(p)}")
    assert not e and not i and not p, (e, i, p)

    img = bytearray(stock)
    for name, addr, old, new in EDITS:
        apply(img, name, addr, old, new)

    for nm, ad, want in MPS_STOCK:
        got = bytes(img[ad - BASE: ad - BASE + len(want)])
        assert got == want, (nm, got.hex(), want.hex())

    # FADDRCAVE scan on FINAL image: exactly one entry (the trampoline), nothing else
    e, i, p = branch_ptr_scan(img, FCAVE_LO, FCAVE_HI)
    print(f"FADDRCAVE scan final: entry={[hex(a) for a in e]} interior={len(i)} ptr={len(p)}")
    assert e == [FADDRFIX_ADDR] and not i and not p, (e, i, p)

    code_len, old_crc = struct.unpack_from("<II", img, INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c, hex(code_len)
    # tail caves outside inner CRC, everything else inside
    assert (CAVE0_ADDR - BASE) >= code_len and (CAVE1_ADDR - BASE) >= code_len, "tail caves outside inner CRC"
    for nm, ad, ln in (("CAVEBU", CAVEBU_ADDR, len(CAVEBU_NEW)),
                       ("REDIR", REDIR_ADDR, 4),
                       ("FADDRFIX", FADDRFIX_ADDR, 4),
                       ("FADDRCAVE", FADDRCAVE_ADDR, len(FADDRCAVE_NEW)),
                       ("EDIT4", EDIT4_ADDR, 2)):
        assert (ad - BASE) < code_len and (ad + ln - BASE) <= code_len, f"{nm} must be inside inner CRC"
    new_crc = go4_crc32(img[:code_len])
    struct.pack_into("<I", img, INNER_CRC_OFF, new_crc)
    print(f"\ninner metadata CRC {old_crc:#010x} -> {new_crc:#010x} (go4crc over [0x40000:0x5e39c))")

    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT / "stage0_patched.bin"
    part.write_bytes(img)
    assert len(img) == STAGE0.stat().st_size

    container = OUT / "Go4_ota_all0640_hid_win7.bin"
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

    print("\npartition comparison (win7 vs stock):")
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

    # ---- AFTER: full modified-region disassembly of the EP0 ISR ----
    print("\n================ FUN_000528e8 AFTER (patched) ================")
    for ins in md.disasm(data[0x528e8 - BASE:0x52932 - BASE], 0x528e8):
        note = ""
        if ins.address == FADDRFIX_ADDR:
            note = "   <-- trampoline: apply BEFORE the guard; lr=0x528f2"
        if ins.address == 0x528f4:
            note = "   <-- early-return GUARD (now harmless: addr already applied)"
        if ins.address == 0x52918:
            note = "   <-- original apply block (now inert: stash already cleared)"
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{note}")
    dump(md, "FADDRCAVE (apply thunk)", data, FADDRCAVE_ADDR, len(FADDRCAVE_NEW))
    print("    branch targets: bl@0x528ee->0x4d744 (cave entry, 4B-aligned, insn boundary);"
          " cbz->0x4d756 (insn boundary); bx lr->0x528f2 (insn boundary)")

    print("\ncode edits (disassembly) from re-extracted stage0:")
    for name, addr, old, new in EDITS:
        if name in ("CAVE0", "DESC", "DTOT", "DNIF", "RPTR", "CAVEBU", "FADDRCAVE"):
            print(f"  {name} @{addr:#x}: {new.hex()}  (data/mixed or dumped above)")
            continue
        print(f"  {name} @{addr:#x}:")
        for ins in md.disasm(new, addr):
            print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    print("\nMPS is STOCK 64 (unchanged):")
    for name, addr in (("EP0HW", 0x5a440), ("EP0SW", 0x5a7f4)):
        for ins in md.disasm(data[addr - BASE: addr - BASE + 2], addr):
            print(f"  {name} @{addr:#x}: {ins.bytes.hex()} {ins.mnemonic} {ins.op_str}")
    assert data[0x5dab3 - BASE] == 0x40
    assert data[0x5a440 - BASE:0x5a440 - BASE + 2] == bytes.fromhex("4021")
    assert data[0x5a7f4 - BASE:0x5a7f4 - BASE + 2] == bytes.fromhex("4020")
    print(f"  DMPS0 @0x5dab3: bMaxPacketSize0 = {data[0x5dab3 - BASE]:#04x}")

    # descriptor chain still terminates
    pcur = 0x5daac - BASE
    while data[pcur] != 0:
        pcur += data[pcur]
    assert pcur == 0x5dbaf - BASE, hex(pcur + BASE)
    print(f"  descriptor bLength chain terminates correctly at {hex(pcur + BASE)}")

    assert data[0x56622 - BASE:0x56622 - BASE + 2] == bytes.fromhex("3031"), "0x56622 must stay STOCK in win7"
    vd = data[EDIT4_ADDR - BASE:EDIT4_ADDR - BASE + 2]
    print(f"\nversion EDIT4 @0x56616 = {vd.hex()} (adds r3,#0x31); 0x56622 stays stock 3031")
    print(f"  => reported version {REPORTED_VERSION}")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": REPORTED_VERSION, "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_hid_win7.bin",
           "note": "LOCAL experimental build usb-parity-hid-win7 (win6 + EP0-ISR "
                   "SET_ADDRESS apply fix: flush the stashed non-zero USB address to "
                   "FADDR unconditionally at the top of the EP0 ISR, before the "
                   "early-return guard). NOT an official Harman image."}
    (OUT / "Go4_ota_all0640_hid_win7.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print(f"  stage0 diff: {len(expected)} bytes (0 unexpected)")
    print(f"  reported version: {REPORTED_VERSION}")
    print("  wrote config json alongside")


if __name__ == "__main__":
    main()
