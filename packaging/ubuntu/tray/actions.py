import subprocess

from gi.repository import Gtk
from model import SERVER

def confirm(title, detail, accept, parent=None):
    dialog = Gtk.MessageDialog(
        transient_for=parent,
        modal=True,
        message_type=Gtk.MessageType.WARNING,
        text=title,
    )
    dialog.format_secondary_text(detail)
    dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
    dialog.add_button(accept, Gtk.ResponseType.OK)
    dialog.set_default_response(Gtk.ResponseType.CANCEL)
    try:
        return dialog.run() == Gtk.ResponseType.OK
    finally:
        dialog.destroy()

def error(message, parent=None):
    d = Gtk.MessageDialog(
        transient_for=parent,
        modal=True,
        buttons=Gtk.ButtonsType.CLOSE,
        message_type=Gtk.MessageType.ERROR,
        text=message,
    )
    d.run()
    d.destroy()

def service(action, parent=None):
    if action == "disconnect":
        try:
            subprocess.run(
                [
                    "systemctl",
                    "--user",
                    "kill",
                    "--kill-whom=main",
                    "--signal=SIGUSR1",
                    SERVER,
                ],
                check=True,
                timeout=5,
            )
            return True
        except (OSError, subprocess.SubprocessError):
            error("Could not end the connection.", parent)
            return False
    if action not in ("start", "stop", "restart", "enable", "disable"):
        raise ValueError(action)
    if action in ("stop", "restart"):
        verb = "Stop" if action == "stop" else "Restart"
        if not confirm(
            f"{verb} the server?",
            "Any remote connection will end and this PC will be locked.",
            verb,
            parent,
        ):
            return
    try:
        subprocess.run(
            ["systemctl", "--user", "--no-block", action, SERVER], check=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        error("Could not change the RD Web service.", parent)
        return False
    return True
