"""Packet format of the Redragon K530 configuration protocol.

Reconstructed statically from `Redragon K530RGB Keyboard.exe` (wrappers at
0x440045-0x4410b0, transport at 0x43fd90). It has NOT been checked against
hardware. This module only builds and parses byte strings; it opens no device.

Packet, 64 bytes, always:
    [0]     0x04            report ID
    [1:3]   checksum        16-bit little-endian sum of bytes [3:64]
    [3]     command
    [4]     payload length  (0..0x38)
    [5:7]   offset          16-bit little-endian
    [7]     0 in requests; in replies 0xFF or 0xFE means error/busy
    [8:64]  payload         zero-padded
The reply echoes the command in byte [3]; the tool retries up to 3 times.
"""

REPORT_ID = 0x04
PACKET_LEN = 0x40
MAX_PAYLOAD = 0x38  # 56 bytes per packet
BLOCK_LEN = 0x17A  # 378 = 126 * 3, used by the paged block commands
PAGE_STRIDE = 0x200

# Observed in the exe. Meaning of each command is mostly inferred; see NOTES.md.
CMD_QUERY = 0x01  # no payload; the exe calls it before writing (FUN_00440020)
CMD_02 = 0x02  # no payload; called after each write, 39 call sites (FUN_004400d0)
CMD_READ_44 = 0x03  # reads a 44-byte structure
CMD_WRITE_44 = 0x04  # writes a 44-byte structure
CMD_READ = 0x05  # read `length` bytes at `offset`
CMD_WRITE = 0x06  # write `length` bytes at `offset`
CMD_READ_PAGE = 0x07  # 378-byte block, page 0..2, chunked by 56
CMD_WRITE_PAGE = 0x08
CMD_READ_VAR = 0x09
CMD_WRITE_VAR = 0x0A
CMD_0B = 0x0B  # no payload
CMD_0C = 0x0C  # no payload (the exe sleeps 10 ms before it)
CMD_0D = 0x0D  # no payload
CMD_0E = 0x0E  # no payload
CMD_READ_BLOCK = 0x0F  # 378-byte block without page
CMD_READ_IDX = 0x10  # offset = page * 0x200 + index * 3
CMD_WRITE_IDX = 0x11

# 0xEE is sent by the exe at 0x441190 with no checksum and no reply wait. Its
# purpose is unknown (possibly a reset or mode switch), so this module refuses it.
FORBIDDEN = {0xEE}


def checksum(packet):
    return sum(packet[3:PACKET_LEN]) & 0xFFFF


def build_packet(cmd, length=0, offset=0, payload=b""):
    if cmd in FORBIDDEN:
        raise ValueError(f"command {cmd:#04x} is not allowed")
    if not 0 <= cmd <= 0xFF:
        raise ValueError("cmd out of range")
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("payload too long")
    if not 0 <= length <= 0xFF or not 0 <= offset <= 0xFFFF:
        raise ValueError("length or offset out of range")
    pkt = bytearray(PACKET_LEN)
    pkt[0] = REPORT_ID
    pkt[3] = cmd
    pkt[4] = length
    pkt[5] = offset & 0xFF
    pkt[6] = offset >> 8
    pkt[8:8 + len(payload)] = payload
    pkt[1:3] = checksum(pkt).to_bytes(2, "little")
    return bytes(pkt)


def parse_reply(request, reply):
    """Return the reply payload, or raise if it does not match the request."""
    if len(reply) != PACKET_LEN:
        raise ValueError("reply must be 64 bytes")
    if reply[3] != request[3]:
        raise ValueError("reply command does not match request")
    if reply[7] in (0xFF, 0xFE):
        raise ValueError(f"device reported status {reply[7]:#04x}")
    return bytes(reply[8:8 + reply[4]])


def chunks(total, size=MAX_PAYLOAD):
    """(offset, length) pairs used to move `total` bytes in 56-byte packets."""
    return [(o, min(size, total - o)) for o in range(0, total, size)]


