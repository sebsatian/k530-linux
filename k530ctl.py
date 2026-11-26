#!/usr/bin/env python3
"""k530ctl: inspect and configure a Redragon K530 (Draconic) from Linux.

Talks to the keyboard's vendor HID interface (0c45:5004, usage page 0xFF1C) with
the 64-byte protocol rebuilt from the Windows tool (see protocol.py, NOTES.md).
Needs read/write access to the hidraw node, so run it with sudo.

Safety rules built into the tool:
  * Every write command only PLANS by default. Nothing is sent without --apply.
  * Before any write the whole keyboard state is saved to backups/.
  * After a write the region is read back and compared with what was intended;
    on a mismatch the old bytes are written back.
  * Only commands the Windows tool uses are ever sent (never 0xEE).
  * Operations are labelled [hardware-tested] or [experimental]. Experimental
    ones need --experimental as well.
"""
import argparse
import datetime
import json
import os
import select
import sys
import time

import protocol as p

ALLOWED = {p.CMD_QUERY, p.CMD_02, p.CMD_READ_44, p.CMD_WRITE_44, p.CMD_READ,
           p.CMD_WRITE, p.CMD_READ_PAGE, p.CMD_WRITE_PAGE}
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backups")
PROFILES = (0, 1, 2)

# --- names -----------------------------------------------------------------
HID_NAMES = {4 + i: c for i, c in enumerate("abcdefghijklmnopqrstuvwxyz")}
HID_NAMES.update({30 + i: c for i, c in enumerate("1234567890")})
HID_NAMES.update({
    40: "enter", 41: "esc", 42: "backspace", 43: "tab", 44: "space", 45: "-",
    46: "=", 47: "[", 48: "]", 49: "\\", 50: "#", 51: ";", 52: "'", 53: "`",
    54: ",", 55: ".", 56: "/", 57: "capslock", 70: "printscreen",
    71: "scrolllock", 72: "pause", 73: "insert", 74: "home", 75: "pageup",
    76: "delete", 77: "end", 78: "pagedown", 79: "right", 80: "left",
    81: "down", 82: "up", 83: "numlock", 101: "menu",
})
HID_NAMES.update({58 + n: f"f{n + 1}" for n in range(12)})
HID_BY_NAME = {v: k for k, v in HID_NAMES.items()}
CONSUMER = {"playpause": 0xCD, "next": 0xB5, "prev": 0xB6, "stop": 0xB7,
            "mute": 0xE2, "volup": 0xE9, "voldown": 0xEA}
CONSUMER_NAMES = {v: k for k, v in CONSUMER.items()}

# Effect numbers and names come from the Windows tool's own language file
# (Lang0409.ini, [MODE]); the English text is a machine translation. The numbers are
# the values the tool writes to byte +0 (1..18 and 20). Slugs are short CLI names.
EFFECTS = {
    1: ("stream", "Go with the stream"), 2: ("clouds", "Clouds fly"),
    3: ("paths", "Winding paths"), 4: ("trail", "The trial of light"),
    5: ("breathing", "Breathing"), 6: ("static", "Normally on"),
    7: ("passby", "Pass without trace"), 8: ("ripple", "Ripple graff"),
    9: ("fastrun", "Fast run without trace"), 10: ("snow", "Snow winter jasmine"),
    11: ("bloom", "Flowers blooming"), 12: ("swift", "Swift action"),
    13: ("hurricane", "Hurricane"), 14: ("accumulate", "Accumulate"),
    15: ("digital", "Digital Times"), 16: ("bothways", "Both ways"),
    17: ("surmount", "Surmount"), 18: ("furious", "Fast and the Furious"),
    20: ("coastal", "Coastal"),
}
EFFECT_BY_SLUG = {slug: n for n, (slug, _) in EFFECTS.items()}
FACTORY_EFFECT = 4
LEVEL_MAX = 4  # brightness and speed sliders: 0..4 in the Windows tool


