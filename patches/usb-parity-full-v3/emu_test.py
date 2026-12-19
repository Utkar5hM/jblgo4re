#!/usr/bin/env python3
"""Comprehensive Unicorn emulation test suite for usb-parity-full-v3 (0.6.5.9).

Executes the REAL patched stage0 code for:
  - CAVE0 (plug @0x5e3b8)
  - UNPLUGCAVE (unplug @0x5944c)
  - PWROFFCAVE + real 0x59e32 (power-off 0x902)
  - CAVEBU (USB start 0x806 via real router 0x4f7c8)
  - STOPCAVE (USB stop 0x808 via real router 0x4f7c8)
  - PLAYCAVE & VOLCAVE (0xe00, 0xf05, 0xf06 via real router 0x4f7c8)
  - BTCAVE + real key lookup 0x50a24 (all 19 key-table entries)
  - Real stock HID sender 0x5a298 with closed stack

Checks SP 8-byte alignment at every stubbed call boundary.
Usage: python patches/usb-parity-full-v3/emu_test.py <stage0_patched.bin>
"""
import struct
import sys
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED
from unicorn.arm_const import *

BASE, RET = 0x40000, 0x0FFF0000
img = open(sys.argv[1], "rb").read()
USBOBJ = 0x20000598
FADDR_PENDING = 0x20003240


def bl_target(addr):
    hi, lo = struct.unpack_from("<HH", img, addr - BASE)
    s_, i10, j1, j2, i11 = (hi >> 10) & 1, hi & 0x3ff, (lo >> 13) & 1, (lo >> 11) & 1, lo & 0x7ff
    off = (s_ << 24) | ((~(j1 ^ s_) & 1) << 23) | ((~(j2 ^ s_) & 1) << 22) | (i10 << 12) | (i11 << 1)
    return addr + 4 + (off - (1 << 25) if s_ else off)


def machine(stubs):
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(BASE, 0x20000)
    uc.mem_write(BASE, img)
    uc.mem_map(0x20000000, 0x10000)
    uc.mem_map(RET, 0x1000)
    calls = []
    misaligned = []

    def code(uc, addr, size, _):
        if addr in stubs:
            sp = uc.reg_read(UC_ARM_REG_SP)
            if sp % 8 != 0:
                misaligned.append((addr, sp))
            r = [uc.reg_read(x) for x in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2)]
            calls.append((addr, *r))
            v = stubs[addr]
            uc.reg_write(UC_ARM_REG_R0, (v(uc) if callable(v) else v) & 0xffffffff)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)

    uc.hook_add(UC_HOOK_CODE, code)

    def bad(uc, access, addr, size, value, _):
        raise RuntimeError(f"unmapped access {addr:#x} pc={uc.reg_read(UC_ARM_REG_PC):#x}")

    uc.hook_add(UC_HOOK_MEM_UNMAPPED, bad)
    return uc, calls, misaligned


def call(uc, fn, *args):
    for reg, a in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
        uc.reg_write(reg, a)
    sp0 = 0x2000f000
    uc.reg_write(UC_ARM_REG_SP, sp0)
    uc.reg_write(UC_ARM_REG_LR, RET | 1)
    uc.emu_start(fn | 1, RET, count=50000)
    assert uc.reg_read(UC_ARM_REG_PC) == RET, hex(uc.reg_read(UC_ARM_REG_PC))
    assert uc.reg_read(UC_ARM_REG_SP) == sp0, "stack imbalance"
    return uc.reg_read(UC_ARM_REG_R0)


def posted(calls):
    return [c[1] for c in calls if c[0] == 0x51ff8]


fails = 0


def check(name, cond, detail=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))
    fails += not cond


# --- 1. CAVE0 (plug @0x59428): byte0 == 1 ONLY, 8-byte SP aligned ---
cave0 = bl_target(0x59428)
for mode, want_ev in ((0, []), (1, [0x806]), (2, []), (3, [])):
    uc, calls, mis = machine({0x59a14: mode, 0x51ff8: 0})
    r0 = call(uc, cave0)
    r1, r2 = uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)
    check(f"CAVE0 mode={mode} -> post {[hex(x) for x in posted(calls)]}, ret=({r0:#x},{r1},{r2}), aligned={not mis}",
          posted(calls) == want_ev and (r0, r1, r2) == (0xc00, 0, 0) and not mis)

