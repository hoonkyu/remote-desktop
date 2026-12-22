import os
import subprocess
import sys
from pathlib import Path

from gi.repository import Gio

home = Path.home()
extensions = home / ".local/share/gnome-shell/extensions"
source = Path(__file__).parent / "extensions"
unlock = "allowlockedremotedesktop@kamens.us"
curtain = "curtain@rd.local"
units = ["rd-web.service", "rd-web-lock.service", "rd-web-tray.service"]
live = Path(os.environ["XDG_RUNTIME_DIR"], "systemd/private").exists()

def systemctl(*args):
    if live:
        subprocess.run(["systemctl", "--user", *args], check=True)

def preferences(add, locked=True):
    shell = Gio.Settings.new("org.gnome.shell")
    for key in ("enabled-extensions", "disabled-extensions"):
        managed = (unlock, curtain) if locked else (curtain,)
        names = [n for n in shell.get_strv(key) if n not in managed]
        if add and key == "disabled-extensions":
            names.append(curtain)
        if add and locked and key == "enabled-extensions":
            names.append(unlock)
        if not shell.set_strv(key, names):
            raise RuntimeError("GNOME extension settings are locked")
    Gio.Settings.sync()

def stop(names):
    root = home / ".config/systemd/user"
    if live:
        for name in names:
            if (
                subprocess.run(
                    [
                        "systemctl",
                        "--user",
                        "show",
                        "--property=LoadState",
                        "--value",
                        name,
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                == "loaded"
            ):
                systemctl("stop", name)
    for target in ("default.target", "graphical-session.target"):
        for name in names:
            link = root / (target + ".wants") / name
            if link.is_symlink():
                link.unlink()
    systemctl("daemon-reload")

def main(action):
    if os.getuid() == 0:
        raise PermissionError("Desktop user required")
    paths = [extensions / name for name in (unlock, curtain)]
    if action == "check":
        if not live:
            raise RuntimeError("Enroll from the target GNOME session")
        for path in paths:
            if path.exists() or path.is_symlink():
                raise FileExistsError(f"Existing extension: {path}")
    elif action in ("enable", "enable-unlocked"):
        if action == "enable-unlocked":
            paths = [extensions / curtain]
        extensions.mkdir(parents=True, exist_ok=True)
        for path in paths:
            path.mkdir()
            for file in (source / path.name).iterdir():
                (path / file.name).symlink_to(file)
        preferences(True, locked=action == "enable")
        systemctl("daemon-reload")
        systemctl("enable", "--now", *units)
    elif action == "disable":
        stop(units)
        owned = [
            p
            for p in paths
            if not p.is_symlink()
            and (p / "metadata.json").is_symlink()
            and (p / "metadata.json").readlink() == source / p.name / "metadata.json"
        ]
        if owned:
            preferences(False, locked=extensions / unlock in owned)
            for path in owned:
                for link in path.iterdir():
                    if (
                        link.is_symlink()
                        and link.readlink() == source / path.name / link.name
                    ):
                        link.unlink()
                if not any(path.iterdir()):
                    path.rmdir()
    elif action in ("upgrade", "package-upgrade"):
        systemctl("daemon-reload")
        systemctl("try-restart", units[0])
        if action == "package-upgrade":
            if live:
                systemctl("enable", "rd-web-tray.service")
                if (
                    subprocess.run(
                        [
                            "systemctl",
                            "--user",
                            "is-active",
                            "--quiet",
                            "graphical-session.target",
                        ],
                        check=False,
                    ).returncode
                    == 0
                ):
                    systemctl("restart", "rd-web-tray.service")
            else:
                target = home / ".config/systemd/user/graphical-session.target.wants"
                target.mkdir(parents=True, exist_ok=True)
                link = target / "rd-web-tray.service"
                if not link.is_symlink() and not link.exists():
                    link.symlink_to("/usr/lib/systemd/user/rd-web-tray.service")
    else:
        raise ValueError(action)

if __name__ == "__main__":
    main(sys.argv[1])
