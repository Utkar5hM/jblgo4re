#!/usr/bin/env python3
"""usb-parity-full-v3 (stage0 ONLY; main/part2/part3 byte-identical to stock).

Supersedes usb-parity-full (0.6.5.6) and usb-parity-full-v2 (0.6.5.7), fixing
every lifecycle, enumeration-timing, button, and power-off defect found in the
2026-12-18 full audit:

  1. CAVE0 @0x5e3b8 (plug hook @0x59428):
     - Fixes 4-byte stack misalignment (push {lr} -> push {r4, lr}).
     - Gates on byte0 == 1 (normal-ON mode) instead of byte0 != 2, eliminating
       the byte0 == 0 (powered-off charging) 11.36s USB-attach/timeout storm
       (1,239x VID_0000&PID_0002 overnight on 2026-11-11).
  2. CAVEBU_V3 (USB start hook @0x4f974):
     - Re-entry guard: returns immediately if [0x20000598+4] != 0, keeping
       refcount strictly 0/1 in normal mode (no refcount leak, no mid-enum MMIO
       reset, no forced refcount overwrite needed).
     - Cable-present guard (0x540a0() != 0) before and after settle: cancels if
       cable is pulled during wait, and stops BT triple-click from opening USB
       without a cable.
     - Calls 0x453fc(0,7,10) ONLY when 0x4f4d2() == 1 (matching stock 0x4f43e),
       polls up to 100x 10 ms for >= 2, and ABORTS on timeout instead of calling
       0x4fdc4 with main unready.
     - Unconditional 180 ms settle delay (18x 10 ms) before 0x4fdc4 so USB-C
       D+/D- contact bounce and SC89619D VBUS inrush finish before D+ pull-up.
     - Zeroes stale session bytes: *(u8*)0x20003240 = 0 (pending FADDR) and
       *(u8*)0x20000598 = 0 (configured flag) right before 0x4fdc4.
  3. STOPCAVE (router case 0x808 hook @0x4f97a):
     - Underflow guard: returns immediately if [0x20000598+4] == 0.
     - Always clears *(u8*)0x20000598 = 0 (configured) and *(u8*)0x20003240 = 0
       before calling 0x4fe54, so VOLCAVE/PLAYCAVE immediately return to BT mode.
  4. UNPLUGCAVE (unplug hook @0x5944c, NO --btquiet):
     - On cable removal (0xc01) in normal mode (byte0 == 1) with USB open:
       clears *(u8*)0x20000598 = 0 and posts 0x808 so main releases the USB
       stream back to BT, D+ pull-up drops cleanly, and BT Vol+- never freezes.
  5. PWROFFCAVE (0x902 hook @0x59e98):
     - On power-off in normal mode (byte0 == 1) with USB open (e.g. power button
       or 10s Play+BT chord while plugged in): clears session bytes and calls
       0x4fe54 to tear down USB before main cmd 8 power-off runs. Mode 2 stays
       byte-identical in behavior.
  6. PLAYCAVE_V3 (Play click hook @0x4f84e):
     - Gates HID Play/Pause on [0x20000598+0] != 0 && [+0x30] != 0 (same as
       VOLCAVE), uses stock 0x5a298 with 8-byte aligned SP, and returns 0 when
       HID is sent so stock BT AVRCP (0x4fa38) is skipped (no HID+AVRCP double-
       toggle cancellation), while still letting 0x4fae0 handle active calls.
     - When USB HID is not active, calls stock 0x4fa90 directly (BT unchanged).
  7. BTCAVE_V3 (BT triple-click hook @0x50a9c + TBL @0x5d1ac):
     - Cleanly toggles 0x808 (clearing configured flag, NO forced refcount
       overwrite) vs 0x806.

Reports 0.6.5.9. Offline build + verification only; never transmitted.
"""
import importlib.util
import hashlib
import json
import pathlib
import struct
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve()
ROOT = HERE.parents[2]
spec = importlib.util.spec_from_file_location("full_v1", ROOT / "patches/usb-parity-full/build.py")
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)
sys.path.insert(0, str(ROOT / "tools"))
from extract_fw import go4_crc32, extract
import repack_fw

