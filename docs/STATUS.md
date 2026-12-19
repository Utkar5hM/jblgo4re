# Status board

_Lead-owned. Updated 2026-12-19._

## Current state — **COMPLETE & WORKING LIVE (`0.6.6.1` / `usb-parity-full-v4`)**
- **Flashed & confirmed live (`0.6.6.1`, 2026-12-19):** Normal-boot USB-C audio on Windows (including AMD xHCI rear USB-C root port `6&F7C04ED&0&1`) and Linux with working `Speakers (JBL Go 4)` native volume scaling, 5-key HID media controls (`Vol±`, Play/Pause, Next/Prev Track), one-step BT → USB A2DP hand-off, clean unplug → BT teardown, custom EQ resend, boot-with-USB-seated auto-start, and intact BLE/OTA recovery window. Full guide: [`docs/USB_AUDIO_FIRMWARE.md`](USB_AUDIO_FIRMWARE.md) · Patch: [`patches/usb-parity-full-v4/`](../patches/usb-parity-full-v4/). `[live]`
- **Windows BLE OTA fixed (`tools/ota_sender.py`):** Fixed BLE `0x44` 1-byte length framing (`stage0 0x577e0`) and added an 8-packet sliding-window `--ack` mode — streams all 5,752 frames reliably on Windows WinRT BLE. `[live]`
- **Retired leads:** `patches/usb-enum-bisect` and `0.6.5.8 --btquiet` are retired (2026-12-18 Windows PnP forensics proved both stock `0.6.4.0` and patched builds were intermittent on `6&F7C04ED&0&1` prior to `v3`'s 180 ms settle + `byte0 == 1` + unplug teardown fixes). `[live]`

## Reference docs
- [`docs/USB_AUDIO_FIRMWARE.md`](USB_AUDIO_FIRMWARE.md) — Complete user & technical guide for `0.6.6.1` (`usb-parity-full-v4`)
- [`docs/findings/usb-mode.md`](findings/usb-mode.md) — USB audio mode, Plan A', HID, and power-off chord traces
- [`docs/findings/usb-enumeration.md`](findings/usb-enumeration.md) — Windows/Linux enumeration root cause and PnP forensics
- [`docs/findings/buttons.md`](findings/buttons.md) — Button scanner, gesture machine, key table, and volume/Play paths
- [`docs/findings/ota.md`](findings/ota.md) — BLE OTA protocol, A/B banking, CRCs, and recovery analysis
- [`docs/findings/dsp-eq.md`](findings/dsp-eq.md) — Main DSP/EQ routing
- [`docs/findings/power.md`](findings/power.md) — Secondary: plugged-in shutdown candidates (P1, kept untouched)
- [`docs/findings/firmware-images.md`](findings/firmware-images.md) — Dual-core memory map and partition layout

## Optional future polish (low priority)
- **Wall-charger DSP isolation:** Defer `0x4fdc4` DSP acquisition until `IF1 alt 1` (`0x5a0b0`/`0x5a040`) so wall chargers never open the USB controller/stream at all.
- **Linux UAC1 rate-control quirk:** `0x5db23` advertises `bmAttributes = 0x01` while stock `GET_CUR` returns `16000 Hz` (4 B) instead of `48000 Hz` (3 B); test `0x00` separately if Linux ever complains.
- **P1 (secondary):** Plugged-in spontaneous shutdown root-cause (`docs/findings/power.md`) remains unverified live; battery/charge cutoffs remain untouched by design.
