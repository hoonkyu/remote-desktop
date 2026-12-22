import re
import subprocess
import time
from pathlib import Path

import dbus

class Modes:
    def __init__(self, bus):
        name = "org.gnome.Mutter.DisplayConfig"
        self.api = dbus.Interface(
            bus.get_object(name, "/org/gnome/Mutter/DisplayConfig"), name
        )
        self.monitor = None
        self.original = self.current = self.read()
        self.changed = False

    def read(self, *, allow_double=False):
        serial, monitors, logical, _ = self.api.GetCurrentState()
        if len(monitors) != 1 or len(logical) != 1:
            raise ValueError("single monitor required")
        spec, modes, _ = monitors[0]
        if self.monitor and spec != self.monitor:
            raise ValueError("monitor changed")
        x, y, scale, rotation, primary, devices, _ = logical[0]
        if (
            scale not in ((1, 2) if allow_double else (1,))
            or (x, y, rotation, primary) != (0, 0, 0, True)
            or list(devices) != [spec]
        ):
            raise ValueError("unsupported desktop layout")
        self.scale = int(scale)
        self.preferred = None
        self.supported = {}
        choices = {}
        self.available = set()
        current = None
        for mode, w, h, _, _, scales, props in modes:
            if 1.0 not in scales or w > 4096 or h > 2160:
                continue
            label = f"{w}x{h}"
            self.available.add(mode)
            self.supported[mode] = scales
            if props.get("is-preferred"):
                self.preferred = label
            choices.setdefault(label, mode)
            if props.get("is-current"):
                current = mode
                choices[label] = mode
        if not current:
            raise ValueError("unknown mode")
        self.monitor = spec
        self.serial = serial
        self.choices = choices
        return current

    def apply(self, mode):
        if self.read() != self.current or mode not in self.available:
            raise RuntimeError("configuration changed")
        self.set_mode(mode, 1)

    def set_mode(self, mode, scale):
        layout = [(0, 0, float(scale), 0, True, [(self.monitor[0], mode, {})])]
        for method in (0, 1):
            self.api.ApplyMonitorsConfig(self.serial, dbus.UInt32(method), layout, {})
        self.changed = True
        self.current = mode
        self.scale = scale

    def restore(self):
        if self.changed and self.current != self.original:
            self.apply(self.original)

class WebModes(Modes):

    def __init__(self, bus):
        super().__init__(bus)
        self.initial_hint = self.preferred
        self.dynamic = bool(
            self.initial_hint
            and self.monitor[0] == "Virtual-1"
            and Path("/etc/sudoers.d/rd-web-display").is_file()
        )
        self.hinted = False

    def check(self):
        scale = self.scale
        if self.read(allow_double=True) != self.current or self.scale != scale:
            raise EOFError("Local display configuration changed")

    def hint(self, label):
        if self.preferred == label:
            return
        self.check()
        subprocess.run(
            [
                "/usr/bin/sudo",
                "-n",
                "/usr/bin/python3",
                "-I",
                "/usr/lib/rd-web/display.py",
            ],
            input=(label + "\n").encode("ascii"),
            check=True,
            timeout=1.2,
        )
        self.changed = True
        self.hinted = True
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            self.current = self.read(allow_double=True)
            if self.preferred == label and label in self.choices:
                return
            time.sleep(0.025)
        raise TimeoutError("Display hint was not applied")

    def prepare_scale(self, mode, scale, progress=None, *, hotplug_changed_scale=False):
        if not self.dynamic or (self.scale == scale and not hotplug_changed_scale):
            return
        for name in ("1920x1080", "1920x1200", "1600x1200"):
            stage = self.choices.get(name)
            if stage and stage != mode and scale in self.supported[stage]:
                if scale == 2 and self.current != stage:
                    if self.scale == 1:
                        self.set_mode(stage, 1)
                    if progress:
                        progress()
                    time.sleep(0.65)
                    self.check()
                self.set_mode(stage, scale)
                if progress:
                    progress()
                time.sleep(0.85)
                self.check()
                return

    def choose(self, label, scale, *, progress=None):
        if scale == 1 and self.scale != scale:
            self.prepare_scale(self.choices.get(label), scale, progress)
            if progress:
                progress()
        before = self.scale
        if label not in self.choices:
            self.hint(label)
            if progress:
                progress()
        mode = self.choices[label]
        if scale not in self.supported[mode]:
            raise ValueError("Unsupported desktop scale")
        if self.scale != scale or before != self.scale:
            self.prepare_scale(
                mode, scale, progress, hotplug_changed_scale=before != self.scale
            )
            if progress:
                progress()
        if self.current != mode or self.scale != scale:
            self.set_mode(mode, scale)

    def exact(self, choice, *, progress=None):
        match = re.fullmatch(r"auto:([1-9][0-9]{2,3})x([1-9][0-9]{2,3})@([12])", choice)
        if not self.dynamic or not match:
            raise ValueError("Dynamic sizing unavailable")
        w, h, scale = map(int, match.groups())
        if not (320 <= w <= 4096 and 200 <= h <= 2160):
            raise ValueError("Unsupported dimensions")
        self.check()
        if scale == 2 and w * 2 <= 4096 and h * 2 <= 2160:
            try:
                self.choose(f"{w * 2}x{h * 2}", 2, progress=progress)
                return
            except (subprocess.CalledProcessError, ValueError, dbus.DBusException):
                self.check()
        self.choose(f"{w}x{h}", 1, progress=progress)

    def apply(self, mode):
        self.check()
        if mode == self.original:
            self.restore()
            return
        if mode not in self.available:
            raise ValueError("Unavailable mode")
        self.prepare_scale(mode, 1)
        self.set_mode(mode, 1)

    def restore(self):
        if not self.changed:
            return
        self.check()
        self.prepare_scale(self.original, 1)
        if self.hinted:
            self.hint(self.initial_hint)
        if self.original not in self.available:
            raise RuntimeError("Original mode unavailable")
        if self.current != self.original or self.scale != 1:
            self.set_mode(self.original, 1)
        self.hinted = self.changed = False
