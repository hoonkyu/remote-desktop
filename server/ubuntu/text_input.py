import contextlib
import os
import select
import time

import dbus
import transfers as tx
from gi.repository import GLib

LIMIT = 8192
FORMATS = ("text/plain;charset=utf-8", "text/plain", "UTF8_STRING")
HEX = dict(
    zip(
        "0123456789abcdef",
        (19, 10, 11, 12, 13, 14, 15, 16, 17, 18, 38, 56, 54, 40, 26, 41),
        strict=True,
    )
)

def chord(screen, *keys):
    pressed = []
    try:
        for key in keys:
            screen.inject("key", key, 1)
            pressed.append(key)
    finally:
        for key in reversed(pressed):
            screen.inject("key", key, 0)

def commit(screen, text):
    if not text or len(text) > 32 or not text.isprintable():
        raise ValueError
    for char in text:
        chord(screen, 37, 50, 30)
        for digit in format(ord(char), "x"):
            chord(screen, HEX[digit])
        chord(screen, 65)
        time.sleep(0.035)

def pump():
    ctx = GLib.MainContext.default()
    while ctx.pending():
        ctx.iteration(False)

class Clipboard:
    def __init__(self, api):
        self.api = api
        self.data = None
        self.formats = ()
        self.revision = 0
        self.session_owner = False
        self.signals = []
        try:
            self.signals.append(
                api.connect_to_signal("SelectionOwnerChanged", self.owner)
            )
            self.signals.append(
                api.connect_to_signal("SelectionTransfer", self.transfer)
            )
            api.EnableClipboard({}, timeout=0.5)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.data = None
        for signal in self.signals:
            signal.remove()
        self.signals.clear()

    def owner(self, options):
        self.revision += 1
        formats = options.get("mime-types", ())
        if len(formats) == 1 and isinstance(formats[0], (list, tuple)):
            formats = formats[0]
        self.formats = formats
        self.session_owner = bool(options.get("session-is-owner"))
        if not self.session_owner:
            self.data = None

    def transfer(self, mime, serial):
        ok = False
        try:
            if self.data and mime in self.data:
                fd = self.api.SelectionWrite(serial, timeout=0.4).take()
                with os.fdopen(fd, "wb", buffering=0):
                    os.set_blocking(fd, False)
                    data = memoryview(self.data[mime])
                    deadline = time.monotonic() + 3
                    while data:
                        wait = deadline - time.monotonic()
                        if wait <= 0 or not select.select([], [fd], [], wait)[1]:
                            raise TimeoutError
                        data = data[os.write(fd, data) :]
                    ok = True
        except (dbus.DBusException, OSError):
            pass
        finally:
            with contextlib.suppress(dbus.DBusException):
                self.api.SelectionWriteDone(serial, ok, timeout=0.4)

    def paste(self, screen, text):
        self.put(screen, dict.fromkeys(FORMATS, text.encode()))

    def put(self, screen, data):
        pump()
        self.data = data
        self.api.SetSelection(
            {"mime-types": dbus.Array(list(data), signature="s")}, timeout=0.4
        )
        if tx.GNOME in data or tx.PNG in data:
            for _ in range(15):
                pump()
                time.sleep(0.01)
        chord(screen, 37, 55)

    def read(self, screen, copy):
        return self.fetch(screen, copy, FORMATS, LIMIT)[1].decode()

    def fetch(self, screen, copy, formats, limit, kinds=None):
        pump()
        if copy:
            previous = self.revision
            chord(screen, 37, 54)
            deadline = time.monotonic() + 0.65
            while self.revision == previous:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                time.sleep(0.01)
                pump()
        if kinds is not None:
            offered = self.data or self.formats
            if tx.GNOME in offered or tx.URIS in offered:
                kind = "files"
            elif any(f in offered for f in (tx.PNG, "image/jpeg", "image/webp")):
                kind = tx.PNG
            else:
                kind = "text/plain"
            if not isinstance(kinds, list) or kind not in kinds:
                raise ValueError
        if self.data:
            for mime in formats:
                if mime in self.data:
                    return mime, self.data[mime]
            raise ValueError
        mime = next((m for m in formats if m in self.formats), None)
        if not mime:
            raise ValueError
        fd = self.api.SelectionRead(mime, timeout=0.4).take()
        with os.fdopen(fd, "rb", buffering=0) as src:
            buf = bytearray()
            deadline = time.monotonic() + 3
            while len(buf) <= limit:
                wait = deadline - time.monotonic()
                if wait <= 0 or not select.select([fd], [], [], wait)[0]:
                    raise TimeoutError
                chunk = src.read(limit + 1 - len(buf))
                if not chunk:
                    return mime, bytes(buf)
                buf.extend(chunk)
        raise ValueError

