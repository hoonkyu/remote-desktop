from html import escape
from html.parser import HTMLParser
import io
import json
import os
import re
import secrets
import shutil
import stat
import tarfile
import tempfile
import time
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

from gi.repository import GLib
from PIL import Image

IMAGE = 16 << 20
TEXT = 1 << 20
FILES = 32
FINDER = {".DS_Store", ".localized", "Icon\r"}
GNOME = "x-special/gnome-copied-files"
URIS = "text/uri-list"
PNG = "image/png"

class Refused(ValueError):
    pass

def directory():
    return Path(os.environ["RD_TRANSFER_DIR"])

def item(folder, token, suffix):
    if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{48}", token):
        raise ValueError
    return folder / (token + suffix)

def check_size(folder, extra):
    if extra < 0 or len(list(folder.iterdir())) > 256:
        raise ValueError
    if extra > shutil.disk_usage(folder).free:
        raise OSError("Insufficient disk space")

def fingerprint(info):
    if not stat.S_ISREG(info.st_mode):
        raise ValueError
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

def folder_manifest(source):
    rows = []

    def walk(path, depth):
        if depth > 16 or len(rows) >= 1024:
            raise Refused("too-many-items")
        if path.name.startswith("."):
            raise Refused("hidden-in-folder")
        filename(path.name)
        info = path.lstat()
        folder = stat.S_ISDIR(info.st_mode)
        if not folder:
            if stat.S_ISLNK(info.st_mode):
                raise Refused("link-in-folder")
            fingerprint(info)
        rows.append(
            [
                str(path.relative_to(source.parent)),
                folder,
                info.st_size,
                info.st_dev,
                info.st_ino,
                info.st_mtime_ns,
                info.st_ctime_ns,
            ]
        )
        if folder:
            with os.scandir(path) as children:
                for child in children:
                    if child.name not in FINDER:
                        walk(path / child.name, depth + 1)

    if directory().resolve().is_relative_to(source.resolve()):
        raise ValueError
    walk(source, 0)
    return rows

def tar_header(row):
    name, folder, size, _, _, modified, _ = row
    header = tarfile.TarInfo(unicodedata.normalize("NFC", name))
    header.type = tarfile.DIRTYPE if folder else tarfile.REGTYPE
    header.size = 0 if folder else size
    header.mode = 0o700 if folder else 0o600
    header.mtime = modified // 1000000000
    return header.tobuf()

