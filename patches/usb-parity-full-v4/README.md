# usb-parity-full-v4 (stage0 + minimal main caves)

Supersedes `usb-parity-full-v3` (`0.6.6.0`), fixing the BT⇄USB handoff, EQ,
boot-plugged, HID media-key, and 18-minute plugged-in auto-standby issues.
Reports **0.6.6.2** (live-verified).

- Build/verify: `python patches/usb-parity-full-v4/build.py`
- Emulated functional test (Unicorn, BOTH `stage0` and `main` caves + 8-byte SP
  alignment check): `python patches/usb-parity-full-v4/emu_test.py captures/patch-candidates/usb-parity-full-v4/stage0_patched.bin captures/patch-candidates/usb-parity-full-v4/main_patched.bin` → **21/21 ALL PASS**
- Container (gitignored): `captures/patch-candidates/usb-parity-full-v4/Go4_ota_all0640_usbparity_full_v4.bin`,
  md5 `32ba33ef8baa2654c56db2fc68d92982` (stage0 diff 792 B, main diff 111 B;
  `part2`/`part3` byte-identical to stock; all 4 outer CRCs + both inner CRCs validated).

## What changed vs `0.6.6.0` (`v3`)
1. **`[main]` One-step BT → USB audio handoff (`MAIN_USBSTART_HOOK` @ `0x922e2` → `0xd50e8`):**
   After `0x9187c(2)`, checks `0x8fa60() == 2` (active HFP call guard), then runs
   the stock media-only A2DP yield (`0x8c138` → `0x8bf80` → `0x8926c` if
   `[r4+0x11]==1`, clears `+0x11/+0x13/+0x14`, `0x8bdd4` release BT selection,
   `0x8cac8`, `0x8c7fc`) without disconnecting BT or disabling BLE.
2. **`[main]` Clear stale deferred USB bit (`MAIN_USBSTOP_HOOK` @ `0x9237a` → `0xd513c`):**
   Clears `0x10000000` via `0x8d658(0x10000000, 0)` before `0x8e8c0()` (runs even
   when `USB state == 0`) so a prompt tone finishing after unplug cannot ghost-start USB.
3. **`[stage0]` Normal-mode custom EQ resend (`CAVEBU` @ `0x4d8dc`):** calls `0x43184`
   right after `0x4fdc4` (without `0x4f278`'s level-32 clobber).
4. **`[stage0]` Power-on with USB-C already plugged in (`BOOTHOOK` @ `0x59e6a` → `0x4d8b8`):**
   On `0x901` in normal mode (`byte0 == 1`) with `0x540a0() != 0` and USB closed,
   returns `2` to `0x59e6e` so stock `0x59e72..0x59e7c` schedules delayed `0x806` (+200 ms).
5. **`[stage0]` HID Next/Prev Track (`0xB5`/`0xB6`) + HFP call priority:**
   Expands Consumer Control HID report to 31 B (`bcdDevice 0x0005`), hooks Play
   double-click (`0x4f87c`) and triple-click (`0x4f892`) through shared `MEDIA`
   helper (`0x4d7a4`), and checks `0x4fae0() >= 2` (active call) before HID.
6. **`[stage0]` No 18-minute auto-standby while connected to power (`IDLEHOOK` @ `0x5526c` → `0x4d954`, added in `0.6.6.2`):**
   Hooks the 1-second `"idle"` timer callback (`0x5526c`). When USB VBUS is
   present (`0x540a0() != 0`, PC or wall charger), holds `idle_seconds`
   (`0x200010b8`) at `0` so `0x907` / State 4 standby (`0x908`) never fires.
   When unplugged on battery (`0x540a0() == 0`), runs the exact stock 1,080 s
   (18 min) countdown → `0x907` → `0x902` reason `1`. NTC thermal (`0x53aec`,
   reason `8`) and low-battery (`0x59328`, reason `6`) cutoffs remain 100% stock.
