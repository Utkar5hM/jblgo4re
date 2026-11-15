#!/usr/bin/env python3
"""Functional check of the v2 caves by emulating the PATCHED stage0 image (Unicorn).

Real code is executed for the key lookup/post (0x50a24), the router (0x4f7c8),
BTCAVE, PLAYCAVE and VOLCAVE. Only their leaf callees (event post, HID send, IPC
helpers) are replaced by recording stubs. Usage: emu_test.py <stage0_patched.bin>
"""
import struct, sys
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED
from unicorn.arm_const import *

BASE, RET = 0x40000, 0x0FFF0000
img = open(sys.argv[1], "rb").read()
USBOBJ = 0x20000598


def machine(stubs):
    """stubs: {addr: retval or callable(uc)->retval}. Returns (uc, calls)."""
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(BASE, 0x20000); uc.mem_write(BASE, img)
    uc.mem_map(0x20000000, 0x10000)
    uc.mem_map(RET, 0x1000)
    calls = []

    def code(uc, addr, size, _):
        if addr in stubs:
            r = [uc.reg_read(x) for x in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2)]
            calls.append((addr, *r))
            v = stubs[addr]
            uc.reg_write(UC_ARM_REG_R0, (v(uc) if callable(v) else v) & 0xffffffff)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)
    uc.hook_add(UC_HOOK_CODE, code)

    def bad(uc, access, addr, size, value, _):
        raise RuntimeError(f"unmapped access {addr:#x} pc={uc.reg_read(UC_ARM_REG_PC):#x}")
    uc.hook_add(UC_HOOK_MEM_UNMAPPED, bad)
    return uc, calls


def call(uc, fn, *args):
    for reg, a in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
        uc.reg_write(reg, a)
    sp0 = 0x2000f000
    uc.reg_write(UC_ARM_REG_SP, sp0)
    uc.reg_write(UC_ARM_REG_LR, RET | 1)
    uc.emu_start(fn | 1, RET, count=20000)
    assert uc.reg_read(UC_ARM_REG_PC) == RET, hex(uc.reg_read(UC_ARM_REG_PC))
    assert uc.reg_read(UC_ARM_REG_SP) == sp0, "stack imbalance"
    return uc.reg_read(UC_ARM_REG_R0)


def key_machine(refcount):
    # 0x50a24 reads: [0x20000200+4] -> device obj {+4 diag cb, +8 translate};
    # 0x20001170 = {table ptr, count, filter}
    uc, calls = machine({0x51ff8: 0, 0x4d674: 1})
    uc.mem_write(0x20000204, struct.pack("<I", 0x20008000))        # obj, cbs = 0
    uc.mem_write(0x20001170, struct.pack("<III", 0x5d080, 19, 0x4d675))
    uc.mem_write(USBOBJ + 4, struct.pack("<I", refcount))
    return uc, calls


def posted(calls):
    return [c[1] for c in calls if c[0] == 0x51ff8]


fails = 0
def check(name, cond, detail=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))
    fails += not cond


# --- 1. every key-table entry still posts its own event (except the re-purposed one)
tbl = img[0x5d080 - BASE:0x5d080 - BASE + 19 * 20]
for i in range(19):
    mask, hi = struct.unpack_from("<II", tbl, i * 20)
    ev = struct.unpack_from("<H", tbl, i * 20 + 16)[0]
    uc, calls = key_machine(0)
    call(uc, 0x50a24, mask, hi & 0xffffff, hi >> 24)
    want = [0x806] if ev == 0xe09 else [ev]
    check(f"key entry {i:2d} mask {mask:#04x} type {hi >> 24:#04x} -> {[hex(x) for x in posted(calls)]}",
          posted(calls) == want)
    assert all(c[2] == 0 and c[3] == 0 for c in calls if c[0] == 0x51ff8), "r1/r2 must be 0"

# --- 2. BT triple click: start when closed, stop (refcount forced to 1) when open
for rc, want_ev, want_rc in ((0, 0x806, 0), (1, 0x808, 1), (3, 0x808, 1)):
    uc, calls = key_machine(rc)
    call(uc, 0x50a24, 0x02, 0, 0x11)
    got_rc = struct.unpack("<I", uc.mem_read(USBOBJ + 4, 4))[0]
    check(f"BT triple, refcount {rc} -> post {hex(posted(calls)[0])}, refcount {got_rc}",
          posted(calls) == [want_ev] and got_rc == want_rc)
# BT single click and 5 s hold untouched; old diag chord gone
for mask, typ, want in ((0x02, 3, [0xe04]), (0x02, 7, [0xe05]), (0x62, 0x0b, []), (0x02, 2, [])):
    uc, calls = key_machine(1)
    call(uc, 0x50a24, mask, 0, typ)
    check(f"mask {mask:#04x} type {typ:#04x} -> {[hex(x) for x in posted(calls)]}", posted(calls) == want)

