# usb-parity-hid-win2

`usb-parity-hid-winfix` (CDC→HID consumer-control + Windows `bcdDevice` cache
bust) **plus a fix for a USB enumeration bring-up race**. Re-derived from the
stock stage0 and the stock container; every winfix edit is re-applied verbatim,
the version digit is bumped to **0.6.4.5** as proof-of-apply, and two new edits
install the bring-up fix. stage0-only; main / part2 / part3 stay byte-identical
to stock.

## Root cause (static trace + live Linux dmesg)
Normal-boot USB comes up through router `FUN_0004f7c8` case `0x806`, whose lone
`bl FUN_0004fdc4` is at **[stage0] 0x4f974** — called **bare**. Stock SERVICE
mode handles the same `0x806` in `FUN_00059e32` (0x59e7e) as a four-call
sequence:

```
bl 0x4f43e   ; enable USB IRQ#7 + block up to ~5s until USB engine ready
bl 0x51424   ; (service-mode main-side IPC config)
bl 0x4fdc4   ; USB stream / descriptor setup
bl 0x4f278   ; (service-mode DSP level = 32)
```

The skipped `FUN_0004f43e` (0x4f43e) does `FUN_000453fc(0,7,0xa)` (enable NVIC
IRQ #7) then loops on `FUN_0004f4d2() >= 2` with a ~5 s timeout. IRQ #7 drives
EP0's ISR `FUN_000528e8`. Bare `FUN_0004fdc4` connects the device **before that
ISR is live**, so the host's first SETUP / `GET_DESCRIPTOR(Device)` /
`SET_ADDRESS` is never answered. Live Linux: `device descriptor read/64,
error -71`, `Device not responding to setup address`, port power-cycle + retry.
Windows (fast xHCI, fewer retries) gives up → "Device Descriptor Request
Failed". Descriptor **content** is correct (installed pre-connect at
`0x20000598+0x18` via `FUN_0005a114`); the fault is purely timing.

## The fix (Branch A — minimal, surgical)
Redirect the `bl FUN_0004fdc4` at `0x4f974` into a 12-byte cave thunk that runs
the IRQ-enable + USB-ready gate first:

```
0x4d71c  push {lr}
0x4d71e  bl 0x4f43e      ; FUN_0004f43e  (enable IRQ7, wait USB ready)
0x4d722  bl 0x4fdc4      ; FUN_0004fdc4  (original stream/descriptor setup)
0x4d726  pop {pc}
```

### Inclusion decision: 51424 and 4f278 are NOT included
- **`FUN_0004f43e` — INCLUDED.** It is the confirmed root cause: it enables the
  EP0 IRQ and waits for USB-ready. Enumeration cannot succeed without it.
- **`FUN_00051424` — EXCLUDED.** It is `FUN_0004f220` (IPC send cmd `0xa`,
  len `0x14`) + `FUN_0004f6b4` (IPC send cmd `0x2`, len `0x64`) to main, both via
  `FUN_0005b944`. These configure main's DSP mailbox for the **service-mode**
  stream; they are not on the stage0 EP0/enumeration path (enumeration is pure
  stage0 USB-controller + IRQ7). On a normal boot main is already in full BT app
  state and (per findings/dsp-eq.md) handles the USB stream like A2DP, so
  injecting service-mode main-side config risks pulling in byte0==2 behaviour.
  Lean-minimal rule → excluded.
- **`FUN_0004f278` — EXCLUDED.** It is `FUN_0004f510(0,1,0x20)` = DSP level set
  to 32 (the service-mode volume clobber). Not an enumeration/stream-start
  requirement; on a normal boot we keep the BT-side volume. This is exactly the
  service-mode-specific behaviour the task warned against importing.

