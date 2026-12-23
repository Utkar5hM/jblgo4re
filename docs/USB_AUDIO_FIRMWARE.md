# JBL Go 4 USB-C Audio Firmware (`0.6.6.2` / `usb-parity-full-v4`)

Complete technical guide for the finished, live-verified USB-C audio firmware on the **JBL Go 4** (base `0.6.4.0`, PID `0x20e4`, Zgmicro WS9652A).

## Features (all confirmed live on Windows & Linux)

- **Plug-and-play USB-C audio on a normal boot** (no Play+BT service-mode chord): enumerates cleanly on Windows (including AMD xHCI rear USB-C root ports) and Linux as `Speakers (JBL Go 4)` (`0ac8:bb91`, `bcdDevice 0x0005`).
- **Native host volume scaling:** Removes the stock UAC1 empty/no-op Feature Unit 2 and wires Input Terminal 1 → Output Terminal 3 directly (`bSourceID = 1`), so Windows `usbaudio.sys` creates `#msft_wave`/`#msft_topo` and software-scales PCM cleanly (no dead slider, no false max-volume beep).
- **5-key USB HID Consumer Control** (replaces dead CDC interface):
  - `Vol+` / `Vol−` → host system volume (`0xE9` / `0xEA`)
  - **1× Play** → host Play/Pause (`0xCD`)
  - **2× Play** → host Next Track (`0xB5`)
  - **3× Play** → host Previous Track (`0xB6`)
  - Active HFP phone calls (`0x4fae0() >= 2`) automatically take priority over HID.
- **One-step BT ⇄ USB audio hand-off:**
  - **BT triple-click** toggles USB audio ON/OFF cleanly.
  - Switching to USB while Bluetooth A2DP is streaming automatically yields A2DP in `main` (without disconnecting BT or disabling BLE) so USB audio plays in one step.
  - **Unplugging USB-C** tears down the USB stack, clears session state, and restores Bluetooth audio + speaker-internal `Vol±` immediately.
- **No 18-minute auto-standby while connected to power (`0.6.6.2`):** Holds the stock 18-minute `"idle"` timer (`0x5526c`) at `0` whenever USB power (`0x540a0() != 0`, PC or wall charger) is present, while keeping the stock 18-minute battery auto-off when unplugged and leaving NTC thermal (reason `8`) and low-battery (reason `6`) cutoffs 100% intact.
- **Custom EQ & boot-plugged support:** Resends the stored custom EQ profile (`0x43184`) on normal-mode USB start, auto-starts USB when powering on with a cable already seated, suppresses USB during powered-off charging (`byte0 == 0`), and stops USB cleanly on normal-mode power-off (`0x902`).

## Architecture (`patches/usb-parity-full-v4/`)

| Partition | Diff vs Stock `0.6.4.0` | Summary |
|---|---|---|
| `stage0` (id 1) | 792 bytes | `CAVE0` (`byte0 == 1` + 8B SP align), `CAVEBU` (re-entry guard, cable check, 180 ms settle, timeout abort, session clear, `0x43184` EQ resend), `BOOTCAVE` (`0x901` boot-with-USB), `IDLECAVE` (`0x5526c` → `0x4d954`, keep awake while USB VBUS present), `UNPLUGCAVE`, `STOPCAVE`, `PWROFFCAVE`, `VOLCAVE`, shared `MEDIA` helper + Play/Next/Prev trampolines, `BTCAVE` + key-table entry 15, UAC1 no-Feature-Unit + 31-byte 5-key HID descriptors (`bcdDevice 0x0005`). |
| `main` (id 2) | 111 bytes | `MAIN_USBSTART_CAVE` (`0x922e2` → `0xd50e8`): HFP guard (`0x8fa60() == 2`) + stock media-only A2DP yield (`0x8c138` → `0x8bf80` → `0x8926c` → `0x8bdd4` → `0x8cac8` → `0x8c7fc`). `MAIN_USBSTOP_CAVE` (`0x9237a` → `0xd513c`): clears stale deferred USB bit `0x10000000` unconditionally. |
| `part2` (id 3, DSP) | **0 bytes (identical)** | Stock CoolFlux DSP image untouched. |
| `part3` (id 6) | **0 bytes (identical)** | Stock partition untouched. |

### Recovery window
All boot, reset, scatter-load, RTOS, BLE, and OTA paths remain byte-identical to stock `0.6.4.0`. Booting with USB unplugged runs stock BT + BLE OTA, keeping the speaker re-flashable over BLE.

## Build & Verify Offline

1. Place the official stock `0.6.4.0` OTA container at `captures/Go4_ota_all0640.bin` (SHA-256 `56867f41fb985776ae530b5a7d50ae01bd188561480caf0aae66661c3dc8d3aa`) and extract:
   ```bash
   python tools/extract_fw.py captures/Go4_ota_all0640.bin --output captures/firmware0640
   ```
2. Build and verify the full 4-partition container (requires `keystone-engine`, `capstone`, `unicorn`):
   ```bash
   python patches/usb-parity-full-v4/build.py
   python patches/usb-parity-full-v4/emu_test.py \
     captures/patch-candidates/usb-parity-full-v4/stage0_patched.bin \
     captures/patch-candidates/usb-parity-full-v4/main_patched.bin
   ```
   Expected: **21/21 Unicorn tests PASS**, 0 unexpected diff bytes, all 4 outer CRCs + both inner CRCs valid, MD5 `32ba33ef8baa2654c56db2fc68d92982`.

## Flashing Over BLE (Windows or Linux)

> Flashing modified vendor firmware carries brick risk. Always keep the speaker charged, unplugged from USB, and in normal BT mode (not service mode) with Classic BT disconnected so BLE advertises.

```bash
# 1. Verify BLE visibility (read-only)
python tools/ble_probe.py

# 2. Reversible dry-run to inactive bank (no apply)
python -u tools/ota_sender.py \
  captures/patch-candidates/usb-parity-full-v4/Go4_ota_all0640_usbparity_full_v4.bin \
  --transmit --ack --mtu 247

# 3. Power-cycle speaker, then stream + apply (prompts for typed FLASH)
python -u tools/ota_sender.py \
  captures/patch-candidates/usb-parity-full-v4/Go4_ota_all0640_usbparity_full_v4.bin \
  --transmit --ack --mtu 247 --commit

# 4. Confirm 0.6.6.2 booted
python tools/ble_probe.py
```

Key protocol detail: on BLE (channel 0), `stage0` (`0x577e0`) uses a **1-byte length** for opcode `0x44`, and `--ack` uses an 8-packet sliding window tracking `aa 45 02 <seq>` ACKs (~8 min, 0–1 retries).