def parse_effect(text):
    t = text.strip().lower()
    n = EFFECT_BY_SLUG.get(t)
    if n is None:
        try:
            n = int(t, 0)
        except ValueError:
            n = None
    if n not in EFFECTS:
        raise argparse.ArgumentTypeError(
            f"unknown effect {text!r}; run `k530ctl effects` to list them")
    return n


def effect_name(n):
    slug, name = EFFECTS.get(n, ("?", "unknown"))
    return f"{n} {slug} ({name})"

# Fn combinations measured with fn_probe.py: the slot of the keymap that the
# firmware seems to use. HYPOTHESIS: changing that slot changes the combination.
FN_ALIASES = {"fn-esc": (0, 0x35), "fn-[": (36, 0x4A), "fn-]": (57, 0x4D),
              "fn-ñ": (37, 0x4B), "fn-;": (37, 0x4B), "fn-.": (35, 0x49)}
for _n, _k in enumerate("1234567890-="):
    FN_ALIASES[f"fn-{_k}"] = (2 + _n, 0x3A + _n)


def entry_text(entry):
    kind, val = p.decode_entry(bytes(entry))
    if kind == "key":
        return "(no key)" if val == 0 else f"key {HID_NAMES.get(val, hex(val))}"
    if kind == "modifier":
        return "modifier " + "+".join(val)
    if kind == "consumer":
        return f"media {CONSUMER_NAMES.get(val, hex(val))}"
    return kind if kind != "raw" else f"raw {bytes(entry).hex(' ')}"


def parse_action(text):
    """'key:a', 'media:playpause', 'mod:lshift', 'none' -> 3-byte entry."""
    text = text.strip().lower()
    if text == "none":
        return p.encode_entry("empty", None)
    kind, _, name = text.partition(":")
    if kind == "key":
        usage = int(name, 0) if name.startswith("0x") else HID_BY_NAME.get(name)
        if usage is None or not 0 < usage < 0xE0:
            raise SystemExit(f"unknown key {name!r}; see `k530ctl keys-list`")
        return p.encode_entry("key", usage)
    if kind == "media":
        usage = int(name, 0) if name.startswith("0x") else CONSUMER.get(name)
        if usage is None:
            raise SystemExit(f"unknown media action {name!r}: {sorted(CONSUMER)}")
        return p.encode_entry("consumer", usage)
    if kind == "mod":
        names = {v.lower(): v for v in p.MODIFIER_BITS.values()}
        if name not in names:
            raise SystemExit(f"unknown modifier {name!r}: {sorted(names)}")
        return p.encode_entry("modifier", [names[name]])
    raise SystemExit("action must be none, key:NAME, media:NAME or mod:NAME")


def parse_target(text):
    """Slot number or Fn alias -> (index, expected usage or None)."""
    t = text.strip().lower()
    if t in FN_ALIASES:
        return FN_ALIASES[t]
    try:
        idx = int(t, 0)
    except ValueError:
        raise SystemExit(f"unknown target {text!r}; use a slot 0..125 or an Fn alias")
    if not 0 <= idx < p.KEY_SLOTS:
        raise SystemExit("slot must be 0..125")
    return idx, None


# --- device ------------------------------------------------------------------
STRUCT_SIGNATURE = bytes.fromhex("55aaff02450c0450")  # magic + VID 0c45, PID 5004


def is_k530_struct(data):
    return len(data) == 0x2C and bytes(data[:8]) == STRUCT_SIGNATURE


class HidLink:
    def __init__(self, path):
        self.fd = os.open(path, os.O_RDWR)

    def request(self, pkt):
        for _ in range(3):  # the Windows tool retries 3 times
            os.write(self.fd, pkt)
            r, _, _ = select.select([self.fd], [], [], 1.0)
            if not r:
                continue
            reply = os.read(self.fd, 64)
            if len(reply) == p.PACKET_LEN and reply[3] == pkt[3] \
                    and reply[7] not in (0xFF, 0xFE):
                return reply
        raise RuntimeError(f"no valid reply to command {pkt[3]:#04x}")


