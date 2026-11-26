"""Tests for k530ctl against a simulated keyboard. They never touch real hardware.

Run:  python3 -B -m unittest -v test_k530ctl
"""
import contextlib
import io
import json
import os
import tempfile
import unittest

import k530ctl as k
import protocol as p


class SimLink:
    """In-memory keyboard that speaks the 64-byte protocol and checks every packet."""

    def __init__(self):
        self.struct = bytearray.fromhex(
            "55aaff02450c04501201001800000000040506010203" + "0b0a0c10111214150000" + "0000" * 2)[:44]
        self.struct += bytes(44 - len(self.struct))
        self.config = bytearray()
        for prof in range(3):
            blk = bytearray(p.CONFIG_LEN)
            blk[:9] = bytes([4, 4, 2, 0, 0xFF, 0xFF, 0, 0, 9])
            self.config += blk
        self.keymap = [bytearray(p.BLOCK_LEN) for _ in range(3)]
        for page in self.keymap:
            for i in range(p.KEY_SLOTS):
                page[i * 3:i * 3 + 3] = bytes([2, 2, 4 + (i * 7) % 90])
            for idx, usage in ((0, 0x35), (35, 0x49), (36, 0x4A), (37, 0x4B), (57, 0x4D)):
                page[idx * 3:idx * 3 + 3] = bytes([2, 2, usage])
        self.sent = []
        self.corrupt_count = 0  # corrupt the next N write commands

    def request(self, pkt):
        assert len(pkt) == 64 and pkt[0] == 4
        assert int.from_bytes(pkt[1:3], "little") == sum(pkt[3:]) & 0xFFFF, "bad checksum"
        cmd, ln, off = pkt[3], pkt[4], pkt[5] | pkt[6] << 8
        data = pkt[8:8 + ln]
        self.sent.append((cmd, off, ln))
        out = b""
        if cmd == p.CMD_READ_44:
            out = bytes(self.struct)
        elif cmd == p.CMD_WRITE_44:
            self._store(self.struct, 0, data)
        elif cmd == p.CMD_READ:
            out = bytes(self.config[off:off + ln]).ljust(ln, b"\0")
        elif cmd == p.CMD_WRITE:
            self._store(self.config, off, data)
        elif cmd == p.CMD_READ_PAGE:
            out = bytes(self.keymap[off // 0x200][off % 0x200:off % 0x200 + ln])
        elif cmd == p.CMD_WRITE_PAGE:
            self._store(self.keymap[off // 0x200], off % 0x200, data)
        reply = bytearray(64)
        reply[0], reply[3], reply[4] = 4, cmd, ln
        reply[5], reply[6] = pkt[5], pkt[6]
        reply[8:8 + len(out)] = out
        return bytes(reply)

    def _store(self, mem, off, data):
        if self.corrupt_count > 0:
            self.corrupt_count -= 1
            data = bytes(b ^ 0xFF for b in data)
        mem[off:off + len(data)] = data

    def writes(self):
        return [s for s in self.sent if s[0] in (p.CMD_WRITE, p.CMD_WRITE_PAGE, p.CMD_WRITE_44)]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        k.BACKUP_DIR = self.tmp.name
        self.sim = SimLink()

    def run_cmd(self, *argv):
        args = k.build_parser().parse_args(list(argv))
        dev = k.Device(self.sim, apply=getattr(args, "apply", False))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args.fn(args, dev)
        return out.getvalue()


class ReadTests(Base):
    def test_info_and_show(self):
        self.assertIn("0c45:5004", self.run_cmd("info"))
        self.assertIn("effect", self.run_cmd("show", "--profile", "1"))

    def test_keymap_lists_pageup_slot(self):
        self.assertIn("pageup", self.run_cmd("keymap", "--profile", "0"))

    def test_reads_send_no_writes(self):
        for argv in (("info",), ("show",), ("keymap",)):
            self.run_cmd(*argv)
        self.assertEqual(self.sim.writes(), [])


class EffectTests(Base):
    def test_dry_run_sends_no_write_and_no_backup(self):
        out = self.run_cmd("effect", "0x0b")
        self.assertIn("plan only", out)
        self.assertEqual(self.sim.writes(), [])
        self.assertEqual(os.listdir(self.tmp.name), [])

    def test_apply_changes_only_byte_zero_and_backs_up(self):
        before = bytes(self.sim.config)
        out = self.run_cmd("effect", "0x0b", "--apply")
        self.assertIn("PASS", out)
        diff = [i for i in range(len(before)) if before[i] != self.sim.config[i]]
        self.assertEqual(diff, [0])  # profile 0 is active
        self.assertEqual(self.sim.config[0], 0x0B)
        self.assertEqual(len(os.listdir(self.tmp.name)), 1)

    def test_untested_effect_needs_experimental(self):
        with self.assertRaises(SystemExit):
            self.run_cmd("effect", "0x01", "--apply")
        self.assertEqual(self.sim.writes(), [])

    def test_effect_with_flag_also_writes_byte_four(self):
        self.run_cmd("effect", "0x01", "--apply", "--experimental")
        self.assertEqual(self.sim.config[0], 1)
        self.assertEqual(self.sim.config[4], 1)  # 0xFF normalised to 1, as the UI does

    def test_unknown_effect_refused(self):
        with self.assertRaises(SystemExit):  # argparse rejects effect 0x13
            self.run_cmd("effect", "0x13", "--apply", "--experimental")
        self.assertEqual(self.sim.writes(), [])

    def test_coastal_is_not_supported(self):
        with self.assertRaises(SystemExit):
            self.run_cmd("effect", "coastal", "--apply", "--experimental")
        self.assertEqual(self.sim.writes(), [])

    def test_effect_by_name(self):
        self.run_cmd("effect", "static", "--apply")  # static = 6, hardware-tested
        self.assertEqual(self.sim.config[0], 6)

    def test_every_effect_number_has_a_name_and_slug(self):
        self.assertEqual(sorted(k.EFFECTS), list(range(1, 19)) + [20])
        self.assertEqual(len(k.EFFECT_BY_SLUG), len(k.EFFECTS))
        self.assertEqual(k.parse_effect("Breathing"), 5)
        self.assertEqual(k.parse_effect("0x0b"), 11)

    def test_failed_verification_rolls_back_and_exits_nonzero(self):
        original = bytes(self.sim.config)
        self.sim.corrupt_count = 1  # the effect write arrives damaged
        with self.assertRaises(SystemExit) as cm:
            self.run_cmd("effect", "0x0b", "--apply")
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(bytes(self.sim.config), original)

    def test_rollback_covers_keymap_and_profile(self):
        original = [bytes(m) for m in self.sim.keymap]
        self.sim.corrupt_count = 1
        with self.assertRaises(SystemExit):
            self.run_cmd("map", "fn-ñ", "media:playpause", "--apply", "--experimental")
        self.assertEqual([bytes(m) for m in self.sim.keymap], original)
        before = bytes(self.sim.struct)
        self.sim.corrupt_count = 1
        with self.assertRaises(SystemExit):
            self.run_cmd("profile", "2", "--apply", "--experimental")
        self.assertEqual(bytes(self.sim.struct), before)


class LightsTests(Base):
    def test_effects_listing_needs_no_device(self):
        args = k.build_parser().parse_args(["effects"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args.fn(args, None)
        self.assertIn("Normally on", out.getvalue())
        self.assertIn("factory default", out.getvalue())

    def test_show_is_readable(self):
        out = self.run_cmd("show", "--profile", "0")
        self.assertIn("4 trail", out)
        self.assertIn("brightness 4/4", out)
        self.assertIn("speed      2/4", out)  # stored 2 -> slider 2

    def test_brightness_changes_only_byte_one(self):
        before = bytes(self.sim.config)
        self.run_cmd("brightness", "2", "--apply")
        diff = [i for i in range(len(before)) if before[i] != self.sim.config[i]]
        self.assertEqual(diff, [1])
        self.assertEqual(self.sim.config[1], 2)

    def test_speed_is_stored_inverted(self):
        self.run_cmd("speed", "4", "--apply", "--experimental")
        self.assertEqual(self.sim.config[2], 0)  # slider maximum is stored as 0
        self.run_cmd("speed", "0", "--apply", "--experimental")
        self.assertEqual(self.sim.config[2], 4)

    def test_levels_outside_range_are_rejected(self):
        for cmd in ("brightness", "speed"):
            with self.assertRaises(SystemExit):
                self.run_cmd(cmd, "5", "--apply", "--experimental")
        self.assertEqual(self.sim.writes(), [])

    def test_brightness_and_speed_need_no_experimental_flag(self):
        self.run_cmd("brightness", "1", "--apply")
        self.run_cmd("speed", "3", "--apply")
        self.assertEqual((self.sim.config[1], self.sim.config[2]), (1, 1))

    def test_try_applies_then_undoes(self):
        original = bytes(self.sim.config)
        slept = []
        real_sleep = k.time.sleep
        k.time.sleep = lambda s: slept.append(s)
        self.addCleanup(lambda: setattr(k.time, "sleep", real_sleep))
        out = self.run_cmd("brightness", "1", "--apply", "--experimental", "--try", "3")
        self.assertEqual(slept, [3.0])
        self.assertIn("undone", out)
        self.assertEqual(bytes(self.sim.config), original)

    def test_try_without_apply_does_not_write(self):
        self.run_cmd("brightness", "1", "--experimental", "--try", "3")
        self.assertEqual(self.sim.writes(), [])


class MapTests(Base):
    def test_pageup_to_playpause_touches_only_that_entry(self):
        before = bytes(self.sim.keymap[0])
        self.run_cmd("map", "fn-ñ", "media:playpause", "--apply", "--experimental")
        after = bytes(self.sim.keymap[0])
        diff = [i for i in range(p.BLOCK_LEN) if before[i] != after[i]]
        self.assertEqual(after[37 * 3:37 * 3 + 3], bytes([0x03, 0xCD, 0x00]))
        self.assertTrue(all(37 * 3 <= i < 37 * 3 + 3 for i in diff))
        self.assertEqual(bytes(self.sim.keymap[1]), before)  # other profiles untouched

    def test_only_affected_chunks_are_written(self):
        self.run_cmd("map", "fn-ñ", "media:playpause", "--apply", "--experimental")
        page_writes = [s for s in self.sim.writes() if s[0] == p.CMD_WRITE_PAGE]
        # entry 37 spans bytes 111..113: chunks at 56 and 112
        self.assertEqual([s[1] for s in page_writes], [56, 112])

    def test_alias_refuses_when_slot_differs(self):
        self.sim.keymap[0][37 * 3:37 * 3 + 3] = bytes([2, 2, 0x50])
        with self.assertRaises(SystemExit):
            self.run_cmd("map", "fn-ñ", "media:playpause", "--apply", "--experimental")
        self.assertEqual(self.sim.writes(), [])

    def test_map_needs_experimental(self):
        with self.assertRaises(SystemExit):
            self.run_cmd("map", "37", "media:playpause", "--apply")

    def test_map_dry_run_writes_nothing(self):
        self.run_cmd("map", "fn-ñ", "media:playpause", "--experimental")
        self.assertEqual(self.sim.writes(), [])

    def test_restore_returns_to_backup(self):
        original = [bytes(m) for m in self.sim.keymap]
        self.run_cmd("backup", os.path.join(self.tmp.name, "orig.json"))
        self.run_cmd("map", "fn-ñ", "media:playpause", "--apply", "--experimental")
        self.assertNotEqual(bytes(self.sim.keymap[0]), original[0])
        out = self.run_cmd("restore", os.path.join(self.tmp.name, "orig.json"),
                           "--apply", "--experimental")
        self.assertIn("PASS", out)
        self.assertEqual([bytes(m) for m in self.sim.keymap], original)


class OtherTests(Base):
    def test_profile_switch_changes_only_byte_ten(self):
        before = bytes(self.sim.struct)
        self.run_cmd("profile", "2", "--apply", "--experimental")
        diff = [i for i in range(44) if before[i] != self.sim.struct[i]]
        self.assertEqual(diff, [10])
        self.assertEqual(self.sim.struct[10], 2)

    def test_profile_refuses_a_structure_without_signature(self):
        self.sim.struct[:8] = bytes(8)
        with self.assertRaises(SystemExit):
            self.run_cmd("profile", "1", "--apply", "--experimental")
        self.assertEqual(self.sim.writes(), [])

    def test_color_writes_flag_and_rgb_only(self):
        before = bytes(self.sim.config)
        self.run_cmd("color", "1", "2", "3", "--apply", "--experimental")
        diff = [i for i in range(len(before)) if before[i] != self.sim.config[i]]
        self.assertEqual(diff, [4, 5, 6, 7])
        self.assertEqual(bytes(self.sim.config[4:8]), bytes([0, 1, 2, 3]))

    def test_forbidden_command_never_sent(self):
        dev = k.Device(self.sim, apply=True)
        with self.assertRaises(SystemExit):
            dev._req(0xEE)

    def test_config_write_outside_block_refused(self):
        dev = k.Device(self.sim, apply=True)
        with self.assertRaises(SystemExit):
            dev.write_config(0, 41, b"\1\2\3")

    def test_parse_action(self):
        self.assertEqual(k.parse_action("media:playpause"), bytes([3, 0xCD, 0]))
        self.assertEqual(k.parse_action("mod:lshift"), bytes([2, 1, 2]))
        self.assertEqual(k.parse_action("key:a"), bytes([2, 2, 4]))
        self.assertEqual(k.parse_action("none"), bytes(3))
        with self.assertRaises(SystemExit):
            k.parse_action("media:nope")

    def test_aliases(self):
        self.assertEqual(k.parse_target("fn-1"), (2, 0x3A))
        self.assertEqual(k.parse_target("fn-="), (13, 0x45))
        self.assertEqual(k.parse_target("fn-ñ"), (37, 0x4B))
        self.assertEqual(k.parse_target("37"), (37, None))

    def test_alias_slots_match_hid_names(self):
        for name, (idx, usage) in k.FN_ALIASES.items():
            self.assertIn(usage, k.HID_NAMES, name)

    def test_backup_file_is_valid_json(self):
        path = os.path.join(self.tmp.name, "b.json")
        self.run_cmd("backup", path)
        snap = json.load(open(path))
        self.assertEqual(len(snap["keymap"]), 3)
        self.assertEqual(len(bytes.fromhex(snap["keymap"][0])), p.BLOCK_LEN)


if __name__ == "__main__":
    unittest.main()
