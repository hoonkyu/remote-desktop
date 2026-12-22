import ctypes as c
import os
import re
import select
import signal
import subprocess
import sys
import struct
import time
from contextlib import contextmanager
from pathlib import Path

class OutputUnavailable(Exception):
    pass

class OutputGuard:
    def __init__(self, size):
        self.process = None
        if (
            os.getuid() == 0
            or os.environ.get("XDG_SESSION_TYPE") != "x11"
            or not re.fullmatch(r":[0-9]+(?:\.0)?", os.environ.get("DISPLAY", ""))
            or len(size) != 2
            or not all(0 < n <= 32768 for n in size)
        ):
            raise OutputUnavailable("A local X11 desktop is required")
        try:
            self.process = subprocess.Popen(
                [
                    "/usr/bin/python3",
                    "-I",
                    str(Path(__file__).resolve()),
                    *map(str, size),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                bufsize=0,
            )
        except InterruptedError:
            raise
        except OSError as exc:
            raise OutputUnavailable("Unable to launch output guard") from exc
        try:
            self._confirm(b"S", 1.5)
        except InterruptedError:
            self.close()
            raise
        except EOFError as exc:
            self.close()
            raise OutputUnavailable("Cannot verify a black output") from exc

    def _confirm(self, command, timeout):
        p = self.process
        if not p:
            raise EOFError("Output guard closed")
        try:
            p.stdin.write(command)
            if (
                select.select([p.stdout], [], [], timeout)[0]
                and p.stdout.read(1) == b"+"
            ):
                return
        except InterruptedError:
            raise
        except (OSError, ValueError) as exc:
            raise EOFError("Output guard lost") from exc
        raise EOFError("Output lease not confirmed")

    def check(self):
        self._confirm(b"+", 0.65)

    def close(self):
        p, self.process = self.process, None
        if p is not None:
            p.stdin.close()
            try:
                if p.wait(timeout=3) != 0:
                    raise EOFError("Output restoration not confirmed")
            except subprocess.TimeoutExpired as exc:
                raise EOFError("Output guardian stalled") from exc
            finally:
                p.stdout.close()

U, I, L, P = c.c_uint, c.c_int, c.c_ulong, c.c_void_p

class _Resources(c.Structure):
    _fields_ = [
        ("stamp", L),
        ("config", L),
        ("ncrtc", I),
        ("crtcs", c.POINTER(L)),
        ("count", I),
        ("outputs", c.POINTER(L)),
    ]

class _Output(c.Structure):
    _fields_ = [
        ("stamp", L),
        ("crtc", L),
        ("name", c.c_char_p),
        ("length", I),
        ("mmw", L),
        ("mmh", L),
        ("connection", c.c_ushort),
    ]

class _Crtc(c.Structure):
    _fields_ = [
        ("stamp", L),
        ("x", I),
        ("y", I),
        ("width", U),
        ("height", U),
        ("mode", L),
        ("rotation", c.c_ushort),
        ("count", I),
        ("outputs", c.POINTER(L)),
    ]

class _Gamma(c.Structure):
    _fields_ = [("size", I), ("red", P), ("green", P), ("blue", P)]

def _function(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = args, result
    return fn

@contextmanager
def _owned(ptr, release):
    if not ptr:
        raise EOFError("Missing XRandR data")
    try:
        yield ptr.contents
    finally:
        release(ptr)

class _Display:
    def __init__(self, size):
        x = c.CDLL("libX11.so.6")
        rr = c.CDLL("libXrandr.so.2")
        self.size = size
        self.failed = False

        def error(display, event):
            self.failed = True
            return 0

        callback = c.CFUNCTYPE(I, P, P)
        self.handler = callback(error)
        _function(x, "XSetErrorHandler", P, callback)(self.handler)
        self.sync = _function(x, "XSync", I, P, I)
        self.grab = _function(x, "XGrabServer", I, P)
        self.ungrab = _function(x, "XUngrabServer", I, P)
        self.pending = _function(x, "XPending", I, P)
        self.close = _function(x, "XCloseDisplay", I, P)
        self.free = _function(x, "XFree", I, P)
        self.resources = _function(
            rr, "XRRGetScreenResourcesCurrent", c.POINTER(_Resources), P, L
        )
        self.release = _function(rr, "XRRFreeScreenResources", None, P)
        self.output = _function(rr, "XRRGetOutputInfo", c.POINTER(_Output), P, P, L)
        self.release_output = _function(rr, "XRRFreeOutputInfo", None, P)
        self.crtc = _function(rr, "XRRGetCrtcInfo", c.POINTER(_Crtc), P, P, L)
        self.release_crtc = _function(rr, "XRRFreeCrtcInfo", None, P)
        self.edid = _function(
            rr,
            "XRRGetOutputProperty",
            I,
            P,
            L,
            L,
            c.c_long,
            c.c_long,
            I,
            I,
            L,
            P,
            P,
            P,
            P,
            P,
        )
        self.gamma = _function(rr, "XRRGetCrtcGamma", c.POINTER(_Gamma), P, L)
        self.alloc = _function(rr, "XRRAllocGamma", c.POINTER(_Gamma), I)
        self.release_gamma = _function(rr, "XRRFreeGamma", None, P)
        self.set_gamma = _function(rr, "XRRSetCrtcGamma", None, P, L, P)
        self.display = d = _function(x, "XOpenDisplay", P, c.c_char_p)(None)
        if not d or _function(x, "XScreenCount", I, P)(d) != 1:
            raise EOFError("Single X11 screen required")
        self.root = _function(x, "XDefaultRootWindow", L, P)(d)
        intern = _function(x, "XInternAtom", L, P, c.c_char_p, I)
        self.atom = intern(d, b"EDID", 1)
        self.ctm_atom = intern(d, b"CTM", 1)
        self.change = _function(
            rr, "XRRChangeOutputProperty", None, P, L, L, L, I, I, P, I
        )
        self.next_event = _function(x, "XNextEvent", I, P, P)
        major, minor = I(), I()
        if not _function(rr, "XRRQueryVersion", I, P, P, P)(
            d, c.byref(major), c.byref(minor)
        ) or (major.value, minor.value) < (1, 3):
            raise EOFError("RandR 1.3 required")
        _function(rr, "XRRSelectInput", None, P, L, I)(d, self.root, 15)
        self.fd = _function(x, "XConnectionNumber", I, P)(d)
        try:
            fixes = c.CDLL("libXfixes.so.3")
            self.hide_cursor = _function(fixes, "XFixesHideCursor", None, P, L)
            self.show_cursor = _function(fixes, "XFixesShowCursor", None, P, L)
            base, error = I(), I()
            if not _function(fixes, "XFixesQueryExtension", I, P, P, P)(
                d, c.byref(base), c.byref(error)
            ):
                raise OSError("XFixes unavailable")
        except (OSError, AttributeError):
            self.hide_cursor = self.show_cursor = None
        self.cursor_hidden = False
        self.flush()

    def hide_pointer(self):
        if self.hide_cursor and not self.cursor_hidden:
            self.hide_cursor(self.display, self.root)
            self.flush()
            self.cursor_hidden = True

    def show_pointer(self):
        if self.cursor_hidden:
            self.cursor_hidden = False
            self.show_cursor(self.display, self.root)
            self.flush()

    def flush(self):
        self.sync(self.display, 0)
        if self.failed:
            self.failed = False
            raise EOFError("X11 request failed")

    def panel(self, output):
        if not self.atom:
            return None
        kind, fmt, count, left, data = L(), I(), L(), L(), P()
        status = self.edid(
            self.display,
            output,
            self.atom,
            0,
            1024,
            0,
            0,
            0,
            *map(c.byref, (kind, fmt, count, left, data)),
        )
        try:
            if (
                not status
                and fmt.value == 8
                and count.value >= 128
                and not left.value
                and data
            ):
                return c.string_at(data, count.value)
        finally:
            if data:
                self.free(data)
        return None

    def target(self):
        d = self.display
        found = None
        with _owned(self.resources(d, self.root), self.release) as res:
            for output in res.outputs[: res.count]:
                with _owned(
                    self.output(d, c.byref(res), output), self.release_output
                ) as info:
                    if info.connection == 1 and not info.crtc:
                        continue
                    if info.connection or not info.crtc or found is not None:
                        raise EOFError("Unexpected display connection")
                    with _owned(
                        self.crtc(d, c.byref(res), info.crtc), self.release_crtc
                    ) as cr:
                        if (
                            cr.count != 1
                            or cr.outputs[0] != output
                            or cr.rotation != 1
                            or cr.x
                            or cr.y
                            or not cr.mode
                            or (cr.width, cr.height) != self.size
                        ):
                            raise EOFError("Output configuration changed")
                        panel = self.panel(output)
                        if not panel and not info.name.startswith(b"VNC-"):
                            raise EOFError("Monitor cannot be identified")
                        found = (
                            info.crtc,
                            output,
                            info.name,
                            panel,
                            cr.mode,
                            res.config,
                            res.stamp,
                        )
        self.flush()
        if not found:
            raise EOFError("No output")
        return found

    def read(self, target):
        with _owned(self.gamma(self.display, target[0]), self.release_gamma) as ramp:
            if not 2 <= ramp.size <= 65536:
                raise EOFError("Invalid gamma length")
            return tuple(
                c.string_at(a, ramp.size * 2) for a in (ramp.red, ramp.green, ramp.blue)
            )

    def write(self, target, expected, values):
        with _owned(self.alloc(len(values[0]) // 2), self.release_gamma) as ramp:
            for dst, data in zip((ramp.red, ramp.green, ramp.blue), values):
                c.memmove(dst, data, len(data))
            self.grab(self.display)
            try:
                if self.target() != target or self.read(target) != expected:
                    raise EOFError("Output ownership changed")
                self.set_gamma(self.display, target[0], c.byref(ramp))
            finally:
                self.ungrab(self.display)
                self.flush()

    def changed(self):
        return self.failed or self.pending(self.display) != 0

    def drain(self):
        event = c.create_string_buffer(192)
        while self.pending(self.display):
            self.next_event(self.display, event)

    def ctm(self, output):
        if not self.ctm_atom:
            return None
        kind, fmt, count, left, data = L(), I(), L(), L(), P()
        status = self.edid(
            self.display, output, self.ctm_atom, 0, 64, 0, 0, 0,
            *map(c.byref, (kind, fmt, count, left, data)),
        )
        try:
            if status or not data or fmt.value != 32 or count.value != 18 or left.value:
                return None
            values = tuple(c.cast(data, c.POINTER(L))[i] & 0xFFFFFFFF for i in range(18))
        finally:
            if data:
                self.free(data)
        return kind.value, values

    def set_ctm(self, target, expected, values):
        kind, _ = expected
        data = (L * 18)(*values)
        self.grab(self.display)
        try:
            if self.target() != target or self.ctm(target[1]) != expected:
                raise EOFError("Output ownership changed")
            self.change(self.display, target[1], self.ctm_atom, kind, 32, 0,
                        c.cast(data, P), 18)
            self.sync(self.display, 0)
            self.drain()
        finally:
            self.ungrab(self.display)
            self.flush()

LOW, HIGH = 5, 65
RAMP, HOLD = 2.6, 5.0
PERIOD = 2 * (RAMP + HOLD)
STEP = 0.1

ZERO_CTM = (0,) * 18

def uniform(length, rgb):
    return tuple(struct.pack(f"={length}H", *([value] * length)) for value in rgb)

def is_uniform(ramps):
    return all(len(set(struct.iter_unpack("=H", ch))) == 1 for ch in ramps)

def effect_level(t):
    t %= PERIOD
    if t < RAMP:
        return LOW + (HIGH - LOW) * t / RAMP
    t -= RAMP
    if t < HOLD:
        return HIGH
    t -= HOLD
    if t < RAMP:
        return HIGH - (HIGH - LOW) * t / RAMP
    return LOW

def effect_color(t):
    return (round(effect_level(t) * 257),) * 3

class _Lease:
    def __init__(self, display, effect=True, clear=False):
        self.d = display
        self.clear = clear
        self.original = None
        self.ctm = None
        self.effect = effect
        self.steps = 1

    def start(self, now=0.0):
        self.target = self.d.target()
        original = self.d.read(self.target)
        length = len(original[0]) // 2
        if is_uniform(original) or self.d.changed():
            raise EOFError("Cannot own output")
        self.length = length
        self.started = now
        self.current = uniform(length, effect_color(0) if self.effect else (0, 0, 0))
        self.original = original
        ctm = self.d.ctm(self.target[1]) if self.clear else None
        if ctm is not None:
            if ctm[1] == ZERO_CTM:
                raise EOFError("Cannot own output")
            self.ctm = ctm
            self.d.set_ctm(self.target, ctm, ZERO_CTM)
        self.d.write(self.target, original, self.current)
        self.d.hide_pointer()
        self.check()

    def step(self, now):
        if not self.effect:
            return
        values = uniform(self.length, effect_color(now - self.started))
        if values != self.current:
            self.d.write(self.target, self.current, values)
            self.current = values

    def check(self):
        if (
            self.d.target() != self.target
            or self.d.read(self.target) != self.current
            or (self.ctm is not None
                and self.d.ctm(self.target[1]) != (self.ctm[0], ZERO_CTM))
            or self.d.changed()
        ):
            raise EOFError("Output no longer verified")

    def restore(self):
        if self.original is None:
            return True
        try:
            self.d.show_pointer()
        except EOFError:
            pass
        if self.d.target() != self.target:
            return False
        current = self.d.read(self.target)
        if current == self.original:
            return self.restore_ctm()
        if not is_uniform(current):
            return False
        self.d.write(self.target, current, self.original)
        return (
            self.d.target() == self.target
            and self.d.read(self.target) == self.original
            and self.restore_ctm()
        )

    def restore_ctm(self):
        if self.ctm is None:
            return True
        kind, original = self.ctm
        now = self.d.ctm(self.target[1])
        if now == self.ctm:
            return True
        if now != (kind, ZERO_CTM):
            return False
        self.d.set_ctm(self.target, now, original)
        return self.d.ctm(self.target[1]) == self.ctm

def _clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)

def _run(size):
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    lease = None
    try:
        if not select.select([0], [], [], 1)[0] or os.read(0, 1) != b"S":
            return 0
        d = _Display(size)
        deadline = _clock() + 1.8
        lease = _Lease(
            d,
            effect=os.environ.get("RD_X11_BLANK_EFFECT", "1") != "0",
            clear=os.environ.get("RD_X11_BLANK_CLEAR") == "1",
        )
        if stopping:
            raise EOFError
        lease.start(_clock())
        if stopping or _clock() >= deadline:
            raise EOFError
        os.write(1, b"+")
        while not stopping and _clock() < deadline:
            ready = select.select([0, d.fd], [], [], 0.1)[0]
            if (
                stopping
                or _clock() >= deadline
                or (0 in ready and os.read(0, 1) != b"+")
            ):
                break
            lease.check()
            if _clock() >= lease.started + STEP * lease.steps:
                lease.steps = int((_clock() - lease.started) / STEP) + 1
                lease.step(_clock())
                lease.check()
            if 0 in ready:
                if stopping or _clock() >= deadline:
                    break
                deadline = _clock() + 1.8
                os.write(1, b"+")
    except (EOFError, OSError, ValueError):
        pass
    finally:
        if lease is not None:
            try:
                restored = lease.restore()
            except (EOFError, OSError, ValueError):
                restored = False
            finally:
                lease.d.close(lease.d.display)
    return 0 if lease is None or restored else 1

if __name__ == "__main__":
    sys.exit(_run(tuple(map(int, sys.argv[1:]))))