# Keymap storage (from FUN_004363e0): 3 profiles, each 126 entries of 3 bytes,
# at offset profile * 0x200. Per-profile settings use 42-byte blocks at
# profile * 0x2a (cmd 05/06). The active profile is byte 10 of the 44-byte
# structure (cmd 03/04, FUN_0043c4f0).
KEY_SLOTS = 126
MODIFIER_BITS = {
    0x01: "LCtrl", 0x02: "LShift", 0x04: "LAlt", 0x08: "LWin",
    0x10: "RCtrl", 0x20: "RShift", 0x40: "RAlt", 0x80: "RWin",
}


def keymap_offset(profile, index):
    if not 0 <= profile <= 2 or not 0 <= index < KEY_SLOTS:
        raise ValueError("profile 0..2, index 0..125")
    return profile * PAGE_STRIDE + index * 3


def profile_config_offset(profile):
    if not 0 <= profile <= 2:
        raise ValueError("profile 0..2")
    return profile * 0x2A


# Per-profile settings block, 42 bytes (FUN_004238b0 reads it, the handlers at
# 0x41f090-0x41fe30 write single fields with cmd 06). Offsets are observed;
# the labels are inferred from the UI handlers and may be imprecise.
CONFIG_LEN = 0x2A
CFG_EFFECT = 0x00  # lighting effect, written by FUN_0041cd80 (confirmed in code).
#                    Values the UI writes: 1..0x12 and 0x14. Factory default is 4
#                    (FUN_0042e030 resets the block to 04 04 02 00 ff ff ff ff).
# Effects for which the UI writes only +0, i.e. exactly cmd 01, write +0, cmd 02:
EFFECTS_WRITE_ONLY_0 = (0x04, 0x06, 0x0A, 0x0B, 0x0C, 0x10, 0x11, 0x12)
# Effects for which the UI also writes +4 (custom-color flag):
EFFECTS_WRITE_0_AND_4 = (0x01, 0x02, 0x03, 0x05, 0x07, 0x08, 0x09, 0x0D, 0x0E, 0x0F)
# 0x14 is special-cased by the UI (extra call FUN_00417660), so it is not listed.
CFG_BRIGHTNESS = 0x01  # LightSlider (FUN_00417fe0, id 0x49a). Default 4. UI range 0..4.
CFG_SPEED = 0x02  # SpeedSlider (id 0x49b). Default 2. The UI stores 4 - slider (0..4).
CFG_FLAG_03 = 0x03  # handlers write 0xFF / 0x00 here (0x41f090 / 0x41f190). The UI calls
#                    it "Light" (Deng, the per-key color mode). NOT "backlight on":
#                    it reads 0 on a unit whose lights are on.
CFG_CUSTOM_COLOR = 0x04  # 1 = use the custom color below (toggle at 0x41f440)
CFG_COLOR = 0x05  # 3 bytes R, G, B
CFG_LEVEL = 0x0F  # value 0..3, the exe clamps it (speed or brightness)


def decode_config(block):
    if len(block) != CONFIG_LEN:
        raise ValueError("config block must be 42 bytes")
    return {
        "effect": block[CFG_EFFECT],
        "brightness": block[CFG_BRIGHTNESS],
        "speed_stored": block[CFG_SPEED],
        "flag_03": block[CFG_FLAG_03],
        "custom_color": block[CFG_CUSTOM_COLOR] != 0,
        "color": tuple(block[CFG_COLOR:CFG_COLOR + 3]),
        "level": min(block[CFG_LEVEL], 3),
    }


def with_flag_03(block, value):
    """Copy of `block` with byte +3 set; every other byte is preserved."""
    b = bytearray(block)
    b[CFG_FLAG_03] = value
    return bytes(b)