# --- 2. CAVEBU (router 0x806): re-entry, cable, readiness, settle, timeout, session clear ---
# 2a. Already open (refcount == 1) -> abort immediately
uc, calls, mis = machine({0x540a0: 1, 0x4f4d2: 2, 0x453fc: 0, 0x5b4d8: 0, 0x4fdc4: 0})
uc.mem_write(USBOBJ + 4, struct.pack("<I", 1))
call(uc, 0x4f7c8, 0x806, 0, 0)
check("CAVEBU refcount=1 -> aborts without calling 0x4fdc4 or delaying", not calls and not mis)

# 2b. Cable absent (0x540a0 == 0) -> abort immediately
uc, calls, mis = machine({0x540a0: 0, 0x4f4d2: 2, 0x453fc: 0, 0x5b4d8: 0, 0x4fdc4: 0})
call(uc, 0x4f7c8, 0x806, 0, 0)
check("CAVEBU cable=0 -> aborts without calling 0x4fdc4", [c[0] for c in calls] == [0x540a0] and not mis)

# 2c. Main already ready (>=2), cable=1 -> no 0x453fc, 18x settle, recheck cable, clear session, call 0x4fdc4
uc, calls, mis = machine({0x540a0: 1, 0x4f4d2: 2, 0x453fc: 0, 0x5b4d8: 0, 0x4fdc4: 0})
uc.mem_write(USBOBJ, b"\x01")
uc.mem_write(FADDR_PENDING, b"\x07")
call(uc, 0x4f7c8, 0x806, 0, 0)
delays = [c[1] for c in calls if c[0] == 0x5b4d8]
check("CAVEBU main ready -> no 0x453fc, 18x10ms settle, clears configured+FADDR, calls 0x4fdc4",
      0x453fc not in [c[0] for c in calls]
      and len(delays) == 18 and all(d == 10000 for d in delays)
      and calls[-1][0] == 0x4fdc4
      and uc.mem_read(USBOBJ, 1) == b"\x00"
      and uc.mem_read(FADDR_PENDING, 1) == b"\x00"
      and not mis)

# 2d. Main state 1 -> wakes via 0x453fc(0,7,10) once, polls until >=2, settles 18x, calls 0x4fdc4
polls = [1, 1, 1, 2]
uc, calls, mis = machine({
    0x540a0: 1,
    0x4f4d2: lambda _uc: polls.pop(0) if polls else 2,
    0x453fc: 0, 0x5b4d8: 0, 0x4fdc4: 0,
})
call(uc, 0x4f7c8, 0x806, 0, 0)
wakes = [c for c in calls if c[0] == 0x453fc]
check("CAVEBU main=1->2 -> 1x 0x453fc(0,7,10), polls, 18x settle, calls 0x4fdc4",
      wakes == [(0x453fc, 0, 7, 10)] and calls[-1][0] == 0x4fdc4 and not mis)

# 2e. Main timeout (stays 1 for >100 polls) -> ABORTS, 0x4fdc4 NOT called
uc, calls, mis = machine({0x540a0: 1, 0x4f4d2: 1, 0x453fc: 0, 0x5b4d8: 0, 0x4fdc4: 0})
call(uc, 0x4f7c8, 0x806, 0, 0)
check("CAVEBU main timeout -> aborts without calling 0x4fdc4",
      0x4fdc4 not in [c[0] for c in calls]
      and len([c for c in calls if c[0] == 0x5b4d8]) == 100
      and not mis)

# 2f. Cable pulled during 180ms settle -> ABORTS before 0x4fdc4
cable_seq = [1, 0]
uc, calls, mis = machine({
    0x540a0: lambda _uc: cable_seq.pop(0) if cable_seq else 0,
    0x4f4d2: 2, 0x453fc: 0, 0x5b4d8: 0, 0x4fdc4: 0,
})
call(uc, 0x4f7c8, 0x806, 0, 0)
check("CAVEBU cable pulled during settle -> aborts before 0x4fdc4",
      0x4fdc4 not in [c[0] for c in calls] and not mis)

