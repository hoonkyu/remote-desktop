import subprocess
import sys
from pathlib import Path

import dbus
import gi
from dbus.mainloop.glib import DBusGMainLoop

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT))
from actions import service
from history import warnings
from model import STATES, menu, settings, snapshot
from sni import DBusMenu, StatusNotifierItem, pixmap_from_file

class Tray:
    def __init__(self, bus):
        self.bus = bus
        self.last = None
        self.alerts = []
        self.check_certificates()
        GLib.timeout_add_seconds(3600, self.check_certificates)
        self.menu = DBusMenu(bus, self.click)
        self.icon = StatusNotifierItem(
            bus,
            app_id="rd-web",
            title="RD Web",
            icon_theme_path=str(ROOT / "icons"),
            on_activate=self.open_settings,
        )
        self.pixmaps = {}
        self.refresh()
        self.icon.register()
        GLib.timeout_add_seconds(2, self.refresh)

    def check_certificates(self):
        self.alerts = warnings()
        return True

    def refresh(self):
        try:
            config = settings()
            state, enabled, data = snapshot(self.bus)
        except (OSError, ValueError, KeyError, dbus.DBusException):
            config, state, enabled, data = {}, "warning", False, {}
        items = menu(config, state, enabled, data | {"alerts": self.alerts})
        if items != self.last:
            self.menu.set_items(items)
            self.last = items
            name = "rd-web-" + (
                state
                if state in ("normal", "protected", "ready", "off", "warning")
                else "warning"
            )
            if name not in self.pixmaps:
                self.pixmaps[name] = pixmap_from_file(
                    str(ROOT / "icons" / (name + ".svg"))
                )
            self.icon.set_icon(name, "RD Web · " + STATES[state], self.pixmaps[name])
        return True

    def open_settings(self):
        subprocess.Popen(["/usr/bin/python3", "-IB", str(ROOT.parent / "setup.py")])

    def click(self, action):
        if action[0] == "copy":
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            clipboard.set_text(action[1], -1)
            clipboard.store()
        elif action[0] == "settings":
            self.open_settings()
        else:
            GLib.idle_add(self.change, action[0])

    def change(self, action):
        service(action)
        self.refresh()
        return False

if __name__ == "__main__":
    GLib.set_prgname("rd-web-setup")
    Gtk.Window.set_default_icon_name("rd-web")
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    if "--settings" in sys.argv:
        from preferences import Preferences

        Preferences(bus).run()
    else:
        settings()
        if (
            bus.request_name("org.rdweb.Tray", dbus.bus.NAME_FLAG_DO_NOT_QUEUE)
            == dbus.bus.REQUEST_NAME_REPLY_PRIMARY_OWNER
        ):
            tray = Tray(bus)
            Gtk.main()
