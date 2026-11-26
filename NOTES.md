<!-- Research log of the reverse engineering. It records what was observed, what was inferred
and what is unknown, in the order it was found. Early sections contain guesses that later
sections correct; the corrections are marked "CORRECTED" or "RESULT". Read the README first. -->

# Redragon K530 (Draconic) – reverse engineering notes

Source: `Redragon K530RGB Keyboard.exe` (InstallShield, sha256 of inner exe
`a69cfa0c…b664`) and `HidServ.dll` (sha256 `efbafe30…8038`).

## Observed
- Installer holds two volumes (`data1.cab` 521824 B, `data2.cab` 10648766 B) and
  `data1.hdr` (23239 B); extracted with unshield 1.5.1 (`-O` not needed once the
  volumes were carved at their exact sizes).
- The app loads `HidServ.dll` and calls its exports: `Init`, `RequestGetDeviceCount`,
  `RequestWrite`, `RequestWriteOne`, `RequestStatusWrite`, `RequestStatusGet`,
  `RequestAsyncRead`, `RequestGetFeature`, `RequestSetFeature`,
  `RequestStatusSetFeature`, `DeleteRequestFromUnitId/Handle`, `End`, `Debug`.
- Each request takes a 16-byte device-ID struct, two 4-byte values, a payload
  pointer and length, and a checksum (sum over those fields).
- Both device-ID structs in the exe contain the bytes `45 0c 04 50`.
- `FUN_00436150` (exe, 0x436150) sends an 8-byte feature report starting
  `0a 01`, third byte = (param == 0), remaining bytes zero, tagged 'STAT'.
- Bluetooth: keyboard shows as `Draconic -3`, `093A:2801`, bus 0x0005. Its HID
  descriptor has only keyboard / mouse / consumer / system collections
  (report IDs 1,2,3,4,8) and no vendor usage page, so it cannot be configured
  over Bluetooth.

## Packet protocol (observed in the exe's code, not tested on hardware)
Transport `FUN_0043fd90` sends a 64-byte packet through `RequestWriteOne`, waits
up to 1 s for the reply, retries up to 3 times. Layout (see `protocol.py`):
`[0]=0x04`, `[1:3]`=16-bit sum of bytes 3..63, `[3]`=command, `[4]`=length,
`[5:7]`=offset, `[7]`=0 (reply: 0xFF/0xFE = error), `[8:]`=payload (max 56).
The reply must echo byte 3.

Commands (byte 3): 01 query, 02/0B/0C/0D/0E no payload, 03/04 read/write a
44-byte struct, 05/06 read/write by offset, 07/08 paged 378-byte block (pages
0..2, stride 0x200), 09/0A variable-length block, 0F 378-byte block, 10/11 read/
write at `page*0x200 + index*3`.
- `0xEE` (exe 0x441190) is sent unchecksummed and without waiting for a reply.
  Purpose unknown, possibly a reset or mode switch. `protocol.py` refuses it.

## Confirmed on hardware (read-only checks, no packets sent yet)
- Wired USB ID is `0c45:5004` ("SONiX Draconic"), matching the bytes `45 0c 04 50`
  found in the exe. It exposes two hidraw nodes; the second has vendor usage
  page 0xFF1C, usage 0x92, Report ID 4, a 63-byte Output and a 63-byte Input.
  That equals the 64-byte packets reconstructed from the exe (ID 4 + 63 bytes).
- The cable that did not work was charge-only; a USB-A to USB-C adapter fixed it.
- `read_config.py --keymap` ran against the real keyboard (reads only) and every
  request got a valid reply, so the 64-byte framing, checksum and command echo
  are confirmed. Results:
  - 44-byte struct: `55 aa ff 02 | 45 0c 04 50 | 12 01 00 18 ...`. Bytes 4..7
    are the VID/PID (0x0C45, 0x5004). Byte 10 = 0 (active profile 0). Bytes 8-9
    (`12 01`) may be a firmware version; not confirmed.
  - The three profile blocks are identical except block 0 has byte 0x15 = 2:
    `04 04 02 00 ff ff 00 00 09 ...`. Decoded: mode 4, byte +4 = 0xFF, color
    bytes +5..7 = ff 00 00.
  - All three keymap pages are identical and decode to a sensible layout.
  - The backlight on this unit is ON and cycling through many colors (red, blue,
    turquoise, green, pink, purple...) while byte +3 reads 0. So +3 is NOT
    "backlight on"; its meaning is unknown (renamed `flag_03` in protocol.py).
    The stored custom color is red (`ff 00 00`) yet the lights cycle, so the
    color bytes are not what is displayed. Mode byte 4 is the only candidate for
    "color cycling", from this single observation (inferred, not confirmed).