BASE = b.STAGE0_BASE
OUT = ROOT / "captures/patch-candidates/usb-parity-full-v3"
NAME = "Go4_ota_all0640_usbparity_full_v3.bin"
REPORTED_VERSION = "0.6.6.0"
DEAD_LO, DEAD_HI = 0x4d71c, 0x4dd7a      # dead AT parser region (0xa03 chord removed)

USBOBJ = 0x20000598                      # +0=configured, +2=busy, +4=refcount, +0x30=hid_sem
FADDR_PENDING = 0x20003240               # pending SET_ADDRESS byte

EDIT4_NEW = bytes.fromhex("3233")        # adds r3,#0x32 -> 3rd group '6' (0.6.6.0)
EDIT8_NEW = bytes.fromhex("3031")        # adds r1,#0x30 -> last digit '0' (stock)

# ---- UAC1 descriptor fix (v3.1): remove empty Feature Unit 2 completely ----
# Windows usbaudio.sys refuses to create #msft_wave / #msft_topo when Feature
# Unit 2 has bmaControls = 00 00 00. Removing the 10-byte Feature Unit and
# wiring Output Terminal 3 directly to Input Terminal 1 (bSourceID = 1) is
# 100% UAC1 spec-legal: Windows creates Speakers (JBL Go 4) AND software-scales
# volume natively. String table at 0x5db6f stays at the exact same address.
BCDDEV_V3_NEW = bytes.fromhex("0400")    # bcdDevice 0x0004 (fresh Windows PnP node)
DTOT_V3_NEW   = bytes.fromhex("8500")    # wTotalLength 0x8f - 10 = 0x85 (133 B)
ACTOT_ADDR    = 0x5dadd                  # AC Header wTotalLength (u16 LE)
ACTOT_OLD     = bytes.fromhex("2800")    # 40 B (9 + 12 + 10 + 9)
ACTOT_NEW     = bytes.fromhex("1e00")    # 30 B (9 + 12 + 9, no Feature Unit)
UAC_HID_ADDR  = 0x5daed                  # replaces 0x5daed..0x5db6f (130 B)
HID_REPORT_DESC = bytes.fromhex(
    "050c0901a101150025017501950309e909ea09cd810295058101c0"  # 27 B Consumer Control
)
assert len(HID_REPORT_DESC) == 27
UAC_HID_NEW = (
    bytes.fromhex("092403030103000100")          # 0x5daed: Output Terminal 3, bSourceID=1 (Input Terminal 1)
    + bytes.fromhex("090401000001020000")        # 0x5daf6: IF1 alt0 AudioStreaming
    + bytes.fromhex("090401010101020000")        # 0x5daff: IF1 alt1 AudioStreaming
    + bytes.fromhex("07240101010100")            # 0x5db08: AS General (bTerminalLink=1)
    + bytes.fromhex("0b2402010202100180bb00")    # 0x5db0f: AS Format Type I (48kHz 16-bit stereo)
    + bytes.fromhex("09050201c000010000")        # 0x5db1a: EP 0x02 OUT iso
    + bytes.fromhex("07250101000000")            # 0x5db23: CS Endpoint
    + bytes.fromhex("090402000103000000")        # 0x5db2a: IF2 HID
    + bytes.fromhex("092111010001221b00")        # 0x5db33: HID Descriptor (27 B report)
    + bytes.fromhex("0705830308000a")            # 0x5db3c: EP 0x83 IN int (mps 8, 10 ms)
    + bytes([44, 0xff]) + HID_REPORT_DESC + (b"\xff" * 15)  # 0x5db43..0x5db6f (44 B filler)
)
assert len(UAC_HID_NEW) == 0x5db6f - UAC_HID_ADDR  # exact 130 B; 0x5db6f strings unmoved!
RPTR_V3_NEW = struct.pack("<I", 0x5db45)         # HID report desc now at 0x5db45

