import contextlib
import select
import subprocess
import sys
import threading
import time
from pathlib import Path

import dbus
import timing
from dbus.mainloop.glib import DBusGMainLoop
from portal import MissingCaptureTarget
from x_output import OutputGuard, OutputUnavailable

class Curtain:
    def __init__(self):
        DBusGMainLoop(set_as_default=True)
        bus = dbus.SessionBus()
        self.service = dbus.Interface(
            bus.get_object("org.gnome.Shell", "/org/example/RdCurtain"),
            "org.example.RdCurtain",
        )
        self.token = None
        self.gio = None

    def start(self):
        deadline = time.monotonic() + 1.5
        while True:
            try:
                self.token = self.service.Start(timeout=2)
                return
            except dbus.DBusException as error:
                if error.get_dbus_name() not in {
                    "org.freedesktop.DBus.Error.UnknownMethod",
                    "org.freedesktop.DBus.Error.UnknownObject",
                }:
                    raise
                if time.monotonic() >= deadline:
                    raise InputReleased("Curtain registration timed out") from error
                time.sleep(0.05)

    def pulse(self):
        try:
            return tuple(map(int, self.service.Pulse(self.token, timeout=1.5)))
        except dbus.DBusException as error:
            if error.get_dbus_name() in {
                "org.freedesktop.DBus.Error.UnknownMethod",
                "org.freedesktop.DBus.Error.UnknownObject",
                "org.gnome.gjs.JSError.Error",
            }:
                print("Curtain unavailable:", error.get_dbus_name(), file=sys.stderr)
                raise InputReleased("Curtain unavailable") from error
            raise

    def renew(self):
        from gi.repository import Gio, GLib

        if self.gio is None:
            self.gio = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        try:
            reply = self.gio.call_sync(
                "org.gnome.Shell", "/org/example/RdCurtain", "org.example.RdCurtain",
                "Pulse", GLib.Variant("(s)", (self.token,)), GLib.VariantType("(uu)"),
                Gio.DBusCallFlags.NONE, 1500, None,
            )
        except GLib.Error as error:
            if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.TIMED_OUT):
                raise TimeoutError("Curtain pulse timed out") from error
            name = Gio.DBusError.get_remote_error(error) or error.message
            print("Curtain unavailable:", name, file=sys.stderr)
            raise InputReleased("Curtain unavailable") from error
        return tuple(reply.unpack())

    def covers(self, size):
        try:
            return bool(
                self.service.Covers(
                    self.token, dbus.UInt32(size[0]), dbus.UInt32(size[1]), timeout=1.5
                )
            )
        except dbus.DBusException as error:
            if error.get_dbus_name() == "org.freedesktop.DBus.Error.UnknownMethod":
                return False
            raise

    def close(self):
        if self.token is not None:
            try:
                self.service.Stop(self.token, timeout=1)
            except dbus.DBusException as error:
                if error.get_dbus_name() not in {
                    "org.freedesktop.DBus.Error.UnknownMethod",
                    "org.freedesktop.DBus.Error.UnknownObject",
                    "org.freedesktop.DBus.Error.Disconnected",
                    "org.freedesktop.DBus.Error.ServiceUnknown",
                    "org.freedesktop.DBus.Error.NameHasNoOwner",
                }:
                    raise
            self.token = None

class InputReleased(RuntimeError):
    pass

