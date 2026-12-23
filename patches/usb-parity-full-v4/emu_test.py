#!/usr/bin/env python3
"""Unicorn emulation suite for usb-parity-full-v4 (0.6.6.1) — tests BOTH stage0 and main.

Checks 8-byte SP alignment at every stubbed call boundary.
Usage: python patches/usb-parity-full-v4/emu_test.py <stage0_patched.bin> <main_patched.bin>
"""
import struct
import sys
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED
from unicorn.arm_const import *

S_BASE, M_BASE, RET = 0x40000, 0x0, 0x0FFF0000
s_img = open(sys.argv[1], "rb").read()
m_img = open(sys.argv[2], "rb").read()
USBOBJ = 0x20000598
FADDR_PENDING = 0x20003240


def bl_target(img, base, addr):
    hi, lo = struct.unpack_from("<HH", img, addr - base)
    s_, i10, j1, j2, i11 = (hi >> 10) & 1, hi & 0x3ff, (lo >> 13) & 1, (lo >> 11) & 1, lo & 0x7ff
    off = (s_ << 24) | ((~(j1 ^ s_) & 1) << 23) | ((~(j2 ^ s_) & 1) << 22) | (i10 << 12) | (i11 << 1)
    return addr + 4 + (off - (1 << 25) if s_ else off)


def make_uc(img, base, map_size, ram_base, ram_size, stubs, extra_maps=()):
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(base, map_size)
    uc.mem_write(base, img)
    uc.mem_map(ram_base, ram_size)
    uc.mem_map(RET, 0x1000)
    for ma, ms in extra_maps:
        uc.mem_map(ma, ms)
    calls, mis = [], []

    def code(uc, addr, size, _):
        if addr in stubs:
            sp = uc.reg_read(UC_ARM_REG_SP)
            if sp % 8 != 0:
                mis.append((addr, sp))
            r = [uc.reg_read(x) for x in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2)]
            calls.append((addr, *r))
            v = stubs[addr]
            uc.reg_write(UC_ARM_REG_R0, (v(uc) if callable(v) else v) & 0xffffffff)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)

    uc.hook_add(UC_HOOK_CODE, code)
    uc.hook_add(UC_HOOK_MEM_UNMAPPED, lambda uc, a, addr, sz, val, _: (_ for _ in ()).throw(
        RuntimeError(f"unmapped {addr:#x} pc={uc.reg_read(UC_ARM_REG_PC):#x}")))
    return uc, calls, mis


def call(uc, fn, sp0, *args):
    for reg, a in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
        uc.reg_write(reg, a)
    uc.reg_write(UC_ARM_REG_SP, sp0)
    uc.reg_write(UC_ARM_REG_LR, RET | 1)
    uc.emu_start(fn | 1, RET, count=50000)
    assert uc.reg_read(UC_ARM_REG_PC) == RET, hex(uc.reg_read(UC_ARM_REG_PC))
    assert uc.reg_read(UC_ARM_REG_SP) == sp0, "stack imbalance"
    return uc.reg_read(UC_ARM_REG_R0)


fails = 0
def check(name, cond, detail=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))
    fails += not cond


# ==================== STAGE0 TESTS ====================
def s_uc(stubs):
    return make_uc(s_img, S_BASE, 0x20000, 0x20000000, 0x10000, stubs)

# 1. CAVEBU calls 0x4fdc4 THEN 0x43184 (custom EQ resend)
uc, calls, mis = s_uc({0x540a0: 1, 0x4f4d2: 2, 0x453fc: 0, 0x5b4d8: 0, 0x4fdc4: 0, 0x43184: 0})
call(uc, 0x4f7c8, 0x2000f000, 0x806, 0, 0)
check("stage0 CAVEBU -> 18x settle, 0x4fdc4, then 0x43184 (EQ resend)",
      [c[0] for c in calls[-2:]] == [0x4fdc4, 0x43184] and not mis)

