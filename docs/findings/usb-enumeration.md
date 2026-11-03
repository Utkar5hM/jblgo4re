# USB enumeration (full-speed bring-up) — root cause + spec requirements

Target: make normal-boot USB (plan-a-min line + HID) enumerate first-try on BOTH Linux and Windows. fw 0.6.4.0, PID 0x20e4, device is **full-speed** on an xHCI root port.

## Root cause (2026-11-03, Opus 5.5 spec research + live ETW/dmesg) — pull-up-before-ready race, NOT bMaxPacketSize0
- **Windows ETW:** xHCI Enable-Slot + Address-Device succeed, then the **first GET_DESCRIPTOR(Device) 64-byte IN on EP0 fails with USBD_STATUS_XACT_ERROR (0xC0000011), 0 bytes, every retry** → "Unknown USB Device (Device Descriptor Request Failed)", VID_0000 placeholder. — [live]
- **Linux:** without a readiness wait → `device descriptor read/64, error -71` (EPROTO) repeated + `can't set config #1, error -71` + port cycling, eventually enumerates (hub_port_init retries + power-cycles). With a readiness wait before bring-up → clean first-try. — [live]
- **Decisive logic:** `bMaxPacketSize0` is a STATIC descriptor field; a static mismatch cannot be fixed by inserting a time delay. A readiness delay DID fix it ⇒ the fault is **the device driving the bus (pull-up asserted / SETUP serviced) before EP0/ISR/PHY can source valid data for the first IN**. xHCI code 4 / Linux -71 = "device returned no valid response on the data stage." — [spec]/[hyp]
- **Why Windows fails where Linux "works":** Windows (USBXHCI) retries the first descriptor read a small fixed number of times then declares failure; Linux retries + logically disconnects/re-resets the port repeatedly, eventually catching the device once its init finishes. Same underlying code-4 fault. — [driver]

## Spec-correct requirements (USB 2.0 §9 / xHCI; cited in research task 2026-11-03)
- **EP0 bMaxPacketSize0 = 64 is correct for this FS device.** Modern Linux AND Windows issue the first device-descriptor read as an *up-to-64-byte* request (they dropped the historical "read 8 first" rule; FS initial MPS guess = 64). Stock EP0 emits 64 fine. MPS=8 is legal but pointless here and adds a host Evaluate-Context round-trip. **Keep 64.** (win4's MPS=8 was a wrong turn; reverted in win6.) — [spec]/[driver]
- **Single clean attach, in order:** PHY/clock ready → USB IRQ armed (so EP0 ISR services SETUP) → descriptor set installed → EP0 configured (MPS 64) → **then assert D+ soft-connect/pull-up (bit 0x40 @ MMIO 0x40048000+4), once.** Never assert the pull-up with EP0/ISR un-armed. — [spec]
- **Readiness wait before the pull-up is required** for an undocumented PHY (gates on PLL/clock lock); it returns in ms on a real host. Keep it, but **bounded** so it can't block the shared message-pump/button task for seconds. — [spec]/[hyp]
- **Do NOT use connect→disconnect→reconnect** as a bring-up technique (win3 did). It is a recovery hack that risks the host catching a half-ready device; attach once. Linux supplies the retry/power-cycle net, Windows does not. — [spec]/[hyp]
- Timing anchors: attach debounce ~100 ms; host reset drive ≥10 ms (stacks ~50 ms); **reset recovery 10 ms** (device must answer at addr 0 on EP0 by then); SET_ADDRESS status ≤50 ms + 2 ms recovery; standard-request data within 500 ms. — [spec]
- **Zgmicro WS9652A / Vimicro UDC: no public datasheet** (confirmed). Register map (base 0x40048000, connect bit 0x40 @+4, software-FIFO EP0, EP config in RAM 0x20003240, IRQ#7, readiness state via FUN_0004f4d2>=2) rests entirely on our RE. — [static]

## Build history on this issue (all stage0, HID line)
- **win2** (0.6.4.5): f43e (arm IRQ + ~5s wait) + fdc4, no reconnect. Linux: -71 ×2 then success. Windows: fail (MPS was the red herring we hadn't addressed). Buttons: the ~5s wait in the pump task is the wedge seed.
- **win3** (0.6.4.6): + disconnect→settle→reconnect. Linux: clean first-try. **Buttons wedged** after repeated USB plug/unplug (the ~5s wait, worst case, in the button/event task). Recovered via BLE OTA → plan-a-min.
- **win4** (0.6.4.7): + EP0 MPS=8. Not flashed (MPS was wrong per research).
- **win5** (0.6.4.8): dropped the wait entirely (non-blocking) → **-71 storm returned on Linux** (proves the wait is required). Buttons safe but USB thrashes.
- **win6** (0.6.4.9, CURRENT candidate): **spec-correct** — MPS stock 64; arm IRQ → **bounded readiness wait (100×~10ms, break on ready, ~1s cap)** → fdc4; **no reconnect**. Worst-case pump block ~1s (realistically ms) ⇒ clean enum expected on both OSes with no multi-second button wedge. Offline-verified; HID host-volume intact. — [static], live-test pending.

## Recovery note (Q5 window held live)
When win3 wedged the buttons, **BLE/OTA stayed alive** and we re-flashed plan-a-min over BLE to reboot/recover — the "no-USB boot = stock, BLE/OTA re-flashable" window worked exactly as designed. Catching the device on LE required disconnecting its classic BT link and removing the host bond so it advertised the control service (addr 55:… in discovery, or 90:… identity).