class Gate:
    def __init__(self, *, enrolled=False):
        script = Path(__file__).resolve().parent / "gnome" / "console_gate.py"
        self.process = subprocess.Popen(
            [
                "sudo",
                "-n",
                "/usr/bin/python3",
                "-I",
                str(Path(__file__).resolve().with_name("gate.py")),
            ]
            if enrolled
            else ["sudo", "/usr/bin/python3", "-I", str(script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
        )
        if not self.expect(b"ready\n", 4 if enrolled else 190):
            self.close()
            raise PermissionError("Local input authorization failed")

    def expect(self, reply, timeout=1):
        out = self.process.stdout
        return (
            bool(select.select([out], [], [], timeout)[0]) and out.readline(20) == reply
        )

    def command(self, data):
        self.process.stdin.write(data)
        if not self.expect(b"held\n"):
            raise InputReleased("Local input released")

    @contextlib.contextmanager
    def changing_output(self):
        stop = threading.Event()
        failed = threading.Event()

        start = time.monotonic()
        until = start + 2.8

        def confirmed():
            nonlocal until
            if failed.is_set() or time.monotonic() >= until:
                raise InputReleased("Display change stalled")
            until = min(start + 6, time.monotonic() + 2.8)

        def renew():
            try:
                while not stop.wait(0.4):
                    if time.monotonic() >= until:
                        failed.set()
                        return
                    self.command(b"+")
            except (OSError, InputReleased):
                failed.set()

        self.command(b"+")
        worker = threading.Thread(target=renew)
        worker.start()
        try:
            yield confirmed
        finally:
            stop.set()
            worker.join()
        if failed.is_set():
            raise InputReleased("Display change interrupted")
        self.command(b"+")

    def close(self):
        self.process.stdin.close()
        self.process.wait(timeout=4)
        self.process.stdout.close()

class CurtainWatch:

    PERIOD = 0.05
    STALE = 1.0
    WAIT = 1.5
    ALIVE = 2.0

    def __init__(self, renew, *, timing=None, clock=time.monotonic):
        self.renew = renew
        self.timing = timing
        self.clock = clock
        self.changed = threading.Condition()
        self.stopped = False
        self.error = None
        self.ok = self.seen = clock()
        self.thread = threading.Thread(target=self.run, name="curtain-watch", daemon=True)
        self.thread.start()

    def run(self):
        timeouts = 0
        while True:
            with self.changed:
                while not self.stopped and self.clock() - self.seen > self.ALIVE:
                    self.changed.wait()
                if self.stopped:
                    return
            sent = self.clock()
            try:
                local, remote = self.renew()
                if not local or not remote:
                    raise RuntimeError("Curtain lost")
                timeouts = 0
            except TimeoutError as error:
                timeouts += 1
                if timeouts < 2:
                    continue
                self.fail(error)
                return
            except Exception as error:
                self.fail(error)
                return
            if self.timing is not None:
                self.timing.add("pulse", (self.clock() - sent) * 1000)
            with self.changed:
                self.ok = max(self.ok, sent)
                self.changed.notify_all()
                self.changed.wait_for(lambda: self.stopped, self.PERIOD)

    def fail(self, error):
        with self.changed:
            self.error = error
            self.changed.notify_all()

    def verify(self):
        with self.changed:
            self.seen = self.clock()
            self.changed.notify_all()
            waited = False
            deadline = self.seen + self.WAIT
            while self.error is None and self.clock() - self.ok > self.STALE:
                left = deadline - self.clock()
                if left <= 0 or self.stopped:
                    raise RuntimeError("Curtain unresponsive")
                waited = True
                self.changed.wait(left)
            if self.error is not None:
                raise RuntimeError("Curtain lost") from self.error
            return waited

    def stop(self):
        with self.changed:
            self.stopped = True
            self.changed.notify_all()
        if self.thread is not threading.current_thread():
            self.thread.join(timeout=2)

class Protected:
    modes = ()
    output = None
    watch = None
    timing = None

    def timed(self, key):
        return timing.Stopwatch(self.timing)(key) if self.timing else contextlib.nullcontext()

    def __init__(self, portal, curtain, gate, *, recover=None, background=False):
        self.portal = portal
        self.gate = gate
        self.curtain = curtain
        self.background = background
        self.confirm_curtain(recover)
        gate.command(b"start\n")

    def confirm_curtain(self, recover=None):
        curtain, portal = self.curtain, self.portal
        curtain.start()
        deadline = time.monotonic() + 3
        baseline = (0, 0)
        while time.monotonic() < deadline:
            if self.output:
                self.output.check()
                self.gate.command(b"+")
            local, remote = curtain.pulse()
            try:
                portal.frame(75)
            except MissingCaptureTarget:
                if recover is None:
                    raise
                curtain.pulse()
                recover()
                baseline = curtain.pulse()
                deadline = time.monotonic() + 1
                recover = None
                continue
            if local > baseline[0] and remote > baseline[1]:
                break
            time.sleep(0.04)
        else:
            raise RuntimeError("Output separation not verified")
        self.size = portal.size
        if self.background:
            self.stop_watch()
            self.watch = CurtainWatch(curtain.renew, timing=self.timing)

    def stop_watch(self):
        if self.watch is not None:
            self.watch.stop()
            self.watch = None

    def try_output(self, stack):
        self.check()
        if not self.curtain.covers(self.size):
            return
        try:
            guard = OutputGuard(self.size)
        except OutputUnavailable:
            self.check()
            print("X11 output unsupported, retaining GNOME curtain", file=sys.stderr)
            return
        stack.callback(guard.close)
        self.check()
        guard.check()
        self.stop_watch()
        self.curtain.close()
        self.output = guard
        self.check()
        self.portal.direct_x11 = True
        print("X11 output lease verified", file=sys.stderr)

    def use_curtain(self):
        if self.output is None:
            return
        self.portal.direct_x11 = False
        self.check()
        self.confirm_curtain()
        self.check()
        self.output.close()
        self.output = None
        self.check()
        print("GNOME curtain restored before display change", file=sys.stderr)

    def configure(self, request):
        self.use_curtain()
        if not request.get("resolution") or not self.portal.manager:
            return self.portal.configure(request, allow_resize=False)
        if not self.curtain.covers(self.portal.size):
            return self.portal.configure(request, allow_resize=False)
        with self.gate.changing_output() as confirmed:

            def progress():
                try:
                    local, remote = self.curtain.pulse()
                    if not local or not remote:
                        raise InputReleased("Curtain lost")
                    confirmed()
                except (dbus.DBusException, InputReleased) as exc:
                    raise EOFError("Display protection interrupted") from exc

            self.portal.configure(request, allow_resize=True, progress=progress)
            self.portal.frame(75)
            self.portal.check_layout()
            before = self.curtain.pulse()
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                time.sleep(0.03)
                local, remote = self.curtain.pulse()
                if (
                    local > before[0]
                    and remote > before[1]
                    and self.curtain.covers(self.portal.size)
                ):
                    self.size = self.portal.size
                    return
            raise InputReleased("New output separation not confirmed")

    def check(self):
        with self.timed("gate"):
            self.gate.command(b"+")
        if self.output is not None:
            self.output.check()
            self.gate.command(b"+")
            return
        if self.watch is not None:
            self.watch.timing = self.timing
            with self.timed("curtain"):
                waited = self.watch.verify()
            if waited:
                self.gate.command(b"+")
            return
        try:
            with self.timed("pulse"):
                local, remote = self.curtain.pulse()
        except dbus.DBusException as error:
            if error.get_dbus_name() != "org.freedesktop.DBus.Error.NoReply":
                raise
            self.gate.command(b"+")
            local, remote = self.curtain.pulse()
            print("Curtain pulse recovered after NoReply", file=sys.stderr)
        if not local or not remote:
            raise RuntimeError("Curtain lost")
        with self.timed("gate"):
            self.gate.command(b"+")

    def frame(self, quality):
        self.check()
        return self.portal.frame(quality)

    def inject(self, *args):
        self.portal.inject(*args)

    def resize(self, mode):
        raise PermissionError("Fixed geometry while protected")