# 2. BOOTCAVE (0x901 via real 0x59e30)
for mode, cable, rc, want_delayed in (
    (1, 1, 0, True),    # normal boot + USB seated -> schedule delayed 0x806
    (1, 0, 0, False),   # normal boot + no cable -> no 0x806
    (1, 1, 1, False),   # normal boot + USB already open -> no 0x806
    (0, 1, 0, False),   # off-charging -> no 0x806
    (2, 1, 0, True),    # service mode -> stock delayed 0x806
):
    uc, calls, mis = s_uc({0x59a14: mode, 0x540a0: cable, 0x51e20: 0})
    uc.mem_write(USBOBJ + 4, struct.pack("<I", rc))
    call(uc, 0x59e30, 0x2000f000, 0x901, 0, 0)
    delayed = [c for c in calls if c[0] == 0x51e20]
    ok = (delayed == [(0x51e20, 0x806, 0, 0)]) if want_delayed else (not delayed)
    check(f"stage0 0x901 boot mode={mode} cable={cable} rc={rc} -> delayed_0x806={bool(delayed)}", ok and not mis)

# 3. Play / Next / Prev HID + HFP call priority
def run_media(ev, cfg, sem, call_state=0, links=1):
    sent = []
    def hid(uc):
        sent.append((bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R0), 1))[0], uc.reg_read(UC_ARM_REG_R1)))
        return 1
    stubs = {0x5a298: hid, 0x4fa90: links, 0x424c0: 0, 0x4fae0: call_state,
             0x4fb88: 0, 0x4fa04: 0, 0x4fa38: 0, 0x4f9d4: 0, 0x4fa68: 0}
    uc, calls, mis = s_uc(stubs)
    uc.mem_write(USBOBJ, bytes([cfg]))
    uc.mem_write(USBOBJ + 0x30, struct.pack("<I", sem))
    call(uc, 0x4f7c8, 0x2000f000, ev, 0, 0)
    return sent, [c[0] for c in calls], mis

for ev, rep, bt_fn, name in (
    (0xe00, 0x04, 0x4fa38, "Play"),
    (0xe02, 0x08, 0x4f9d4, "Next"),
    (0xe03, 0x10, 0x4fa68, "Prev"),
):
    sent, seq, mis = run_media(ev, cfg=1, sem=0x20009000, call_state=0)
    check(f"stage0 {name} (USB active) -> HID {rep:#04x}/00 ONLY, no BT {bt_fn:#x}",
          sent == [(rep, 1), (0x00, 1)] and bt_fn not in seq and not mis)
    sent, seq, mis = run_media(ev, cfg=0, sem=0x20009000, call_state=0)
    check(f"stage0 {name} (BT mode) -> NO HID, runs stock BT {bt_fn:#x}",
          sent == [] and bt_fn in seq and not mis)

# HFP call active (0x4fae0 == 2) -> Play must NOT send HID, MUST call 0x4fb88!
sent, seq, mis = run_media(0xe00, cfg=1, sem=0x20009000, call_state=2)
check("stage0 Play during active HFP call -> NO HID, calls stock 0x4fb88",
      sent == [] and 0x4fb88 in seq and not mis)

# ==================== MAIN TESTS ====================
def m_uc(stubs):
    return make_uc(m_img, M_BASE, 0xe0000, 0x20020000, 0x30000, stubs, extra_maps=[(0x40c000, 0x2000)])

# 4. MAIN_USBSTART_CAVE (@0xd50e8): active A2DP streaming -> yields A2DP + releases BT selection
def test_main_start(a2dp_addr, a2dp_active, hfp_state=0):
    req_captured = []
    def memcpy_stub(uc):
        dst, src, n = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)
        uc.mem_write(dst, bytes(uc.mem_read(src, n)))
        return dst
    def stop_a2dp_stub(uc):
        p = uc.reg_read(UC_ARM_REG_R0)
        req_captured.append(bytes(uc.mem_read(p, 8)))
        return 0
    stubs = {
        0x9187c: 0,
        0x8fa60: hfp_state,
        0x8c138: a2dp_addr,
        0x8bf80: 0x20029000 if a2dp_addr else 0,
        0x40cb3c: memcpy_stub,
        0x8926c: stop_a2dp_stub,
        0x8bdd4: 0,
        0x8cac8: 0,
        0x8c7fc: 0,
    }
    uc, calls, mis = m_uc(stubs)
    if a2dp_addr:
        uc.mem_write(a2dp_addr, bytes([0x11, 0x22, 0x33, 0x44, 0x55, 0x66]))
        uc.mem_write(0x20029000 + 4, struct.pack("<H", 0x0042))   # handle
        uc.mem_write(0x20029000 + 0x11, bytes([a2dp_active, 0, 1, 1]))
    cave = bl_target(m_img, M_BASE, 0x922e2)
    call(uc, cave, 0x2004e000, 2)
    return uc, calls, mis, req_captured

