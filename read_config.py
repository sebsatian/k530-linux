#!/usr/bin/env python3
"""Read the K530 settings over its vendor HID interface (usage page 0xFF1C).

Read-only. It sends the same requests the Windows tool sends when it starts
(FUN_004238b0): cmd 03, cmd 01, cmd 05 for the three profile blocks, cmd 02.
With --keymap it also reads the three keymap pages (cmd 07). Nothing is ever
written to the keyboard: only commands in READ_ONLY can be sent.

Needs read/write access to the hidraw node, so run it with sudo or add a udev
rule. Use --dry-run to print the packets without opening any device.
"""
import argparse
import glob
import os
import select
import sys

import protocol as p

VENDOR_PAGE = 0xFF1C
READ_ONLY = {p.CMD_QUERY, p.CMD_02, p.CMD_READ_44, p.CMD_READ, p.CMD_READ_PAGE}


def find_config_node():
    for dev in sorted(glob.glob("/sys/class/hidraw/hidraw*/device")):
        try:
            with open(os.path.join(dev, "uevent")) as f:
                ids = next(l for l in f if l.startswith("HID_ID="))
            _, vid, pid = ids.strip().split("=")[1].split(":")
            if (int(vid, 16), int(pid, 16)) != (0x0C45, 0x5004):
                continue
            with open(os.path.join(dev, "report_descriptor"), "rb") as f:
                desc = f.read()
        except (OSError, StopIteration):
            continue
        if bytes([0x06, 0x1C, 0xFF]) in desc:  # Usage Page (0xFF1C)
            return "/dev/" + dev.split("/")[4]
    return None


class Link:
    def __init__(self, path, dry_run):
        self.dry_run = dry_run
        self.fd = None if dry_run else os.open(path, os.O_RDWR)

    def request(self, pkt):
        if pkt[3] not in READ_ONLY:
            raise SystemExit(f"refusing to send command {pkt[3]:#04x}")
        if self.dry_run:
            print("  would send:", pkt[:12].hex(" "), "...")
            return bytes(p.PACKET_LEN)
        for attempt in range(3):  # the Windows tool retries 3 times
            os.write(self.fd, pkt)
            r, _, _ = select.select([self.fd], [], [], 1.0)
            if not r:
                continue
            reply = os.read(self.fd, 64)
            if len(reply) == p.PACKET_LEN and reply[3] == pkt[3] \
                    and reply[7] not in (0xFF, 0xFE):
                return reply
        raise SystemExit(f"no valid reply to command {pkt[3]:#04x}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--keymap", action="store_true")
    ap.add_argument("--device")
    args = ap.parse_args()

    path = args.device or find_config_node()
    if not path and not args.dry_run:
        sys.exit("K530 config interface (0c45:5004, page 0xff1c) not found")
    print("device:", path or "(dry run)")
    link = Link(path, args.dry_run)

    r = link.request(p.build_packet(p.CMD_READ_44, length=0x2C))
    struct = r[8:8 + 0x2C]
    print("struct (44 B):", struct.hex(" "))
    print("active profile (byte 10):", struct[10])

    link.request(p.build_packet(p.CMD_QUERY))
    for profile in range(3):
        off = profile * p.CONFIG_LEN
        r = link.request(p.build_packet(p.CMD_READ, length=0x38, offset=off))
        block = r[8:8 + p.CONFIG_LEN]
        print(f"profile {profile} config:", block.hex(" "))
        print("   ", p.decode_config(block))
    link.request(p.build_packet(p.CMD_02))

    if args.keymap:
        link.request(p.build_packet(p.CMD_QUERY))
        for page in range(3):
            data = b""
            for off, n in p.chunks(p.BLOCK_LEN):
                r = link.request(p.build_packet(
                    p.CMD_READ_PAGE, length=n, offset=page * p.PAGE_STRIDE + off))
                data += r[8:8 + n]
            print(f"keymap page {page}:")
            for i in range(p.KEY_SLOTS):
                kind, val = p.decode_entry(data[i * 3:i * 3 + 3])
                if kind != "empty":
                    print(f"  {i:3d} {data[i*3:i*3+3].hex(' ')}  {kind} {val}")
        link.request(p.build_packet(p.CMD_02))


if __name__ == "__main__":
    main()