def tar_size(rows):
    return 1024 + sum(
        len(tar_header(r)) + (0 if r[1] else (r[2] + 511) // 512 * 512) for r in rows
    )

def tar_chunks(source, rows):
    for row in rows:
        name, folder, size, dev, ino, modified, changed = row
        yield tar_header(row)
        if folder:
            continue
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        path = source.parent / name
        fd = os.open("/", flags | os.O_DIRECTORY)
        try:
            for part in path.parts[1:]:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            expected = [dev, ino, size, modified, changed]
            if fingerprint(os.fstat(fd)) != expected:
                raise ValueError("File changed")
            left = size
            while left:
                data = os.read(fd, min(262144, left))
                if not data:
                    raise OSError("File truncated")
                left -= len(data)
                yield data
            if fingerprint(os.fstat(fd)) != expected:
                raise ValueError("File changed")
        finally:
            os.close(fd)
        if size % 512:
            yield bytes(-size % 512)
    yield bytes(1024)

class Archive(io.RawIOBase):
    def __init__(self, source, rows):
        self.size = tar_size(rows)
        self.chunks = tar_chunks(source, rows)
        self.pending = b""

    def readable(self):
        return True

    def readinto(self, buf):
        data = self.pending or next(self.chunks, b"")
        n = min(len(data), len(buf))
        buf[:n] = data[:n]
        self.pending = data[n:]
        return n

    def close(self):
        self.chunks.close()
        super().close()

def open_export(ref):
    source, expected = json.loads(ref.read_text())
    if isinstance(expected, dict):
        return io.BufferedReader(Archive(Path(source), expected["rows"])), filename(
            Path(source).name
        ) + ".tar"
    return open_checked(source, expected), filename(Path(source).name)

def open_checked(source, expected):
    f = os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    try:
        if fingerprint(os.fstat(f.fileno())) != expected:
            raise ValueError("Copied file changed")
        return f
    except BaseException:
        f.close()
        raise

def permit():
    folder = directory()
    for f in folder.iterdir():
        if (
            f.suffix
            in (".out", ".allow", ".ref", ".chunks", ".part", ".progress", ".cancel")
            and time.time() - f.stat().st_mtime > 120
        ):
            f.unlink(missing_ok=True)
    check_size(folder, 0)
    token = secrets.token_hex(24)
    item(folder, token, ".allow").touch(exist_ok=False)
    return {"upload": token}

def filename(name):
    if not isinstance(name, str):
        raise ValueError
    name = unicodedata.normalize("NFC", name)
    if len(name.encode()) > 240:
        raise Refused("name-too-long")
    if (
        not name
        or name.startswith(".")
        or "/" in name
        or "\\" in name
        or not name.isprintable()
    ):
        raise Refused("bad-name")
    return name

def save_files(entries, drop):
    if not isinstance(entries, list) or not 1 <= len(entries) <= FILES:
        raise ValueError
    folder = directory()
    sources = [(item(folder, e["id"], ".in"), filename(e["name"])) for e in entries]
    if len(set(p for p, _ in sources)) != len(sources):
        raise ValueError
    downloads = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
    dest = Path(downloads or Path.home() / "Downloads") if drop else folder / "paste"
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    if dest.stat().st_dev != folder.stat().st_dev and shutil.disk_usage(
        dest
    ).free < sum(p.stat().st_size for p, _ in sources):
        raise ValueError("Insufficient disk space")
    paths = [entry.get("parents", []) for entry in entries]
    for parts in paths:
        if not isinstance(parts, list) or len(parts) > 16 or (parts and not drop):
            raise ValueError
        for part in parts:
            filename(part)
    root = Path(tempfile.mkdtemp(prefix="RD-Web-", dir=dest)) if any(paths) else None
    results = []
    try:
        for (source, name), parts in zip(sources, paths):
            target = root.joinpath(*parts) if root else dest
            if root:
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
            for i in range(1000):
                path = target / (
                    name if not i else f"{Path(name).stem} ({i}){Path(name).suffix}"
                )
                try:
                    if source.stat().st_dev == target.stat().st_dev:
                        source.chmod(0o600)
                        os.link(source, path)
                        results.append(path)
                    else:
                        with path.open("xb") as out:
                            results.append(path)
                            path.chmod(0o600)
                            with source.open("rb") as src:
                                shutil.copyfileobj(src, out)
                    break
                except FileExistsError:
                    continue
            else:
                raise ValueError
            source.unlink()
    except BaseException:
        if root:
            shutil.rmtree(root)
        else:
            for path in results:
                path.unlink(missing_ok=True)
        raise
    return results

def png(data):
    if len(data) > IMAGE:
        raise ValueError
    try:
        source = Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"])
    except Image.DecompressionBombError as e:
        raise ValueError from e
    with source as image:
        if image.width * image.height > 16000000:
            raise ValueError
        out = io.BytesIO()
        image.convert("RGBA").save(out, format="PNG", compress_level=1)
        if out.tell() > IMAGE:
            raise ValueError
        return out.getvalue()

class Formatting(HTMLParser):

    allowed = set(
        "p b i em strong u s sub sup br pre code ul ol li table thead tbody tr th td blockquote".split()
    )
    hidden = {"script", "style", "head", "template", "iframe", "svg", "math", "object"}

    def __init__(self):
        super().__init__()
        self.output = []
        self.plain = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.skip += 1
        if not self.skip and tag in self.allowed:
            self.output.append(f"<{tag}>")
            if tag == "br":
                self.plain.append("\n")

    def handle_endtag(self, tag):
        if tag in self.hidden:
            self.skip = max(0, self.skip - 1)
        if not self.skip and tag in self.allowed:
            self.output.append(f"</{tag}>")
            if tag in ("td", "th"):
                self.plain.append("\t")
            if tag in ("tr", "p", "li", "pre"):
                self.plain.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.plain.append(data)
            self.output.append(escape(data, quote=False))

def formatted(raw):
    if not raw or len(raw) > TEXT or b"\x00" in raw:
        raise ValueError
    parser = Formatting()
    try:
        parser.feed(raw.decode("utf-8-sig"))
        parser.close()
    except AssertionError as error:
        raise ValueError from error
    plain = "".join(parser.plain).rstrip("\n").encode()
    rich = "".join(parser.output).encode()
    if not plain or len(rich) > TEXT:
        raise ValueError
    return plain, rich

def export(mime, data):
    folder = directory()
    files = []
    if mime == "text/html":
        plain, rich = formatted(data)
        result = export("text/plain", plain)
        result["html"] = export("text/plain", rich)["files"][0]["id"]
        return result
    if mime == GNOME:
        lines = data.decode().rstrip("\0").splitlines()
        if not lines or lines.pop(0) != "copy":
            raise ValueError
        if not lines:
            raise ValueError
        if len(lines) > FILES:
            raise Refused("too-many-files")
        for uri in lines:
            u = urlsplit(uri)
            if (
                u.scheme != "file"
                or u.netloc not in ("", "localhost")
                or u.query
                or u.fragment
            ):
                raise ValueError
            source = Path(unquote(u.path, errors="strict"))
            if not source.is_absolute():
                raise ValueError
            if source.is_symlink():
                raise Refused("link-not-allowed")
            name = filename(source.name)
            token = secrets.token_hex(24)
            if source.is_dir():
                rows = folder_manifest(source)
                item(folder, token, ".ref").write_text(
                    json.dumps([str(source), {"rows": rows}])
                )
                files.append(
                    {"id": token, "name": name + ".tar", "size": tar_size(rows)}
                )
                continue
            if not source.is_file():
                raise ValueError
            with os.fdopen(
                os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
            ) as src:
                info = os.fstat(src.fileno())
                item(folder, token, ".ref").write_text(
                    json.dumps([str(source), fingerprint(info)])
                )
            files.append(
                {"id": token, "name": name, "size": info.st_size, "chunks": True}
            )
        return {"kind": "files", "files": files}
    if mime.startswith("image/"):
        data = png(data)
        mime = PNG
    else:
        if not data or b"\0" in data or len(data) > TEXT:
            raise ValueError
        data.decode()
        mime = "text/plain"
    check_size(folder, len(data))
    token = secrets.token_hex(24)
    item(folder, token, ".out").write_bytes(data)
    return {"kind": mime, "files": [{"id": token}]}