### The ~5 s block is safe in this context
`FUN_0004f7c8` is **not an ISR**. It is registered as the handler for message
id `0x110001` in the software dispatch table at `[stage0] 0x5e138` (triple
`{link 0x5d254, id 0x110001, handler 0x4f7c9}`) and runs in the message-pump
task — the same context in which stock `FUN_00059e32` already runs the identical
blocking `FUN_0004f43e` for the same `0x806` event. The USB-ready state that
`f43e` polls (`FUN_0004f4d2 >= 2`) is advanced by the IRQ7 ISR that `f43e` just
enabled; the ISR runs in interrupt context, independent of the blocked task, so
there is no deadlock. The thunk runs only when message `0x806` is dispatched,
i.e. only on USB host attach (posted by winfix `CAVE0`'s plug hook).

## Cave: verified-dead CDC region (option 2; option 1 did not fit)
Option 1 (`0x5e3a4..0x5e3b8`) is **not free** — it holds trailer metadata
(`00060303 ae476a00 1907110a 042d3acd 01002e00`, not `0xFF`). The stage0 tail
`0xFF` pad (`0x5e3b8..0x5e3fc`) is consumed by winfix `CAVE0` (32B) + `CAVE1`
(35B), leaving ~1 byte. So the 12-byte thunk goes into the prologue of the
AT-command parser `FUN_0004d71c` at **0x4d71c**, proven dead in the no-CDC HID
build:

- A full-image capstone branch scan finds the **only** inbound branch to the
  parser entry `0x4d71c` is `bl 0x4d71c` at **0x44076**; no data pointer to
  `0x4d71c` exists anywhere in the image. (Ghidra never recognised `0x44044` as
  a function, which is why the index misreports "0 callers".)
- `0x44076` is in the **"App USB Transmit" task** loop at `0x44044`: it memsets a
  60-byte buffer and reads 60 bytes one-at-a-time from the **CDC EP 0x04 OUT**
  ring via `bl 0x4a6e4` (`0x44062` loop), then calls the parser. The HID build
  removes the CDC interface and EP 0x04 OUT from the config descriptor, so the
  host can never feed that ring: the read blocks forever and `0x44076` is never
  reached → `FUN_0004d71c` is never entered.
- No branch anywhere targets any address in `[0x4d71c, 0x4d800)` other than the
  entry `0x4d71c` itself, so overwriting the 12-byte prologue cannot split a
  live path. (Neighbouring functions `0x4d800`, `0x4dbea`, `0x4dc46` — with real
  callers — begin at or after `0x4d800` and are untouched.)
- `0x4d71c` is **inside** the inner-metadata-CRC region `[0x40000:0x5e39c)`, so
  the recomputed inner go4 CRC covers it (and the `0x4f974` redirect).

This is the same CDC-dead fact the winfix build already relied on; win2 only
reuses 12 bytes of it.

## Edit table (stage0; all OLD bytes asserted against stock)
| id | addr | old → new | kind |
|----|------|-----------|------|
| HOOK | `0x59428` | `4ff44060` → `04f0c6ff` (`mov.w r0,#0xc00` → `bl 0x5e3b8`) | winfix |
| CAVE0 | `0x5e3b8` | 32B `0xFF` → plan-a-min plug hook | winfix (tail pad) |
| EDIT1 | `0x4f278` | USB-start thunk also `bl 0x43184` (EQ resend) | winfix |
| EDIT4 | `0x56622` | `3031` → `3531` (`adds r1,#0x30` → `#0x35`) → **0.6.4.5** | value |
| BCDDEV | `0x5dab8` | `0100` → `0200` (`bcdDevice` 0x0001 → 0x0002) | value |
| DESC | `0x5db34` | 59B CDC block → HID if + HID desc + EP + report desc | winfix (data) |
| DTOT | `0x5dac0` | `b100` → `8f00` (wTotalLength 0xb1 → 0x8f) | winfix (data) |
| DNIF | `0x5dac2` | `04` → `03` (bNumInterfaces 4 → 3) | winfix (data) |
| RPTR | `0x5ac94` | `58050020` → `4fdb0500` (literal → &report desc 0x5db4f) | winfix (data) |
| RGET | `0x5ac58` | `09e0027f424506d14169` → `28601b202060012003e0` | winfix |
| RHOOK | `0x4f8d6` | `fff71bfe` → `0ef07ffd` (`bl 0x4f510` → `bl 0x5e3d8`) | winfix |
| CAVE1 | `0x5e3d8` | 35B `0xFF` → HID-send cave | winfix (tail pad) |
| **REDIR** | **`0x4f974`** | **`00f026fa` → `fdf7d2fe`** (`bl 0x4fdc4` → `bl 0x4d71c`) | **bring-up (new)** |
| **CAVEBU** | **`0x4d71c`** | **`2de9fc5f0746e7a10cf016f9` → `00b501f08efe02f04ffb00bd`** (parser prologue → thunk) | **bring-up (new, dead CDC)** |

All branch encodings are keystone-verified and re-disassembled from the
round-tripped container: `REDIR 0x4f974 → 0x4d71c`; thunk `0x4d71e → 0x4f43e`,
`0x4d722 → 0x4fdc4`. All targets land on instruction boundaries.

## Recovery window (Q5)
Every changed byte is on a **USB-plug / USB-enumeration** path (`0x806` handler
redirect, bring-up thunk, HID descriptor + request handler, Vol± router) or is
**value-only** (`bcdDevice`, version digit, inner CRC). **None** is on reset /
scatter-load / BLE-init. The re-extracted manifest confirms the stage0 reset
vector (`0x00040071`) and initial SP (`0x20010000`) are unchanged. A boot with
**no USB cable** executes exactly stock code → BLE/OTA stays alive → the image
stays re-flashable. The bring-up thunk only runs when `0x806` is dispatched,
which only happens on USB host attach.

## Build / verify
`.venv/bin/python patches/usb-parity-hid-win2/build.py` → container + `.json`
under the gitignored `captures/patch-candidates/usb-parity-hid-win2/`.
Verification (all pass): inner metadata go4 CRC recomputed over
`[0x40000:0x5e39c)`; full 4-partition repack with all four outer CRCs
re-validated by re-extract; **stage0 = 182 bytes differ, exactly the edits +
inner CRC, zero unexpected offsets**; main / part2 / part3 **byte-identical** to
stock; every code edit re-disassembled from the re-extracted stage0. Never
transmits (`guard.sh` blocks the sender; flashing is the user's call).
