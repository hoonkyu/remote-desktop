import ctypes
import fcntl
import os
import re
import signal
import struct
import sys
from pathlib import Path

UPDATE_LAYOUT = 0x40106454

def dimensions(line):
    if not re.fullmatch(rb"[1-9][0-9]{2,3}x[1-9][0-9]{2,3}\n", line):
        raise ValueError("Expected WIDTHxHEIGHT")
    width, height = map(int, line.split(b"x"))
    if not (320 <= width <= 4096 and 200 <= height <= 2160):
        raise ValueError("Size outside the protected envelope")
    return width, height

def verify():
    drm = Path("/sys/class/drm")
    if (
        os.uname().machine != "x86_64"
        or Path("/sys/class/dmi/id/product_name").read_text().strip() != "VirtualBox"
        or (drm / "card0/device/driver").resolve().name != "vmwgfx"
        or [
            p.name
            for p in drm.glob("card*-*")
            if (p / "status").is_file()
            and (p / "status").read_text().strip() == "connected"
        ]
        != ["card0-Virtual-1"]
    ):
        raise PermissionError("Requires one VirtualBox VMSVGA output")

def main():
    signal.alarm(2)
    line = sys.stdin.buffer.readline(16)
    verify()
    if not line:
        return
    width, height = dimensions(line)
    rect = (ctypes.c_uint32 * 4)(0, 0, width, height)
    fd = os.open("/dev/dri/card0", os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.ioctl(
            fd, UPDATE_LAYOUT, struct.pack("=IIQ", 1, 0, ctypes.addressof(rect))
        )
    finally:
        os.close(fd)

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
