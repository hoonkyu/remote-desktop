from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field

import dbus
import dbus.service

@dataclass
class Item:
    label: str = ""
    kind: str = "normal"
    checked: bool = False
    enabled: bool = True
    action: tuple | None = None
    children: list[Item] = field(default_factory=list)

log = logging.getLogger("rdweb.sni")

SNI_IFACE = "org.kde.StatusNotifierItem"
WATCHER_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
MENU_IFACE = "com.canonical.dbusmenu"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"

def _escape(label: str) -> str:
    return label.replace("_", "__")

class DBusMenu(dbus.service.Object):
    def __init__(self, bus: dbus.Bus | None, on_click: Callable[[tuple], None]):
        super().__init__(bus, MENU_PATH if bus is not None else None)
        self._on_click = on_click
        self.revision = 0
        self._next_id = 1
        self._items: dict[int, Item] = {}
        self._children: dict[int, list[int]] = {0: []}

    def set_items(self, items: list[Item]) -> None:
        self._items = {}
        self._children = {0: []}

        def add(parent: int, its: list[Item]) -> None:
            for it in its:
                i = self._next_id
                self._next_id = self._next_id + 1 if self._next_id < 2**31 - 1 else 1
                self._items[i] = it
                self._children[parent].append(i)
                self._children[i] = []
                add(i, it.children)

        add(0, items)
        self.revision += 1
        self.LayoutUpdated(dbus.UInt32(self.revision), dbus.Int32(0))

    def _props(self, i: int, names: list[str] | None = None) -> dbus.Dictionary:
        if i == 0:
            p: dict = {"children-display": dbus.String("submenu")}
        else:
            it = self._items[i]
            sep = it.kind == "separator"
            toggle = {"check": "checkmark", "radio": "radio"}.get(it.kind, "")
            p = {
                "type": dbus.String("separator" if sep else "standard"),
                "label": dbus.String("" if sep else _escape(it.label)),
                "enabled": dbus.Boolean(bool(it.enabled) and not sep),
                "visible": dbus.Boolean(True),
                "toggle-type": dbus.String(toggle),
                "toggle-state": dbus.Int32(1 if (toggle and it.checked) else 0),
                "children-display": dbus.String(
                    "submenu" if (it.children and not sep) else ""
                ),
            }
        if names:
            p = {k: v for k, v in p.items() if k in names}
        return dbus.Dictionary(p, signature="sv")

    def _layout(self, i: int, depth: int, names: list[str]) -> dbus.Struct:
        kids = []
        if depth != 0:
            for c in self._children.get(i, []):
                kids.append(
                    dbus.Struct(
                        self._layout(c, depth - 1, names),
                        signature="ia{sv}av",
                        variant_level=1,
                    )
                )
        return dbus.Struct(
            (dbus.Int32(i), self._props(i, names), dbus.Array(kids, signature="v")),
            signature="ia{sv}av",
        )

    @dbus.service.method(
        MENU_IFACE,
        in_signature="iias",
        out_signature="u(ia{sv}av)",
        sender_keyword="sender",
    )
    def GetLayout(self, parent_id, recursion_depth, property_names, sender=None):
        parent_id = int(parent_id)
        log.debug(
            "GetLayout parent=%s depth=%s from %s", parent_id, recursion_depth, sender
        )
        if parent_id != 0 and parent_id not in self._items:
            raise dbus.exceptions.DBusException(
                "unknown id", name="com.canonical.dbusmenu.Error"
            )
        return dbus.UInt32(self.revision), self._layout(
            parent_id, int(recursion_depth), [str(n) for n in property_names]
        )

    @dbus.service.method(MENU_IFACE, in_signature="aias", out_signature="a(ia{sv})")
    def GetGroupProperties(self, ids, property_names):
        names = [str(n) for n in property_names]
        want = [int(i) for i in ids] or [0, *self._items.keys()]
        out = [
            dbus.Struct((dbus.Int32(i), self._props(i, names)), signature="ia{sv}")
            for i in want
            if i == 0 or i in self._items
        ]
        return dbus.Array(out, signature="(ia{sv})")

    @dbus.service.method(MENU_IFACE, in_signature="is", out_signature="v")
    def GetProperty(self, item_id, name):
        return self._props(int(item_id)).get(str(name), dbus.String(""))

    @dbus.service.method(MENU_IFACE, in_signature="isvu", out_signature="")
    def Event(self, item_id, event_id, data, timestamp):
        log.debug("Event %s %s", item_id, event_id)
        if str(event_id) != "clicked":
            return
        it = self._items.get(int(item_id))
        if it and it.enabled and it.action:
            self._on_click(it.action)

    @dbus.service.method(MENU_IFACE, in_signature="a(isvu)", out_signature="ai")
    def EventGroup(self, events):
        errors = []
        for item_id, event_id, data, ts in events:
            if int(item_id) not in self._items:
                errors.append(dbus.Int32(item_id))
                continue
            self.Event(item_id, event_id, data, ts)
        return dbus.Array(errors, signature="i")

    @dbus.service.method(MENU_IFACE, in_signature="i", out_signature="b")
    def AboutToShow(self, item_id):
        return False

    @dbus.service.method(MENU_IFACE, in_signature="ai", out_signature="aiai")
    def AboutToShowGroup(self, ids):
        return dbus.Array([], signature="i"), dbus.Array([], signature="i")

    @dbus.service.signal(MENU_IFACE, signature="ui")
    def LayoutUpdated(self, revision, parent):
        pass

    @dbus.service.signal(MENU_IFACE, signature="a(ia{sv})a(ias)")
    def ItemsPropertiesUpdated(self, updated, removed):
        pass

    def _all_props(self) -> dict:
        return {
            "Version": dbus.UInt32(3),
            "TextDirection": dbus.String("ltr"),
            "Status": dbus.String("normal"),
            "IconThemePath": dbus.Array([], signature="s"),
        }

    @dbus.service.method(PROPS_IFACE, in_signature="ss", out_signature="v")
    def Get(self, iface, prop):
        return self._all_props()[str(prop)]

    @dbus.service.method(PROPS_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, iface):
        return dbus.Dictionary(self._all_props(), signature="sv")