class Device:
    """High-level operations. Writes are only sent when apply is True."""

    def __init__(self, link, apply=False):
        self.link, self.apply = link, apply

    def _req(self, cmd, length=0, offset=0, payload=b"", write=False):
        if cmd not in ALLOWED:
            raise SystemExit(f"refusing to send command {cmd:#04x}")
        pkt = p.build_packet(cmd, length, offset, payload)
        if write and not self.apply:
            print(f"    [plan] {pkt[:14].hex(' ')}")
            return None
        return self.link.request(pkt)

    # reads (always sent)
    def struct(self):
        return self._req(p.CMD_READ_44, 0x2C)[8:8 + 0x2C]

    def active_profile(self):
        return self.struct()[10]

    def read_config(self, profile):
        self._req(p.CMD_QUERY)
        r = self._req(p.CMD_READ, 0x38, profile * p.CONFIG_LEN)
        self._req(p.CMD_02)
        return bytes(r[8:8 + p.CONFIG_LEN])

    def read_keymap(self, profile):
        self._req(p.CMD_QUERY)
        data = b""
        for off, n in p.chunks(p.BLOCK_LEN):
            r = self._req(p.CMD_READ_PAGE, n, profile * p.PAGE_STRIDE + off)
            data += r[8:8 + n]
        self._req(p.CMD_02)
        return data

    def snapshot(self):
        return {"time": datetime.datetime.now().isoformat(timespec="seconds"),
                "struct": self.struct().hex(),
                "config": [self.read_config(i).hex() for i in PROFILES],
                "keymap": [self.read_keymap(i).hex() for i in PROFILES]}

    # writes (planned unless apply)
    def write_config(self, profile, rel, data):
        if rel < 0 or rel + len(data) > p.CONFIG_LEN or len(data) not in (1, 3):
            raise SystemExit("refusing config write outside the block")
        off = profile * p.CONFIG_LEN + rel
        self._req(p.CMD_QUERY, write=True)
        self._req(p.CMD_WRITE, len(data), off, data, write=True)
        self._req(p.CMD_02, write=True)

    def write_keymap(self, profile, old, new):
        if len(old) != p.BLOCK_LEN or len(new) != p.BLOCK_LEN:
            raise SystemExit("keymap page must be 378 bytes")
        changed = [(o, n) for o, n in p.chunks(p.BLOCK_LEN) if old[o:o + n] != new[o:o + n]]
        self._req(p.CMD_QUERY, write=True)
        for off, n in changed:
            self._req(p.CMD_WRITE_PAGE, n, profile * p.PAGE_STRIDE + off,
                      new[off:off + n], write=True)
        self._req(p.CMD_02, write=True)

    def write_struct(self, data):
        if not is_k530_struct(data):
            raise SystemExit("refusing to write a structure without the K530 signature")
        self._req(p.CMD_WRITE_44, 0x2C, 0, bytes(data), write=True)

    def set_active_profile(self, profile):
        st = bytearray(self.struct())
        if not is_k530_struct(st):
            raise SystemExit("the device structure has no K530 signature; not writing")
        st[10] = profile  # byte 10 of the 44-byte structure (FUN_0043c4f0)
        self.write_struct(st)


# --- commands ----------------------------------------------------------------
def tag(tested):
    return "[hardware-tested]" if tested else "[experimental]"


def need_experimental(args, tested):
    if not tested and not args.experimental:
        raise SystemExit("this operation is experimental (never run on real hardware "
                         "by this tool). Add --experimental if you accept that.")


def give_back(path):
    """Under sudo, hand files we create back to the user who ran sudo."""
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if os.geteuid() == 0 and uid and gid:
        os.chown(path, int(uid), int(gid))


def write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    give_back(os.path.dirname(os.path.abspath(path)))
    with open(path, "w") as f:
        json.dump(data, f)
    give_back(path)


