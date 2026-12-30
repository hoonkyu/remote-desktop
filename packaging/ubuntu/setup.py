import fcntl
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

sys.path.insert(0, str(Path(__file__).parent / "tray"))
from network import choices, arguments

CONFIG = Path("/etc/rd-web/settings.json")
MARK = Path.home() / ".config/rd-web/setup-deferred"

def show(title, text):
    dialog = Gtk.MessageDialog(
        text=title, buttons=Gtk.ButtonsType.CLOSE, message_type=Gtk.MessageType.INFO
    )
    dialog.format_secondary_text(text)
    dialog.run()
    dialog.destroy()

def local_session(uid):
    def prop(kind, subject, key):
        return subprocess.check_output(
            ["loginctl", "show-" + kind, subject, "-p", key, "--value"],
            text=True,
            timeout=3,
        ).strip()

    sid = prop("user", str(uid), "Display")
    if (
        not sid
        or prop("session", sid, "Remote") != "no"
        or prop("session", sid, "Active") != "yes"
    ):
        return None
    return prop("session", sid, "Type")

def main():
    auto = "--auto" in sys.argv
    if auto and (CONFIG.exists() or MARK.exists()):
        return
    uid = os.getuid()
    if uid == 0:
        raise PermissionError("Run setup as the desktop user")
    with (Path(os.environ["XDG_RUNTIME_DIR"]) / "rd-web-setup.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if CONFIG.exists() and not auto:
            if json.loads(CONFIG.read_text())["uid"] != uid:
                show("This PC is enrolled to another user", "Open Settings from the enrolled account.")
                return
            subprocess.run(
                [
                    "/usr/bin/python3",
                    "-IB",
                    str(Path(__file__).parent / "tray/app.py"),
                    "--settings",
                ],
                check=True,
            )
            return
        kind = local_session(uid)
        if kind not in ("x11", "wayland") or "GNOME" not in os.environ.get(
            "XDG_CURRENT_DESKTOP", ""
        ):
            if not auto:
                show(
                    "GNOME session required",
                    "Run this from an Ubuntu X11 or Wayland session.",
                )
            return
        user = pwd.getpwuid(uid).pw_name
        dialog = Gtk.Dialog(title="RD Web Setup")
        dialog.set_resizable(False)
        dialog.add_button("Later", Gtk.ResponseType.CANCEL)
        dialog.add_button("Enroll and Start at Login", Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_spacing(12)
        box.set_border_width(22)

        def label(text):
            item = Gtk.Label(label=text, xalign=0)
            item.set_line_wrap(True)
            item.set_max_width_chars(48)
            box.add(item)

        label(f"Ubuntu account  ·  {user}   /   GNOME {kind.upper()}")
        label(
            "Connections sign in with this account's password only. Starts at GNOME login, and the PC locks when a connection ends."
        )
        label(
            "Select the addresses that accept HTTPS connections. Any device that can reach them can try to sign in."
        )
        options = choices(box, ["127.0.0.1"])
        for check in options.values():
            check.connect(
                "toggled",
                lambda _: dialog.set_response_sensitive(
                    Gtk.ResponseType.OK, bool(arguments(options))
                ),
            )
        protection = Gtk.CheckButton(label="Use protected mode")
        box.add(protection)
        label(
            "Hides the on-site screen and blocks physical input. The input-only helper runs without asking for administrator authentication again. Press F12 on the on-site keyboard to release."
        )
        locked = Gtk.CheckButton(label="Allow lock screen sharing")
        box.add(locked)
        label(
            "Also applies to this user's other GNOME sharing apps. Unlocking still requires the Ubuntu password."
        )
        login = Gtk.CheckButton(label="Connect after a restart without logging in here")
        login.set_sensitive(False)
        locked.connect(
            "toggled",
            lambda check: (
                login.set_sensitive(check.get_active()),
                check.get_active() or login.set_active(False),
            ),
        )
        box.add(login)
        label(
            "Needs lock screen sharing. Ubuntu logs this account in at boot, then RD Web locks the screen. The desktop can be seen and used on site for a few seconds before it locks, and apps may ask for the keyring password."
        )
        label(
            "You may need to log in again after first enabling these. Do not control this PC from another remote session at the same time."
        )
        dialog.show_all()
        accepted = dialog.run() == Gtk.ResponseType.OK
        addresses = arguments(options)
        flags = [
            flag
            for flag, check in [
                ("--protection", protection),
                ("--allow-locked-desktop", locked),
                ("--auto-login", login),
            ]
            if check.get_active()
        ]
        dialog.destroy()
        while Gtk.events_pending():
            Gtk.main_iteration()
        if not accepted or not addresses:
            MARK.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            MARK.touch(mode=0o600)
            return
        result = subprocess.run(
            [
                "/usr/bin/pkexec",
                "/usr/sbin/rd-web",
                "enable",
                "--user",
                user,
                *addresses,
                *flags,
            ],
            check=False,
        )
        if result.returncode:
            show(
                "Could not complete enrollment",
                "Check administrator authentication, network addresses, input devices, existing GNOME extensions, and whether another user already logs in automatically, then open RD Web Setup again.",
            )
            return
        MARK.unlink(missing_ok=True)
        status()

def status():
    settings = json.loads(CONFIG.read_text())
    if settings["uid"] != os.getuid():
        show("This PC is enrolled to another user", "Open RD Web Setup from the enrolled account.")
        return
    active = (
        subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", "rd-web.service"],
            check=False,
        ).returncode
        == 0
    )
    state = "Running" if active else "Check service status"
    show(
        "RD Web · " + state,
        "\n".join(f"https://{ip}:{settings['port']}/" for ip in settings["addresses"])
        + "\nCheck the CA fingerprint in the tray Settings and add it to your Mac once.\nStarts automatically at GNOME login.\nNewly installed protection and lock screen extensions take effect after you log in again.",
    )

if __name__ == "__main__":
    GLib.set_prgname("rd-web-setup")
    Gtk.Window.set_default_icon_name("rd-web")
    main()