class ImageWatch:

    def __init__(self):
        self.paste_baseline = None
        self.baseline = None
        self.retry = 0

    def poll(self, console, device, epoch, manual=False, *, paste_epoch=None):
        if type(epoch) is not int or not 0 < epoch < 2**31:
            self.baseline = None
            epoch = None
        if type(paste_epoch) is not int or not 0 < paste_epoch < 2**31:
            paste_epoch = None
        if epoch is None and paste_epoch is None:
            return {}
        result = {}
        if time.monotonic() < self.retry:
            return {}
        try:
            if device.clipboard is None:
                if console.locked():
                    self.retry = time.monotonic() + 1
                    return {}
                device.clipboard = Clipboard(device.input)
            clip = device.clipboard
            pump()
            if paste_epoch is not None:
                prior = self.paste_baseline
                self.paste_baseline = (paste_epoch, clip, clip.revision)
                if (
                    prior
                    and prior[:2] == (paste_epoch, clip)
                    and prior[2] != clip.revision
                    and clip.formats
                    and not clip.session_owner
                    and clip.data is None
                    and not console.locked()
                ):
                    result["remoteCopy"] = paste_epoch
            if epoch is None:
                return result
            previous = self.baseline
            self.baseline = (epoch, clip, clip.revision)
            if (
                not previous
                or previous[:2] != (epoch, clip)
                or previous[2] == clip.revision
                or manual
                or clip.session_owner
                or clip.data is not None
                or tx.GNOME in clip.formats
                or tx.URIS in clip.formats
            ):
                return result
            formats = (tx.PNG, "image/jpeg", "image/webp")
            if not any(fmt in clip.formats for fmt in formats) or console.locked():
                return result
            mime, data = clip.fetch(device, False, formats, tx.IMAGE)
            pump()
            if clip.revision != self.baseline[2] or console.locked():
                return result
            exported = tx.export(mime, data)
            return result | {
                "newImage": {"epoch": epoch, "id": exported["files"][0]["id"]}
            }
        except InterruptedError:
            raise
        except (OSError, RuntimeError, ValueError, dbus.DBusException):
            self.retry = time.monotonic() + 1
            self.baseline = self.paste_baseline = None
            if epoch is None:
                return result
            return result | {"newImage": {"epoch": epoch, "error": True}}

def edit(console, portal, control, request):
    console.check()
    try:
        op = request["op"]
        text = request.get("text", "")
        if (
            op
            not in (
                "commit",
                "copy",
                "read",
                "paste",
                "prepare",
                "drop",
                "import",
                "collect",
                "selection",
            )
            or not isinstance(text, str)
            or len(text.encode()) > LIMIT
            or "\x00" in text
        ):
            raise ValueError
        if console.locked():
            return {"error": "locked"}
        control.release()
        device = portal.device
        if op == "commit":
            commit(device, text)
            return {}
        if op == "prepare":
            return tx.permit()
        if op == "drop":
            files = tx.save_files(request["files"], True)
            return {"saved": len(files)}
        if device.clipboard is None:
            device.clipboard = Clipboard(device.input)
        clip = device.clipboard
        if op in ("collect", "selection"):
            rich = ("text/html",) if request.get("rich") is True else ()
            mime, data = clip.fetch(
                device,
                op == "selection",
                (tx.GNOME, tx.PNG, "image/jpeg", "image/webp", *rich, *FORMATS),
                tx.IMAGE,
                request.get("kinds"),
            )
            result = tx.export(mime, data)
            if console.locked():
                raise ValueError
            return result
        if op == "import":
            kind = request["kind"]
            if kind == "files":
                files = tx.save_files(request["files"], False)
                uris = [f.as_uri() for f in files]
                data = {
                    tx.GNOME: ("copy\n" + "\n".join(uris)).encode(),
                    tx.URIS: ("\r\n".join(uris) + "\r\n").encode(),
                }
            else:
                path = tx.item(tx.directory(), request["id"], ".in")
                if path.stat().st_size > tx.IMAGE:
                    raise ValueError
                raw = path.read_bytes()
                path.unlink()
                if kind == tx.PNG:
                    data = {tx.PNG: tx.png(raw)}
                elif (
                    kind == "text/plain"
                    and 0 < len(raw) <= tx.TEXT
                    and b"\0" not in raw
                ):
                    if request.get("rich") is True:
                        plain, rich = tx.formatted(raw)
                        data = dict.fromkeys(FORMATS, plain)
                        data["text/html"] = rich
                    else:
                        raw.decode()
                        data = dict.fromkeys(FORMATS, raw)
                else:
                    raise ValueError
            if console.locked():
                raise ValueError
            clip.put(device, data)
            return {}
        if op == "paste":
            if not text:
                raise ValueError
            clip.paste(device, text)
            return {}
        text = clip.read(device, op == "copy")
        if not text or "\x00" in text or console.locked():
            raise ValueError
        return {"text": text}
    except InterruptedError:
        raise
    except tx.Refused as error:
        return {"error": str(error)}
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        RuntimeError,
        IndexError,
        dbus.DBusException,
    ):
        return {"error": "transfer-failed"}