def save_backup(snap, label):
    path = os.path.join(BACKUP_DIR, f"k530-{label}-"
                        f"{datetime.datetime.now():%Y%m%d-%H%M%S}.json")
    write_json(path, snap)
    print(f"backup saved: {path}")
    return path


def restore_plan(dev, snap):
    """What has to be written so that the keyboard matches the snapshot."""
    plan = []
    for prof in PROFILES:
        want = bytes.fromhex(snap["config"][prof])
        have = dev.read_config(prof)
        plan += [("config", prof, i, want[i:i + 1])
                 for i in range(p.CONFIG_LEN) if want[i] != have[i]]
        want_km = bytes.fromhex(snap["keymap"][prof])
        have_km = dev.read_keymap(prof)
        if want_km != have_km:
            plan.append(("keymap", prof, have_km, want_km))
    want_struct = bytes.fromhex(snap["struct"])
    if is_k530_struct(want_struct) and dev.struct() != want_struct:
        plan.append(("struct", None, None, want_struct))
    return plan


def apply_plan(dev, plan):
    for kind, prof, a, b in plan:
        if kind == "config":
            dev.write_config(prof, a, b)
        elif kind == "keymap":
            dev.write_keymap(prof, a, b)
        else:
            dev.write_struct(b)


def run_write(args, dev, label, do_writes, check, what):
    """Plan, back up, write, verify and roll back on failure.

    Without --apply it only prints the plan."""
    if not args.apply:
        do_writes()  # the Device prints packets instead of sending them
        print("plan only: nothing was sent. Add --apply to do it.")
        return
    snap = dev.snapshot()
    path = save_backup(snap, f"before-{label}")
    do_writes()
    if check():
        print(f"PASS: {what} read back as intended")
        trial = getattr(args, "try_seconds", None)
        if trial:
            print(f"keeping it for {trial:g} s, then undoing it...")
            time.sleep(trial)
            apply_plan(dev, restore_plan(dev, snap))
            if restore_plan(dev, snap):
                print(f"UNDO INCOMPLETE. Restore by hand: k530ctl restore {path} "
                      "--experimental --apply")
                raise SystemExit(1)
            print("undone: the keyboard matches the state from before")
        return
    print(f"FAIL: {what} does not match what was written. Rolling back...")
    apply_plan(dev, restore_plan(dev, snap))
    if restore_plan(dev, snap):
        print(f"ROLLBACK INCOMPLETE. Restore by hand: k530ctl restore {path} "
              "--experimental --apply")
    else:
        print("rolled back: the keyboard matches the backup again")
    raise SystemExit(1)


def cmd_info(args, dev):
    st = dev.struct()
    print("struct:", st.hex(" "))
    print(f"USB id: {st[4] | st[5] << 8:04x}:{st[6] | st[7] << 8:04x}  "
          f"active profile: {st[10]}")


def describe_lights(blk):
    cfg = p.decode_config(blk)
    bright = cfg["brightness"]
    speed = cfg["speed_stored"]
    return [
        f"effect     {effect_name(cfg['effect'])}",
        f"brightness {bright}/{LEVEL_MAX}" if bright <= LEVEL_MAX
        else f"brightness raw {bright} (outside the 0..{LEVEL_MAX} the Windows tool uses)",
        f"speed      {LEVEL_MAX - speed}/{LEVEL_MAX}" if speed <= LEVEL_MAX
        else f"speed      raw {speed} (outside the 0..{LEVEL_MAX} the Windows tool uses)",
        f"color      {cfg['color']}  (flag byte +4 = {blk[p.CFG_CUSTOM_COLOR]:#04x}; "
        "effects that ignore it still store it)",
    ]


def cmd_show(args, dev):
    for prof in ([args.profile] if args.profile is not None else PROFILES):
        blk = dev.read_config(prof)
        print(f"profile {prof}: {blk.hex(' ')}")
        for line in describe_lights(blk):
            print("   ", line)


