# USB full-speed UAC1-audio + HID composite — canonical implementation reference

Authoritative, cited reference (Opus 5.5 research, 2026-11-03) for how a full-speed UAC1 audio-OUT + HID consumer-control composite device MUST be built/behave, mapped to our device (full-speed, 0ac8:bb91, bcdUSB 0x0200, class 0xEF/02/01 IAD, software-FIFO EP0, iso-OUT audio + interrupt-IN HID). Use to make our stage0 USB stack conform. Tags: [spec]/[driver]/[hyp].

## Root cause of the Windows XACT_ERROR (0xC0000011) — EP0 control-transfer mechanics, NOT descriptors
- 0xC0000011 = xHCI USB **transaction-level** error (CRC, timeout, bad PID, **bad data-toggle**, or **babble/overrun**) on the device's **first EP0 IN data packet** of the Device-descriptor read, reported before any class parsing → IAD/UAC1/HID descriptors are NOT the cause. — [spec]
- **Windows is strict, single-pass:** issues GET_DESCRIPTOR(Device) wLength=64, assumes EP0 MPS=64 for FS, ignores transfer errors only "if ≥8 bytes were returned." A surfaced XACT_ERROR ⇒ <8 good bytes reached the host. ([MS USB enumerate blog]) — [driver]
- **Linux is forgiving:** hub.c GET_DESCRIPTOR_TRIES=2 + use_both_schemes; on failure it retries the "old scheme" 8-byte read (wLength=8), so a botched 64-byte first transfer still enumerates. Windows never gets that second chance. ([kernel hub.c]) — [driver]
- **Cross-ref our win6 ETW:** EP0 context MPS was 64 on BOTH sides and the device descriptor is 18 bytes (one ≤64B packet) ⇒ NOT a size/babble overrun. Fails on the first IN **after SET_ADDRESS** (Linux reads at addr 0 first; works). ⇒ remaining causes = **EP0 data-toggle not reset / EP0 not re-armed / new address not applied** across the SET_ADDRESS transition. — [live]/[hyp]

## EP0 / Chapter-9 rules the device MUST obey (USB 2.0 §5.5.3/§8.5.3.2/§9.4)
- Control-read: Setup(DATA0) → Data stage (first IN packet is **DATA1**, then toggles) → Status (opposite-dir ZLP). Device must re-arm EP0 for a new Setup at any time. — [spec]
- Packetize the data stage in packets of exactly bMaxPacketSize0; **never emit a packet > bMaxPacketSize0**; return min(wLength, descLen); **never exceed wLength**. — [spec]
- **ZLP rule:** if returned data < wLength AND an exact multiple of bMaxPacketSize0, terminate with a zero-length packet; else the natural short packet terminates. — [spec]
- Timing: reset recovery 10ms (§7.1.7.5); SET_ADDRESS status ≤50ms then 2ms recovery, address switches AFTER the status stage (§9.2.6.3/§9.4.6); any request serviced ≤500ms (§9.2.6). — [spec]
- Standard requests required: GET_DESCRIPTOR, SET_ADDRESS, SET/GET_CONFIGURATION, **SET/GET_INTERFACE** (audio alt-switch must gate the iso EP), GET_STATUS, CLEAR/SET_FEATURE (EP halt). — [spec]

## bMaxPacketSize0 — definitive
- Legal FS values 8/16/32/64. **Use 64** (both Linux & Windows assume 64 for the FS first read; fits the 18-byte descriptor in one packet; TinyUSB/STM32 default 64). MPS=8 is the bulletproof fallback ONLY if the EP0 FIFO can't emit a 64B packet, at the cost of extra round-trips. The portable guarantee is strict ≤MPS packetization, not the MPS value. ([MS control-transfer]; [Linux 47aded8a FS-EP0=64]; [TinyUSB #184/#3930]) — [driver]