# --- 3. Play click through the real router: press report, release report, then stock logic
def router(ev, links=0, sender=1):
    sent = []
    def hid(uc):
        sent.append((bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R0), 1))[0], uc.reg_read(UC_ARM_REG_R1),
                     uc.reg_read(UC_ARM_REG_SP) % 8))
        return sender
    stubs = {0x5a298: hid, 0x4fa90: links, 0x424c0: 0, 0x4fae0: 0, 0x4fb88: 0, 0x4fa04: 0,
             0x4fa38: 0, 0x4f510: 0}
    uc, calls = machine(stubs)
    r = call(uc, 0x4f7c8, ev, 0, 0)
    return r, sent, [c[0] for c in calls]

r, sent, seq = router(0xe00)
check(f"Play click -> HID reports {[hex(s[0]) for s in sent]} len {[s[1] for s in sent]}",
      [s[:2] for s in sent] == [(0x04, 1), (0x00, 1)] and r == 1)
check("Play: SP 8-byte aligned at both sender calls", all(s[2] == 0 for s in sent))
check("Play: stock 0xe00 logic still runs after the reports (0x4fa90, 0x424c0, 0x4fae0)",
      seq[2:5] == [0x4fa90, 0x424c0, 0x4fae0], str([hex(x) for x in seq]))
r, sent, seq = router(0xe00, links=1)
check("Play with a BT link: stock media command still sent (0x4fa38)", 0x4fa38 in seq)

# --- 4. Vol keys unchanged from the live-proven build
for ev, rep in ((0xf05, 0x01), (0xf06, 0x02)):
    r, sent, seq = router(ev)
    check(f"event {ev:#x} -> HID {[hex(s[0]) for s in sent]}", [s[0] for s in sent] == [rep, 0x00])

# --- 5. real stock sender returns at once when the USB stack is closed (sem == 0)
uc, calls = machine({0x5a5a4: 0, 0x59db8: 0})
uc.mem_write(USBOBJ, b"\x01")                       # stale 'configured', semaphore freed
r = call(uc, 0x5a298, 0x4d7c0, 1)
check("sender with stack closed: returns -5, no submit, busy stays 0",
      r == 0xfffffffb and not calls and uc.mem_read(USBOBJ + 2, 1) == b"\x00")

# --- 6. USB start/stop sequencing through the real router (and the btquiet variant)
def bl_target(addr):
    hi, lo = struct.unpack_from("<HH", img, addr - BASE)
    s_, i10, j1, j2, i11 = (hi >> 10) & 1, hi & 0x3ff, (lo >> 13) & 1, (lo >> 11) & 1, lo & 0x7ff
    off = (s_ << 24) | ((~(j1 ^ s_) & 1) << 23) | ((~(j2 ^ s_) & 1) << 22) | (i10 << 12) | (i11 << 1)
    return addr + 4 + (off - (1 << 25) if s_ else off)

quiet = bl_target(0x4f97a) != 0x4fe54
print(f"variant: {'btquiet' if quiet else 'plain v2'}")
seqstubs = {0x453fc: 0, 0x4f4d2: 2, 0x5b4d8: 0, 0x51424: 0, 0x4fdc4: 0, 0x4fe54: 0, 0x4f248: 0}
uc, calls = machine(seqstubs); call(uc, 0x4f7c8, 0x806, 0, 0)
want = [0x453fc, 0x4f4d2] + ([0x51424] if quiet else []) + [0x4fdc4]
check(f"0x806 -> {[hex(c[0]) for c in calls]}", [c[0] for c in calls] == want)
uc, calls = machine(seqstubs); call(uc, 0x4f7c8, 0x808, 0, 0)
want = [0x4fe54] + ([0x4f248] if quiet else [])
check(f"0x808 -> {[hex(c[0]) for c in calls]}", [c[0] for c in calls] == want)
if quiet:
    cave = bl_target(0x5944c)
    for mode, rc, want_post, want_rc in ((1, 2, [0x808], 1), (1, 0, [], 0), (2, 2, [], 2), (3, 1, [0x808], 1)):
        uc, calls = machine({0x59a14: mode, 0x51ff8: 0})
        uc.mem_write(USBOBJ + 4, struct.pack("<I", rc))
        r0 = call(uc, cave)
        r1, r2 = uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)
        got_rc = struct.unpack("<I", uc.mem_read(USBOBJ + 4, 4))[0]
        check(f"unplug, mode {mode}, refcount {rc} -> post {[hex(x) for x in posted(calls)]}, "
              f"refcount {got_rc}, returns ({r0:#x},{r1},{r2})",
              posted(calls) == want_post and got_rc == want_rc and (r0, r1, r2) == (0xc01, 0, 0))
else:
    check("unplug post site is stock", img[0x5944c - BASE:0x5944c - BASE + 4] == bytes.fromhex("40f60140"))

print("\nALL PASS" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
