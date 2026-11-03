# usb-parity-hid-win4

`usb-parity-hid-win3` (CDC→HID consumer-control host volume + Windows `bcdDevice`
cache-bust + IRQ-enable/USB-ready bring-up gate + clean soft-disconnect→settle→
soft-reconnect connect-ordering fix) **plus a fix for the Windows enumeration
failure**: the first `GET_DESCRIPTOR(Device)` on EP0 fails with
`USBD_STATUS_XACT_ERROR (0xC0000011)`. Re-derived from the **stock** stage0 and
stock container: every win3 edit is re-applied verbatim, the version digit is
bumped to **0.6.4.7** (proof-of-apply), and EP0 `bMaxPacketSize0` is forced to
**8** (descriptor byte + hardware/software EP0 config). stage0-only; main / part2 /
part3 stay byte-identical to stock.

## Root cause (Windows USB ETW trace, high confidence)
Windows fails the **first** `GET_DESCRIPTOR(Device)` (64-byte IN on EP0) with
`XACT_ERROR`, every attempt, 0 bytes read. xHCI Enable-Slot + Address-Device
**succeed** first (addressing is fine); it is **not** a timeout / STALL / NAK, not
a disconnect, not SDEV. The device is **full-speed on an xHCI root port**. Linux
enumerates the same device cleanly (it drives EP0 MPS = 8 for the first FS read,
then re-reads at the real MPS).

Classic cause: the device's **EP0 `bMaxPacketSize0` = 0x40 (64)** mismatches the
8-byte EP0 pipe that Windows' xHCI uses for the initial full-speed read → the
device's data packet overruns the host pipe → transaction error. Fix: set EP0 MPS
to **8** everywhere — descriptor byte **and** the hardware/software EP0 config
**and** make sure the data-stage packetizer honours it.

## EP0 MPS trace (stage0) — where 64 lives, and what the packetizer reads
EP0 on this controller is a **software-FIFO control endpoint**: its max-packet-size
is held in the **per-EP software RAM at `0x20003240`**, and firmware packetizes EP0
data by hand. There is **no controller-MMIO (`0x40048000`) EP0 MPS register** write
in the EP0 code path — the EP0 branch of the EP-config routine writes only the RAM
mirror. So the RAM MPS *is* the EP0 packet size.

- **Device descriptor `bMaxPacketSize0`** — device descriptor base `0x5daac`, byte
  `+7` = `0x5dab3`. Stock `0x40`.
- **`FUN_0005a7e0`** (EP0 arm) builds a 4-byte stack struct
  `{+0: EP addr (0x80 IN / 0x00 OUT), +1: 0, +2: MPS halfword}`, MPS set once by
  `movs r0,#0x40` @`0x5a7f4`, and calls the generic EP-config `FUN_0005a418` twice
  (IN then OUT).
- **`FUN_0005a418`** has an **EP0-specific branch** (`beq 0x5a43e`, taken only when
  `EP# == 0`) that **ignores the struct MPS** and **hardcodes** `movs r1,#0x40`
  @`0x5a440`, writing it to the per-EP RAM:
  - `[0x200032cc]` (`0x20003240+0x8c`) — EP0 **IN** MPS mirror
  - `[0x20003268]` (`0x20003240+0x28`) — EP0 **OUT** MPS mirror

  (The non-EP0 branches read `[struct+2]`; only the EP0 branch hardcodes 64. So
  `0x5a440` is EP0-only and no other endpoint is affected.)
- **The packetizer reads MPS from that RAM — it does NOT hardcode 64:**
  - submit `FUN_0005a5a4` caps each chunk `r7 = min([r8+0x28], len)` with
    `r8 = 0x20003240 + EP#*0x14` (= `0x20003268` for EP0) @`0x5a606..0x5a610`, then
    writes exactly `r7` bytes to the FIFO via `FUN_00057204` @`0x5a616`.
  - first descriptor IN packet: `FUN_0005a670` @`0x5a6e6` `bl 0x5a5a4` (MPS-capped).
  - IN continuation: ISR `FUN_000528e8` @`0x52972` reads MPS from `[r5+0x28]`
    (`r5 = 0x20003240` → `0x20003268`), advances the offset by MPS, re-submits via
    `FUN_0005a70c` @`0x5a766` `b.w 0x5a5a4` (MPS-capped again).
  - OUT continuation: ISR @`0x529be` reads MPS from `[r5+0x8c]` → `0x200032cc`.
  - the ISR's `cmp r0,#0x8` / `movs r2,#0x8` (`0x5294a`/`0x52950`) are the
    **SETUP-packet** length (SETUP is always an 8-byte packet regardless of MPS) and
    are **left untouched**.