## Descriptor set (validated against reference stacks)
- Device desc: bcdUSB 0x0200, class 0xEF/0x02/0x01 (IAD — required for Windows to group a multi-interface composite), bMaxPacketSize0 0x40, bNumConfigurations 1. ([MS IAD])
- Config: IAD(audio, first-IF=AC, count=2, class 0x01) → IF0 AudioControl (+CS: Header/InputTerminal/FeatureUnit/OutputTerminal) → IF1 AudioStreaming alt0 (0 EP) + alt1 (iso OUT + Type-I format + CS iso-EP) → IF2 HID (+HID desc + interrupt-IN). **A single-interface HID function does NOT need its own IAD; multi-interface audio DOES.** bNumInterfaces/bNumEndpoints must match emitted descriptors (xHCI Configure-Endpoint validates the whole context). ([f_uac1 topology]; [MS IAD])
- Iso OUT: adaptive (bmAttributes 0x05) avoids a feedback EP; **bInterval MUST = 1** at FS (UAC1 p.61); wMaxPacketSize ≥ one 1ms frame of PCM (+1 sample headroom for adaptive). ([f_uac1 bInterval/adaptive patches])
- HID: interface 0x03/0/0; HID desc (bcdHID 0x0111, report len); interrupt IN (bInterval ~10ms FS). Consumer report = TinyUSB TUD_HID_REPORT_DESC_CONSUMER (VolInc 0x00E9 / VolDec 0x00EA / PlayPause 0x00CD). ([TinyUSB hid_device.h]; [HID usage tables])
- **No MS OS descriptors** — UAC1 & HID are standard classes with in-box Windows drivers (usbaudio.sys / hidusb.sys). — [driver]

## Class requests
- HID: GET_DESCRIPTOR(HID 0x21 / Report 0x22) mandatory (exact length); **SET_IDLE must ACK (not STALL)**; GET_REPORT may be STALLed for input-only (Windows tolerates). ([HID 1.11 §7.2])
- UAC1: every Feature-Unit control bit you DECLARE must answer SET_CUR/GET_CUR/GET_MIN/MAX/RES (Windows usbaudio.sys queries all); don't over-declare. ([USB Audio 1.0 §5.2.2])

## Prioritized fixes for our firmware
- **[P0] EP0 data-stage packetization**: emit exactly ≤bMaxPacketSize0 per packet, correct DATA1-first toggle, ZLP rule, wLength cap. Direct cause/fix class for XACT_ERROR.
- **[P0] EP0 across SET_ADDRESS** (our specific live signature): reset EP0 data toggle + re-arm EP0 + apply the new device address to the controller at the SET_ADDRESS status-stage completion, so the first IN at the new address is a valid DATA1 transaction. (Trace in progress.)
- **[P1] bMaxPacketSize0 = 64** (already correct in win6).
- **[P1] IAD/interface counts/ordering** (already correct).
- **[P2] UAC1 control completeness; HID SET_IDLE ACK / GET_REPORT; audio alt-switch gates iso EP.**

## Sources
MS: [USB enumerate](https://techcommunity.microsoft.com/blog/microsoftusbblog/how-does-usb-stack-enumerate-a-device/270685), [control transfer](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/usb-control-transfer), [IAD](https://learn.microsoft.com/windows-hardware/drivers/usbcon/usb-interface-association-descriptor) · TinyUSB [#184](https://github.com/hathach/tinyusb/issues/184), [#3930](https://github.com/hathach/tinyusb/issues/3930), [audio.h](https://raw.githubusercontent.com/hathach/tinyusb/master/src/class/audio/audio.h), [hid_device.h](https://raw.githubusercontent.com/hathach/tinyusb/master/src/class/hid/hid_device.h) · Linux [hub.c](https://codebrowser.dev/linux/linux/drivers/usb/core/hub.c.html), [xHCI FS EP0=64 47aded8a](https://git.zx2c4.com/linux-dev/commit/?id=47aded8ade9fee6779b121b2b156235f261239d7), [2d3f1fac](https://git.zx2c4.com/linux-dev/commit/?id=2d3f1fac7ee8bb4c6fad40f838488edbeabb0c50), [f_uac1](https://gem5.googlesource.com/arm/linux/+/917e007a4150d26a0a/drivers/usb/gadget/function/f_uac1.c) · [xHCI spec](https://cdrdv2-public.intel.com/625472/625472_xHCI_Rev1_2b.pdf)