## Inferred (not confirmed)
- Earlier guess that the 378-byte pages were RGB colors was WRONG (corrected).

## Keymap storage (observed: FUN_004363e0 encoder and the default table at 0x6d79f0)
- 3 profiles, each 126 entries x 3 bytes = 378 bytes, at offset `profile*0x200`
  (cmd 07 read / 08 write page, cmd 10/11 single entry at `profile*0x200+idx*3`).
- Entry = `[type, subtype, value]`: `02 02 XX` HID keyboard usage, `02 01 MM`
  modifier mask (01 LCtrl, 02 LShift, 04 LAlt, 08 LWin, 10 RCtrl, 20 RShift,
  40 RAlt, 80 RWin), `03 lo hi` consumer usage, `05 02 02` Fn, `00 00 00` empty.
  Other types exist in the encoder (01 01 mask, 01 05, 05 01, 05 05) and are
  not decoded yet; mouse buttons and wheel are the likely meaning of 01 xx.
- Matrix order (CORRECTED by the real device): index = row*21 + column, 6 rows
  of 21 columns. My earlier column*8+row guess, taken from a table in the exe,
  was wrong. Left column on the device: idx 0 = 0x35, 21 = 0x29 (Esc), 42 = Tab,
  63 = Caps, 84 = LShift, 105 = LCtrl. Row 0 holds F1-F12 at idx 2..13 and
  PrintScreen/ScrollLock/Pause at 14..16. Fn (05 02 02) is at idx 115.
- Write sequence in the exe: cmd 01, then cmd 0A (macro data) and cmd 08 per
  page, then cmd 02. Macros use cmd 09/0A; size limit is checked in the UI.
- Active profile: read the 44-byte struct (cmd 03), set payload byte 10, write
  it back (cmd 04), FUN_0043c4f0.
- (Superseded by "Lighting block, second pass" at the end.) Per-profile settings:
  42-byte blocks at `profile*0x2a` (cmd 05/06). The exe
  reads all three at startup (FUN_004238b0, cmd 05 with offsets 0, 0x2a, 0x54).
  Offsets seen in the code: +0 mode, +3 Light flag (0xFF on / 0x00 off, set by
  FUN_0041f090 / FUN_0041f190), +4 custom-color flag, +5..+7 R,G,B (FUN_0041f2a0,
  FUN_0041f390), +0x0f level clamped to 3, and further fields at +0x12, +0x13,
  +0x18, +0x19..0x1b (RGB), +0x1c, +0x1e..0x20 (RGB), +0x21 whose meaning is not
  known. Field labels are inferred from the handlers, offsets are observed.
- The exe writes only the field that changed (cmd 06, 1 or 3 bytes), wrapped in
  cmd 01 / cmd 02. `protocol.with_flag_03` / `with_color` do the same on a copy.
- FUN_0041f4f0 writes the color at offset 5 without the profile multiplier,
  so it targets profile 0 (probably a quirk of the original).
- `45 0c` little-endian is 0x0C45 (SONiX), so the wired VID is probably 0x0C45.
  The PID bytes `04 50` may be 0x5004 but the field layout is a guess.

## Unknown
- Wired-mode VID:PID and which HID interface/report type carries these 64-byte
  packets (output report vs feature report). Needs the keyboard on USB.
- The meaning of each command (see Inferred).

## Safety
Nothing has been written to the keyboard. Do not send commands until the
protocol is confirmed on the wired interface.

## Lighting block, second pass (re-extracted installer, same hashes; every row cites code)
Offsets are inside the 42-byte block at `profile*0x2a`. "abs" means the exe writes
the offset WITHOUT the profile multiplier, so it only ever touches profile 0.