uc, calls, mis, reqs = test_main_start(0x2002a000, a2dp_active=1)
check("main USBSTART (BT streaming) -> 0x9187c(2), 0x8fa60, 0x8926c([0,0,bdaddr]), clears +11/+13/+14, 0x8bdd4(0x42), 0x8cac8, 0x8c7fc",
      [c[0] for c in calls] == [0x9187c, 0x8fa60, 0x8c138, 0x8bf80, 0x40cb3c, 0x8926c, 0x8bdd4, 0x8cac8, 0x8c7fc]
      and reqs == [bytes([0, 0, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66])]
      and uc.mem_read(0x20029000 + 0x11, 4) == b"\x00\x00\x00\x00"
      and [c[1] for c in calls if c[0] == 0x8bdd4] == [0x42]
      and not mis)

uc, calls, mis, reqs = test_main_start(0x2002a000, a2dp_active=1, hfp_state=2)
check("main USBSTART (HFP call active) -> skips A2DP yield cleanly",
      [c[0] for c in calls] == [0x9187c, 0x8fa60] and not reqs and not mis)

uc, calls, mis, reqs = test_main_start(0x2002a000, a2dp_active=0)
check("main USBSTART (BT idle) -> skips 0x8926c, still releases selection 0x8bdd4 + 0x8cac8 + 0x8c7fc",
      [c[0] for c in calls] == [0x9187c, 0x8fa60, 0x8c138, 0x8bf80, 0x8bdd4, 0x8cac8, 0x8c7fc] and not reqs and not mis)

uc, calls, mis, reqs = test_main_start(0, a2dp_active=0)
check("main USBSTART (no BT) -> calls 0x9187c(2), 0x8fa60, 0x8c138 -> returns cleanly",
      [c[0] for c in calls] == [0x9187c, 0x8fa60, 0x8c138] and not mis)

# 5. MAIN_USBSTOP_CAVE (@0x9237a): clears stale deferred bit 0x10000000 EVEN when state==0, then returns 0x8e8c0()
uc, calls, mis = m_uc({0x8e8c0: 0, 0x8d658: 0})
cave = bl_target(m_img, M_BASE, 0x9237a)
r0 = call(uc, cave, 0x2004e000)
check("main USBSTOP (state=0) -> clears 0x10000000 first, then returns 0x8e8c0()=0",
      calls == [(0x8d658, 0x10000000, 0, 0), (0x8e8c0, 0, 0, 0)] and r0 == 0 and not mis)

# 6. IDLEHOOK (@0x5526c -> IDLECAVE): never times out while USB power (VBUS) is present;
#    on battery, runs stock 1,080s (18-min) countdown and posts 0x907.
uc, calls, mis = s_uc({0x540a0: 1, 0x51ff8: 0})
uc.mem_write(0x200010b8, struct.pack("<I", 0x437))  # 1,079 s
call(uc, 0x5526c, 0x20007000)
cnt = struct.unpack("<I", uc.mem_read(0x200010b8, 4))[0]
check("IDLEHOOK (plugged into PC/wall, 1079s) -> resets idle_seconds=0, no 0x907",
      calls == [(0x540a0, 0, 0, 0)] and cnt == 0 and not mis)

uc, calls, mis = s_uc({0x540a0: 0, 0x51ff8: 0})
uc.mem_write(0x200010b8, struct.pack("<I", 100))
call(uc, 0x5526c, 0x20007000)
cnt = struct.unpack("<I", uc.mem_read(0x200010b8, 4))[0]
check("IDLEHOOK (on battery, 100s) -> increments to 101, no 0x907",
      calls == [(0x540a0, 0, 0, 0)] and cnt == 101 and not mis)

uc, calls, mis = s_uc({0x540a0: 0, 0x51ff8: 0})
uc.mem_write(0x200010b8, struct.pack("<I", 0x437))  # 1,079 s
call(uc, 0x5526c, 0x20007000)
cnt = struct.unpack("<I", uc.mem_read(0x200010b8, 4))[0]
check("IDLEHOOK (on battery, 1079s) -> increments to 1080 (0x438) and posts 0x907",
      calls == [(0x540a0, 0, 0, 0), (0x51ff8, 0x907, 0, 0)] and cnt == 0x438 and not mis)

print("\nALL PASS" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
