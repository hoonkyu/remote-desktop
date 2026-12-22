import contextlib
import ctypes
import fcntl
import os
import select
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

GRAB = 0x40044590
SET_MASK = 0x40104593
F12 = 88
EVENT = struct.Struct("@llHHi")
POINTERS = {"MOUSE", "TOUCHPAD", "TOUCHSCREEN", "TABLET", "POINTINGSTICK"}
SYSTEM = {"Power Button", "Sleep Button", "Video Bus", "Lid Switch"}

def classify(flags, keys, name):
    if name in SYSTEM or (
        "JOYSTICK" in flags and not flags & (POINTERS | {"KEYBOARD"})
    ):
        return None
    if "KEYBOARD" in flags or {30, 57, F12} <= keys:
        return "escape" if F12 in keys else "keyboard"
    if flags & POINTERS:
        return "pointer"
    if "KEY" in flags or keys:
        return "auxiliary"
    return None

def inventory():
    devices = {}
    for path in Path("/sys/class/input").glob("event*"):
        dev = (path / "dev").read_text().strip()
        info = Path("/run/udev/data", "c" + dev)
        if not info.exists():
            for cap in ("key", "rel", "abs"):
                if any(
                    int(word, 16)
                    for word in (path / "device/capabilities" / cap).read_text().split()
                ):
                    raise RuntimeError("Unclassified input device")
            continue
        props = dict(
            line[2:].split("=", 1)
            for line in info.read_text().splitlines()
            if line.startswith("E:") and "=" in line
        )
        if props.get("ID_SEAT", "seat0") != "seat0":
            continue
        flags = {
            k[9:] for k, v in props.items() if k.startswith("ID_INPUT_") and v == "1"
        }
        bits = (path / "device/capabilities/key").read_text().split()
        keys = {
            64 * i + j
            for i, word in enumerate(reversed(bits))
            for j in range(64)
            if int(word, 16) & (1 << j)
        }
        role = classify(flags, keys, (path / "device/name").read_text().strip())
        if role:
            devices[Path("/dev/input") / path.name] = (role, path.resolve(), dev)
    roles = {item[0] for item in devices.values()}
    if not {"escape", "pointer"} <= roles:
        raise RuntimeError("A local F12 keyboard and pointer are required")
    return devices

def active_seat():
    owner = os.environ.get("SUDO_UID")
    if not owner:
        return False
    sid = subprocess.check_output(
        ["/usr/bin/loginctl", "show-seat", "seat0", "-p", "ActiveSession", "--value"],
        text=True,
        timeout=0.5,
    ).strip()
    if not sid:
        return False
    state = subprocess.check_output(
        [
            "/usr/bin/loginctl",
            "show-session",
            sid,
            "-p",
            "User",
            "-p",
            "Type",
            "-p",
            "Remote",
            "-p",
            "Active",
        ],
        text=True,
        timeout=0.5,
    ).splitlines()
    return {"User=" + owner, "Remote=no", "Active=yes"} <= set(state) and bool(
        {"Type=x11", "Type=wayland"} & set(state)
    )

def configure(fd):
    mask = (ctypes.c_ubyte * 96)()
    mask[F12 // 8] = 1 << (F12 % 8)
    fcntl.ioctl(fd, SET_MASK, struct.pack("@IIQ", 1, len(mask), ctypes.addressof(mask)))

def run():
    if os.uname().machine != "x86_64" or os.getuid() != 0:
        raise PermissionError("Requires the enrolled x86-64 desktop")
    devices = inventory()
    print("ready", flush=True)
    signal.alarm(120)
    if (
        sys.stdin.buffer.readline(16) != b"start\n"
        or devices != inventory()
        or not active_seat()
    ):
        return
    signal.alarm(4)
    with contextlib.ExitStack() as resources:
        keyboards = []
        for path, (role, _, dev) in devices.items():
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            resources.callback(os.close, fd)
            if os.fstat(fd).st_rdev != os.makedev(*map(int, dev.split(":"))):
                raise RuntimeError("Device changed")
            if role == "escape":
                keyboards.append(fd)
                configure(fd)
            fcntl.ioctl(fd, GRAB, 1)
        print("held", flush=True)
        deadline = time.monotonic() + 2
        check_at = time.monotonic() + 0.6
        while time.monotonic() < deadline and inventory() == devices:
            if time.monotonic() >= check_at:
                if not active_seat():
                    return
                check_at = time.monotonic() + 0.6
            ready, _, _ = select.select([*keyboards, 0], [], [], 0.15)
            for keyboard in set(ready).intersection(keyboards):
                for _, _, kind, code, value in EVENT.iter_unpack(
                    os.read(keyboard, EVENT.size * 32)
                ):
                    if kind == 1 and code == F12 and value == 1:
                        return
            if 0 in ready:
                if os.read(0, 1) != b"+":
                    return
                signal.alarm(4)
                deadline = time.monotonic() + 2
                print("held", flush=True)

if __name__ == "__main__":
    run()