| Offset | What the exe does | Status |
|---|---|---|
| +0 | Effect number. FUN_0041cd80 writes the chosen effect (1..0x12, 0x14). | confirmed in code |
| +1, +2 | Index (0..25) of two dropdowns, FUN_00417fe0 (ids 0x49a, 0x49b). | confirmed in code, meaning unknown |
| +3 | 0xFF / 0x00 written by FUN_0041f090 / FUN_0041f190. Default 0. | meaning unknown |
| +4 | 0 when a preset or picked color is applied; 0/1 with some effects; default 0xFF. | observed, meaning inferred |
| +5..+7 | R, G, B of the custom color (preset buttons write these, FUN_0041a930 etc.). | confirmed in code |
| +0x0F | 4-way radio set, values 0..3 (FUN_00418cd0..00418e50). | confirmed, meaning unknown |
| +0x12 | Another 4-way radio set, values 0..3 (FUN_0041fbf0..0041fe30). | confirmed, meaning unknown |
| +0x13 abs | 0 / 1 (FUN_0041f8f0, FUN_0041f970). | confirmed, meaning unknown |
| +0x18 | 0 / 1 (FUN_00417380). | confirmed, meaning unknown |
| +0x19..+0x1B abs, +0x1C abs | RGB and a flag (FUN_0041f9f0, FUN_0041fb10). | confirmed, meaning unknown |
| +0x1E..+0x20 abs, +0x21 abs | RGB and a flag (FUN_0041fa80, FUN_0041fb80). | confirmed, meaning unknown |

- Factory reset (FUN_0042e030) writes 0x23 bytes at the block start beginning
  `04 04 02 00 ff ff ff ff`. The real keyboard reads `04 04 02 00 ff ff 00 00` in
  all three profiles, so it is at the factory effect (4) and its lights cycle
  through colors. Effect 4 is therefore the default color-cycling effect
  (inferred from that match plus your description of the lights).
- Effect 4 does not use the stored custom color, so changing +4..+7 while effect
  4 is active shows nothing. A color-only test would have been invisible.
- Effects for which the exe writes only +0: 04, 06, 0A, 0B, 0C, 10, 11, 12.
  Effects that also write +4: 01, 02, 03, 05, 07, 08, 09, 0D, 0E, 0F. Effect
  0x14 triggers an extra call (FUN_00417660) and is left alone.
- CONFIRMED ON HARDWARE (effect_test.py, 2026-11-26): writing +0 with the
  sequence cmd 01, cmd 06 (1 byte at the profile base), cmd 02 changes the
  lighting effect. Effects 06, 0A, 0B, 0C, 10, 11, 12 each produced a visibly
  different mode (6 s each). The original effect (04) was restored and the whole
  42-byte block read back identical to the backup (PASS). So writing works with
  the framing, checksum and offsets documented here.
- Visual notes from a phone video of a second run (5 s per effect, order 06, 0A,
  0B, 0C, 10, 11, 12). TENTATIVE: judged from video frames, timing aligned by the
  5 s cadence and color jumps (about +-1 s), not from timestamps.
  - 06: all keys lit blue with a teal edge, looked static.
  - 0A: mostly dark, a few keys lit pink/purple.
  - 0B and 0C: per-key colors flowing like a rainbow wave. Could not tell them
    apart in the video.
  - 10: dim, mostly dark, faint blue/purple.
  - 11: all keys one pink/purple glow.
  - 12: blue, purple, cyan and pink varying across keys.
  - After the restore, effect 04 showed pink/red keys again.
  No effect names are confirmed.

## Key actions and the Fn layer (feasibility, not yet traced)
- CORRECTED: I first read the "Magic Fn" dialog as offering four actions per key
  (key, macro, media, function). Those lines are commented out (`;`) in
  Files1/MagicFN.ini, so they are not evidence. See the trace result below.