# --- 3. STOPCAVE (router 0x808): underflow guard + session clear ---
uc, calls, mis = machine({0x4fe54: 0})
call(uc, 0x4f7c8, 0x808, 0, 0)
check("STOPCAVE refcount=0 -> no-op (prevents underflow)", not calls and not mis)

uc, calls, mis = machine({0x4fe54: 0})
uc.mem_write(USBOBJ, b"\x01")
uc.mem_write(USBOBJ + 4, struct.pack("<I", 1))
uc.mem_write(FADDR_PENDING, b"\x09")
call(uc, 0x4f7c8, 0x808, 0, 0)
check("STOPCAVE refcount=1 -> clears configured+FADDR, calls 0x4fe54",
      [c[0] for c in calls] == [0x4fe54]
      and uc.mem_read(USBOBJ, 1) == b"\x00"
      and uc.mem_read(FADDR_PENDING, 1) == b"\x00"
      and not mis)

# --- 4. UNPLUGCAVE (@0x5944c): plain teardown on mode=1, refcount untouched ---
unplug = bl_target(0x5944c)
for mode, rc, want_ev, want_cfg in (
    (1, 1, [0x808], 0),
    (1, 0, [],      1),
    (0, 1, [],      1),
    (2, 1, [],      1),
):
    uc, calls, mis = machine({0x59a14: mode, 0x51ff8: 0})
    uc.mem_write(USBOBJ, b"\x01")
    uc.mem_write(USBOBJ + 4, struct.pack("<I", rc))
    r0 = call(uc, unplug)
    r1, r2 = uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)
    got_rc = struct.unpack("<I", uc.mem_read(USBOBJ + 4, 4))[0]
    got_cfg = uc.mem_read(USBOBJ, 1)[0]
    check(f"UNPLUGCAVE mode={mode} rc={rc} -> post {[hex(x) for x in posted(calls)]}, cfg={got_cfg}, rc={got_rc}",
          posted(calls) == want_ev and got_cfg == want_cfg and got_rc == rc
          and (r0, r1, r2) == (0xc01, 0, 0) and not mis)

# --- 5. PWROFFCAVE (@0x59e98 via real 0x59e32 for 0x902) ---
# Note: 0x59e32 expects pushed {r3,r4,r5,lr} at entry (function starts at 0x59e30: push {r3,r4,r5,lr})
for mode, rc, want_calls in (
    (1, 1, [0x59a14, 0x4fe54]),
    (1, 0, [0x59a14]),
    (2, 1, [0x59a14, 0x4fe54, 0x4f248, 0x4f3e4]),
):
    uc, calls, mis = machine({0x59a14: mode, 0x4fe54: 0, 0x4f248: 0, 0x4f3e4: 0})
    uc.mem_write(USBOBJ, b"\x01")
    uc.mem_write(USBOBJ + 4, struct.pack("<I", rc))
    uc.mem_write(FADDR_PENDING, b"\x05")
    call(uc, 0x59e30, 0x902, 0, 0)
    got = [c[0] for c in calls]
    cfg_ok = (uc.mem_read(USBOBJ, 1) == b"\x00" and uc.mem_read(FADDR_PENDING, 1) == b"\x00") if (mode == 1 and rc == 1) else True
    check(f"0x902 poweroff mode={mode} rc={rc} -> {[hex(x) for x in got]}",
          got == want_calls and cfg_ok and not mis)

# --- 6. Key table + BTCAVE (@0x50a24) ---
def key_machine(rc, cfg=1):
    uc, calls, mis = machine({0x51ff8: 0, 0x4d674: 1})
    uc.mem_write(0x20000204, struct.pack("<I", 0x20008000))
    uc.mem_write(0x20001170, struct.pack("<III", 0x5d080, 19, 0x4d675))
    uc.mem_write(USBOBJ, bytes([cfg]))
    uc.mem_write(USBOBJ + 4, struct.pack("<I", rc))
    return uc, calls, mis