### Does the packetizer need a separate edit? NO.
Every EP0 data packet (first + all continuations, IN and OUT) is sized by
`min(MPS, remaining)` where MPS is read from the per-EP RAM that `FUN_0005a418`'s
EP0 branch writes. Setting that RAM field to 8 (via `EP0HW` below) makes every EP0
packet 8 bytes. **No hardcoded 64 exists in the chunking/FIFO-write path, so no
separate packetizer edit is required.** The device no longer overruns Windows'
8-byte EP0 pipe on the first read.

## MPS edit set (the three new edits; all inside the inner-CRC region)
| id | addr | old → new | effect |
|----|------|-----------|--------|
| **DMPS0** | `0x5dab3` | `40` → `08` | device descriptor `bMaxPacketSize0` 64 → 8 |
| **EP0HW** | `0x5a440` | `4021` → `0821` (`movs r1,#0x40` → `#0x08`) | EP0 branch of `FUN_0005a418`: sets per-EP RAM EP0 MPS at `0x20003268` (IN-submit + IN-continuation) and `0x200032cc` (OUT-continuation) to 8 — **the effective hw/sw MPS write; drives the packetizer** |
| **EP0SW** | `0x5a7f4` | `4020` → `0820` (`movs r0,#0x40` → `#0x08`) | `FUN_0005a7e0` struct MPS halfword → 8. The struct MPS is **ignored** by `FUN_0005a418`'s EP0 branch, so this is **defensive/consistency only** (keeps the struct self-describing MPS=8 for any future reader) |

These are value / single-instruction-immediate changes in **existing code**; no code
cave is needed for the MPS fix.

## Inherited win3 edit table (stage0; all OLD bytes asserted against stock)
| id | addr | old → new | kind |
|----|------|-----------|------|
| HOOK | `0x59428` | `4ff44060` → `04f0c6ff` (`mov.w r0,#0xc00` → `bl 0x5e3b8`) | win2 |
| CAVE0 | `0x5e3b8` | 32B `0xFF` → plug hook | win2 (tail pad) |
| EDIT1 | `0x4f278` | USB-start thunk also `bl 0x43184` (EQ resend) | win2 |
| EDIT4 | `0x56622` | `3031` → `3731` (`adds r1,#0x30` → `#0x37`) → **0.6.4.7** | value |
| BCDDEV | `0x5dab8` | `0100` → `0200` (`bcdDevice` 0x0001 → 0x0002) | value |
| DESC | `0x5db34` | 59B CDC block → HID if + HID desc + EP + report desc | win2 (data) |
| DTOT | `0x5dac0` | `b100` → `8f00` (wTotalLength) | win2 (data) |
| DNIF | `0x5dac2` | `04` → `03` (bNumInterfaces) | win2 (data) |
| RPTR | `0x5ac94` | `58050020` → `4fdb0500` (→ &report desc 0x5db4f) | win2 (data) |
| RGET | `0x5ac58` | `09e0027f424506d14169` → `28601b202060012003e0` | win2 |
| RHOOK | `0x4f8d6` | `fff71bfe` → `0ef07ffd` (`bl 0x4f510` → `bl 0x5e3d8`) | win2 |
| CAVE1 | `0x5e3d8` | 35B `0xFF` → HID-send cave | win2 (tail pad) |
| REDIR | `0x4f974` | `00f026fa` → `fdf7d2fe` (`bl 0x4fdc4` → `bl 0x4d71c`) | win2 |
| CAVEBU | `0x4d71c` | 44B stock parser prologue → bring-up + reconnect thunk | win3 (dead CDC) |
| INNER CRC | `0x5e3a0` | recomputed go4 CRC over `[0x40000:0x5e39c)` | derived |

The win3 edits are unchanged except `EDIT4` (`3631` → `3731`, 0.6.4.6 → 0.6.4.7).
The bring-up/reconnect thunk (`CAVEBU`), the `REDIR`, the plug hook and the HID
interface are all kept verbatim. The MPS fix is orthogonal to the connect-ordering
fix: the reconnect removed the Linux first-read `-71`, the MPS fix removes the
Windows `XACT_ERROR`; both are retained.