def cmd_effects(args, dev):
    print("effects (names from the Windows tool; * = tried on real hardware by this tool):")
    for n, (slug, name) in EFFECTS.items():
        mark = "*" if n in p.EFFECTS_WRITE_ONLY_0 else " "
        note = "  (factory default)" if n == FACTORY_EFFECT else ""
        if n == 20:
            note = "  (not supported: the Windows tool runs an extra routine for it)"
        print(f"  {mark} {n:2d}  {slug:10s} {name}{note}")


def cmd_keymap(args, dev):
    prof = dev.active_profile() if args.profile is None else args.profile
    page = dev.read_keymap(prof)
    print(f"keymap, profile {prof} (slot = row*21 + column):")
    for i in range(p.KEY_SLOTS):
        e = page[i * 3:i * 3 + 3]
        if e != b"\0\0\0":
            print(f"  {i:3d} r{i // 21}c{i % 21:<2d} {e.hex(' ')}  {entry_text(e)}")


def cmd_backup(args, dev):
    path = args.file or os.path.join(
        BACKUP_DIR, f"k530-manual-{datetime.datetime.now():%Y%m%d-%H%M%S}.json")
    write_json(path, dev.snapshot())
    print("saved", path)


def cmd_effect(args, dev):
    if args.number == 20:
        raise SystemExit("effect 20 (coastal) is not supported: the Windows tool calls an "
                         "extra routine for it that has not been analysed")
    tested = args.number in p.EFFECTS_WRITE_ONLY_0
    need_experimental(args, tested)
    prof = dev.active_profile() if args.profile is None else args.profile
    before = dev.read_config(prof)
    after = bytearray(p.with_effect(before, args.number))
    # For some effects the Windows tool also writes byte +4 as a 0/1 flag.
    extra = args.number in p.EFFECTS_WRITE_0_AND_4
    if extra:
        after[p.CFG_CUSTOM_COLOR] = 1 if before[p.CFG_CUSTOM_COLOR] else 0
    print(f"effect {effect_name(before[p.CFG_EFFECT])} -> {effect_name(args.number)}, "
          f"profile {prof} {tag(tested)}")

    def do_writes():
        dev.write_config(prof, p.CFG_EFFECT, bytes([args.number]))
        if extra:
            dev.write_config(prof, p.CFG_CUSTOM_COLOR, bytes([after[p.CFG_CUSTOM_COLOR]]))

    run_write(args, dev, "effect", do_writes,
              lambda: dev.read_config(prof) == bytes(after), "profile block")


def cmd_color(args, dev):
    need_experimental(args, False)
    prof = dev.active_profile() if args.profile is None else args.profile
    before = dev.read_config(prof)
    after = bytearray(before)
    after[p.CFG_CUSTOM_COLOR] = 0
    after[p.CFG_COLOR:p.CFG_COLOR + 3] = bytes((args.r, args.g, args.b))
    print(f"custom color -> ({args.r},{args.g},{args.b}), profile {prof} {tag(False)}")
    print("note: effect 04 (color cycle) ignores the custom color")

    def do_writes():
        dev.write_config(prof, p.CFG_CUSTOM_COLOR, bytes([0]))
        dev.write_config(prof, p.CFG_COLOR, bytes((args.r, args.g, args.b)))

    run_write(args, dev, "color", do_writes,
              lambda: dev.read_config(prof) == bytes(after), "profile block")


def level_command(args, dev, offset, stored, label):
    """Brightness / speed: one byte of the profile block. Write path tested on hardware."""
    need_experimental(args, True)
    prof = dev.active_profile() if args.profile is None else args.profile
    before = dev.read_config(prof)
    after = bytearray(before)
    after[offset] = stored
    print(f"{label} {args.level}/{LEVEL_MAX} (byte +{offset}: {before[offset]} -> {stored}), "
          f"profile {prof} {tag(True)}")
    run_write(args, dev, label, lambda: dev.write_config(prof, offset, bytes([stored])),
              lambda: dev.read_config(prof) == bytes(after), "profile block")


def cmd_brightness(args, dev):
    level_command(args, dev, p.CFG_BRIGHTNESS, args.level, "brightness")