# ---- 1. CAVE0 @0x5e3b8: aligned SP + byte0 == 1 only (no off-charging storm) ----
CAVE0_V3_ASM = """
push {r4, lr}
bl #0x59a14
cmp r0, #1
bne skip
movs r1, #0
movs r2, #0
movw r0, #0x806
bl #0x51ff8
skip:
movs r1, #0
movs r2, #0
movw r0, #0xc00
pop {r4, pc}
"""

# ---- 2. VOLCAVE_V3 @0x4d768: HID-only when USB active, speaker-only when not ----
VOLCAVE_V3_ASM = """
push {{r3, r4, r5, lr}}
mov r4, r1
movw r5, #{usb_lo}
movt r5, #{usb_hi}
ldrb r3, [r5]
cbz r3, dostep
ldr r3, [r5, #0x30]
cbnz r3, dohid
dostep:
bl #0x4f510
pop {{r3, r4, r5, pc}}
dohid:
movw r5, #{lo}
movt r5, #{hi}
adds r0, r5, r4
subs r0, r0, #2
movs r1, #1
bl #0x5a298
adds r0, r5, #2
movs r1, #1
bl #0x5a298
pop {{r3, r4, r5, pc}}
"""

# ---- 3. PLAYCAVE_V3: HID-only when USB configured, else stock 0x4fa90 ----
PLAYCAVE_V3_ASM = """
push {{r4, lr}}
movw r3, #{usb_lo}
movt r3, #{usb_hi}
ldrb r0, [r3]
cbz r0, bt_path
ldr r0, [r3, #0x30]
cbz r0, bt_path
movw r4, #{lo}
movt r4, #{hi}
mov r0, r4
movs r1, #1
bl #0x5a298
adds r0, r4, #1
movs r1, #1
bl #0x5a298
movs r0, #0
pop {{r4, pc}}
bt_path:
bl #0x4fa90
pop {{r4, pc}}
"""
PLAY_REPORT = bytes([0x04, 0x00])        # bit2 = Consumer Play/Pause press, release

# ---- 3. BT triple-click table + BTCAVE_V3 (no forced refcount overwrite) ----
TBL_ADDR = 0x5d1ac
TBL_OLD  = bytes.fromhex("620000000000000bffffffffffffff00030a0000")
TBL_NEW  = bytes.fromhex("0200000000000011ffffffffffffff00090e0000")
SENTINEL = 0xe09
KEYHOOK_ADDR = 0x50a9c
KEYHOOK_OLD  = bytes.fromhex("01f0acfa")  # bl 0x51ff8

BTCAVE_V3_ASM = f"""
movw r3, #{SENTINEL}
cmp r0, r3
beq toggle
b.w #0x51ff8
toggle:
movw r3, #{USBOBJ & 0xffff}
movt r3, #{USBOBJ >> 16}
ldr r0, [r3, #4]
cbz r0, start
movs r0, #0
strb r0, [r3]
movw r0, #0x808
b.w #0x51ff8
start:
movw r0, #0x806
b.w #0x51ff8
"""

# ---- 4. STOPCAVE (router case 0x808 @0x4f97a): guard underflow + clear session ----
STOPHOOK_ADDR = 0x4f97a
STOPHOOK_OLD  = bytes.fromhex("00f06bfa")  # bl 0x4fe54
STOPCAVE_ASM = f"""
push {{r4, lr}}
movw r3, #{USBOBJ & 0xffff}
movt r3, #{USBOBJ >> 16}
ldr r0, [r3, #4]
cbz r0, done
movs r0, #0
strb r0, [r3]
movw r2, #{FADDR_PENDING & 0xffff}
movt r2, #{FADDR_PENDING >> 16}
strb r0, [r2]
bl #0x4fe54
done:
pop {{r4, pc}}
"""

