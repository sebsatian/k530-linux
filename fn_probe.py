#!/usr/bin/env python3
"""Show which key codes the K530 sends. Read-only: it only reads input events.

Press Fn+B (or any other combination) and watch what appears. If nothing shows
up for a combination, the keyboard handles it itself and sends no key code.

It does not grab the device, so typing keeps working. Needs read access to
/dev/input/event*, so run it with sudo. Stop with Ctrl-C.
Use --list to only show the device nodes found (no root needed).
"""
import os
import re
import select
import struct
import sys
import time

VID, PID = "0c45", "5004"
EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit Linux
EV_KEY, EV_MSC = 1, 4
MSC_SCAN = 4


def find_nodes():
    nodes, block = [], []
    with open("/proc/bus/input/devices") as f:
        text = f.read()
    for block in text.strip().split("\n\n"):
        if re.search(rf"Vendor={VID} Product={PID}", block):
            name = re.search(r'Name="([^"]*)"', block)
            for m in re.finditer(r"\bevent(\d+)\b", block):
                nodes.append((f"/dev/input/event{m.group(1)}",
                              name.group(1) if name else "?"))
    return nodes


def key_names():
    names = {}
    path = "/usr/include/linux/input-event-codes.h"
    if os.path.exists(path):
        for line in open(path):
            m = re.match(r"#define\s+(KEY_\w+)\s+(0x[0-9a-fA-F]+|\d+)\b", line)
            if m:
                names.setdefault(int(m.group(2), 0), m.group(1))
    return names


def main():
    nodes = find_nodes()
    for path, name in nodes:
        print(f"found {path}  ({name})")
    if not nodes:
        sys.exit(f"no input device with {VID}:{PID}; is the keyboard plugged in?")
    if "--list" in sys.argv:
        return
    names = key_names()
    fds = {}
    for path, _ in nodes:
        try:
            fds[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = path
        except PermissionError:
            sys.exit("permission denied: run with sudo")
    print("press one combination at a time, pausing about a second between them.")
    print("each one is numbered so you can match it to your list. Ctrl-C to stop\n")
    last, count = None, 0
    try:
        while True:
            ready, _, _ = select.select(list(fds), [], [])
            for fd in ready:
                data = os.read(fd, EVENT.size * 16)
                for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
                    _, _, etype, code, value = EVENT.unpack_from(data, off)
                    node = fds[fd].rsplit("/", 1)[1]
                    if etype == EV_KEY and value in (0, 1):
                        now = time.monotonic()
                        if value == 1 and (last is None or now - last > 0.8):
                            count += 1
                            print(f"--- #{count}")
                        if value == 1:
                            last = now
                        label = names.get(code, f"code {code}")
                        print(f"{node}  {'press  ' if value else 'release'} {label} ({code})")
                    elif etype == EV_MSC and code == MSC_SCAN:
                        print(f"{node}  scancode {value:#x}")
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
