#!/usr/bin/env python3
"""Offline build of usb-parity-hid-win8 (stage0, STOCK base).

Stacks on usb-parity-hid-win7 (all its edits re-applied from STOCK) PLUS the
REAL fix for the Windows enumeration XACT_ERROR: the EP0 ISR drops a SETUP that
the controller delivers coalesced with the previous control transfer's status
completion (SETUPEND, CSR0 bit 4).

NEVER FLASHED by the assistant. Offline build + disassembly verification only.

=============================================================================
ROOT CAUSE (VERIFIED against the ETW traces + FUN_000528e8 @[stage0]0x528e8)
=============================================================================
Windows ETW (usbtrace.zip/win4, usbtrace2.zip/win6, usbtrace3.zip/win7),
decoded TRBs: on an AMD xHCI ROOT port the full-speed device is reset,
EnableSlot succeeds, AddressDevice runs with BSR=1 (slot -> Default state, NO
SET_ADDRESS on the bus -> device stays at address 0), then the FIRST
GET_DESCRIPTOR(Device, wLength=64) control transfer at address 0 fails with
UsbdStatus=0xC0000011 (USB transaction error), TransferLength=0, ~1.3-2.1 ms
after submit. 4 attempts/reset-cycle, 2 cycles, then "Device Descriptor Request
Failed". Linux (dmesg) hits the SAME fault ("device descriptor read/64, error
-71" x2) but its hub driver re-resets/power-cycles far more and eventually
catches a good attempt. => the fault is a device-side EP0 drop that Windows'
few-retry policy exposes; it is NOT MPS, descriptors, caching, readiness timing,
or win7's address-apply (all disproven by the captures: SET_ADDRESS never runs
on Windows, and win5..win7 are indistinguishable on Windows).

The controller is MUSB-class. CSR0 = the per-EP word at DAT_000529f0[0x41]
(0x40048000 + 0x104), written in this ISR as 0x40 (ServicedRxPktRdy), 0x48
(ServicedRxPktRdy|DataEnd) and 0x80 (ServicedSetupEnd). CSR0 bits: 0=RxPktRdy,
2=SentStall, 3=DataEnd, 4=SetupEnd, 7=ServicedSetupEnd.

The bug in FUN_000528e8 (raw):
  0x5290e lsls r1,r0,#0x1b     ; test CSR0 bit 4 = SETUPEND
  0x52910 bpl 0x52918          ; clear -> skip
  0x52912 movs r1,#0x80        ; SETUPEND set:
  0x52914 str.w r1,[r4,#0x104] ;   CSR0 = ServicedSetupEnd  (ack only!)
  0x52918 ... (addr-apply block, inert after win7) ...
  0x52924 ldrb r1,[r6]         ; r1 = *software-EP0-state (0x2000058c)
  0x5292e cmp r1,#7 ; bhs ret
  0x52932 tbb [pc,r1]          ; switch on the STALE state
Case 4/6 (0x529e8) = the previous transfer's STATUS states: they set state=0 and
call FUN_0005a70c(0x80,0) to finish that old status, and RETURN -- ignoring the
newly-arrived SETUP (RxPktRdy=CSR0 bit0, count==8 at [r4,#0x110]). So when the
host ends the previous control transfer's status and immediately issues the next
SETUP (GET_DESCRIPTOR), the controller coalesces status-done + new-SETUP into one
EP0 IRQ with SETUPEND set; the ISR acks SETUPEND but dispatches the stale
state 4/6 and drops the SETUP => 0 descriptor bytes => XACT_ERROR. Linux does not
coalesce the same way, so it mostly avoids this branch (and retries when it does).

Per MUSB rules (musb_g_ep0): on SETUPEND you must abort the current transfer,
return EP0 to IDLE, and -- if RxPktRdy is also set -- service the new SETUP.

=============================================================================
THE FIX (win8): reset the software EP0 state to IDLE on SETUPEND
=============================================================================
On the SETUPEND branch, after writing ServicedSetupEnd (0x80), also write
*software-EP0-state = 0 (IDLE) BEFORE the switch. Because the switch then reads
state==0, control falls into CASE 0 -- which is exactly the state-0 SETUP
handler and already does:
    if ((uVar4 & 1 /*RxPktRdy*/) && count==8) {
        FUN_000571c4(0, &setupbuf, 8);         // read the 8-byte SETUP from FIFO
        CSR0 = (wLength==0)?0x48:0x40;          // ServicedRxPktRdy (+DataEnd)
        FUN_0005a670(&setupbuf);                // dispatch the request
        FUN_000571e0(0, *(u16*)(stash+0x8c));   // arm EP0
    }
so the coalesced SETUP is serviced immediately; if RxPktRdy is NOT set (plain
early-abort, no new SETUP) case 0 just breaks and returns to IDLE. This is the
MUSB-correct behaviour and reuses the existing, proven case-0 code rather than
duplicating it.

Mechanics: the SETUPEND body at 0x52912 is only 6 bytes (movs+str.w) with no
room to add the 2-byte `strb r3,[r6]`. Replace those 6 bytes with `b.w 0x4d75c`
(4B) + `nop` (2B, dead: reached only via `bpl`->0x52918 when bit4 is clear, and
via the b.w otherwise). The 12-byte cave at 0x4d75c re-does the ack, sets
state=0, and branches back to 0x52918:
    SECAVE @0x4d75c:
        movs r1,#0x80            ; (re-done ack)
        str.w r1,[r4,#0x104]     ; CSR0 = ServicedSetupEnd
        strb r3,[r6]             ; *software-EP0-state = 0  (r3==0, r6=&state)
        b.w 0x52918              ; back to addr-apply block + switch (state now 0)
Register contract: r1 is scratch here (re-derived downstream); r3==0 (set at
0x528f6 mov.w r3,#0, untouched); r4=0x40048000 (CSR base); r6=&state
(0x2000058c, loaded at 0x528f2). r0 (CSR0, needed by case 0's RxPktRdy test) is
NOT touched by the hook or cave. All preserved.

SECAVE at 0x4d75c..0x4d768 sits immediately after win7's FADDRCAVE
(0x4d744..0x4d75c), inside the dead AT-command parser FUN_0004d71c (size 1630,
0x4d71c..0x4dd7a, zero callers). A full-image branch+word-pointer scan finds ZERO
inbound refs on STOCK and, after all edits, EXACTLY ONE entry (the 0x52912 b.w)
and zero interior/pointer. Both the hook (0x52912) and SECAVE (0x4d75c) are
inside the inner-metadata-CRC region [0x40000:0x5e39c), covered by the recomputed
inner CRC.

VERSION: win7 reports 0.6.5.0 (third group '4'->'5' @0x56616; 0x56622 left
stock). win8 ALSO bumps the last-digit adder @0x56622 `adds r1,#0x30`->`#0x32`
(stock '0'->'2'), so it reports **0.6.5.2** -- distinct from 0.6.5.0 as
proof-of-apply. (win7's 0x56616 third-group edit is kept.)

All other edits are byte-for-byte identical to win7 (re-derived from STOCK).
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
OUT = ROOT / "captures/patch-candidates/usb-parity-hid-win8"

REPORTED_VERSION = "0.6.5.2"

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

# version digit: win7 bumps the THIRD group '4'->'5' => 0.6.5.0
EDIT4_ADDR = 0x56616
EDIT4_OLD  = bytes.fromhex("3033")   # adds r3,#0x30  (stock third-group digit -> '4')
EDIT4_NEW  = bytes.fromhex("3133")   # adds r3,#0x31  => third-group digit -> '5'

# NEW in win8: bump the LAST-group digit adder => 0.6.5.2
EDIT8_ADDR = 0x56622
EDIT8_OLD  = bytes.fromhex("3031")   # adds r1,#0x30  (stock last digit -> '0')
EDIT8_NEW  = bytes.fromhex("3231")   # adds r1,#0x32  => last digit -> '2'

# ---------------- Windows cache-bust: bump bcdDevice (kept, 0x0002) ---------
BCDDEV_ADDR = 0x5dab8
BCDDEV_OLD  = bytes.fromhex("0100")   # bcdDevice 0x0001
BCDDEV_NEW  = bytes.fromhex("0200")   # bcdDevice 0x0002

# ---------------- HID descriptor edits (verbatim from win5/win6/win7) -------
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
REDIR_NEW  = bytes.fromhex("fdf7d2fe")   # bl 0x4d71c

# ---------------- bring-up thunk (win6, 40B, no literal) -------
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
assert len(CAVEBU_NEW) == len(CAVEBU_OLD) == 40, (len(CAVEBU_NEW), len(CAVEBU_OLD))

# ---------------- win7: EP0-ISR SET_ADDRESS apply fix (kept verbatim) -------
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
assert len(FADDRCAVE_NEW) == len(FADDRCAVE_OLD) == 24, (len(FADDRCAVE_NEW), len(FADDRCAVE_OLD))

# ---------------- NEW in win8: EP0-ISR SETUPEND -> IDLE fix -----------------
# Hook: replace the 6-byte SETUPEND body (movs r1,#0x80 ; str.w r1,[r4,#0x104])
# at 0x52912 with `b.w 0x4d75c` + nop.
SEHOOK_ADDR = 0x52912
SEHOOK_OLD  = bytes.fromhex("8021c4f80411")   # movs r1,#0x80 ; str.w r1,[r4,#0x104]
SECAVE_ADDR = 0x4d75c
# b.w from 0x52912 -> 0x4d75c, then nop (2B)
SEHOOK_NEW  = None   # filled by keystone in main()

SECAVE_OLD  = bytes.fromhex("0cf0faf8dff8a0830d250a26")   # 12B dead-parser body
SECAVE_ASM  = """
movs r1, #0x80
str.w r1, [r4, #0x104]
strb r3, [r6]
b.w #0x52918
"""
SECAVE_NEW  = None   # filled by keystone in main()
assert len(SECAVE_OLD) == 12

EDITS = None  # built in main() after keystone fills SEHOOK_NEW/SECAVE_NEW

INNER_CRC_LEN_OFF = 0x1e39c
INNER_CRC_OFF     = 0x1e3a0

MPS_STOCK = [
    ("DMPS0 (device desc bMaxPacketSize0)", 0x5dab3, bytes.fromhex("40")),
    ("EP0HW (FUN_0005a418 movs r1,#0x40)",  0x5a440, bytes.fromhex("4021")),
    ("EP0SW (FUN_0005a7e0 movs r0,#0x40)",  0x5a7f4, bytes.fromhex("4020")),
]

CAVEBU_LO, CAVEBU_HI = CAVEBU_ADDR, CAVEBU_ADDR + len(CAVEBU_NEW)             # [0x4d71c,0x4d744)
FCAVE_LO,  FCAVE_HI  = FADDRCAVE_ADDR, FADDRCAVE_ADDR + len(FADDRCAVE_NEW)    # [0x4d744,0x4d75c)
SCAVE_LO,  SCAVE_HI  = SECAVE_ADDR, SECAVE_ADDR + len(SECAVE_OLD)             # [0x4d75c,0x4d768)


def assemble(asm, addr, want=None):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code, _ = ks.asm(asm, addr)
    code = bytes(code)
    if want is not None:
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
    global SEHOOK_NEW, SECAVE_NEW, EDITS
    # keystone cross-check of the hand-encoded thunks/caves/trampolines
    assemble(CAVEBU_ASM, CAVEBU_ADDR, CAVEBU_NEW)
    assemble(FADDRCAVE_ASM, FADDRCAVE_ADDR, FADDRCAVE_NEW)
    assemble(f"bl #{FADDRCAVE_ADDR:#x}", FADDRFIX_ADDR, FADDRFIX_NEW)
    assemble("adds r3,#0x31", EDIT4_ADDR, EDIT4_NEW)
    assemble("adds r1,#0x32", EDIT8_ADDR, EDIT8_NEW)

    # NEW: encode the SETUPEND hook (b.w + nop) and the cave body
    bw = assemble(f"b.w #{SECAVE_ADDR:#x}", SEHOOK_ADDR)
    assert len(bw) == 4, bw.hex()
    SEHOOK_NEW = bw + bytes.fromhex("00bf")           # b.w 0x4d75c ; nop
    assert len(SEHOOK_NEW) == len(SEHOOK_OLD) == 6
    SECAVE_NEW = assemble(SECAVE_ASM, SECAVE_ADDR)
    assert len(SECAVE_NEW) == len(SECAVE_OLD) == 12, (len(SECAVE_NEW),)
    print("keystone cross-check OK: CAVEBU(40B), FADDRCAVE(24B), FADDRFIX bl, "
          "EDIT4, EDIT8, SEHOOK(b.w+nop), SECAVE(12B)")
    print(f"  SEHOOK_NEW = {SEHOOK_NEW.hex()}  (b.w 0x4d75c ; nop)")
    print(f"  SECAVE_NEW = {SECAVE_NEW.hex()}")

    EDITS = [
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
        ("RHOOK",     RHOOK_ADDR,     RHOOK_OLD,     RHOOK_NEW),
        ("CAVE1",     CAVE1_ADDR,     CAVE1_OLD,     CAVE1_NEW),
        ("REDIR",     REDIR_ADDR,     REDIR_OLD,     REDIR_NEW),
        ("CAVEBU",    CAVEBU_ADDR,    CAVEBU_OLD,    CAVEBU_NEW),
        ("FADDRFIX",  FADDRFIX_ADDR,  FADDRFIX_OLD,  FADDRFIX_NEW),
        ("FADDRCAVE", FADDRCAVE_ADDR, FADDRCAVE_OLD, FADDRCAVE_NEW),
        ("SEHOOK",    SEHOOK_ADDR,    SEHOOK_OLD,    SEHOOK_NEW),
        ("SECAVE",    SECAVE_ADDR,    SECAVE_OLD,    SECAVE_NEW),
    ]

    stock = STAGE0.read_bytes()
    for nm, ad, want in MPS_STOCK:
        got = stock[ad - BASE: ad - BASE + len(want)]
        assert got == want, (nm, got.hex(), want.hex())
    print("MPS stock check (pre-edit): device desc=0x40, EP0 config movs #0x40: OK")

    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    print("\n================ FUN_000528e8 BEFORE (stock) ================")
    for ins in md.disasm(stock[0x528e8 - BASE:0x52936 - BASE], 0x528e8):
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    # cave-safety proof on the STOCK image for ALL THREE caves
    e, i, p = branch_ptr_scan(bytearray(stock), CAVEBU_LO, CAVEBU_HI)
    print(f"\nCAVEBU scan [0x{CAVEBU_LO:x},0x{CAVEBU_HI:x}) stock: entry={[hex(a) for a in e]} "
          f"interior={len(i)} ptr={len(p)}")
    assert e == [0x44076] and not i and not p, (e, i, p)
    e, i, p = branch_ptr_scan(bytearray(stock), FCAVE_LO, FCAVE_HI)
    print(f"FADDRCAVE scan [0x{FCAVE_LO:x},0x{FCAVE_HI:x}) stock: entry={[hex(a) for a in e]} "
          f"interior={len(i)} ptr={len(p)}")
    assert not e and not i and not p, (e, i, p)
    e, i, p = branch_ptr_scan(bytearray(stock), SCAVE_LO, SCAVE_HI)
    print(f"SECAVE scan [0x{SCAVE_LO:x},0x{SCAVE_HI:x}) stock: entry={[hex(a) for a in e]} "
          f"interior={len(i)} ptr={len(p)}")
    assert not e and not i and not p, (e, i, p)

    img = bytearray(stock)
    for name, addr, old, new in EDITS:
        apply(img, name, addr, old, new)

    for nm, ad, want in MPS_STOCK:
        got = bytes(img[ad - BASE: ad - BASE + len(want)])
        assert got == want, (nm, got.hex(), want.hex())

    # FADDRCAVE + SECAVE scans on FINAL image
    e, i, p = branch_ptr_scan(img, FCAVE_LO, FCAVE_HI)
    print(f"FADDRCAVE scan final: entry={[hex(a) for a in e]} interior={len(i)} ptr={len(p)}")
    assert e == [FADDRFIX_ADDR] and not i and not p, (e, i, p)
    e, i, p = branch_ptr_scan(img, SCAVE_LO, SCAVE_HI)
    print(f"SECAVE scan final: entry={[hex(a) for a in e]} interior={len(i)} ptr={len(p)}")
    assert e == [SEHOOK_ADDR] and not i and not p, (e, i, p)

    code_len, old_crc = struct.unpack_from("<II", img, INNER_CRC_LEN_OFF)
    assert code_len == 0x1e39c, hex(code_len)
    assert (CAVE0_ADDR - BASE) >= code_len and (CAVE1_ADDR - BASE) >= code_len, "tail caves outside inner CRC"
    for nm, ad, ln in (("CAVEBU", CAVEBU_ADDR, len(CAVEBU_NEW)),
                       ("REDIR", REDIR_ADDR, 4),
                       ("FADDRFIX", FADDRFIX_ADDR, 4),
                       ("FADDRCAVE", FADDRCAVE_ADDR, len(FADDRCAVE_NEW)),
                       ("SEHOOK", SEHOOK_ADDR, len(SEHOOK_NEW)),
                       ("SECAVE", SECAVE_ADDR, len(SECAVE_NEW)),
                       ("EDIT4", EDIT4_ADDR, 2),
                       ("EDIT8", EDIT8_ADDR, 2)):
        assert (ad - BASE) < code_len and (ad + ln - BASE) <= code_len, f"{nm} must be inside inner CRC"
    new_crc = go4_crc32(img[:code_len])
    struct.pack_into("<I", img, INNER_CRC_OFF, new_crc)
    print(f"\ninner metadata CRC {old_crc:#010x} -> {new_crc:#010x} (go4crc over [0x40000:0x5e39c))")

    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT / "stage0_patched.bin"
    part.write_bytes(img)
    assert len(img) == STAGE0.stat().st_size

    container = OUT / "Go4_ota_all0640_hid_win8.bin"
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

    print("\npartition comparison (win8 vs stock):")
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

    # ---- AFTER: full modified-region disassembly of the EP0 ISR SETUPEND path ----
    print("\n================ FUN_000528e8 AFTER (patched) ================")
    for ins in md.disasm(data[0x528e8 - BASE:0x52936 - BASE], 0x528e8):
        note = ""
        if ins.address == FADDRFIX_ADDR:
            note = "   <-- win7 trampoline (addr apply before guard)"
        if ins.address == SEHOOK_ADDR:
            note = "   <-- win8 SETUPEND hook: b.w SECAVE (set state IDLE)"
        if ins.address == 0x52924:
            note = "   <-- switch reads state (now 0 on SETUPEND) -> case 0 services SETUP"
        print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}{note}")
    dump(md, "SECAVE (SETUPEND -> ack + state=IDLE + return)", data, SECAVE_ADDR, len(SECAVE_NEW))
    print("    branch targets: b.w@0x52912->0x4d75c (cave entry, insn boundary);"
          " b.w cave->0x52918 (addr-apply/switch, insn boundary)")
    dump(md, "FADDRCAVE (win7 apply thunk, unchanged)", data, FADDRCAVE_ADDR, len(FADDRCAVE_NEW))

    print("\ncode edits (disassembly) from re-extracted stage0:")
    for name, addr, old, new in EDITS:
        if name in ("CAVE0", "DESC", "DTOT", "DNIF", "RPTR", "CAVEBU", "FADDRCAVE", "SECAVE"):
            print(f"  {name} @{addr:#x}: {new.hex()}  (data/mixed or dumped above)")
            continue
        print(f"  {name} @{addr:#x}:")
        for ins in md.disasm(new, addr):
            print(f"    {ins.address:#07x}  {ins.bytes.hex():<10} {ins.mnemonic} {ins.op_str}")

    print("\nMPS is STOCK 64 (unchanged):")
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

    vd3 = data[EDIT4_ADDR - BASE:EDIT4_ADDR - BASE + 2]
    vd4 = data[EDIT8_ADDR - BASE:EDIT8_ADDR - BASE + 2]
    print(f"\nversion EDIT4 @0x56616 = {vd3.hex()} (adds r3,#0x31, third group '5'); "
          f"EDIT8 @0x56622 = {vd4.hex()} (adds r1,#0x32, last digit '2')")
    print(f"  => reported version {REPORTED_VERSION}")

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    cfg = {"version": REPORTED_VERSION, "targetPID": "20e4", "md5": md5,
           "binUrl": "local/Go4_ota_all0640_hid_win8.bin",
           "note": "LOCAL experimental build usb-parity-hid-win8 (win7 + EP0-ISR "
                   "SETUPEND->IDLE fix: on CSR0 SETUPEND reset the software EP0 state "
                   "to idle before the dispatch switch, so a SETUP coalesced with the "
                   "previous control transfer's status completion is serviced by the "
                   "state-0 handler instead of being dropped). NOT an official Harman image."}
    (OUT / "Go4_ota_all0640_hid_win8.bin.json").write_text(json.dumps(cfg, indent=2))

    print(f"\ncontainer: {container}\n  size: {len(blob)}\n  md5:  {md5}")
    print(f"  stage0 diff: {len(expected)} bytes (0 unexpected)")
    print(f"  reported version: {REPORTED_VERSION}")


if __name__ == "__main__":
    main()
