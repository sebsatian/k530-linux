#!/usr/bin/env python3
"""Reversible lighting-effect test for the K530. This script WRITES to the keyboard.

It shows a few effects one after another so you can note what each looks like.
For every effect it does exactly what the Windows tool does when the effect is
picked (FUN_0041cd80): cmd 01, write 1 byte at +0 of the active profile's block,
cmd 02. Only effects for which the Windows tool writes nothing else are used.

Before it starts, the 42-byte block is saved to a backup file. At the end (also on
error or Ctrl-C) the original effect byte is written back and the whole block is
read again and compared with the backup.

Run with sudo. Use --dry-run to print the packets without opening a device.
"""
import argparse
import json
import os
import select
import sys
import time

import protocol as p
from read_config import find_config_node

ALLOWED = {p.CMD_QUERY, p.CMD_02, p.CMD_READ_44, p.CMD_READ, p.CMD_WRITE}


class Link:
    def __init__(self, path, dry_run):
        self.dry_run = dry_run
        self.fd = None if dry_run else os.open(path, os.O_RDWR)
        self.write_offset = None  # the only offset cmd 06 may touch (1 byte)

    def request(self, pkt):
        cmd = pkt[3]
        if cmd not in ALLOWED:
            raise SystemExit(f"refusing to send command {cmd:#04x}")
        if cmd == p.CMD_WRITE:
            off = pkt[5] | pkt[6] << 8
            if pkt[4] != 1 or off != self.write_offset:
                raise SystemExit(f"refusing write of {pkt[4]} byte(s) at {off}")
        if self.dry_run:
            print("  would send:", pkt[:12].hex(" "))
            return bytes(p.PACKET_LEN)
        for _ in range(3):
            os.write(self.fd, pkt)
            r, _, _ = select.select([self.fd], [], [], 1.0)
            if not r:
                continue
            reply = os.read(self.fd, 64)
            if len(reply) == p.PACKET_LEN and reply[3] == cmd \
                    and reply[7] not in (0xFF, 0xFE):
                return reply
        raise RuntimeError(f"no valid reply to command {cmd:#04x}")


def read_block(link, profile):
    link.request(p.build_packet(p.CMD_QUERY))
    r = link.request(p.build_packet(
        p.CMD_READ, length=0x38, offset=profile * p.CONFIG_LEN))
    link.request(p.build_packet(p.CMD_02))
    return r[8:8 + p.CONFIG_LEN]


def set_effect(link, base, effect):
    link.request(p.build_packet(p.CMD_QUERY))
    link.request(p.build_packet(p.CMD_WRITE, length=1, offset=base,
                                payload=bytes([effect])))
    link.request(p.build_packet(p.CMD_02))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--effects", default=",".join(
        str(e) for e in p.EFFECTS_WRITE_ONLY_0 if e != 4))
    args = ap.parse_args()
    effects = [int(x, 0) for x in args.effects.split(",")]
    bad = [e for e in effects if e not in p.EFFECTS_WRITE_ONLY_0]
    if bad:
        sys.exit(f"only effects {list(p.EFFECTS_WRITE_ONLY_0)} are allowed: {bad}")

    path = find_config_node()
    if not path and not args.dry_run:
        sys.exit("K530 config interface not found")
    link = Link(path, args.dry_run)

    struct = link.request(p.build_packet(p.CMD_READ_44, length=0x2C))
    profile = 0 if args.dry_run else struct[8 + 10]
    if profile > 2:
        sys.exit(f"unexpected active profile {profile}")
    base = profile * p.CONFIG_LEN
    link.write_offset = base

    original = read_block(link, profile)
    if not args.dry_run:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              f"backup-profile{profile}-{stamp}.json")
        with open(backup, "w") as f:
            json.dump({"profile": profile, "block": original.hex()}, f)
        print(f"active profile {profile}, backup saved to {backup}")
    print("original block:", original.hex(" "))
    print(f"original effect: {original[p.CFG_EFFECT]:#04x}")

    try:
        for e in effects:
            print(f"effect {e:#04x}: watch the keyboard for {args.seconds:.0f} s")
            set_effect(link, base, e)
            time.sleep(0 if args.dry_run else args.seconds)
    finally:
        print("restoring the original effect...")
        set_effect(link, base, original[p.CFG_EFFECT])

    after = read_block(link, profile)
    print("block after restore:", after.hex(" "))
    if args.dry_run:
        print("dry run: nothing was sent")
    elif after == original:
        print("PASS: the block matches the backup byte for byte")
    else:
        print("FAIL: block differs from backup. Restore it with the backup file.")
        sys.exit(1)


if __name__ == "__main__":
    main()