`CAVEBU` OLD = `2de9fc5f0746e7a10cf016f9002878d0e7a138460cf010f94ff00709002871d0e6a138460cf008f96ff02f0b`
(44 B); NEW = `10b501f08efe02f04ffb074c616821f04001616042f210700df0d0fe616841f04001616010bd000000800440`.

## Recovery window (Q5)
Every changed byte is on a **USB-enumeration** path or **value-only**:
- MPS edits (`DMPS0`, `EP0HW`, `EP0SW`) only change the EP0 max-packet-size used by
  **USB enumeration** (descriptor byte + EP0 config + packetizer). They touch
  **no** non-zero endpoint, **no** reset/scatter-load, **no** BLE/OTA path.
- the win3 edits are the `0x806` handler redirect, bring-up+reconnect thunk, HID
  descriptor + request handler, Vol± router (all USB), or value-only (`bcdDevice`,
  version digit, inner CRC).

EP0 MPS = 8 is used on **every** USB enumeration, **including stock service mode**
(`0ac8:bb91`, which enumerates EP0 the same way). **That is intended and desired**:
the same Windows fix applies to service-mode enumeration too — called out here
explicitly because it changes stock service-mode USB behaviour (it does not change
anything non-USB in service mode). A boot with **no USB cable** executes exactly
stock code → BLE/OTA stays alive → the image stays re-flashable. The re-extracted
manifest confirms the stage0 reset vector (`0x00040071`) and initial SP
(`0x20010000`) are unchanged.

MPS = 8 is spec-correct for full-speed control endpoints (8/16/32/64 are all legal;
8 is the required minimum every host supports) and is exactly what Linux already
uses for its first FS read, so returning 8 is safe for Linux and BLE alike.

## Build / verify (all pass)
`.venv/bin/python patches/usb-parity-hid-win4/build.py` → container + `.json` under
the gitignored `captures/patch-candidates/usb-parity-hid-win4/`.
- inner metadata go4 CRC recomputed `0xf798464c → 0x90a4aae3` over `[0x40000:0x5e39c)`;
- full 4-partition repack, all four outer CRCs re-validated by re-extract;
- **stage0 = 215 bytes differ** (`cmp -l` = 215), **exactly** the edit set + inner
  CRC, **zero unexpected offsets** (win3's 212 + the 3 new MPS bytes);
- main / part2 / part3 **byte-identical** to stock;
- every code edit re-disassembled from the re-extracted stage0:
  `EP0HW` = `movs r1,#8`, `EP0SW` = `movs r0,#8`,
  device descriptor now `12010002ef020108c80a91bb020001020001` (`bMaxPacketSize0 =
  0x08` at `+7`); the descriptor bLength chain still terminates at `0x5dbaf`
  (string table intact); `CAVEBU` thunk disassembles clean, literal `0x40048000`.
- container md5 `b71f280cce57df0af0aba968bbb709e0`; reports **0.6.4.7**.
Never transmits (`guard.sh` blocks the sender; flashing is the user's call).

## Honest assessment
The `XACT_ERROR` on the first EP0 IN at full-speed on an xHCI root port, with
Address-Device already succeeding and Linux enumerating cleanly, is the textbook
signature of an **EP0 `bMaxPacketSize0` mismatch**: the host opens the default
control pipe at MPS 8 for the initial full-speed read, and a device that answers
with a 64-byte data packet overruns it → transaction error. Setting EP0 MPS = 8 in
the descriptor, the EP0 config, **and** the packetizer (which already derives the
chunk size from the EP0 config, so the single `EP0HW` edit suffices) makes the
device answer with 8-byte packets. **This should resolve the Windows first-EP0-IN
`XACT_ERROR`.** It is spec-correct and matches what Linux already drives, so it is
safe on Linux and does not touch BLE/OTA or any reset path. Residual uncertainty is
live-test-only: confirm Windows now completes `GET_DESCRIPTOR(Device)` and
enumerates, and re-confirm Linux still enumerates (expected: unchanged, since the
connect-ordering reconnect that fixed the `-71` is retained). Lower-level risk: if
the controller additionally has an undocumented EP0 FIFO/MPS MMIO register that
stock never programs (none found — the EP0 branch writes only RAM), the RAM-driven
packetizer still bounds every packet to 8, so the host-visible packet size is 8
regardless.
