#!/usr/bin/env python3
"""usb-parity-full-v4 (stage0 + minimal main caves; part2/part3 stock).

Builds 0.6.6.1 on top of live-proven 0.6.6.0 (commit 0fb078f), fixing the
remaining BT<->USB concurrency, EQ, boot-plugged, and HID media-key issues
identified in the 2026-12-19 Astra 6.3 Med audit:

  1. [main] One-step BT -> USB audio handoff (MAIN_USBSTART_HOOK @0x922e2 ->
     MAIN_USBSTART_CAVE @0xd50e8):
     - After setting USB state = 2 (0x9187c), runs the stock media-only A2DP
       yield sequence (0x8c138 -> 0x8bf80 -> 0x8926c if A2DP active -> clear
       +0x11/+0x13/+0x14 -> 0x8bdd4 release BT selection -> 0x8cac8 -> 0x8c7fc)
       WITHOUT disconnecting BT or disabling BLE advertising.
     - Releases both the shared DSP audio engine (0x20028dc8) and BT source
       priority (0x8e964) so USB audio plays in one triple-click/plug.
  2. [main] Clear stale deferred USB bit on teardown (MAIN_USBSTOP_HOOK
     @0x9238a -> MAIN_USBSTOP_CAVE):
     - Clears global deferred USB bit 0x10000000 via 0x8d658(0x10000000, 0)
       during 0x92374 so a prompt tone finishing after unplug cannot ghost-start
       USB audio.
  3. [stage0] Normal-mode custom EQ resend (CAVEBU):
     - Calls 0x43184 right after 0x4fdc4 (resends stored EQ without 0x4f278's
       level-32 clobber).
  4. [stage0] Power-on with USB-C already seated (BOOTHOOK @0x59e6a -> BOOTCAVE):
     - On 0x901 in normal mode (byte0 == 1) when 0x540a0() != 0 and USB is
       closed, returns 2 to 0x59e6e so stock 0x59e72..0x59e7c schedules a
       200 ms delayed 0x806 via 0x51e20.
  5. [stage0] HID Next/Prev Track (Play 2x/3x) + HFP call priority:
     - Expands Consumer Control report descriptor to 31 B (5 bits: Vol+, Vol-,
       Play/Pause, Scan Next Track 0xB5, Scan Prev Track 0xB6 + 3 pad bits);
       bumps bcdDevice 0x0004 -> 0x0005 so Windows re-reads fresh.
     - PLAYCAVE checks 0x4fae0() == 2 (active call) BEFORE sending HID Play so
       answering a call does not also pause PC media.
     - NEXTHOOK (@0x4f87c) and PREVHOOK (@0x4f892) send HID 0x08/0x00 and
       0x10/0x00 when USB HID is active (and not in a call), else stock 0x4fa90.

Reports 0.6.6.1. Offline build + verification only; never transmitted.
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

S_BASE = b.STAGE0_BASE
M_BASE = 0x0
OUT = ROOT / "captures/patch-candidates/usb-parity-full-v4"
NAME = "Go4_ota_all0640_usbparity_full_v4.bin"
REPORTED_VERSION = "0.6.6.2"
DEAD_LO, DEAD_HI = 0x4d71c, 0x4dd7a

USBOBJ = 0x20000598
FADDR_PENDING = 0x20003240

EDIT4_NEW = bytes.fromhex("3233")        # adds r3,#0x32 -> '6'
EDIT8_NEW = bytes.fromhex("3231")        # adds r1,#0x32 -> '2' (0.6.6.2)

# ---- UAC1 (no empty Feature Unit 2) + 5-key HID Consumer Control (31 B) ----
BCDDEV_V4_NEW = bytes.fromhex("0500")    # bcdDevice 0x0005 (fresh HID+UAC1)
DTOT_V4_NEW   = bytes.fromhex("8500")    # wTotalLength 133 B (0x85)
ACTOT_ADDR    = 0x5dadd
ACTOT_OLD     = bytes.fromhex("2800")
ACTOT_NEW     = bytes.fromhex("1e00")
UAC_HID_ADDR  = 0x5daed
# 31-byte Consumer Control report: Vol+(0xE9), Vol-(0xEA), Play(0xCD),
# Scan Next Track(0xB5), Scan Prev Track(0xB6) -> 5 bits + 3 pad bits = 1 byte
HID_REPORT_DESC = bytes.fromhex(
    "050c0901a101150025017501950509e909ea09cd09b509b6810295038101c0"
)
assert len(HID_REPORT_DESC) == 31
UAC_HID_NEW = (
    bytes.fromhex("092403030103000100")          # 0x5daed: Output Terminal 3, bSourceID=1
    + bytes.fromhex("090401000001020000")        # 0x5daf6: IF1 alt0
    + bytes.fromhex("090401010101020000")        # 0x5daff: IF1 alt1
    + bytes.fromhex("07240101010100")            # 0x5db08: AS General (bTerminalLink=1)
    + bytes.fromhex("0b2402010202100180bb00")    # 0x5db0f: AS Format Type I (48kHz 16-bit stereo)
    + bytes.fromhex("09050201c000010000")        # 0x5db1a: EP 0x02 OUT iso
    + bytes.fromhex("07250101000000")            # 0x5db23: CS Endpoint
    + bytes.fromhex("090402000103000000")        # 0x5db2a: IF2 HID
    + bytes.fromhex("092111010001221f00")        # 0x5db33: HID Descriptor (31 B = 0x1f report)
    + bytes.fromhex("0705830308000a")            # 0x5db3c: EP 0x83 IN int (mps 8, 10 ms)
    + bytes([44, 0xff]) + HID_REPORT_DESC + (b"\xff" * 11)  # 0x5db43..0x5db6f (44 B filler)
)
assert len(UAC_HID_NEW) == 0x5db6f - UAC_HID_ADDR  # exact 130 B; strings at 0x5db6f unmoved
RPTR_V4_NEW = struct.pack("<I", 0x5db45)
RGET_V4_NEW = bytes.fromhex("28601f202060012002e0")  # movs r0,#31 (0x1f) instead of 27

# ---- Stage0 caves ----
CAVE0_V4_ASM = """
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

