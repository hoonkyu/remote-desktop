import fcntl
import os
import signal
import sys
import subprocess as sp
import time

def run(*args):
    return sp.check_output(args, text=True, timeout=3).strip()

class SessionChanged(RuntimeError):
    pass

class Console:
    def __init__(self):
        uid = os.getuid()
        if not uid:
            raise PermissionError("Use the graphical account")
        runtime = f"/run/user/{uid}"
        os.environ.update(
            XDG_RUNTIME_DIR=runtime,
            DBUS_SESSION_BUS_ADDRESS="unix:path=" + runtime + "/bus",
            LC_ALL="C.UTF-8",
        )
        self.guard = os.open(
            runtime + "/rd-session.lock",
            os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW,
            0o600,
        )
        fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.sid = run("loginctl", "show-user", str(uid), "-p", "Display", "--value")
        if not self.sid:
            raise RuntimeError("No graphical session")
        self.kind = self.prop("Type")
        if self.kind not in ("x11", "wayland") or self.prop("Remote") != "no":
            raise RuntimeError("Expected local desktop")
        self.check()
        for line in run("systemctl", "--user", "show-environment").splitlines():
            k, _, v = line.partition("=")
            if k in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP"):
                os.environ[k] = v
        if self.kind == "x11" and not os.environ.get("DISPLAY", "").startswith(":"):
            raise RuntimeError("No local display")
        self.locked()

    def prop(self, key):
        return run("loginctl", "show-session", self.sid, "-p", key, "--value")

    def check(self):
        if self.prop("User") != str(os.getuid()) or self.prop("Active") != "yes":
            raise SessionChanged("Session changed")

    def locked(self):
        state = run(
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.gnome.ScreenSaver",
            "--object-path",
            "/org/gnome/ScreenSaver",
            "--method",
            "org.gnome.ScreenSaver.GetActive",
        )
        hint = self.prop("LockedHint")
        if state == "(true,)" and hint == "yes":
            return True
        if state == "(false,)" and hint == "no":
            return False
        raise RuntimeError("Lock indicators disagree")

    def lock(self):
        self.check()
        run("loginctl", "lock-session", self.sid)
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            try:
                if self.locked():
                    print("GNOME active + LockedHint=yes", file=sys.stderr)
                    return
            except RuntimeError:
                pass
            time.sleep(0.15)
        raise RuntimeError("Lock not confirmed. Check the local console.")

class Control:
    def __init__(self, screen, enabled, *, watchdog=False):
        self.watchdog = watchdog
        self.screen = screen
        self.enabled = enabled
        self.held = set()
        self.generation = 1
        self.quality = 75

    def release(self):
        for kind, key in list(self.held):
            self.screen.inject(kind, key, 0)
            self.held.remove((kind, key))

    def apply(self, request, *, batch_wheel=False):
        if request.get("generation") != self.generation:
            return
        self.quality = max(30, min(92, int(request.get("quality", 75))))
        if not self.enabled:
            return
        events = request.get("events", [])
        if len(events) > 256:
            raise ValueError("too many events")
        w, h = self.screen.size
        for index, (kind, a, b) in enumerate(events):
            if kind == "release":
                self.release()
            elif kind == "resize":
                self.release()
                if self.watchdog:
                    signal.alarm(80)
                replacement = self.screen.resize(a)
                if replacement is not None:
                    self.screen = replacement
                if self.watchdog:
                    signal.alarm(10)
                self.generation += 1
                return
            elif (
                kind == "move"
                and type(a) == type(b) == int
                and 0 <= a < w
                and 0 <= b < h
            ):
                self.screen.inject(kind, a, b)
            elif (
                type(a) == int
                and b in (0, 1)
                and (
                    (kind == "key" and 8 <= a <= 255)
                    or (kind == "button" and 1 <= a <= 7)
                )
            ):
                if batch_wheel and kind == "button" and a >= 4 and b and (kind, a) not in self.held:
                    remaining = len(events) - index
                    if 4 <= remaining <= 12 and remaining % 2 == 0:
                        tail = events[index:]
                        steps = remaining // 2
                        if tail == [["button", a, 1], ["button", a, 0]] * steps and all(
                            type(event[1]) is int for event in tail
                        ):
                            self.screen.inject("button", a, steps)
                            return
                if b:
                    self.held.add((kind, a))
                elif (kind, a) in self.held:
                    self.held.remove((kind, a))
                else:
                    continue
                self.screen.inject(kind, a, b)
            else:
                raise ValueError("invalid input")

def interrupted(*_):
    raise InterruptedError("Connection stopped")
