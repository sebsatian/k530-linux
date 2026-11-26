#!/usr/bin/env python3
"""Read-only probe for the Redragon K530 (Draconic).

Lists HID devices whose VID matches the candidates found in the Windows
software, and prints their report descriptors. It reads only /sys, needs no
root and sends nothing to the keyboard.
"""
import glob
import os

# 0x0C45 is inferred from the Windows tool's device-ID struct (unconfirmed).
# 0x093A:0x2801 is what the keyboard reports over Bluetooth (observed).
CANDIDATES = {0x0C45, 0x093A}

USAGE_PAGES = {0x01: "GenericDesktop", 0x07: "Keyboard", 0x08: "LED", 0x0C: "Consumer"}


def read_ids(dev):
    # HID_ID=bus:vid:pid, each zero-padded hex
    with open(os.path.join(dev, "uevent")) as f:
        for line in f:
            if line.startswith("HID_ID="):
                bus, vid, pid = line.strip().split("=")[1].split(":")
                return int(bus, 16), int(vid, 16), int(pid, 16)
    return None


def vendor_pages(desc):
    """Return vendor-defined usage pages (0xFF00-0xFFFF) found in a descriptor."""
    pages = set()
    i = 0
    while i < len(desc):
        b = desc[i]
        size = {0: 0, 1: 1, 2: 2, 3: 4}[b & 3]
        if b & 0xFC == 0x04:  # Usage Page
            page = int.from_bytes(desc[i + 1:i + 1 + size], "little")
            if page >= 0xFF00:
                pages.add(page)
        i += 1 + size
    return pages


def main():
    found = False
    for dev in sorted(glob.glob("/sys/class/hidraw/hidraw*/device")):
        ids = read_ids(dev)
        if not ids or ids[1] not in CANDIDATES:
            continue
        found = True
        bus, vid, pid = ids
        node = dev.split("/")[4]
        with open(os.path.join(dev, "report_descriptor"), "rb") as f:
            desc = f.read()
        vp = vendor_pages(desc)
        print(f"/dev/{node}  bus={bus:#06x} {vid:04x}:{pid:04x}  descriptor={len(desc)}B")
        print("  vendor usage pages:",
              ", ".join(f"{p:#06x}" for p in sorted(vp)) if vp else "none (no config interface)")
    if not found:
        print("No candidate device found. Connect the keyboard with a data USB cable "
              "and the mode switch set to wired.")


if __name__ == "__main__":
    main()
