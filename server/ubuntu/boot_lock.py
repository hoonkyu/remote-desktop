import os
import subprocess
import time
from pathlib import Path

def run(*args):
    return subprocess.check_output(
        args, text=True, timeout=2, stderr=subprocess.DEVNULL
    ).strip()

def extension_ready():
    import dbus

    try:
        shell = dbus.SessionBus().get_object(
            "org.gnome.Shell", "/org/gnome/Shell", introspect=False
        )
        info = shell.GetExtensionInfo(
            "allowlockedremotedesktop@kamens.us",
            dbus_interface="org.gnome.Shell.Extensions",
            timeout=0.4,
        )
        return info.get("state") == 1 and info.get("enabled")
    except dbus.DBusException:
        return False

def wait_for_extension():
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        if extension_ready():
            print("Remote desktop extension active before lock", flush=True)
            return
        time.sleep(0.05)
    print("Extension unavailable, locking anyway", flush=True)

def ensure_lock():
    sid = run("loginctl", "show-user", str(os.getuid()), "-p", "Display", "--value")
    if not sid:
        return False

    def prop(key):
        return run("loginctl", "show-session", sid, "-p", key, "--value")

    if (
        prop("Type") not in ("x11", "wayland")
        or prop("Active") != "yes"
        or prop("Remote") != "no"
    ):
        return False
    if prop("Service") == "gdm-password":
        return True
    screen = (
        "gdbus",
        "call",
        "--session",
        "--dest",
        "org.gnome.ScreenSaver",
        "--object-path",
        "/org/gnome/ScreenSaver",
        "--method",
    )
    run(*screen, "org.gnome.ScreenSaver.GetActive")
    wait_for_extension()
    if (
        run(*screen, "org.gnome.ScreenSaver.GetActive") != "(true,)"
        or prop("LockedHint") != "yes"
    ):
        try:
            run(*screen, "org.gnome.ScreenSaver.Lock")
        except subprocess.TimeoutExpired:
            pass
    for _ in range(20):
        if (
            run(*screen, "org.gnome.ScreenSaver.GetActive") == "(true,)"
            and prop("LockedHint") == "yes"
        ):
            return True
        time.sleep(0.1)
    return False

def current_session():
    return run("loginctl", "show-user", str(os.getuid()), "-p", "Display", "--value")

def mark_ready(path):
    sid = current_session()
    if not sid.isalnum() or not ensure_lock() or current_session() != sid:
        return False
    tmp = path.with_suffix(".tmp")
    tmp.write_text(sid)
    tmp.replace(path)
    return True

if __name__ == "__main__":
    while True:
        try:
            if mark_ready(Path(os.environ["RUNTIME_DIRECTORY"]) / "ready"):
                print("GNOME session authenticated or lock confirmed", flush=True)
                break
        except (OSError, subprocess.SubprocessError):
            pass
        time.sleep(0.2)