# ---- 5. UNPLUGCAVE (unplug @0x5944c): plain normal-mode teardown, NO btquiet ----
UNPLUGHOOK_ADDR = 0x5944c
UNPLUGHOOK_OLD  = bytes.fromhex("40f60140")  # movw r0,#0xc01
UNPLUGCAVE_ASM = f"""
push {{r4, lr}}
bl #0x59a14
cmp r0, #1
bne skip
movw r3, #{USBOBJ & 0xffff}
movt r3, #{USBOBJ >> 16}
ldr r0, [r3, #4]
cbz r0, skip
movs r0, #0
strb r0, [r3]
movw r0, #0x808
movs r1, #0
movs r2, #0
bl #0x51ff8
skip:
movs r1, #0
movs r2, #0
movw r0, #0xc01
pop {{r4, pc}}
"""

# ---- 6. PWROFFCAVE (0x902 @0x59e98): stop USB before power-off in normal mode ----
PWROFFHOOK_ADDR = 0x59e98
PWROFFHOOK_OLD  = bytes.fromhex("fff7bcfd")  # bl 0x59a14
PWROFFCAVE_ASM = f"""
push {{r4, lr}}
bl #0x59a14
mov r4, r0
cmp r0, #1
bne done
movw r3, #{USBOBJ & 0xffff}
movt r3, #{USBOBJ >> 16}
ldr r0, [r3, #4]
cbz r0, done
movs r0, #0
strb r0, [r3]
movw r2, #{FADDR_PENDING & 0xffff}
movt r2, #{FADDR_PENDING >> 16}
strb r0, [r2]
bl #0x4fe54
done:
mov r0, r4
pop {{r4, pc}}
"""

# ---- 7. CAVEBU_V3 (router case 0x806 @0x4f974): safe, settled USB bring-up ----
CAVEBU_V3_ASM = f"""
push {{r4, lr}}
movw r3, #{USBOBJ & 0xffff}
movt r3, #{USBOBJ >> 16}
ldr r0, [r3, #4]
cbnz r0, abort
bl #0x540a0
cbz r0, abort
bl #0x4f4d2
cmp r0, #2
bge settled
cmp r0, #1
bne wait_init
movs r0, #0
movs r1, #7
movs r2, #10
bl #0x453fc
wait_init:
movs r4, #100
wait_loop:
movw r0, #0x2710
bl #0x5b4d8
bl #0x4f4d2
cmp r0, #2
bge settled
subs r4, #1
bne wait_loop
b abort
settled:
movs r4, #18
settle_loop:
movw r0, #0x2710
bl #0x5b4d8
subs r4, #1
bne settle_loop
bl #0x540a0
cbz r0, abort
movw r3, #{USBOBJ & 0xffff}
movt r3, #{USBOBJ >> 16}
movs r0, #0
strb r0, [r3]
movw r2, #{FADDR_PENDING & 0xffff}
movt r2, #{FADDR_PENDING >> 16}
strb r0, [r2]
bl #0x4fdc4
abort:
pop {{r4, pc}}
"""


def scan_outside_refs(img, lo, hi, exclude_bands):
    """Scan all of stage0 outside exclude_bands for 32-bit pointers or BL/B.W
    instructions targeting [lo, hi)."""
    hits = []
    for off in range(0, len(img) - 4, 2):
        addr = BASE + off
        if any(a <= addr < c for a, c in exclude_bands):
            continue
        if off % 4 == 0:
            w = struct.unpack_from("<I", img, off)[0]
            if lo <= (w & ~1) < hi:
                hits.append(("PTR", addr, w))
        h1, h2 = struct.unpack_from("<HH", img, off)
        if (h1 & 0xf800) == 0xf000 and (h2 & 0xd000) in (0xd000, 0x9000):
            s = (h1 >> 10) & 1
            j1, j2 = (h2 >> 13) & 1, (h2 >> 11) & 1
            i1, i2 = ~(j1 ^ s) & 1, ~(j2 ^ s) & 1
            imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((h1 & 0x3ff) << 12) | ((h2 & 0x7ff) << 1)
            if s:
                imm -= 1 << 25
            tgt = addr + 4 + imm
            if lo <= tgt < hi:
                hits.append(("BR", addr, tgt))
    return hits


