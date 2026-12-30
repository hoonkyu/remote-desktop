import os
import re
import tempfile
from pathlib import Path

CONFIG = Path("/etc/gdm3/custom.conf")
BEGIN = "# BEGIN RD Web automatic login"
END = "# END RD Web automatic login"
KEYS = ("AutomaticLoginEnable", "AutomaticLogin")

def load(path=CONFIG):
    try:
        return path.read_bytes().decode("latin-1")
    except FileNotFoundError:
        if path.parent.is_dir():
            return "[daemon]\n"
        raise

def save(text, path=CONFIG):
    path = path.resolve()
    if path.exists() and path.read_bytes() == text.encode("latin-1"):
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(text.encode("latin-1"))
        temp.flush()
        os.fsync(temp.fileno())
    file = Path(temp.name)
    try:
        file.chmod(0o644)
        file.replace(path)
    finally:
        file.unlink(missing_ok=True)

def entries(text):
    group = None
    for index, line in enumerate(text.splitlines()):
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1]
        elif group == "daemon" and "=" in line and not line.startswith("#"):
            key, value = (part.strip() for part in line.split("=", 1))
            if key in KEYS:
                yield index, key, value

def current(text):
    values = {key: value for _, key, value in entries(text)}
    if values.get("AutomaticLoginEnable", "").lower() in ("true", "1"):
        return values.get("AutomaticLogin") or None
    return None

def release(text):
    return re.sub(
        rf"^{re.escape(BEGIN)}\n.*?^{re.escape(END)}(?:\n|\Z)",
        "",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )

def turn_on(text, user):
    owner = current(text)
    if owner == user:
        return text
    if owner:
        raise ValueError(f"Automatic login is already set for another user: {owner}")
    lines = release(text).splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.strip() == "[daemon]":
            start = index
    if start is None:
        lines.append("[daemon]")
        start = len(lines) - 1
    end = start + 1
    for index in range(start + 1, len(lines)):
        line = lines[index].strip()
        if line.startswith("["):
            break
        if line and not line.startswith("#"):
            end = index + 1
    lines[end:end] = [
        BEGIN,
        "AutomaticLoginEnable=true",
        "AutomaticLogin=" + user,
        END,
    ]
    return "\n".join(lines) + "\n"

def turn_off(text, user):
    text = release(text)
    owner = current(text)
    if owner is None:
        return text
    if owner != user:
        raise ValueError(f"Automatic login is set for another user: {owner}")
    drop = {index for index, _, _ in entries(text)}
    return "".join(
        line
        for index, line in enumerate(text.splitlines(keepends=True))
        if index not in drop
    )
