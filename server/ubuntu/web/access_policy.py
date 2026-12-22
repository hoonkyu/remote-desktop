import ipaddress
import json
import re

KINDS = ("text/plain", "image/png", "files")
DEFAULT = dict(
    upload=list(KINDS),
    download=list(KINDS),
    microphone=True,
    clientCertificate=False,
    blockedCertificates=[],
    protectedOnly=False,
    maxMinutes=0,
    idleMinutes=0,
    networks=[],
)

def load(path):
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        raw = {}
    return validate(raw)

def validate(raw):
    if not isinstance(raw, dict) or raw.keys() - DEFAULT.keys():
        raise ValueError("Unknown RD Web policy")
    values = DEFAULT | raw
    for key, default in DEFAULT.items():
        if type(values[key]) is not type(default):
            raise ValueError(key)
    for key in ("upload", "download"):
        if any(item not in KINDS for item in values[key]):
            raise ValueError(key)
    for key in ("idleMinutes", "maxMinutes"):
        if not 0 <= values[key] <= 525600:
            raise ValueError(key)
    for digest in values["blockedCertificates"]:
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Expected a lowercase SHA-256 certificate fingerprint")
    for net in values["networks"]:
        if not isinstance(net, str) or ipaddress.ip_network(net).version != 4:
            raise ValueError("Expected IPv4 network")
    return values

def filter_message(msg, policy):
    up, down = policy["upload"], policy["download"]
    if not down:
        msg.pop("pasteEpoch", None)
    if "image/png" not in down:
        msg.pop("imageEpoch", None)
    if not policy["microphone"]:
        msg.pop("mic", None)
    if "edit" not in msg:
        return True
    edit = msg["edit"]
    if not isinstance(edit, dict):
        return False
    op = edit.get("op")
    if op in ("selection", "collect"):
        requested = edit.get("kinds", list(KINDS))
        if not isinstance(requested, list):
            return False
        edit["kinds"] = [k for k in down if k in requested]
        return bool(edit["kinds"])
    if op == "prepare":
        return bool(up)
    if op in ("copy", "read"):
        return "text/plain" in down
    if op == "import":
        return edit.get("kind") in up
    if op == "drop":
        return "files" in up
    if op == "paste":
        return "text/plain" in up
    return op == "commit"