VOLCAVE_V4_ASM = """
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

# Shared media-key helper: r0 = index into MEDIA_REPTBL (0=Play 0x04, 1=Next 0x08, 2=Prev 0x10; [3]=0x00)
# Checks HFP call state (0x4fae0() >= 2) FIRST; if in a call or USB HID inactive, falls back to stock 0x4fa90.
MEDIA_REPTBL = bytes([0x04, 0x08, 0x10, 0x00])
MEDIA_HELPER_ASM = """
push {{r4, lr}}
mov r4, r0
movw r3, #{usb_lo}
movt r3, #{usb_hi}
ldrb r0, [r3]
cbz r0, bt_path
ldr r0, [r3, #0x30]
cbz r0, bt_path
bl #0x4fae0
cmp r0, #2
bge bt_path
movw r3, #{tbl_lo}
movt r3, #{tbl_hi}
adds r0, r3, r4
movs r1, #1
bl #0x5a298
movw r3, #{tbl_lo}
movt r3, #{tbl_hi}
adds r0, r3, #3
movs r1, #1
bl #0x5a298
movs r0, #0
pop {{r4, pc}}
bt_path:
bl #0x4fa90
pop {{r4, pc}}
"""

PLAY_TRAMP_ASM = "movs r0, #0\nb.w #{helper:#x}\n"
NEXT_TRAMP_ASM = "movs r0, #1\nb.w #{helper:#x}\n"
PREV_TRAMP_ASM = "movs r0, #2\nb.w #{helper:#x}\n"

NEXTHOOK_ADDR = 0x4f87c
NEXTHOOK_OLD  = bytes.fromhex("00f008f9")  # bl #0x4fa90 (0xe02 Play double-click)
PREVHOOK_ADDR = 0x4f892
PREVHOOK_OLD  = bytes.fromhex("00f0fdf8")  # bl #0x4fa90 (0xe03 Play triple-click)

TBL_ADDR = 0x5d1ac
TBL_OLD  = bytes.fromhex("620000000000000bffffffffffffff00030a0000")
TBL_NEW  = bytes.fromhex("0200000000000011ffffffffffffff00090e0000")
SENTINEL = 0xe09
KEYHOOK_ADDR = 0x50a9c
KEYHOOK_OLD  = bytes.fromhex("01f0acfa")

BTCAVE_V4_ASM = f"""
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

STOPHOOK_ADDR = 0x4f97a
STOPHOOK_OLD  = bytes.fromhex("00f06bfa")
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

UNPLUGHOOK_ADDR = 0x5944c
UNPLUGHOOK_OLD  = bytes.fromhex("40f60140")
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

PWROFFHOOK_ADDR = 0x59e98
PWROFFHOOK_OLD  = bytes.fromhex("fff7bcfd")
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

# Boot-with-USB-seated hook @0x59e6a (0x901 case in 0x59e30):
# If byte0 == 1 && cable present (0x540a0() != 0) && USB closed, return 2 so
# stock 0x59e72..0x59e7c schedules delayed 0x806 (+200 ms) via 0x51e20.
BOOTHOOK_ADDR = 0x59e6a
BOOTHOOK_OLD  = bytes.fromhex("fff7d3fd")  # bl #0x59a14
BOOTCAVE_ASM = f"""
push {{r4, lr}}
bl #0x59a14
mov r4, r0
cmp r0, #1
bne done
bl #0x540a0
cbz r0, done
movw r3, #{USBOBJ & 0xffff}
movt r3, #{USBOBJ >> 16}
ldr r0, [r3, #4]
cbnz r0, done
movs r4, #2
done:
mov r0, r4
pop {{r4, pc}}
"""

# CAVEBU_V4: same proven v3 bring-up + resend stored custom EQ (0x43184) right after 0x4fdc4
CAVEBU_V4_ASM = f"""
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
bl #0x43184
abort:
pop {{r4, pc}}
"""

# Idle timer callback (0x5526c, 1s periodic "idle" timer):
# Whenever USB power (VBUS, 0x540a0() != 0) is connected (PC, laptop, or wall
# charger), keep idle_seconds ([0x200010b8]) reset to 0 so the 18-minute
# inactivity timeout (0x907 -> State 4 standby 0x908) never fires while on power.
# On battery (0x540a0() == 0), runs the exact stock 1,080s (18 min) countdown
# and posts 0x907 -> 0x902 reason 1. Thermal (reason 8) and low-battery (reason 6)
# cutoffs remain 100% stock.
IDLEHOOK_ADDR = 0x5526c
IDLEHOOK_OLD  = bytes.fromhex("06490868")  # ldr r1,[pc,#0x18]; ldr r0,[r1]
IDLECAVE_ASM = """
push {r4, lr}
bl #0x540a0
movw r1, #0x10b8
movt r1, #0x2000
cbz r0, on_batt
movs r0, #0
str r0, [r1]
pop {r4, pc}
on_batt:
ldr r0, [r1]
adds r0, r0, #1
str r0, [r1]
cmp.w r0, #0x438
blo done
movs r2, #0
movs r1, #0
movw r0, #0x907
bl #0x51ff8
done:
pop {r4, pc}
"""

# ---- Main partition caves (in 0xFF tail pad @0xd50e8, outside code_len 0xd50cc) ----
M_INNER_CRC_LEN_OFF = 0xd50cc
M_INNER_CRC_OFF     = 0xd50d0
M_CAVE_BASE         = 0xd50e8

MAIN_USBSTART_HOOK_ADDR = 0x922e2
MAIN_USBSTART_HOOK_OLD  = bytes.fromhex("fff7cbfa")  # bl #0x9187c (r0=2)
# Exact stock media-only A2DP yield from 0x8b3a2..0x8b3de (NO BT disconnect, NO BLE off)
# Guards against active HFP call (0x8fa60() == 2) before yielding A2DP.
# Push {r2,r3,r4,r5,r6,lr} = 24 B (8-byte SP aligned; [sp..sp+7] is the 8-byte req buffer)
MAIN_USBSTART_CAVE_ASM = """
push {r2, r3, r4, r5, r6, lr}
bl #0x9187c
bl #0x8fa60
cmp r0, #2
beq done
bl #0x8c138
movs r5, r0
beq done
bl #0x8bf80
movs r4, r0
beq done
ldrb r0, [r4, #0x11]
cmp r0, #1
bne release_sel
movs r6, #0
str r6, [sp]
str r6, [sp, #4]
movs r2, #6
mov r1, r5
add.w r0, sp, #2
bl #0x40cb3c
mov r0, sp
bl #0x8926c
strb r6, [r4, #0x11]
strb r6, [r4, #0x13]
strb r6, [r4, #0x14]
release_sel:
ldrh r0, [r4, #4]
bl #0x8bdd4
bl #0x8cac8
bl #0x8c7fc
done:
pop {r2, r3, r4, r5, r6, pc}
"""

MAIN_USBSTOP_HOOK_ADDR = 0x9237a
MAIN_USBSTOP_HOOK_OLD  = bytes.fromhex("fcf7a1fa")  # bl #0x8e8c0 (before state==0 early return!)
# Clear stale deferred USB bit 0x10000000 unconditionally on USB teardown (even if state==0)
MAIN_USBSTOP_CAVE_ASM = """
push {r4, lr}
mov.w r0, #0x10000000
movs r1, #0
bl #0x8d658
bl #0x8e8c0
pop {r4, pc}
"""


def scan_outside_refs(img, base, lo, hi, exclude_bands):
    hits = []
    for off in range(0, len(img) - 4, 2):
        addr = base + off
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

    def s_stock(addr, n):
        return stock_s[addr - S_BASE:addr - S_BASE + n]

    def m_stock(addr, n):
        return stock_m[addr - M_BASE:addr - M_BASE + n]

    def align4(a):
        return (a + 3) & ~3

    # ---- Assemble stage0 pieces ----
    cave0 = b.assemble(CAVE0_V4_ASM, b.CAVE0_ADDR)
    assert len(cave0) == 32
    b.assemble(b.FADDRCAVE_ASM, b.FADDRCAVE_ADDR, b.FADDRCAVE_NEW)
    sehook = b.assemble(f"b.w #{b.SECAVE_ADDR:#x}", b.SEHOOK_ADDR) + bytes.fromhex("00bf")
    secave = b.assemble(b.SECAVE_ASM, b.SECAVE_ADDR)
    assert b.assemble("adds r3,#0x32", b.EDIT4_ADDR) == EDIT4_NEW
    assert b.assemble("adds r1,#0x32", b.EDIT8_ADDR) == EDIT8_NEW

    # VOLCAVE_V4 @0x4d768
    def asm_vol(tbl_addr):
        return b.assemble(
            VOLCAVE_V4_ASM.format(
                usb_lo=USBOBJ & 0xffff, usb_hi=USBOBJ >> 16,
                lo=tbl_addr & 0xffff, hi=tbl_addr >> 16,
            ),
            b.VOLCAVE_ADDR,
        )
    vlen = len(asm_vol(b.VOLCAVE_ADDR))
    vol_tbl_addr = b.VOLCAVE_ADDR + vlen
    volcave = asm_vol(vol_tbl_addr) + b.REPTBL
    rhook = b.assemble(f"bl #{b.VOLCAVE_ADDR:#x}", b.RHOOK_ADDR)

    # MEDIA_HELPER + 3 trampolines (Play / Next / Prev)
    media_addr = align4(b.VOLCAVE_ADDR + len(volcave))
    def asm_media(tbl_addr):
        return b.assemble(
            MEDIA_HELPER_ASM.format(
                usb_lo=USBOBJ & 0xffff, usb_hi=USBOBJ >> 16,
                tbl_lo=tbl_addr & 0xffff, tbl_hi=tbl_addr >> 16,
            ),
            media_addr,
        )
    mlen = len(asm_media(media_addr))
    media_tbl_addr = media_addr + mlen
    media_cave = asm_media(media_tbl_addr) + MEDIA_REPTBL

    play_tramp_addr = align4(media_addr + len(media_cave))
    play_tramp = b.assemble(PLAY_TRAMP_ASM.format(helper=media_addr), play_tramp_addr)
    playhook = b.assemble(f"bl #{play_tramp_addr:#x}", b.PLAYHOOK_ADDR)

    next_tramp_addr = align4(play_tramp_addr + len(play_tramp))
    next_tramp = b.assemble(NEXT_TRAMP_ASM.format(helper=media_addr), next_tramp_addr)
    nexthook = b.assemble(f"bl #{next_tramp_addr:#x}", NEXTHOOK_ADDR)

    prev_tramp_addr = align4(next_tramp_addr + len(next_tramp))
    prev_tramp = b.assemble(PREV_TRAMP_ASM.format(helper=media_addr), prev_tramp_addr)
    prevhook = b.assemble(f"bl #{prev_tramp_addr:#x}", PREVHOOK_ADDR)

    btcave_addr = align4(prev_tramp_addr + len(prev_tramp))
    btcave = b.assemble(BTCAVE_V4_ASM, btcave_addr)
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

    boot_addr = align4(pwroff_addr + len(pwroffcave))
    bootcave = b.assemble(BOOTCAVE_ASM, boot_addr)
    boothook = b.assemble(f"bl #{boot_addr:#x}", BOOTHOOK_ADDR)

    cavebu_addr = align4(boot_addr + len(bootcave))
    cavebu = b.assemble(CAVEBU_V4_ASM, cavebu_addr)
    redir = b.assemble(f"bl #{cavebu_addr:#x}", b.REDIR_ADDR)

    idlecave_addr = align4(cavebu_addr + len(cavebu))
    idlecave = b.assemble(IDLECAVE_ASM, idlecave_addr)
    idlehook = b.assemble(f"b.w #{idlecave_addr:#x}", IDLEHOOK_ADDR)

    assert idlecave_addr + len(idlecave) <= DEAD_HI, f"stage0 cave overflow {idlecave_addr + len(idlecave):#x}"

    # ---- Assemble main caves ----
    m_start_addr = M_CAVE_BASE
    m_start_cave = b.assemble(MAIN_USBSTART_CAVE_ASM, m_start_addr)
    m_start_hook = b.assemble(f"bl #{m_start_addr:#x}", MAIN_USBSTART_HOOK_ADDR)

    m_stop_addr = align4(m_start_addr + len(m_start_cave))
    m_stop_cave = b.assemble(MAIN_USBSTOP_CAVE_ASM, m_stop_addr)
    m_stop_hook = b.assemble(f"bl #{m_stop_addr:#x}", MAIN_USBSTOP_HOOK_ADDR)

    assert m_stock(m_start_addr, (m_stop_addr + len(m_stop_cave)) - m_start_addr) == (
        b"\xff" * ((m_stop_addr + len(m_stop_cave)) - m_start_addr)
    ), "main tail cave region is not 0xFF pad"

    S_EDITS = [
        ("HOOK",       b.HOOK_ADDR,      b.HOOK_OLD,      b.HOOK_NEW),
        ("CAVE0",      b.CAVE0_ADDR,     b.CAVE0_OLD,     cave0),
        ("EDIT1",      b.EDIT1_ADDR,     b.EDIT1_OLD,     b.EDIT1_NEW),
        ("EDIT4",      b.EDIT4_ADDR,     b.EDIT4_OLD,     EDIT4_NEW),
        ("EDIT8",      b.EDIT8_ADDR,     b.EDIT8_OLD,     EDIT8_NEW),
        ("BCDDEV",     b.BCDDEV_ADDR,    b.BCDDEV_OLD,    BCDDEV_V4_NEW),
        ("DTOT",       b.DTOT_ADDR,      b.DTOT_OLD,      DTOT_V4_NEW),
        ("DNIF",       b.DNIF_ADDR,      b.DNIF_OLD,      b.DNIF_NEW),
        ("ACTOT",      ACTOT_ADDR,       ACTOT_OLD,       ACTOT_NEW),
        ("UAC_HID",    UAC_HID_ADDR,     s_stock(UAC_HID_ADDR, len(UAC_HID_NEW)), UAC_HID_NEW),
        ("RPTR",       b.RPTR_ADDR,      b.RPTR_OLD,      RPTR_V4_NEW),
        ("RGET",       b.RGET_ADDR,      b.RGET_OLD,      RGET_V4_NEW),
        ("RHOOK",      b.RHOOK_ADDR,     b.RHOOK_OLD,     rhook),
        ("VOLCAVE",    b.VOLCAVE_ADDR,   s_stock(b.VOLCAVE_ADDR, len(volcave)), volcave),
        ("FADDRFIX",   b.FADDRFIX_ADDR,  b.FADDRFIX_OLD,  b.FADDRFIX_NEW),
        ("FADDRCAVE",  b.FADDRCAVE_ADDR, b.FADDRCAVE_OLD, b.FADDRCAVE_NEW),
        ("SEHOOK",     b.SEHOOK_ADDR,    b.SEHOOK_OLD,    sehook),
        ("SECAVE",     b.SECAVE_ADDR,    b.SECAVE_OLD,    secave),
        ("TBL",        TBL_ADDR,         TBL_OLD,         TBL_NEW),
        ("MEDIA",      media_addr,       s_stock(media_addr, len(media_cave)), media_cave),
        ("PLAYHOOK",   b.PLAYHOOK_ADDR,  b.PLAYHOOK_OLD,  playhook),
        ("PLAYTRAMP",  play_tramp_addr,  s_stock(play_tramp_addr, len(play_tramp)), play_tramp),
        ("NEXTHOOK",   NEXTHOOK_ADDR,    NEXTHOOK_OLD,    nexthook),
        ("NEXTTRAMP",  next_tramp_addr,  s_stock(next_tramp_addr, len(next_tramp)), next_tramp),
        ("PREVHOOK",   PREVHOOK_ADDR,    PREVHOOK_OLD,    prevhook),
        ("PREVTRAMP",  prev_tramp_addr,  s_stock(prev_tramp_addr, len(prev_tramp)), prev_tramp),
        ("KEYHOOK",    KEYHOOK_ADDR,     KEYHOOK_OLD,     keyhook),
        ("BTCAVE",     btcave_addr,      s_stock(btcave_addr, len(btcave)), btcave),
        ("STOPHOOK",   STOPHOOK_ADDR,    STOPHOOK_OLD,    stophook),
        ("STOPCAVE",   stopcave_addr,    s_stock(stopcave_addr, len(stopcave)), stopcave),
        ("UNPLUGHOOK", UNPLUGHOOK_ADDR,  UNPLUGHOOK_OLD,  unplughook),
        ("UNPLUGCAVE", unplug_addr,      s_stock(unplug_addr, len(unplugcave)), unplugcave),
        ("PWROFFHOOK", PWROFFHOOK_ADDR,  PWROFFHOOK_OLD,  pwroffhook),
        ("PWROFFCAVE", pwroff_addr,      s_stock(pwroff_addr, len(pwroffcave)), pwroffcave),
        ("BOOTHOOK",   BOOTHOOK_ADDR,    BOOTHOOK_OLD,    boothook),
        ("BOOTCAVE",   boot_addr,        s_stock(boot_addr, len(bootcave)), bootcave),
        ("REDIR",      b.REDIR_ADDR,     b.REDIR_OLD,     redir),
        ("CAVEBU",     cavebu_addr,      s_stock(cavebu_addr, len(cavebu)), cavebu),
        ("IDLEHOOK",   IDLEHOOK_ADDR,    IDLEHOOK_OLD,    idlehook),
        ("IDLECAVE",   idlecave_addr,    s_stock(idlecave_addr, len(idlecave)), idlecave),
    ]

    M_EDITS = [
        ("MAIN_USBSTART_HOOK", MAIN_USBSTART_HOOK_ADDR, MAIN_USBSTART_HOOK_OLD, m_start_hook),
        ("MAIN_USBSTART_CAVE", m_start_addr,            m_stock(m_start_addr, len(m_start_cave)), m_start_cave),
        ("MAIN_USBSTOP_HOOK",  MAIN_USBSTOP_HOOK_ADDR,  MAIN_USBSTOP_HOOK_OLD,  m_stop_hook),
        ("MAIN_USBSTOP_CAVE",  m_stop_addr,             m_stock(m_stop_addr, len(m_stop_cave)), m_stop_cave),
    ]

    for label, edits in (("stage0", S_EDITS), ("main", M_EDITS)):
        spans = sorted((ad, ad + len(new), nm) for nm, ad, old, new in edits)
        for (a0, a1, n0), (c0, c1, n1) in zip(spans, spans[1:]):
            assert a1 <= c0, f"{label} OVERLAP: {n0} [{a0:#x},{a1:#x}) vs {n1} [{c0:#x},{c1:#x})"

    s_img = bytearray(stock_s)
    for nm, ad, old, new in S_EDITS:
        b.apply(s_img, S_BASE, nm, ad, old, new)
    for nm, ad, want in b.MPS_STOCK:
        assert bytes(s_img[ad - S_BASE:ad - S_BASE + len(want)]) == want, nm

    m_img = bytearray(stock_m)
    for nm, ad, old, new in M_EDITS:
        b.apply(m_img, M_BASE, nm, ad, old, new)

    # Disassembly + inbound-ref verification
    s_caves = [
        ("CAVE0",      b.CAVE0_ADDR,     len(cave0),      b.HOOK_ADDR),
        ("FADDRCAVE",  b.FADDRCAVE_ADDR, 24,              b.FADDRFIX_ADDR),
        ("SECAVE",     b.SECAVE_ADDR,    12,              b.SEHOOK_ADDR),
        ("VOLCAVE",    b.VOLCAVE_ADDR,   vlen,            b.RHOOK_ADDR),
        ("PLAYTRAMP",  play_tramp_addr,  len(play_tramp), b.PLAYHOOK_ADDR),
        ("NEXTTRAMP",  next_tramp_addr,  len(next_tramp), NEXTHOOK_ADDR),
        ("PREVTRAMP",  prev_tramp_addr,  len(prev_tramp), PREVHOOK_ADDR),
        ("BTCAVE",     btcave_addr,      len(btcave),     KEYHOOK_ADDR),
        ("STOPCAVE",   stopcave_addr,    len(stopcave),   STOPHOOK_ADDR),
        ("UNPLUGCAVE", unplug_addr,      len(unplugcave), UNPLUGHOOK_ADDR),
        ("PWROFFCAVE", pwroff_addr,      len(pwroffcave), PWROFFHOOK_ADDR),
        ("BOOTCAVE",   boot_addr,        len(bootcave),   BOOTHOOK_ADDR),
        ("CAVEBU",     cavebu_addr,      len(cavebu),     b.REDIR_ADDR),
        ("IDLECAVE",   idlecave_addr,    len(idlecave),   IDLEHOOK_ADDR),
    ]
    print("stage0 cave verification:")
    for nm, ad, ln, hook in s_caves:
        got = list(md.disasm(bytes(s_img[ad - S_BASE:ad - S_BASE + ln]), ad))
        assert sum(ins.size for ins in got) == ln, (nm, hex(ad))
        refs = scan_outside_refs(s_img, S_BASE, ad, ad + ln, [(DEAD_LO, DEAD_HI), (0x4b1e0, 0x4b210)])
        real_refs = [r for r in refs if r[1] == hook]
        extra = [r for r in refs if r[1] != hook]
        print(f"  {nm:10s} [{ad:#07x}, {ad+ln:#07x}) {ln:3d} B  hook={hook:#07x}  ok={len(real_refs)==1 and not extra}")
        assert len(real_refs) == 1 and not extra, (nm, real_refs, extra)
    got_m = list(md.disasm(bytes(s_img[media_addr - S_BASE:media_addr - S_BASE + mlen]), media_addr))
    assert sum(ins.size for ins in got_m) == mlen
    print(f"  {'MEDIA':10s} [{media_addr:#07x}, {media_addr+mlen:#07x}) {mlen:3d} B  (called by PLAY/NEXT/PREV)")

    print("main cave verification:")
    m_caves = [
        ("MAIN_START", m_start_addr, len(m_start_cave), MAIN_USBSTART_HOOK_ADDR),
        ("MAIN_STOP",  m_stop_addr,  len(m_stop_cave),  MAIN_USBSTOP_HOOK_ADDR),
    ]
    for nm, ad, ln, hook in m_caves:
        got = list(md.disasm(bytes(m_img[ad:ad + ln]), ad))
        assert sum(ins.size for ins in got) == ln, (nm, hex(ad))
        refs = scan_outside_refs(m_img, M_BASE, ad, ad + ln, [(M_CAVE_BASE, m_stop_addr + len(m_stop_cave))])
        real_refs = [r for r in refs if r[1] == hook]
        extra = [r for r in refs if r[1] != hook]
        print(f"  {nm:10s} [{ad:#07x}, {ad+ln:#07x}) {ln:3d} B  hook={hook:#07x}  ok={len(real_refs)==1 and not extra}")
        assert len(real_refs) == 1 and not extra, (nm, real_refs, extra)

    # Recompute inner CRCs for stage0 and main
    s_len, s_old_crc = struct.unpack_from("<II", s_img, b.S_INNER_CRC_LEN_OFF)
    assert s_len == 0x1e39c
    s_new_crc = go4_crc32(s_img[:s_len])
    struct.pack_into("<I", s_img, b.S_INNER_CRC_OFF, s_new_crc)
    print(f"stage0 inner CRC {s_old_crc:#010x} -> {s_new_crc:#010x}")

    m_len, m_old_crc = struct.unpack_from("<II", m_img, M_INNER_CRC_LEN_OFF)
    assert m_len == 0xd50cc
    m_new_crc = go4_crc32(m_img[:m_len])
    struct.pack_into("<I", m_img, M_INNER_CRC_OFF, m_new_crc)
    print(f"main   inner CRC {m_old_crc:#010x} -> {m_new_crc:#010x}")

    OUT.mkdir(parents=True, exist_ok=True)
    s_part = OUT / "stage0_patched.bin"
    m_part = OUT / "main_patched.bin"
    s_part.write_bytes(s_img)
    m_part.write_bytes(m_img)

    # Repack partition 1 (stage0) then partition 2 (main) into full 4-partition container
    tmp_container = OUT / "tmp_stage0_only.bin"
    container = OUT / NAME
    repack_fw.repack(b.CONTAINER, 1, s_part, tmp_container)
    repack_fw.repack(tmp_container, 2, m_part, container)
    tmp_container.unlink()

    # Round-trip extract and verify all 4 partitions
    rex = OUT / "extract"
    extract(container, rex)
    stock_rex = pathlib.Path(tempfile.mkdtemp()) / "stock"
    extract(b.CONTAINER, stock_rex)
    man = json.loads((rex / "manifest.json").read_text())

    s_exp = {b.S_INNER_CRC_OFF + k for k in range(4) if s_img[b.S_INNER_CRC_OFF + k] != stock_s[b.S_INNER_CRC_OFF + k]}
    for nm, ad, old, new in S_EDITS:
        s_exp |= {ad - S_BASE + k for k in range(len(new)) if old[k] != new[k]}
    m_exp = {M_INNER_CRC_OFF + k for k in range(4) if m_img[M_INNER_CRC_OFF + k] != stock_m[M_INNER_CRC_OFF + k]}
    for nm, ad, old, new in M_EDITS:
        m_exp |= {ad - M_BASE + k for k in range(len(new)) if old[k] != new[k]}

    print("\npartition comparison vs stock:")
    for pp in man["partitions"]:
        nb = (rex / f"{pp['name']}.bin").read_bytes()
        sb = (stock_rex / f"{pp['name']}.bin").read_bytes()
        if pp["partition_id"] == 1:
            diff = {k for k, (x, y) in enumerate(zip(nb, sb)) if x != y}
            print(f"  {pp['name']} (id 1): {len(diff)} bytes differ, unexpected {sorted(hex(x) for x in diff - s_exp)}")
            assert diff == s_exp and len(nb) == len(sb)
        elif pp["partition_id"] == 2:
            diff = {k for k, (x, y) in enumerate(zip(nb, sb)) if x != y}
            print(f"  {pp['name']} (id 2): {len(diff)} bytes differ, unexpected {sorted(hex(x) for x in diff - m_exp)}")
            assert diff == m_exp and len(nb) == len(sb)
        else:
            assert nb == sb, pp["name"]
            print(f"  {pp['name']} (id {pp['partition_id']}): IDENTICAL")

    # Verify USB descriptor walk from round-tripped stage0
    s_data = (rex / "stage0_40000.bin").read_bytes()
    off = 0x5daac - S_BASE
    while s_data[off] != 0:
        off += s_data[off]
    assert S_BASE + off == 0x5dbaf, f"descriptor walk ended at {S_BASE+off:#x}"
    assert struct.unpack_from("<I", s_data, 0x5ac94 - S_BASE)[0] == 0x5db45
    assert s_data[0x5db45 - S_BASE:0x5db45 - S_BASE + 31] == HID_REPORT_DESC

    blob = container.read_bytes()
    md5 = hashlib.md5(blob).hexdigest()
    (OUT / (NAME + ".json")).write_text(json.dumps({
        "version": REPORTED_VERSION, "targetPID": "20e4", "md5": md5,
        "binUrl": "local/" + NAME,
        "note": "LOCAL experimental usb-parity-full-v4 (0.6.6.1): one-step BT->USB A2DP yield in main, "
                "clear deferred USB bit on teardown, normal-mode EQ resend, boot-with-USB-seated start, "
                "HID Next/Prev Track (Play 2x/3x), HFP call check before HID. NOT an official Harman image."}, indent=2))
    print(f"\ncontainer: {container}\n  size {len(blob)}  md5 {md5}\n"
          f"  stage0 diff {len(s_exp)} B; main diff {len(m_exp)} B; part2/part3 identical; reports {REPORTED_VERSION}")


if __name__ == "__main__":
    main()
