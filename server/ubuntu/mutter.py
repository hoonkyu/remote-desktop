import subprocess
import sys
import os
import time
from x_cursor import XCursor
from x_input import XTestInput

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from portal import GLib, Gst, Portal

RD = "org.gnome.Mutter.RemoteDesktop"
SC = "org.gnome.Mutter.ScreenCast"

class Desktop(Portal):
    def __init__(self, connector="", *, embedded=True):
        DBusGMainLoop(set_as_default=True)
        self.bus = dbus.SessionBus()
        self.closed = False
        self.clipboard = None
        self.pipe = self.size = self.last = None
        rd = self.interface(RD)
        session = rd.CreateSession()
        self.input = self.interface(RD, session, ".Session")
        self.input.connect_to_signal("Closed", self.on_closed)
        try:
            sid = self.property(RD, session, ".Session", "SessionId")
            cast = self.interface(SC).CreateSession({"remote-desktop-session-id": sid})
            self.stream = self.interface(SC, cast, ".Session").RecordMonitor(
                connector, {"cursor-mode": dbus.UInt32(1 if embedded else 0)}
            )
            self.logical = self.property(SC, self.stream, ".Stream", "Parameters")[
                "size"
            ]
            loop = GLib.MainLoop()
            nodes = []

            def ready(node):
                nodes.append(int(node))
                loop.quit()

            self.interface(SC, self.stream, ".Stream").connect_to_signal(
                "PipeWireStreamAdded", ready
            )
            self.input.Start()
            timer = GLib.timeout_add_seconds(4, lambda: (loop.quit(), True)[1])
            try:
                if not nodes:
                    loop.run()
            finally:
                GLib.source_remove(timer)
            if not nodes:
                raise RuntimeError("Missing monitor stream")
            Gst.init(None)
            raw_queue = (
                "" if os.environ.get("XDG_SESSION_TYPE") == "x11"
                else "queue leaky=downstream max-size-buffers=1 ! "
            )
            self.pipe = Gst.parse_launch(
                f"pipewiresrc path={nodes[0]} do-timestamp=true ! "
                f"tee name=split ! {raw_queue}"
                "appsink name=raw max-buffers=1 drop=true sync=false async=false "
                "split. ! valve name=jpeg_gate ! "
                "queue leaky=downstream max-size-buffers=1 ! "
                "videoconvert ! jpegenc name=jpg ! "
                "appsink name=frames max-buffers=1 drop=true sync=false enable-last-sample=false"
            )
            self.pipe.set_state(Gst.State.PLAYING)
        except BaseException:
            self.close()
            raise

    def interface(self, name, path=None, suffix=""):
        return dbus.Interface(
            self.bus.get_object(name, path or "/" + name.replace(".", "/")),
            name + suffix,
        )

    def property(self, name, path, suffix, key):
        return dbus.Interface(
            self.bus.get_object(name, path), dbus.PROPERTIES_IFACE
        ).Get(name + suffix, key)

    def inject(self, kind, a, b):
        if kind == "move":
            self.input.NotifyPointerMotionAbsolute(
                str(self.stream),
                a * self.logical[0] / self.size[0],
                b * self.logical[1] / self.size[1],
            )
        elif kind == "key":
            self.input.NotifyKeyboardKeycode(a - 8, bool(b))
        elif a <= 3:
            self.input.NotifyPointerButton([0, 272, 274, 273][a], bool(b))
        elif b:
            self.input.NotifyPointerAxisDiscrete(int(a >= 6), -int(b) if a in (4, 6) else int(b))

    def resize(self, mode):
        raise PermissionError("Fixed geometry")

    def close(self):
        if getattr(self, "clipboard", None):
            self.clipboard.close()
            self.clipboard = None
        if self.pipe:
            self.pipe.set_state(Gst.State.NULL)
        if not self.closed:
            self.closed = True
            try:
                self.input.Stop(timeout=1)
            except dbus.DBusException as exc:
                if exc.get_dbus_name() not in {
                    "org.freedesktop.DBus.Error.UnknownMethod",
                    "org.freedesktop.DBus.Error.UnknownObject",
                    "org.freedesktop.DBus.Error.Disconnected",
                    "org.freedesktop.DBus.Error.ServiceUnknown",
                    "org.freedesktop.DBus.Error.NameHasNoOwner",
                }:
                    raise