def cmd_speed(args, dev):
    # The Windows tool stores the slider inverted: slider 4 is stored as 0.
    level_command(args, dev, p.CFG_SPEED, LEVEL_MAX - args.level, "speed")


def cmd_profile(args, dev):
    need_experimental(args, False)
    now = dev.active_profile()
    print(f"active profile {now} -> {args.number} {tag(False)}")
    run_write(args, dev, "profile", lambda: dev.set_active_profile(args.number),
              lambda: dev.active_profile() == args.number, "active profile")


def cmd_map(args, dev):
    need_experimental(args, False)
    prof = dev.active_profile() if args.profile is None else args.profile
    idx, expect_usage = parse_target(args.target)
    new_entry = parse_action(args.action)
    old = dev.read_keymap(prof)
    cur = old[idx * 3:idx * 3 + 3]
    if expect_usage is not None and cur != bytes([2, 2, expect_usage]) and not args.force:
        raise SystemExit(f"slot {idx} holds {cur.hex(' ')}, expected "
                         f"{bytes([2, 2, expect_usage]).hex(' ')}; use --force to override")
    new = bytearray(old)
    new[idx * 3:idx * 3 + 3] = new_entry
    print(f"profile {prof}, slot {idx}: {entry_text(cur)} ({cur.hex(' ')}) -> "
          f"{entry_text(new_entry)} ({new_entry.hex(' ')}) {tag(False)}")
    if args.target.lower() in FN_ALIASES:
        print("WARNING: tested on real hardware for fn-ñ (slot 37): changing the slot "
              "did NOT change what Fn+Ñ sends. Fn combinations look hard-coded in the "
              "firmware, so this mapping probably has no effect on them.")
    run_write(args, dev, "map", lambda: dev.write_keymap(prof, old, bytes(new)),
              lambda: dev.read_keymap(prof) == bytes(new), "keymap page")


def cmd_restore(args, dev):
    need_experimental(args, False)
    with open(args.file) as f:
        snap = json.load(f)
    plan = restore_plan(dev, snap)
    for kind, prof, a, _ in plan:
        where = f" profile {prof}" if prof is not None else ""
        print(f"  would restore {kind}{where}" + (f" byte +{a}" if kind == "config" else ""))
    if not plan:
        print("the keyboard already matches that backup")
        return
    run_write(args, dev, "restore", lambda: apply_plan(dev, plan),
              lambda: not restore_plan(dev, snap), "everything")


def cmd_aliases(args, dev):
    print("Fn combinations -> keymap slot. Seen with fn_probe.py, BUT changing slot 37")
    print("did not change Fn+Ñ on real hardware, so these probably do not work:")
    for name, (idx, usage) in sorted(FN_ALIASES.items(), key=lambda kv: kv[1]):
        print(f"  {name:8s} slot {idx:3d}  normally sends {HID_NAMES.get(usage, hex(usage))}")
    print("\nactions: none | key:NAME | media:NAME | mod:NAME")
    print("  media:", ", ".join(sorted(CONSUMER)))
    print("  mod:", ", ".join(sorted(v.lower() for v in p.MODIFIER_BITS.values())))


def cmd_web(args, dev):
    import k530web
    k530web.serve(args.port, args.device, not args.no_browser)


def cmd_listen(args, dev):
    from fn_probe import find_nodes, key_names
    names = key_names()
    fds = {os.open(n, os.O_RDONLY | os.O_NONBLOCK): n for n, _ in find_nodes()}
    if not fds:
        raise SystemExit("no input device found")
    import struct
    ev = struct.Struct("llHHi")
    print(f"listening {args.seconds:.0f} s (press keys, Ctrl-C to stop)...")
    end = time.monotonic() + args.seconds
    try:
        while time.monotonic() < end:
            ready, _, _ = select.select(list(fds), [], [], 0.5)
            for fd in ready:
                data = os.read(fd, ev.size * 16)
                for o in range(0, len(data) - ev.size + 1, ev.size):
                    _, _, t, code, value = ev.unpack_from(data, o)
                    if t == 1 and value == 1:
                        print("  press", names.get(code, code))
    except KeyboardInterrupt:
        print("\nstopped")


