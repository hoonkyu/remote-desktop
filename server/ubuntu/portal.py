import os
import secrets
import time

import dbus
import gi
from dbus.mainloop.glib import DBusGMainLoop
from modes import Modes

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst

BASE = "org.freedesktop.portal."
RD = BASE + "RemoteDesktop"
SC = BASE + "ScreenCast"
SERVICE = BASE + "Desktop"

class MissingCaptureTarget(RuntimeError):
    pass

def capture_error(msg):
    error, debug = msg.parse_error()
    if (
        isinstance(msg.src, Gst.Element)
        and msg.src.get_factory()
        and msg.src.get_factory().get_name() == "pipewiresrc"
        and error.message == "stream error: target not found"
    ):
        raise MissingCaptureTarget(error.message)
    raise RuntimeError((error, debug))

class Portal:
    modes = ()
    manager = None

    def __init__(self, control):
        DBusGMainLoop(set_as_default=True)
        self.bus = dbus.SessionBus()
        self.obj = self.bus.get_object(SERVICE, "/org/freedesktop/portal/desktop")
        self.kind = RD if control else SC
        self.closed = False
        self.pipe = None
        self.fd = None
        self.session = dbus.ObjectPath(
            self.request(
                self.kind,
                "CreateSession",
                session_handle_token="s" + secrets.token_hex(8),
            )["session_handle"]
        )
        self.proxy = self.bus.get_object(SERVICE, self.session)
        self.proxy.connect_to_signal(
            "Closed", self.on_closed, dbus_interface=BASE + "Session"
        )
        try:
            if control:
                self.request(RD, "SelectDevices", self.session, types=dbus.UInt32(3))
            self.request(
                SC,
                "SelectSources",
                self.session,
                types=dbus.UInt32(1),
                multiple=False,
                cursor_mode=dbus.UInt32(2),
            )
            grant = self.request(self.kind, "Start", self.session, "")
            if control and int(grant.get("devices", 0)) & 3 != 3:
                raise PermissionError("keyboard and pointer required")
            [(node, props)] = grant["streams"]
            self.node = dbus.UInt32(node)
            self.logical = props.get("size")
            if control and not self.logical:
                raise RuntimeError("missing logical size")
            self.fd = (
                dbus.Interface(self.obj, SC).OpenPipeWireRemote(self.session, {}).take()
            )
            Gst.init(None)
            self.pipe = Gst.parse_launch(
                f"pipewiresrc fd={self.fd} path={int(node)} do-timestamp=true ! "
                "queue leaky=downstream max-size-buffers=1 ! videoconvert ! jpegenc name=jpg ! "
                "appsink name=frames max-buffers=1 drop=true sync=false"
            )
            self.pipe.set_state(Gst.State.PLAYING)
            self.last = None
            self.size = None
            self.input = dbus.Interface(self.obj, RD)
            if control:
                try:
                    self.manager = Modes(self.bus)
                    self.modes = list(self.manager.choices)
                except (ValueError, dbus.DBusException):
                    self.manager = None
        except BaseException:
            self.close()
            raise

    def on_closed(self, *_):
        self.closed = True

    def request(self, interface, method, *args, **opts):
        token = "r" + secrets.token_hex(8)
        path = (
            "/org/freedesktop/portal/desktop/request/"
            + self.bus.get_unique_name()[1:].replace(".", "_")
            + "/"
            + token
        )
        loop = GLib.MainLoop()
        reply = []

        def done(code, results):
            reply.extend([code, results])
            loop.quit()

        match = self.bus.add_signal_receiver(
            done, "Response", BASE + "Request", bus_name=SERVICE, path=path
        )
        timeout = GLib.timeout_add_seconds(60, lambda: (loop.quit(), True)[1])
        try:
            opts["handle_token"] = token
            handle = getattr(dbus.Interface(self.obj, interface), method)(
                *args, dbus.Dictionary(opts, signature="sv")
            )
            if handle != path:
                raise RuntimeError("unexpected portal request")
            if not reply:
                loop.run()
            if not reply or reply[0]:
                raise PermissionError("portal refused or timed out")
            return reply[1]
        finally:
            GLib.source_remove(timeout)
            match.remove()

    def frame(self, quality):
        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)
        if self.closed:
            raise EOFError
        self.pipe.get_by_name("jpg").set_property("quality", quality)
        sample = self.pipe.get_by_name("frames").emit(
            "try-pull-sample", 5000000000 if not self.last else 35000000
        )
        if not sample:
            msg = self.pipe.get_bus().pop_filtered(
                Gst.MessageType.ERROR | Gst.MessageType.EOS
            )
            if msg and msg.type == Gst.MessageType.ERROR:
                capture_error(msg)
            if msg or not self.last:
                raise EOFError
            return self.last
        fmt = sample.get_caps().get_structure(0)
        size = tuple(fmt.get_value(k) for k in ("width", "height"))
        if self.size and self.size != size:
            raise EOFError("output changed")
        if (
            self.manager
            and not self.manager.changed
            and not self.size
            and size != tuple(self.logical)
        ):
            self.manager = None
            self.modes = ()
        self.size = size
        buf = sample.get_buffer()
        self.last = buf.extract_dup(0, buf.get_size())
        return self.last

    def inject(self, kind, a, b):
        args = self.session, {}
        if kind == "move":
            w, h = self.size
            self.input.NotifyPointerMotionAbsolute(
                *args, self.node, a * self.logical[0] / w, b * self.logical[1] / h
            )
        elif kind == "key":
            self.input.NotifyKeyboardKeycode(*args, dbus.Int32(a - 8), dbus.UInt32(b))
        elif a <= 3:
            self.input.NotifyPointerButton(
                *args, dbus.Int32([0, 272, 274, 273][a]), dbus.UInt32(b)
            )
        elif b:
            self.input.NotifyPointerAxisDiscrete(
                *args, dbus.UInt32(a >= 6), dbus.Int32(-1 if a in (4, 6) else 1)
            )

    def resize(self, mode):
        if not self.manager or mode not in self.modes:
            raise ValueError("unsupported mode")
        self.manager.apply(self.manager.choices[mode])
        target = tuple(map(int, mode.split("x")))
        manager = self.manager
        self.dispose()
        deadline = time.monotonic() + 3
        while manager.read() != manager.current:
            if time.monotonic() >= deadline:
                raise RuntimeError("monitor change timed out")
            time.sleep(0.1)
        new = Portal(True)
        try:
            new.frame(75)
            if (
                new.size != target
                or not new.manager
                or new.manager.monitor != manager.monitor
            ):
                raise RuntimeError("new monitor did not match the request")
            new.manager = manager
            self.manager = None
            self.size = new.size
            self.modes = new.modes
            return new
        except BaseException:
            new.dispose()
            raise

    def close(self):
        try:
            if self.manager:
                self.manager.restore()
        finally:
            self.dispose()

    def dispose(self):
        if self.pipe:
            self.pipe.set_state(Gst.State.NULL)
            self.pipe = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if not self.closed:
            self.closed = True
            try:
                dbus.Interface(self.proxy, BASE + "Session").Close()
            except dbus.DBusException:
                pass