class NoOutputs(EOFError):
    pass

class Screens:

    cursor = None
    xtest = None

    def __init__(self):
        from modes import WebModes

        DBusGMainLoop(set_as_default=True)
        bus = dbus.SessionBus()
        name = "org.gnome.Mutter.DisplayConfig"
        self.api = dbus.Interface(
            bus.get_object(name, "/org/gnome/Mutter/DisplayConfig"), name
        )
        deadline = time.monotonic() + 2.5
        self.layout = self.read_layout()
        while not self.layout:
            if time.monotonic() >= deadline:
                raise NoOutputs("No active monitor")
            time.sleep(0.08)
            self.layout = self.read_layout()
        self.initial_outputs = self.outputs
        self.primary = next(k for k, v in self.layout.items() if v[2])
        self.selected = self.primary
        self.streams = {}
        self.size = None
        self.tiles = []
        self.manager = None
        self.warning = ""
        try:
            self.manager = WebModes(bus)
        except (ValueError, dbus.DBusException):
            pass
        if os.environ.get("XDG_SESSION_TYPE") == "x11":
            self.cursor = XCursor()
            if os.environ.get("RD_XTEST", "1") != "0":
                try:
                    self.xtest = XTestInput()
                    print("X11 input enabled (XTest)", file=sys.stderr)
                except OSError as error:
                    print("XTest unavailable, using Mutter input:", error, file=sys.stderr)
        try:
            self.open_streams()
        except BaseException:
            if self.cursor:
                self.cursor.close()
            if self.xtest:
                self.xtest.close()
            raise

    def cursor_metadata(self):
        return self.cursor.read(self) if self.cursor else {}

    def read_layout(self):
        self.serial, monitors, logical, _ = self.api.GetCurrentState()
        self.outputs = {
            tuple(spec): (int(w), int(h))
            for spec, modes, _ in monitors
            for _, w, h, _, _, _, props in modes
            if props.get("is-current")
        }
        return {
            str(devices[0][0]): (
                int(x),
                int(y),
                bool(main),
                float(scale),
                int(rotation),
            )
            for x, y, scale, rotation, main, devices, _ in logical
        }

    def wait_original_layout(self):
        deadline = time.monotonic() + 2.5
        stable = None
        while time.monotonic() < deadline:
            layout = self.read_layout()
            if layout != self.layout or self.outputs != self.initial_outputs:
                stable = None
            elif stable is None or self.serial != stable[0]:
                stable = (self.serial, time.monotonic())
            elif time.monotonic() - stable[1] >= 0.3:
                return
            time.sleep(0.08)
        raise EOFError("Original monitor did not stabilize")

    def check_layout(self):
        layout = self.read_layout()
        if not layout:
            raise NoOutputs("Monitor temporarily unavailable")
        if layout != self.layout:
            raise EOFError("Display layout changed")

    def open_streams(self):
        wanted = list(self.layout) if self.selected == "all" else [self.selected]
        try:
            for name in wanted:
                if name not in self.streams:
                    self.streams[name] = Desktop(name, embedded=self.cursor is None)
            for name in list(self.streams):
                if name not in wanted:
                    self.streams.pop(name).close()
        except BaseException:
            self.close_streams()
            raise
        self.device = self.streams[wanted[0]]
        self.in_bounds = False

    def close_streams(self):
        from contextlib import ExitStack

        with ExitStack() as stack:
            for screen in self.streams.values():
                stack.callback(screen.close)
            self.streams.clear()

    def restore_protected(self):
        if self.manager and self.manager.changed:
            self.close_streams()
            self.manager.restore()

    def close(self):
        if self.cursor:
            self.cursor.close()
        if self.xtest:
            self.xtest.close()
            self.xtest = None
        try:
            self.close_streams()
        finally:
            if self.manager:
                self.manager.restore()

    def configure(self, request, *, allow_resize, progress=None):
        selection = request.get("display", self.selected)
        if not isinstance(selection, str) or (
            selection != "all" and selection not in self.layout
        ):
            raise ValueError("Unknown display")
        if selection != self.selected:
            self.selected = selection
            self.open_streams()
        choice = request.get("resolution")
        if choice:
            if not isinstance(choice, str):
                raise ValueError("Invalid resolution")
            if not allow_resize or not self.manager:
                self.warning = "resize-unavailable"
                return
            m = self.manager
            mode = m.original if choice == "original" else m.choices.get(choice)
            exact = choice.startswith("auto:")
            if not mode and not exact:
                self.warning = "resize-unsupported"
                return
            if (
                exact
                or mode != m.current
                or m.scale != 1
                or (choice == "original" and m.changed)
            ):
                self.close_streams()
                try:
                    if exact:
                        m.exact(choice, progress=progress)
                    else:
                        m.apply(mode)
                except (
                    RuntimeError,
                    dbus.DBusException,
                    ValueError,
                    subprocess.CalledProcessError,
                ):
                    self.warning = "resize-refused"
                if len(self.layout) == 1:
                    x, y, primary, _, rotation = self.layout[self.primary]
                    self.layout[self.primary] = (x, y, primary, m.scale, rotation)
                self.check_layout()
                if progress:
                    progress()
                self.open_streams()

    def frame(self, quality):
        parts = []
        self.tiles = []
        left = min(self.layout[k][0] for k in self.streams)
        top = min(self.layout[k][1] for k in self.streams)
        for name, screen in self.streams.items():
            data = screen.frame(quality)
            x, y = self.layout[name][:2]
            w, h = screen.logical if len(self.streams) > 1 else screen.size
            self.tiles.append([name, x - left, y - top, int(w), int(h), len(data)])
            parts.append(data)
        self.size = (
            max(t[1] + t[3] for t in self.tiles),
            max(t[2] + t[4] for t in self.tiles),
        )
        if max(self.size) > 16384 or self.size[0] * self.size[1] > 32000000:
            raise ValueError("Desktop exceeds viewer canvas limits")
        return b"".join(parts)

    def metadata(self, allow_resize):
        warning, self.warning = self.warning, ""
        return {
            **self.cursor_metadata(),
            "tiles": self.tiles,
            "selected": self.selected,
            "displays": list(self.layout),
            "primary": self.primary,
            "warning": warning,
            "dynamic": bool(self.manager and self.manager.dynamic and allow_resize),
            "density": self.manager.scale if self.manager else 1,
            "modes": list(self.manager.choices)
            if self.manager and allow_resize
            else [],
        }

    def inject(self, kind, a, b):
        if kind == "move":
            self.in_bounds = False
            for name, x, y, w, h, _ in self.tiles:
                if x <= a < x + w and y <= b < y + h:
                    self.in_bounds = True
                    pointer = self.streams[name]
                    if self.xtest:
                        lw, lh = tuple(pointer.logical or pointer.size)
                        ox, oy = self.layout[name][:2]
                        self.xtest.move(ox + (a - x) * lw / w, oy + (b - y) * lh / h)
                        return
                    sw, sh = pointer.size
                    pointer.inject(kind, (a - x) * sw / w, (b - y) * sh / h)
                    return
        elif kind != "button" or not b or self.in_bounds:
            if self.xtest:
                self.inject_xtest(kind, a, b)
            else:
                self.device.inject(kind, a, b)

    def inject_xtest(self, kind, a, b):
        if kind == "key":
            self.xtest.key(a, b)
        elif a <= 3 or b <= 1:
            self.xtest.button(a, b)
        else:
            self.xtest.wheel(a, b)
