# usb-enum-bisect (stage0 only, offline-built, never transmitted)

Purpose: find which of our edits makes the Windows AMD rear root port fail where
stock service mode works on the same socket (user-confirmed 2026-11-16). Static audit
found no patched code on the failing first transaction, so this is settled by elimination.

Build: `.venv/bin/python patches/usb-parity-full-v2/build.py` once, then
`.venv/bin/python patches/usb-enum-bisect/build.py a|b`. Each output is a full
4-partition container; main/part2/part3 identical to stock; outer CRCs validated on re-extract.

| variant | reports | content | stage0 diff | md5 |
|---|---|---|---|---|
| a | 0.6.6.1 | descriptors only: DESC, DTOT, RGET/RPTR, FUCTL, bcdDevice 0x0003 | 82 B | `4bc7fa77220c3b8103ec1da4c3378e7b` |
| b | 0.6.6.2 | code only, stock CDC descriptors: HOOK/CAVE0, REDIR/CAVEBU, EDIT1, FADDRFIX, SEHOOK; key-table entry 15 type `0x0b`→`0xff` | 147 B | `0fe3601a876f41426c195771dc1dc0f6` |

- a: no hooks. Normal boot behaves as stock (no USB on plug). Service mode = stock code
  serving the HID descriptor set; buttons dead there, as in stock.
- b: USB audio on plug in a normal boot (the plan-a-min behaviour plus the two EP0 edits),
  enumerates as stock UAC+CDC. No HID, so Vol±/Play act on the speaker only.
  Entry 15 is disabled because its chord starts the AT parser task (`0xa03`) and the
  caves overwrite that parser's first 76 bytes; with CDC present that path would be reachable.

Test for each: service mode (cable out, 10 s Play+BT, then plug) on the failing socket;
for b also a normal-boot plug.

| a (svc) | b | conclusion |
|---|---|---|
| works | fails | cause is in the code group; split b next (EP0 edits vs start path) |
| fails | works | cause is the descriptor set; split a next (bcdDevice / FUCTL / HID) |
| fails | fails | two causes or host-side state per build; re-run the stock control |
| works | works | interaction between groups, or main (0.6.5.6 only): test v2 (stock main) |