# --- main --------------------------------------------------------------------
def build_parser():
    ap = argparse.ArgumentParser(prog="k530ctl", description=__doc__.split("\n")[0])
    ap.add_argument("--device", help="hidraw node (default: auto-detect)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_, write=False, profile=True, trial=False):
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn, write=write)
        if profile:
            sp.add_argument("--profile", type=int, choices=PROFILES,
                            help="profile 0..2 (default: the active one)")
        if write:
            sp.add_argument("--apply", action="store_true", help="actually write")
            sp.add_argument("--experimental", action="store_true",
                            help="allow operations never run on real hardware")
        if trial:
            sp.add_argument("--try", dest="try_seconds", type=float, metavar="SECONDS",
                            help="apply, keep it for SECONDS, then undo it automatically")
        return sp

    add("info", cmd_info, "show the device structure and active profile", profile=False)
    add("show", cmd_show, "show the lights of the profiles (effect, brightness, speed)")
    add("effects", cmd_effects, "list the lighting effects and their numbers", profile=False)
    add("keymap", cmd_keymap, "show the keymap of a profile")
    sp = add("backup", cmd_backup, "save the whole state to a JSON file", profile=False)
    sp.add_argument("file", nargs="?")
    sp = add("effect", cmd_effect, "set the lighting effect (name or number)",
             write=True, trial=True)
    sp.add_argument("number", type=parse_effect, metavar="EFFECT",
                    help="e.g. static, breathing, 6, 0x0b (see `effects`)")
    sp = add("brightness", cmd_brightness, "set the brightness 0..4", write=True, trial=True)
    sp.add_argument("level", type=int, choices=range(LEVEL_MAX + 1), metavar="0..4")
    sp = add("speed", cmd_speed, "set the effect speed 0..4 (4 = slider maximum)",
             write=True, trial=True)
    sp.add_argument("level", type=int, choices=range(LEVEL_MAX + 1), metavar="0..4")
    sp = add("color", cmd_color, "set the custom color", write=True, trial=True)
    for c in "rgb":
        sp.add_argument(c, type=int, choices=range(256), metavar=c.upper())
    sp = add("profile", cmd_profile, "switch the active profile", write=True, profile=False)
    sp.add_argument("number", type=int, choices=PROFILES)
    sp = add("map", cmd_map, "remap a key slot or Fn combination", write=True)
    sp.add_argument("target", help="slot 0..125 or an alias such as fn-ñ")
    sp.add_argument("action", help="none | key:NAME | media:NAME | mod:NAME")
    sp.add_argument("--force", action="store_true", help="skip the expected-value check")
    sp = add("restore", cmd_restore, "restore a backup file", write=True, profile=False)
    sp.add_argument("file")
    add("aliases", cmd_aliases, "list Fn aliases and actions", profile=False)
    sp = add("web", cmd_web, "start the local web interface (graphical)", profile=False)
    sp.add_argument("--port", type=int, default=8530)
    sp.add_argument("--no-browser", action="store_true", help="do not try to open a browser")
    sp = add("listen", cmd_listen, "print key presses (to test a mapping)", profile=False)
    sp.add_argument("--seconds", type=float, default=15.0)
    return ap


def open_device(args):
    from read_config import find_config_node
    path = args.device or find_config_node()
    if not path:
        raise SystemExit("K530 config interface (0c45:5004) not found; use a data USB cable")
    try:
        return HidLink(path)
    except PermissionError:
        raise SystemExit("permission denied: run with sudo")


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.cmd in ("aliases", "listen", "effects", "web"):
        return args.fn(args, None)
    link = open_device(args)
    dev = Device(link, apply=getattr(args, "apply", False))
    args.fn(args, dev)


if __name__ == "__main__":
    main()
