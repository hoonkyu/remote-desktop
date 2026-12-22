import json
import os
import time
from pathlib import Path

import dbus
from sni import Item

CONFIG = Path("/etc/rd-web/settings.json")
SERVER = "rd-web.service"
STATES = {
    "lock-warning": "Check that the last session locked the screen",
    "offline": "Waiting for enrolled address",
    "ready": "Waiting for connection",
    "normal": "Connected in normal mode",
    "protected": "Connected in protected mode",
    "connecting": "Preparing connection",
    "starting": "Server starting",
    "stopping": "Server stopping",
    "off": "Server stopped",
    "warning": "Server needs attention",
}
SHARED = {"normal", "protected", "connecting"}

def settings():
    config = json.loads(CONFIG.read_text())
    if config["uid"] != os.getuid():
        raise PermissionError("Enrolled to another user.")
    return config

def state_for(active, pid, status):
    if active == "inactive":
        return "off"
    if active == "deactivating":
        return "stopping"
    if active not in ("active", "activating"):
        return "warning"
    if not pid or status.get("pid") != pid:
        return "starting"
    return (
        status.get("state")
        if status.get("state") in SHARED | {"ready", "offline", "lock-warning"}
        else "warning"
    )

def snapshot(bus):
    manager = dbus.Interface(
        bus.get_object(
            "org.freedesktop.systemd1", "/org/freedesktop/systemd1", introspect=False
        ),
        "org.freedesktop.systemd1.Manager",
    )
    unit = dbus.Interface(
        bus.get_object(
            "org.freedesktop.systemd1", manager.LoadUnit(SERVER), introspect=False
        ),
        dbus.PROPERTIES_IFACE,
    )
    active = str(unit.Get("org.freedesktop.systemd1.Unit", "ActiveState"))
    pid = int(unit.Get("org.freedesktop.systemd1.Service", "MainPID"))
    enabled = manager.GetUnitFileState(SERVER) == "enabled"
    try:
        data = json.loads(
            (Path(os.environ["XDG_RUNTIME_DIR"]) / "rd-web/status.json").read_text()
        )
    except (OSError, ValueError):
        data = {}
    state = state_for(active, pid, data)
    try:
        limited = (Path(os.environ["XDG_RUNTIME_DIR"]) / "rd-web/login-limited").stat()
        data["limited"] = time.time() - limited.st_mtime < 300
    except OSError:
        pass
    return (
        state,
        enabled,
        data if state in SHARED | {"ready", "offline", "lock-warning"} else {},
    )

def menu(config, state, enabled, data):
    items = [Item("RD Web  ·  " + STATES[state], enabled=False)]
    for alert in data.get("alerts", []):
        items.append(Item(alert, enabled=False))
    if data.get("limited"):
        items.append(Item("Sign-in attempts recently limited · check connection history", enabled=False))
    if data.get("version"):
        items.append(Item("Server version  " + data["version"], enabled=False))
    if data.get("peer"):
        items.append(Item("Connected device  " + data["peer"], enabled=False))
    if data.get("started"):
        items.append(
            Item(
                "Connected since  "
                + time.strftime("%H:%M:%S", time.localtime(data["started"])),
                enabled=False,
            )
        )
    if state == "protected":
        items.append(
            Item("On-site screen hidden · input blocked · F12 emergency release", enabled=False)
        )
    if data.get("lastLock"):
        lock = {
            "confirmed": "Lock confirmed",
            "recovered": "Lock recovered",
            "unconfirmed": "Lock not confirmed",
        }
        end = {
            "local-end": "Ended on-site",
            "client-end": "Ended by user",
            "time-limit": "Time limit reached",
            "timeout": "Timed out",
        }
        items.append(
            Item(
                "Last connection  "
                + end.get(data.get("lastEnd"), "Disconnected")
                + " · "
                + lock.get(data["lastLock"], "Needs checking"),
                enabled=False,
            )
        )
    for address in data.get("addresses", []):
        url = f"https://{address}:{config['port']}/"
        items.append(Item(f"Copy address  {url}", action=("copy", url)))
    if state in SHARED:
        items.append(Item("End current connection now", action=("disconnect",)))
    running = state not in ("off", "warning")
    items.extend(
        [
            Item(kind="separator"),
            Item(
                "Stop server" if running else "Start server",
                enabled=state != "stopping",
                action=("stop" if running else "start",),
            ),
            Item(
                "Restart server",
                enabled=running and state != "stopping",
                action=("restart",),
            ),
            Item(
                "Start server at login",
                kind="check",
                checked=enabled,
                action=("disable" if enabled else "enable",),
            ),
            Item(kind="separator"),
            Item("RD Web Settings…", action=("settings",)),
        ]
    )
    return items