def with_effect(block, effect):
    """Copy of `block` with the effect byte set; every other byte is preserved."""
    if effect not in EFFECTS_WRITE_ONLY_0 + EFFECTS_WRITE_0_AND_4:
        raise ValueError(f"effect {effect:#04x} is not one the UI is known to write")
    b = bytearray(block)
    b[CFG_EFFECT] = effect
    return bytes(b)


def with_color(block, r, g, b_):
    """Copy of `block` using the custom color; every other byte is preserved."""
    b = bytearray(block)
    b[CFG_CUSTOM_COLOR] = 1
    b[CFG_COLOR:CFG_COLOR + 3] = bytes((r, g, b_))
    return bytes(b)


def decode_entry(entry):
    """Decode one 3-byte keymap entry. Types seen in the exe's default table
    and in its encoder; anything else is returned as ('raw', bytes)."""
    if len(entry) != 3:
        raise ValueError("entry must be 3 bytes")
    t, sub, val = entry
    if entry == b"\0\0\0":
        return ("empty", None)
    if (t, sub) == (0x02, 0x02):
        return ("key", val)  # HID keyboard usage code
    if (t, sub) == (0x02, 0x01):
        return ("modifier", [n for b, n in MODIFIER_BITS.items() if val & b])
    if t == 0x03:
        return ("consumer", sub | (val << 8))  # 16-bit consumer usage
    if (t, sub) == (0x05, 0x02):
        return ("fn", val)
    return ("raw", bytes(entry))


def encode_entry(kind, value):
    if kind == "empty":
        return b"\0\0\0"
    if kind == "key":
        return bytes([0x02, 0x02, value])
    if kind == "modifier":
        mask = 0
        for name in value:
            mask |= next(b for b, n in MODIFIER_BITS.items() if n == name)
        return bytes([0x02, 0x01, mask])
    if kind == "consumer":
        return bytes([0x03, value & 0xFF, value >> 8])
    raise ValueError(f"cannot encode {kind!r}")


if __name__ == "__main__":
    # Self-checks against what the exe builds.
    p = build_packet(CMD_READ_44, length=0x2C)
    assert p[0] == 4 and p[3] == 3 and p[4] == 0x2C
    assert int.from_bytes(p[1:3], "little") == 3 + 0x2C == checksum(p)
    assert build_packet(CMD_QUERY)[1:3] == (1).to_bytes(2, "little")
    assert chunks(BLOCK_LEN)[-1] == (336, 42) and len(chunks(BLOCK_LEN)) == 7
    assert keymap_offset(1, 2) == 0x200 + 6 and profile_config_offset(2) == 0x54
    assert decode_entry(bytes.fromhex("020229")) == ("key", 0x29)  # Esc
    assert decode_entry(bytes.fromhex("020102")) == ("modifier", ["LShift"])
    assert decode_entry(bytes.fromhex("050202")) == ("fn", 2)
    for e in ("020229", "020104", "030000", "000000"):
        k, v = decode_entry(bytes.fromhex(e))
        if k != "raw":
            assert encode_entry(k, v) == bytes.fromhex(e), e
    blk = bytes(range(CONFIG_LEN))
    assert decode_config(with_flag_03(blk, 0))["flag_03"] == 0
    assert [i for i in range(CONFIG_LEN) if with_flag_03(blk, 9)[i] != blk[i]] == [3]
    c = with_color(blk, 1, 2, 3)
    assert decode_config(c)["color"] == (1, 2, 3) and decode_config(c)["custom_color"]
    assert [i for i in range(CONFIG_LEN) if c[i] != blk[i]] == [4, 5, 6, 7]
    assert decode_config(with_effect(blk, 6))["effect"] == 6
    assert [i for i in range(CONFIG_LEN) if with_effect(blk, 6)[i] != blk[i]] == [0]
    try:
        with_effect(blk, 0x13)
    except ValueError:
        pass
    else:
        raise SystemExit("0x13 is never written by the UI and must be refused")
    try:
        build_packet(0xEE)
    except ValueError:
        pass
    else:
        raise SystemExit("0xEE must be refused")
    print("protocol.py self-checks passed")