class StatusNotifierItem(dbus.service.Object):
    def __init__(
        self,
        bus: dbus.Bus,
        *,
        app_id: str,
        title: str,
        icon_theme_path: str,
        on_activate: Callable[[], None] | None = None,
    ):
        self.bus = bus
        self.bus_name_str = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._rdweb_busname = dbus.service.BusName(self.bus_name_str, bus)
        super().__init__(bus, ITEM_PATH)
        self.app_id = app_id
        self.title = title
        self.icon_theme_path = icon_theme_path
        self.icon_name = "rd-web-off"
        self.tooltip = title
        self.status = "Active"
        self._pixmaps: dict[str, list] = {}
        self._on_activate = on_activate
        bus.add_signal_receiver(
            self._on_name_owner_changed,
            "NameOwnerChanged",
            "org.freedesktop.DBus",
            arg0=WATCHER_NAME,
        )

    def register(self) -> bool:
        try:
            watcher = self.bus.get_object(WATCHER_NAME, WATCHER_PATH)
            watcher.RegisterStatusNotifierItem(
                self.bus_name_str, dbus_interface=WATCHER_NAME
            )
            return True
        except dbus.exceptions.DBusException:
            return False

    def _on_name_owner_changed(self, name, old, new):
        if new:
            self.register()

    def set_icon(self, name: str, tooltip: str, pixmap: list | None = None) -> None:
        changed_icon = name != self.icon_name
        self.icon_name = name
        if pixmap is not None:
            self._pixmaps[name] = pixmap
        if changed_icon:
            self.NewIcon()
        if tooltip != self.tooltip:
            self.tooltip = tooltip
            self.NewToolTip()
            self.NewTitle()

    def _props(self) -> dict:
        pix = dbus.Array(self._pixmaps.get(self.icon_name, []), signature="(iiay)")
        return {
            "Category": dbus.String("Communications"),
            "Id": dbus.String(self.app_id),
            "Title": dbus.String(self.tooltip),
            "Status": dbus.String(self.status),
            "WindowId": dbus.Int32(0),
            "IconThemePath": dbus.String(self.icon_theme_path),
            "IconName": dbus.String(self.icon_name),
            "IconPixmap": pix,
            "OverlayIconName": dbus.String(""),
            "AttentionIconName": dbus.String(self.icon_name),
            "AttentionMovieName": dbus.String(""),
            "ToolTip": dbus.Struct(
                (
                    dbus.String(self.icon_name),
                    dbus.Array([], signature="(iiay)"),
                    dbus.String(self.title),
                    dbus.String(self.tooltip),
                ),
                signature="sa(iiay)ss",
            ),
            "ItemIsMenu": dbus.Boolean(True),
            "Menu": dbus.ObjectPath(MENU_PATH),
        }

    @dbus.service.method(PROPS_IFACE, in_signature="ss", out_signature="v")
    def Get(self, iface, prop):
        return self._props()[str(prop)]

    @dbus.service.method(PROPS_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, iface):
        return dbus.Dictionary(self._props(), signature="sv")

    @dbus.service.method(SNI_IFACE, in_signature="ii", out_signature="")
    def ContextMenu(self, x, y):
        pass

    @dbus.service.method(SNI_IFACE, in_signature="ii", out_signature="")
    def Activate(self, x, y):
        if self._on_activate:
            self._on_activate()

    @dbus.service.method(SNI_IFACE, in_signature="ii", out_signature="")
    def SecondaryActivate(self, x, y):
        pass

    @dbus.service.method(SNI_IFACE, in_signature="is", out_signature="")
    def Scroll(self, delta, orientation):
        pass

    @dbus.service.signal(SNI_IFACE, signature="")
    def NewTitle(self):
        pass

    @dbus.service.signal(SNI_IFACE, signature="")
    def NewIcon(self):
        pass

    @dbus.service.signal(SNI_IFACE, signature="")
    def NewAttentionIcon(self):
        pass

    @dbus.service.signal(SNI_IFACE, signature="")
    def NewToolTip(self):
        pass

    @dbus.service.signal(SNI_IFACE, signature="s")
    def NewStatus(self, status):
        pass

def pixmap_from_file(path: str, sizes=(22, 32, 48)) -> list:
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    out = []
    for s in sizes:
        pb = GdkPixbuf.Pixbuf.new_from_file_at_size(path, s, s)
        if not pb.get_has_alpha():
            pb = pb.add_alpha(False, 0, 0, 0)
        w, h, stride = pb.get_width(), pb.get_height(), pb.get_rowstride()
        src = pb.get_pixels()
        buf = bytearray(w * h * 4)
        for y in range(h):
            row = y * stride
            for x in range(w):
                r, g, b, a = src[row + x * 4 : row + x * 4 + 4]
                o = (y * w + x) * 4
                buf[o : o + 4] = bytes((a, r, g, b))
        out.append(
            dbus.Struct(
                (dbus.Int32(w), dbus.Int32(h), dbus.ByteArray(bytes(buf))),
                signature="iiay",
            )
        )
    return out
