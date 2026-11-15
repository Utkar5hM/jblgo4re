#!/usr/bin/env python3
"""Bisect builds for the Windows root-port enumeration failure (offline only).

Each variant = stock 0.6.4.0 stage0 + a subset of the byte ranges of the verified
usb-parity-full-v2 stage0 (run that build first). main/part2/part3 stay stock.

  a  descriptors only: HID config descriptor set, report-descriptor GET branch,
     Feature-Unit controls, bcdDevice. No hooks: normal boot = stock (no USB),
     service mode = stock code serving our descriptors.          reports 0.6.6.1
  b  code only, stock CDC descriptors: plug hook + CAVE0, start redirect + CAVEBU,
     EDIT1, FADDRFIX + SEHOOK. No key/HID-send hooks (no HID endpoint exists).
     Key-table entry 15 type -> 0xff so the Vol+ Vol- BT chord can no longer start
     the AT parser task whose body the caves overwrite.           reports 0.6.6.2

Usage: .venv/bin/python patches/usb-enum-bisect/build.py a|b
"""
import json, pathlib, struct, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from extract_fw import go4_crc32, extract
import repack_fw

BASE = 0x40000
STOCK = ROOT / "captures/firmware0640/stage0_40000.bin"
V2 = ROOT / "captures/patch-candidates/usb-parity-full-v2/stage0_patched.bin"
CONTAINER = ROOT / "captures/Go4_ota_all0640.bin"
CRC_LEN_OFF, CRC_OFF = 0x1e39c, 0x1e3a0

RANGES = {
    "a": [("RGET", 0x5ac58, 10), ("RPTR", 0x5ac94, 4), ("BCDDEV", 0x5dab8, 2),
          ("DTOT", 0x5dac0, 3), ("FUCTL", 0x5daf3, 3), ("DESC", 0x5db34, 59)],
    "b": [("CAVEBU+FADDRCAVE+SECAVE", 0x4d71c, 0x4d768 - 0x4d71c), ("EDIT1", 0x4f27a, 18),
          ("REDIR", 0x4f974, 4), ("FADDRFIX", 0x528ee, 4), ("SEHOOK", 0x52912, 6),
          ("HOOK", 0x59428, 4), ("CAVE0", 0x5e3b8, 32)],
}
# literal edits: (name, addr, old, new)
LITERAL = {
    "a": [("VER3", 0x56616, "3033", "3233"), ("VER4", 0x56622, "3031", "3131")],
    "b": [("VER3", 0x56616, "3033", "3233"), ("VER4", 0x56622, "3031", "3231"),
          ("TBLOFF", 0x5d1b3, "0b", "ff")],
}

def main():
    v = sys.argv[1]
    stock, v2 = STOCK.read_bytes(), V2.read_bytes()
    img = bytearray(stock)
    exp = set()
    for nm, ad, ln in RANGES[v]:
        o = ad - BASE
        img[o:o + ln] = v2[o:o + ln]
        ch = {o + k for k in range(ln) if stock[o + k] != v2[o + k]}
        assert ch, nm
        exp |= ch
        print(f"  {nm:26s} {ad:#x} +{ln}: {len(ch)} bytes changed")
    for nm, ad, old, new in LITERAL[v]:
        o, old, new = ad - BASE, bytes.fromhex(old), bytes.fromhex(new)
        assert stock[o:o + len(old)] == old, nm
        img[o:o + len(new)] = new
        exp |= {o + k for k in range(len(new)) if old[k] != new[k]}
        print(f"  {nm:26s} {ad:#x}: {old.hex()} -> {new.hex()}")
    code_len, _ = struct.unpack_from("<II", img, CRC_LEN_OFF)
    assert code_len == 0x1e39c
    struct.pack_into("<I", img, CRC_OFF, go4_crc32(img[:code_len]))
    out = ROOT / f"captures/patch-candidates/usb-enum-bisect-{v}"
    out.mkdir(parents=True, exist_ok=True)
    part = out / "stage0_patched.bin"
    part.write_bytes(img)
    cont = out / f"Go4_ota_all0640_enum_bisect_{v}.bin"
    repack_fw.repack(CONTAINER, 1, part, cont)
    rex = out / "extract"
    extract(cont, rex)                      # validates all 4 outer CRCs
    srex = pathlib.Path(tempfile.mkdtemp()) / "stock"
    extract(CONTAINER, srex)
    man = json.loads((rex / "manifest.json").read_text())
    assert len(man["partitions"]) == 4
    for p in man["partitions"]:
        nb, sb = (rex / f"{p['name']}.bin").read_bytes(), (srex / f"{p['name']}.bin").read_bytes()
        if p["partition_id"] == 1:
            diff = {k for k, (x, y) in enumerate(zip(nb, sb)) if x != y}
            assert len(nb) == len(sb) and diff - {CRC_OFF + k for k in range(4)} == exp, sorted(map(hex, diff ^ exp))
            print(f"  {p['name']}: {len(diff)} bytes differ from stock, all expected")
        else:
            assert nb == sb
            print(f"  {p['name']}: IDENTICAL")
    import hashlib
    print(cont.relative_to(ROOT), "md5", hashlib.md5(cont.read_bytes()).hexdigest())

main()