def main():
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    stock_s = b.STAGE0.read_bytes()
    stock_m = b.MAIN.read_bytes()

    def stock(addr, n):
        return stock_s[addr - BASE:addr - BASE + n]

    # ---- Assemble base pieces ----
    cave0 = b.assemble(CAVE0_V3_ASM, b.CAVE0_ADDR)
    assert len(cave0) == 32, f"CAVE0 size {len(cave0)} != 32"
    b.assemble(b.FADDRCAVE_ASM, b.FADDRCAVE_ADDR, b.FADDRCAVE_NEW)
    sehook = b.assemble(f"b.w #{b.SECAVE_ADDR:#x}", b.SEHOOK_ADDR) + bytes.fromhex("00bf")
    secave = b.assemble(b.SECAVE_ASM, b.SECAVE_ADDR)
    # ---- Place v3 caves sequentially inside [0x4d768, 0x4dd7a), 4-byte aligned ----
    def align4(a):
        return (a + 3) & ~3

    # VOLCAVE_V3 (at 0x4d768, returns immediately after 0x4f510 when USB inactive)
    def asm_vol(tbl_addr):
        return b.assemble(
            VOLCAVE_V3_ASM.format(
                usb_lo=USBOBJ & 0xffff, usb_hi=USBOBJ >> 16,
                lo=tbl_addr & 0xffff, hi=tbl_addr >> 16,
            ),
            b.VOLCAVE_ADDR,
        )
    vlen = len(asm_vol(b.VOLCAVE_ADDR))
    vol_tbl_addr = b.VOLCAVE_ADDR + vlen
    volcave = asm_vol(vol_tbl_addr) + b.REPTBL
    assert len(volcave) == vlen + 3
    rhook = b.assemble(f"bl #{b.VOLCAVE_ADDR:#x}", b.RHOOK_ADDR)

    # PLAYCAVE_V3
    playcave_addr = align4(b.VOLCAVE_ADDR + len(volcave))
    def asm_play(rep_addr):
        return b.assemble(
            PLAYCAVE_V3_ASM.format(
                usb_lo=USBOBJ & 0xffff, usb_hi=USBOBJ >> 16,
                lo=rep_addr & 0xffff, hi=rep_addr >> 16,
            ),
            playcave_addr,
        )
    plen = len(asm_play(playcave_addr))
    play_report_addr = playcave_addr + plen
    playcave = asm_play(play_report_addr) + PLAY_REPORT
    assert len(playcave) == plen + 2
    playhook = b.assemble(f"bl #{playcave_addr:#x}", b.PLAYHOOK_ADDR)

    btcave_addr = align4(playcave_addr + len(playcave))
    btcave = b.assemble(BTCAVE_V3_ASM, btcave_addr)
    keyhook = b.assemble(f"bl #{btcave_addr:#x}", KEYHOOK_ADDR)

    stopcave_addr = align4(btcave_addr + len(btcave))
    stopcave = b.assemble(STOPCAVE_ASM, stopcave_addr)
    stophook = b.assemble(f"bl #{stopcave_addr:#x}", STOPHOOK_ADDR)

    unplug_addr = align4(stopcave_addr + len(stopcave))
    unplugcave = b.assemble(UNPLUGCAVE_ASM, unplug_addr)
    unplughook = b.assemble(f"bl #{unplug_addr:#x}", UNPLUGHOOK_ADDR)

    pwroff_addr = align4(unplug_addr + len(unplugcave))
    pwroffcave = b.assemble(PWROFFCAVE_ASM, pwroff_addr)
    pwroffhook = b.assemble(f"bl #{pwroff_addr:#x}", PWROFFHOOK_ADDR)

    cavebu_addr = align4(pwroff_addr + len(pwroffcave))
    cavebu = b.assemble(CAVEBU_V3_ASM, cavebu_addr)
    redir = b.assemble(f"bl #{cavebu_addr:#x}", b.REDIR_ADDR)

    assert cavebu_addr + len(cavebu) <= DEAD_HI, f"overflow {cavebu_addr + len(cavebu):#x}"

    # Verify sentinel unused in stock key table and USBOBJ literal matches stock
    tbl = stock(0x5d080, 19 * 20)
    assert all(struct.unpack_from("<H", tbl, i * 20 + 16)[0] != SENTINEL for i in range(19))
    assert (TBL_ADDR - 0x5d080) % 20 == 0
    assert stock(0x5a0ac, 4) == struct.pack("<I", USBOBJ)

    S_EDITS = [
        ("HOOK",       b.HOOK_ADDR,      b.HOOK_OLD,      b.HOOK_NEW),
        ("CAVE0",      b.CAVE0_ADDR,     b.CAVE0_OLD,     cave0),
        ("EDIT1",      b.EDIT1_ADDR,     b.EDIT1_OLD,     b.EDIT1_NEW),
        ("EDIT4",      b.EDIT4_ADDR,     b.EDIT4_OLD,     EDIT4_NEW),
        ("BCDDEV",     b.BCDDEV_ADDR,    b.BCDDEV_OLD,    BCDDEV_V3_NEW),
        ("DTOT",       b.DTOT_ADDR,      b.DTOT_OLD,      DTOT_V3_NEW),
        ("DNIF",       b.DNIF_ADDR,      b.DNIF_OLD,      b.DNIF_NEW),
        ("ACTOT",      ACTOT_ADDR,       ACTOT_OLD,       ACTOT_NEW),
        ("UAC_HID",    UAC_HID_ADDR,     stock(UAC_HID_ADDR, len(UAC_HID_NEW)), UAC_HID_NEW),
        ("RPTR",       b.RPTR_ADDR,      b.RPTR_OLD,      RPTR_V3_NEW),
        ("RGET",       b.RGET_ADDR,      b.RGET_OLD,      b.RGET_NEW),
        ("RHOOK",      b.RHOOK_ADDR,     b.RHOOK_OLD,     rhook),
        ("VOLCAVE",    b.VOLCAVE_ADDR,   stock(b.VOLCAVE_ADDR, len(volcave)), volcave),
        ("FADDRFIX",   b.FADDRFIX_ADDR,  b.FADDRFIX_OLD,  b.FADDRFIX_NEW),
        ("FADDRCAVE",  b.FADDRCAVE_ADDR, b.FADDRCAVE_OLD, b.FADDRCAVE_NEW),
        ("SEHOOK",     b.SEHOOK_ADDR,    b.SEHOOK_OLD,    sehook),
        ("SECAVE",     b.SECAVE_ADDR,    b.SECAVE_OLD,    secave),
        ("TBL",        TBL_ADDR,         TBL_OLD,         TBL_NEW),
        ("PLAYHOOK",   b.PLAYHOOK_ADDR,  b.PLAYHOOK_OLD,  playhook),
        ("PLAYCAVE",   playcave_addr,    stock(playcave_addr, len(playcave)), playcave),
        ("KEYHOOK",    KEYHOOK_ADDR,     KEYHOOK_OLD,     keyhook),
        ("BTCAVE",     btcave_addr,      stock(btcave_addr, len(btcave)), btcave),
        ("STOPHOOK",   STOPHOOK_ADDR,    STOPHOOK_OLD,    stophook),
        ("STOPCAVE",   stopcave_addr,    stock(stopcave_addr, len(stopcave)), stopcave),
        ("UNPLUGHOOK", UNPLUGHOOK_ADDR,  UNPLUGHOOK_OLD,  unplughook),
        ("UNPLUGCAVE", unplug_addr,      stock(unplug_addr, len(unplugcave)), unplugcave),
        ("PWROFFHOOK", PWROFFHOOK_ADDR,  PWROFFHOOK_OLD,  pwroffhook),
        ("PWROFFCAVE", pwroff_addr,      stock(pwroff_addr, len(pwroffcave)), pwroffcave),
        ("REDIR",      b.REDIR_ADDR,     b.REDIR_OLD,     redir),
        ("CAVEBU",     cavebu_addr,      stock(cavebu_addr, len(cavebu)), cavebu),
    ]

    # Assert zero overlap between edits
    spans = sorted((ad, ad + len(new), nm) for nm, ad, old, new in S_EDITS)
    for (a0, a1, n0), (c0, c1, n1) in zip(spans, spans[1:]):
        assert a1 <= c0, f"OVERLAP: {n0} [{a0:#x},{a1:#x}) vs {n1} [{c0:#x},{c1:#x})"

    # Apply edits
    img = bytearray(stock_s)
    for nm, ad, old, new in S_EDITS:
        b.apply(img, BASE, nm, ad, old, new)
    for nm, ad, want in b.MPS_STOCK:
        assert bytes(img[ad - BASE:ad - BASE + len(want)]) == want, nm

    # Disassembly sanity check for every cave
    caves = [
        ("CAVE0",      b.CAVE0_ADDR,     len(cave0),      b.HOOK_ADDR),
        ("FADDRCAVE",  b.FADDRCAVE_ADDR, 24,              b.FADDRFIX_ADDR),
        ("SECAVE",     b.SECAVE_ADDR,    12,              b.SEHOOK_ADDR),
        ("VOLCAVE",    b.VOLCAVE_ADDR,   vlen,            b.RHOOK_ADDR),
        ("PLAYCAVE",   playcave_addr,    plen,            b.PLAYHOOK_ADDR),
        ("BTCAVE",     btcave_addr,      len(btcave),     KEYHOOK_ADDR),
        ("STOPCAVE",   stopcave_addr,    len(stopcave),   STOPHOOK_ADDR),
        ("UNPLUGCAVE", unplug_addr,      len(unplugcave), UNPLUGHOOK_ADDR),
        ("PWROFFCAVE", pwroff_addr,      len(pwroffcave), PWROFFHOOK_ADDR),
        ("CAVEBU",     cavebu_addr,      len(cavebu),     b.REDIR_ADDR),
    ]
    print("cave disassembly + inbound-ref verification:")
    for nm, ad, ln, hook in caves:
        got = list(md.disasm(bytes(img[ad - BASE:ad - BASE + ln]), ad))
        assert sum(ins.size for ins in got) == ln, (nm, hex(ad), "disasm mismatch")
        refs = scan_outside_refs(img, ad, ad + ln, [(DEAD_LO, DEAD_HI), (0x4b1e0, 0x4b210)])
        real_refs = [(k, src, tgt) for k, src, tgt in refs if src == hook]
        extra_refs = [(k, src, tgt) for k, src, tgt in refs if src != hook]
        print(f"  {nm:10s} [{ad:#07x}, {ad+ln:#07x}) {ln:3d} B  hook={hook:#07x}  "
              f"matched={len(real_refs)}  extra={extra_refs}")
        assert len(real_refs) == 1 and not extra_refs, (nm, real_refs, extra_refs)

    # Recompute stage0 inner CRC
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

    # Round-trip extract and verify all 4 partitions
    rex = OUT / "extract"
    extract(container, rex)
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

    # Print full disassembly of every new/changed cave from round-tripped container
    data = (rex / "stage0_40000.bin").read_bytes()
    for nm, ad, ln, hook in caves:
        if nm in ("FADDRCAVE", "SECAVE", "VOLCAVE"):
            continue
        b.dis(md, f"{nm} (from {hook:#x})", data, BASE, ad, ln)

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    (OUT / (NAME + ".json")).write_text(json.dumps({
        "version": REPORTED_VERSION, "targetPID": "20e4", "md5": md5,
        "binUrl": "local/" + NAME,
        "caves": {nm: {"addr": hex(ad), "len": ln, "hook": hex(hook)} for nm, ad, ln, hook in caves},
        "note": "LOCAL experimental usb-parity-full-v3: stage0-only; fixes CAVE0 byte0==1 + SP align, "
                "CAVEBU re-entry/settle/timeout-abort/cable-check, plain unplug teardown, "
                "normal-mode poweroff USB stop, Play HID-only gate, clean BT triple-click toggle. "
                "NOT an official Harman image."}, indent=2))
    print(f"\ncontainer: {container}\n  size {len(blob)}  md5 {md5}\n"
          f"  stage0 diff {len(exp)} bytes; main/part2/part3 identical; reports {REPORTED_VERSION}")


if __name__ == "__main__":
    main()