tbl = img[0x5d080 - BASE:0x5d080 - BASE + 19 * 20]
all_keys_ok = True
for i in range(19):
    mask, hi = struct.unpack_from("<II", tbl, i * 20)
    ev = struct.unpack_from("<H", tbl, i * 20 + 16)[0]
    uc, calls, mis = key_machine(0, cfg=0)
    call(uc, 0x50a24, mask, hi & 0xffffff, hi >> 24)
    want = [0x806] if ev == 0xe09 else [ev]
    if posted(calls) != want or mis:
        all_keys_ok = False
        print(f"  key entry {i} failed: got {posted(calls)} want {want} mis={mis}")
check("all 19 key-table entries dispatch properly", all_keys_ok)

for rc, want_ev, want_cfg in ((0, 0x806, 1), (1, 0x808, 0)):
    uc, calls, mis = key_machine(rc, cfg=1)
    call(uc, 0x50a24, 0x02, 0, 0x11)
    got_rc = struct.unpack("<I", uc.mem_read(USBOBJ + 4, 4))[0]
    got_cfg = uc.mem_read(USBOBJ, 1)[0]
    check(f"BT triple rc={rc} -> post {[hex(x) for x in posted(calls)]}, cfg={got_cfg}, rc_unchanged={got_rc==rc}",
          posted(calls) == [want_ev] and got_cfg == want_cfg and got_rc == rc and not mis)

# --- 7. PLAYCAVE & VOLCAVE (USB HID vs BT mode) ---
def run_router(ev, cfg, sem, links=1):
    sent = []
    def hid(uc):
        sent.append((bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R0), 1))[0], uc.reg_read(UC_ARM_REG_R1)))
        return 1
    stubs = {0x5a298: hid, 0x4fa90: links, 0x424c0: 0, 0x4fae0: 0, 0x4fb88: 0,
             0x4fa04: 0, 0x4fa38: 0, 0x4f510: 0}
    uc, calls, mis = machine(stubs)
    uc.mem_write(USBOBJ, bytes([cfg]))
    uc.mem_write(USBOBJ + 0x30, struct.pack("<I", sem))
    call(uc, 0x4f7c8, ev, 0, 0)
    return sent, [c[0] for c in calls], mis

# Play with USB HID active + BT link active -> HID ONLY, NO BT AVRCP double-toggle!
sent, seq, mis = run_router(0xe00, cfg=1, sem=0x20009000, links=1)
check("Play (USB active + BT linked) -> HID 04/00 ONLY, skips 0x4fa90 & 0x4fa38",
      sent == [(0x04, 1), (0x00, 1)] and 0x4fa90 not in seq and 0x4fa38 not in seq and not mis)

# Play with USB disconnected (cfg=0, even if sem still nonzero) -> BT AVRCP ONLY!
sent, seq, mis = run_router(0xe00, cfg=0, sem=0x20009000, links=1)
check("Play (USB unplugged, cfg=0 + BT linked) -> NO HID, runs stock 0x4fa90 -> 0x4fa38",
      sent == [] and 0x4fa90 in seq and 0x4fa38 in seq and not mis)

# Vol+ with USB active -> HID 01/00 ONLY, skips speaker 0x4f510
sent, seq, mis = run_router(0xf05, cfg=1, sem=0x20009000, links=1)
check("Vol+ (USB active) -> HID 01/00 ONLY, skips 0x4f510",
      sent == [(0x01, 1), (0x00, 1)] and 0x4f510 not in seq and not mis)

# Vol+ after unplug (cfg=0, even if sem nonzero) -> speaker 0x4f510 ONLY (zero 2s freeze!)
sent, seq, mis = run_router(0xf05, cfg=0, sem=0x20009000, links=1)
check("Vol+ (after unplug, cfg=0) -> NO HID, calls speaker 0x4f510",
      sent == [] and 0x4f510 in seq and not mis)

# --- 8. Stock sender with closed stack returns -5 immediately ---
uc, calls, mis = machine({0x5a5a4: 0, 0x59db8: 0})
uc.mem_write(USBOBJ, b"\x01")
r = call(uc, 0x5a298, 0x4d7d4, 1)
check("stock 0x5a298 with sem=0 -> returns -5 immediately", r == 0xfffffffb and not calls and not mis)

print("\nALL PASS" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