- Media keys: the keymap supports a consumer entry `03 lo hi` (observed in the
  exe's encoder FUN_004363e0). Play/Pause is consumer usage 0x00CD, so
  `03 cd 00` would be the entry. Not tested on hardware.
- NOT known: where the Fn-layer entries are stored. Candidates: entries of type
  05 (`05 01 v`, `05 02 v`, `05 05 v` exist in the encoder) or another table.
  Needs a static trace of the Magic Fn code path before any write.
- Linux-side alternative that needs no firmware write: if Fn+1 sends F1, remap F1
  to Play/Pause with keyd or a udev hwdb entry. Works only on machines with it.

## Fn layer trace (static, no writes)
- "Magic Fn" (FUN_0043efe0, loads Skins\MagicFN.ini) only shows two pictures, FN1
  and FN2, chosen by the byte at +0x18 of the profile block (0 / 1; written by
  FUN_00417380). It is a two-way setting, not a per-key Fn editor. The FN_*.jpg
  files are button skins for OK/Cancel, not Fn keys.
- Per-key colors are a separate table from the keymap: cmd 0x11 writes 54-byte
  pieces (7 per profile = 378 bytes) at `profile*0x200 + 54*k` (FUN_00418ee0,
  FUN_00427ce0, FUN_00428c80, FUN_0042a500); cmd 0x10 reads. Keymap is cmd 07/08.
  So cmd 07/08 = keymap, cmd 10/11 = per-key RGB, both 126 entries x 3 bytes.
- No code path was found that edits "Fn + key" combinations. The Windows tool
  does not appear to offer that.
- Hypothesis (UNTESTED): on this 60% board the keymap still has the full matrix.
  Row 0 (idx 2..13) holds F1..F12 (0x3a..0x45). If the firmware builds Fn+number
  from those slots, changing one to a consumer entry (`03 cd 00` = Play/Pause)
  would change what Fn+1 does. Test by reading one 56-byte chunk, changing 3
  bytes, writing the same chunk back, checking, and restoring.

## Fn combinations measured with fn_probe.py (wired, read-only, 2026-11-26)
- Fn+1..9, 0, -, = send F1..F12 (HID 0x3a..0x45).
- Fn+B sends plain B (same code as B alone): not a defined combination.
- Fn+I, Fn+J, Fn+K, Fn+L sent plain I, J, K, L (no change).
- Fn+[ sent Home (0x4a), Fn+] sent End (0x4d). Fn+; sent PageUp (0x4b), but a
  Right Shift press was logged around it (cause unclear, may be the finger).
  Fn+Esc sent ` (0x35). Fn+Backspace produced no event (or was not pressed).
- Those outputs match slots of the keymap table (Home idx 36, PageUp idx 37, End
  idx 57, grave idx 0), supporting the hidden-slot hypothesis. Still untested.
- Follow-up run: Fn+N-tilde (position of ';') sends PageUp alone, no Shift. The
  Right Shift seen earlier was the user's finger. Fn+period sends Insert (0x49).
  Fn+Shift+period sends Shift then Insert, i.e. Shift passes through and no
  separate code exists for "Fn+colon".

## k530ctl (the tool)
`k530ctl.py` + `protocol.py`. Run with sudo. Tests: `python3 -B -m unittest test_k530ctl`
(simulated keyboard, 25 tests, they prove the logic, not that the device accepts it).
- Read-only: `info`, `show`, `keymap`, `backup [file]`, `aliases`, `listen`.
  `info`-style reads use sequences already run on real hardware (read_config.py).
- Writes only plan unless `--apply`. Before writing, the whole state is saved to
  `backups/`; afterwards the region is read back and, if it differs, rolled back.
- `effect N` is [hardware-tested] for 04, 06, 0A, 0B, 0C, 10, 11, 12 (effect_test.py).
  Every other effect, and `color`, `profile`, `map`, `restore`, are [experimental]
  and need `--experimental`: the code mirrors the Windows tool but was only run
  against the simulator.
- Not covered: per-key RGB (cmd 10/11), macros (cmd 09/0A), the unexplained bytes of
  the lighting block (+1, +2, +3, +0x0F, +0x12, ...), firmware update, key-name
  tables beyond common US HID usages.
- `map fn-ñ media:playpause` rests on the hidden-slot hypothesis (untested).

## RESULT: the hidden-slot hypothesis is FALSE for Fn+N-tilde (hardware, 2026-11-26)
- `k530ctl map fn-ñ media:playpause --experimental --apply` wrote slot 37 = `03 cd 00`
  and the read-back matched (PASS), but Fn+N-tilde still sent KEY_PAGEUP (4 of 4
  presses, k530ctl listen). So Fn+key outputs are generated by the firmware and do not
  go through the editable keymap table.
- The write path for keymap pages (cmd 08, two 56-byte chunks, no cmd 09/0A macro
  write) therefore WORKS on hardware, and the rollback file was
  backups/k530-before-map-20261126-153719.json.
- Consequence: remapping Fn+key inside the keyboard is not possible with this table.
  Remapping the physical keys (slots with real keys) should work; untested.
- Practical route for "Fn+N-tilde = play/pause": Linux sees KEY_PAGEUP (scancode
  0x7004b) from this keyboard, which has no other PageUp key, so remap that on the
  host (udev hwdb or keyd).

## Lights: names and sliders (from the Windows tool's own files)
- Effect names come from Lang0409.ini `[MODE]` (machine-translated English). The
  numbers are exactly the values written to byte +0: 1..18 and 20.
  1 Go with the stream, 2 Clouds fly, 3 Winding paths, 4 The trial of light (factory
  default), 5 Breathing, 6 Normally on, 7 Pass without trace, 8 Ripple graff, 9 Fast
  run without trace, 10 Snow winter jasmine, 11 Flowers blooming, 12 Swift action,
  13 Hurricane, 14 Accumulate, 15 Digital Times, 16 Both ways, 17 Surmount, 18 Fast
  and the Furious, 20 Coastal. "Coastal" is the one the Reddit post says the reset
  combination (second Win + Backspace) falls back to, which supports the numbering.
- Matches what the video showed: 06 "Normally on" looked like a static color and 0A
  "Snow winter jasmine" like a few scattered lit keys.
- FUN_00417780 registers the controls: CONTROL_LightSlider (Brightness) is the control
  FUN_00417fe0 handles as id 0x49a and writes to byte +1. CONTROL_SpeedSlider is id
  0x49b and writes byte +2. Slider range 0..4 (the code has 26 cases, the extra ones
  are copies). Brightness is stored as is (factory default 4 = maximum, inferred).
  Speed is stored inverted (slider 0..4 -> stored 4..0, factory default stored 2).
- Byte +3 is the "Light" (Deng) checkbox of the UI, the per-key color mode. Its value
  0 on a keyboard whose lights are on means that mode is off.
- Not found: which control owns +0x0F and +0x12 (two 4-way selectors) and +0x13.
- Language file also lists: Direction (FX), Color, Basic color, Colourful (DC) and
  "USB Report Rate". The report-rate byte has not been located.
- k530ctl now has: `effects`, `effect NAME|N`, `brightness 0..4`, `speed 0..4`,
  `color R G B`, `show` (readable), and `--try SECONDS` (apply, wait, undo).
  Brightness, speed and color are [experimental]; the effect names for numbers not in
  the hardware-tested list are [experimental] too.

## Brightness and speed on hardware (2026-11-26, k530ctl --try)
- `brightness 2`, `brightness 0`, `speed 4`, `speed 0` each wrote byte +1 / +2 of profile 0,
  read back identical (PASS) and were undone automatically (the profile block matched the
  snapshot again). The user saw the lights change. The exact direction of the speed
  slider and whether brightness 0 turns the lights off were not recorded.
- Brightness and speed no longer need --experimental. The semantics (4 = brightest,
  slider 4 = fastest) remain inferred.

## Web interface (k530web.py, web/index.html)
- `./k530 web` starts a local server on 127.0.0.1 (port 8530, next ones if busy). It opens
  the hidraw node as root, then drops to SUDO_UID/SUDO_GID, so the process that talks to
  the network runs as the user. A random token (printed once) is required on every request,
  the Host and Origin headers are checked (DNS rebinding and cross-site requests), POST
  bodies must be application/json, bodies over 4 KB are refused, and writes are serialised.
- Every write reuses the k530ctl commands, so the same backup, read-back and rollback
  apply, and the same --experimental gate (the page has a checkbox for it).
- Tested: 26 API tests against the simulator (test_k530web.py) and the real page driven in
  the browser pane against the simulator: render, effect change, key selection by pressing
  the physical key, experimental refusal, key remap with PASS, profiles tab.
- NOT tested: starting the real server (needs sudo), privilege dropping, xdg-open from
  the sudo environment (the URL is printed anyway), and the page against the real keyboard.
