import asyncio
import contextlib
import hashlib
import ipaddress
import json
import os
import pwd
import secrets
import shutil
import signal
import ssl
import struct
import subprocess
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from urllib.parse import quote

import access_policy
import recover_lock
import timing
import transfers
from aiohttp import WSMsgType, web
from audio_stream import Audio

HERE = Path(__file__).resolve().parent
VERSION = (
    (HERE / "version").read_text().strip() if (HERE / "version").exists() else "dev"
)
PROTOCOL = "2"

def load_settings(path):
    config = json.loads(path.read_text())
    if (
        config["uid"] != os.getuid()
        or config["owner"] != pwd.getpwuid(os.getuid()).pw_name
        or config.get("auth") != "pam"
    ):
        raise PermissionError("This desktop account is not enrolled")
    if type(config["port"]) is not int or not 1024 <= config["port"] <= 65535:
        raise ValueError("Invalid HTTPS port")
    addresses = config["addresses"]
    if (
        not isinstance(addresses, list)
        or not addresses
        or any(
            not isinstance(a, str)
            or str(ipaddress.IPv4Address(a)) != a
            or a == "0.0.0.0"
            for a in addresses
        )
    ):
        raise ValueError("Select explicit local addresses")
    return config

CONFIG = load_settings(Path(os.environ.get("RD_WEB_CONFIG", HERE / "settings.json")))
POLICY = access_policy.load(
    Path(os.environ.get("RD_WEB_CONFIG", HERE / "settings.json")).with_name(
        "policy.json"
    )
)
if POLICY["protectedOnly"] and CONFIG.get("protection") is False:
    raise ValueError("Protected-only policy requires host protection")
PORT = CONFIG["port"]
TLS_DIR = Path("/etc/rd-web")
CSP = (
    "default-src 'self'; img-src 'self' blob: data:; frame-ancestors 'none'; "
    "style-src-elem 'self' 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'; connect-src 'self' "
)
TRANSFERS = web.AppKey("transfer_sessions", dict)
SESSIONS = web.AppKey("sessions", set)
STOPPING = web.AppKey("stopping", asyncio.Event)
LISTENING = set()
TICKET_TTL = 90

async def check_password(password):
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/python3",
        "-IB",
        str(HERE / "authenticate.py"),
        stdin=-1,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await asyncio.wait_for(proc.communicate(password.encode()), 12)
        return proc.returncode == 0
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()

def audit(event, peer, lock="-"):
    print("RD-AUDIT", event, peer, lock, file=sys.stderr, flush=True)

class Logins:
    def __init__(self):
        self.attempts = deque()
        self.tickets = {}
        self.last_limit = -60

    async def login(self, req):
        if req.headers.get("X-RD-Protocol", PROTOCOL) != PROTOCOL:
            raise web.HTTPConflict()
        if req.content_type != "application/json" or req.headers.get(
            "Content-Encoding"
        ):
            raise web.HTTPBadRequest()
        try:
            data = await req.json()
            user, password = data["username"], data["password"]
            if (
                not isinstance(user, str)
                or not isinstance(password, str)
                or not password
                or len(password.encode()) > 512
                or "\0" in password
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest() from None
        now = time.monotonic()
        while self.attempts and self.attempts[0][0] <= now - 60:
            self.attempts.popleft()
        if (
            len(self.attempts) >= 12
            or sum(ip == req.remote for _, ip in self.attempts) >= 5
        ):
            if now - self.last_limit >= 60:
                self.last_limit = now
                audit("limited", req.remote)
                if runtime := os.environ.get("RUNTIME_DIRECTORY"):
                    with contextlib.suppress(OSError):
                        (Path(runtime) / "login-limited").touch()
            raise web.HTTPTooManyRequests(headers={"Retry-After": "60"})
        attempt = (now, req.remote)
        self.attempts.append(attempt)
        if user != CONFIG["owner"]:
            await asyncio.sleep(2)
            audit("denied", req.remote)
            raise web.HTTPUnauthorized()
        try:
            valid = await check_password(password)
        except (TimeoutError, OSError):
            audit("unavailable", req.remote)
            raise web.HTTPServiceUnavailable() from None
        if not valid:
            audit("denied", req.remote)
            raise web.HTTPUnauthorized()
        self.attempts.remove(attempt)
        audit("accepted", req.remote)
        now = time.monotonic()
        self.tickets = {k: v for k, v in self.tickets.items() if v[2] > now}
        ticket = secrets.token_urlsafe(32)
        self.tickets[ticket] = (req.remote, req.host, now + TICKET_TTL)
        return web.json_response(
            {
                "ticket": ticket,
                "ttl": TICKET_TTL,
                "version": VERSION,
                "protocol": PROTOCOL,
            },
            headers={"Cache-Control": "no-store"},
        )

    def consume(self, req):
        protocols = [
            x.strip() for x in req.headers.get("Sec-WebSocket-Protocol", "").split(",")
        ]
        if len(protocols) != 2 or protocols[0] != "rd-web":
            return False
        entry = self.tickets.pop(protocols[1], None)
        return bool(
            entry
            and entry[:2] == (req.remote, req.host)
            and entry[2] > time.monotonic()
        )

AUTH = web.AppKey("auth", Logins)

@web.middleware
async def guard(req, handler):
    local = req.transport.get_extra_info("sockname")[0]
    if (
        not req.secure
        or not req.remote
        or local not in CONFIG["addresses"]
        or req.host != f"{local}:{PORT}"
    ):
        raise web.HTTPForbidden()
    if POLICY["clientCertificate"]:
        tls = req.transport.get_extra_info("ssl_object")
        der = tls and tls.getpeercert(binary_form=True)
        if not der or hashlib.sha256(der).hexdigest() in POLICY["blockedCertificates"]:
            raise web.HTTPForbidden()
    if POLICY["networks"] and not any(
        ipaddress.ip_address(req.remote) in ipaddress.ip_network(n)
        for n in POLICY["networks"]
    ):
        raise web.HTTPForbidden()
    if req.path == "/login" or req.path.startswith("/session/"):
        if req.headers.get("Origin") != "https://" + req.host:
            raise web.HTTPForbidden()
    return await handler(req)

async def page(req):
    name = {
        "/": "index.html",
        "/app.js": "app.js",
        "/scene.js": "scene.js",
        "/stream.js": "stream.js",
        "/mic.js": "mic.js",
        "/style.css": "style.css",
        "/icon.svg": "icon.svg",
        "/icon.png": "icon.png",
    }[req.path]
    body = (HERE / name).read_bytes()
    if name == "index.html" and CONFIG.get("protection") is False:
        body = body.replace(b"<body>", b'<body data-protection="off">')
    if name == "index.html" and POLICY != access_policy.DEFAULT:
        public = {
            k: POLICY[k] for k in ("upload", "download", "microphone", "protectedOnly")
        }
        body = body.replace(
            b"<body", b"<body data-policy='" + json.dumps(public).encode() + b"'", 1
        )
    return web.Response(
        body=body,
        content_type={
            "html": "text/html",
            "js": "application/javascript",
            "css": "text/css",
            "svg": "image/svg+xml",
            "png": "image/png",
        }[name.split(".")[-1]],
        charset=None if name.endswith(".png") else "utf-8",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": CSP.replace(
                "form-action 'none'", f"form-action https://{req.host}/save"
            )
            + ("wss://" if req.secure else "ws://")
            + req.host,
            "Permissions-Policy": "camera=(), microphone=(self)"
            if req.secure
            else "camera=(), microphone=()",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "X-Frame-Options": "DENY",
        },
    )

class Backend:
    unavailable = "error:unavailable"
    interrupted = "error:interrupted"

    def __init__(self, mode):
        self.mode = mode
        self.process = None

    async def open(self):
        self.process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-B",
            str(HERE / "web_session.py"),
            self.mode,
            env={**os.environ, "RD_TRANSFER_DIR": str(self.folder)},
            stdin=-1,
            stdout=-1,
        )

    async def packet(self, msg):
        p = self.process
        raw = json.dumps(msg, ensure_ascii=False).encode()
        p.stdin.write(struct.pack("!II", len(raw), 0) + raw)
        await p.stdin.drain()
        head = await p.stdout.readexactly(8)
        meta, n = struct.unpack("!II", head)
        if msg.get("inputOnly"):
            if n or meta > 65536:
                raise ValueError("invalid input acknowledgement")
            return json.loads(await p.stdout.readexactly(meta))
        if not n and meta <= 65536:
            info = json.loads(await p.stdout.readexactly(meta))
            if info.get("video"):
                return info
            raise ValueError("missing frame")
        if meta > 65536 or not 0 < n <= 16777216:
            raise ValueError("invalid frame")
        return head + await p.stdout.readexactly(meta + n)

    async def close(self):
        if self.process:
            p = self.process
            with contextlib.suppress(OSError, RuntimeError):
                raw = json.dumps({"end": True}).encode()
                p.stdin.write(struct.pack("!II", len(raw), 0) + raw)
                await p.stdin.drain()
                p.stdin.close()
            try:
                await asyncio.wait_for(p.communicate(), 5)
            except TimeoutError:
                p.kill()
                await p.wait()

def lock_pending():
    marker = recover_lock.pending()
    return bool(marker and marker.exists())

def publish(state, peer="", **details):
    if state in ("ready", "offline"):
        if lock_pending() or details.get("lastLock") == "unconfirmed":
            state = "lock-warning"
    directory = os.environ.get("RUNTIME_DIRECTORY")
    if not directory:
        return
    target = Path(directory) / "status.json"
    try:
        tmp = target.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "addresses": sorted(LISTENING),
                    "state": state,
                    "peer": peer,
                    **details,
                    "version": VERSION,
                }
            )
        )
        tmp.replace(target)
    except OSError as exc:
        print("Tray status unavailable:", type(exc).__name__, file=sys.stderr)

async def file_response(req, current, ref):
    source, name = transfers.open_export(ref)
    ref.unlink()
    status = ref.with_suffix(".progress")
    size = (
        source.raw.size
        if isinstance(source.raw, transfers.Archive)
        else os.fstat(source.fileno()).st_size
    )
    sent = 0

    def report(state):
        tmp = status.with_suffix(".writing")
        tmp.write_text(json.dumps(dict(state=state, sent=sent, total=size)))
        tmp.replace(status)

    with source:
        try:
            report("active")
            response = web.StreamResponse(
                headers={
                    "Cache-Control": "no-store",
                    "Content-Type": "application/octet-stream",
                    "X-Content-Type-Options": "nosniff",
                    "Content-Disposition": "attachment; filename*=UTF-8''"
                    + quote(name, safe=""),
                }
            )
            response.content_length = size
            await response.prepare(req)
            last_report = 0
            while sent < size:
                if (
                    req.app[TRANSFERS].get((req.remote, req.host)) is not current
                    or status.with_suffix(".cancel").exists()
                ):
                    raise ConnectionResetError
                data = await asyncio.to_thread(source.read, min(262144, size - sent))
                if not data:
                    raise ConnectionResetError
                await asyncio.wait_for(response.write(data), 60)
                sent += len(data)
                if time.monotonic() - last_report >= 0.2:
                    report("active")
                    last_report = time.monotonic()
            await response.write_eof()
            report("done")
            return response
        except BaseException:
            with contextlib.suppress(OSError):
                report("failed")
            if req.transport:
                req.transport.close()
            raise

async def download_chunk(req, current, ref):
    chunk = 4 << 20
    state = ref.with_suffix(".chunks")
    offset = req.headers["X-RD-Offset"]
    async with current[1]:
        if req.app[TRANSFERS].get((req.remote, req.host)) is not current:
            raise web.HTTPForbidden()
        if offset == "close":
            state.unlink(missing_ok=True)
            return web.Response(status=204)
        offset = int(offset)
        if state.exists():
            source, expected, previous, retries = json.loads(state.read_text())
            retries = retries + 1 if previous == offset else 0
            if retries > 2:
                raise web.HTTPForbidden()
            if offset not in (previous, previous + chunk):
                raise web.HTTPForbidden()
            stamp = state.stat().st_mtime
        else:
            retries = 0
            source, expected = json.loads(ref.read_text())
            if offset or isinstance(expected, dict):
                raise web.HTTPForbidden()
            stamp = ref.stat().st_mtime
        if time.time() - stamp > 120 or offset >= expected[2]:
            raise web.HTTPForbidden()

        if ref.exists():
            ref.unlink()
            state.write_text(json.dumps([source, expected, 0, 0]))

        def read():
            with transfers.open_checked(source, expected) as f:
                f.seek(offset)
                count = min(chunk, expected[2] - offset)
                data = f.read(count)
                if (
                    len(data) != count
                    or transfers.fingerprint(os.fstat(f.fileno())) != expected
                ):
                    raise ValueError
                return data, hashlib.sha256(data).hexdigest()

        data, digest = await asyncio.to_thread(read)
        if req.app[TRANSFERS].get((req.remote, req.host)) is not current:
            raise web.HTTPForbidden()
        state.write_text(json.dumps([source, expected, offset, retries]))
        return web.Response(
            body=data, headers={"X-RD-Digest": digest, "Cache-Control": "no-store"}
        )

async def exchange(req):
    sessions = req.app[TRANSFERS]
    current = sessions.get((req.remote, req.host))
    if not current or req.headers.get("Origin") != "https://" + req.host:
        raise web.HTTPForbidden()
    folder, lock = current
    token = req.headers.get("X-RD-Transfer")
    upload = req.path == "/upload"
    try:
        if req.path == "/save":
            if (
                req.content_type != "application/x-www-form-urlencoded"
                or not req.content_length
                or req.content_length > 128
            ):
                raise web.HTTPBadRequest()
            token = (await req.post()).get("token")
        if req.path in ("/progress", "/cancel"):
            status = transfers.item(folder, token, ".progress")
            if req.path == "/cancel":
                if not status.exists():
                    raise web.HTTPNotFound()
                status.with_suffix(".cancel").touch()
                return web.Response(status=204)
            if not status.exists():
                return web.json_response({"state": "pending"})
            progress = json.loads(status.read_text())
            if progress["state"] != "active":
                status.unlink(missing_ok=True)
                status.with_suffix(".cancel").unlink(missing_ok=True)
            return web.json_response(progress)
        if not upload:
            ref = transfers.item(folder, token, ".ref")
            if req.path == "/download" and "X-RD-Offset" in req.headers:
                if "files" not in POLICY["download"]:
                    raise web.HTTPForbidden()
                return await download_chunk(req, current, ref)
            if ref.exists() and time.time() - ref.stat().st_mtime <= 120:
                if "files" not in POLICY["download"]:
                    raise web.HTTPForbidden()
                return await file_response(req, current, ref)
            if req.path == "/save":
                raise web.HTTPForbidden()
        async with lock, asyncio.timeout(90):
            if sessions.get((req.remote, req.host)) is not current:
                raise web.HTTPForbidden()
            path = transfers.item(folder, token, ".allow" if upload else ".out")
            if time.time() - path.stat().st_mtime > 120:
                raise web.HTTPForbidden()
            if upload:
                if req.content_length is None or req.headers.get("Content-Encoding"):
                    raise web.HTTPBadRequest()
                length = req.content_length
                total = int(req.headers.get("X-RD-Total", length))
                offset = int(req.headers.get("X-RD-Offset", 0))
                digest = req.headers.get("X-RD-Digest")
                tmp = transfers.item(folder, token, ".part")
                current_size = tmp.stat().st_size if tmp.exists() else 0
                if total > transfers.IMAGE and "files" not in POLICY["upload"]:
                    raise web.HTTPForbidden()
                if (
                    offset < 0
                    or offset > current_size
                    or offset + length > total
                    or not length
                    and total
                    or (length != total and (not digest or length > 4 << 20))
                ):
                    raise web.HTTPBadRequest()
                if current_size and path.read_text() != str(total):
                    raise web.HTTPBadRequest()
                if current_size > offset and current_size != offset + length:
                    raise web.HTTPConflict()
                transfers.check_size(folder, 0)
                if shutil.disk_usage(folder).free < total - current_size:
                    return web.Response(status=507)
                path.write_text(str(total))
                checksum = hashlib.sha256()
                with tmp.open("r+b" if tmp.exists() else "xb") as f:
                    f.seek(offset)
                    try:
                        async for data in req.content.iter_chunked(262144):
                            if sessions.get((req.remote, req.host)) is not current:
                                raise web.HTTPForbidden()
                            checksum.update(data)
                            await asyncio.to_thread(f.write, data)
                        if f.tell() != offset + length or (
                            digest and digest != checksum.hexdigest()
                        ):
                            raise web.HTTPBadRequest()
                    except BaseException:
                        f.truncate(offset)
                        raise
                if offset + length == total:
                    path.unlink()
                    tmp.replace(transfers.item(folder, token, ".in"))
                return web.Response(status=204)
            with path.open("rb") as f:
                path.unlink()
                response = web.StreamResponse(
                    headers={
                        "Cache-Control": "no-store",
                        "Content-Type": "application/octet-stream",
                        "X-Content-Type-Options": "nosniff",
                    }
                )
                response.content_length = os.fstat(f.fileno()).st_size
                await response.prepare(req)
                while data := await asyncio.to_thread(f.read, 262144):
                    if sessions.get((req.remote, req.host)) is not current:
                        response.force_close()
                        break
                    await response.write(data)
                return response
    except (OSError, ValueError):
        raise web.HTTPForbidden() from None

def changed_displays(frame, previous):

    def split(packet):
        n, size = struct.unpack_from("!II", packet)
        meta = json.loads(packet[8 : 8 + n])
        parts = []
        pos = 8 + n
        for tile in meta["tiles"]:
            end = pos + tile[5]
            parts.append(memoryview(packet)[pos:end])
            pos = end
        if pos != len(packet) or pos != 8 + n + size:
            raise ValueError
        return meta, parts

    meta, parts = split(frame)
    old, baseline = split(previous)
    if (
        meta["generation"] != old["generation"]
        or meta["size"] != old["size"]
        or [t[:5] for t in meta["tiles"]] != [t[:5] for t in old["tiles"]]
    ):
        return frame
    changed = []
    for tile, part, before in zip(meta["tiles"], parts, baseline):
        if part == before:
            tile[5] = 0
        else:
            changed.append(part)
    if len(changed) == len(parts):
        return frame
    header = json.dumps(meta, separators=(",", ":"), ensure_ascii=False).encode()
    return b"".join(
        [struct.pack("!II", len(header), sum(map(len, changed))), header, *changed]
    )

async def session(req):
    if not req.app[AUTH].consume(req):
        raise web.HTTPUnauthorized()
    ws = web.WebSocketResponse(
        protocols=("rd-web",),
        max_msg_size=32768,
        compress=False,
        timeout=1,
        autoping=False,
    )
    await ws.prepare(req)
    if req.match_info["mode"] == "protected" and CONFIG.get("protection") is False:
        await ws.send_str("error:protection-disabled")
        await ws.close()
        return ws
    if POLICY["protectedOnly"] and req.match_info["mode"] != "protected":
        await ws.send_str("error:protected-only")
        await ws.close()
        return ws
    sessions = req.app[SESSIONS]
    if not sessions and lock_pending():
        await ws.send_str("error:lock-unconfirmed")
        await ws.close()
        return ws
    if sessions or req.app[STOPPING].is_set():
        await ws.send_str("error:busy")
        await ws.close()
        return ws
    task = asyncio.current_task()
    sessions.add(task)
    started = last_input = time.monotonic()
    reason = "disconnected"
    outcome = {}
    publish("connecting", req.remote)
    try:
        audio = Audio(ws, req.secure)
        back = Backend(req.match_info["mode"])
        cache = Path.home() / ".cache" / "rd-web"
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging = tempfile.TemporaryDirectory(prefix="session-", dir=cache)
        back.folder = Path(staging.name)
        peer = (req.remote, req.host)
        req.app[TRANSFERS][peer] = (back.folder, asyncio.Lock())
        first = True
        try:
            await back.open()
            previous = None
            background = False
            challenge = None
            next_check = 0
            released = False
            deadline = time.monotonic() + 7
            stats = timing.Window("bridge")
            last_packet_ms = None
            while True:
                now = time.monotonic()
                if (
                    POLICY["maxMinutes"] and now - started >= POLICY["maxMinutes"] * 60
                ) or (
                    POLICY["idleMinutes"]
                    and now - last_input >= POLICY["idleMinutes"] * 60
                ):
                    reason = "time-limit"
                    await ws.send_str("error:time-limit")
                    break
                remaining = deadline - now
                if remaining <= 0:
                    reason = "timeout"
                    break
                if background and time.monotonic() >= next_check:
                    await asyncio.wait_for(
                        back.packet({"inputOnly": True, "background": True}), 3
                    )
                    if challenge is None:
                        challenge = secrets.token_bytes(12)
                        await ws.ping(challenge)
                    next_check = time.monotonic() + 0.7
                waiting = time.monotonic()
                try:
                    packet = await ws.receive(
                        timeout=min(remaining, 0.7 if background else 3)
                        if not first
                        else remaining
                    )
                except TimeoutError:
                    if not first and not background and not released:
                        await asyncio.wait_for(
                            back.packet({"inputOnly": True, "releaseIdle": True}), 3
                        )
                        released = True
                    continue
                if packet.type == WSMsgType.PING:
                    await ws.pong(packet.data)
                    continue
                if packet.type == WSMsgType.PONG:
                    if (
                        background
                        and challenge is not None
                        and packet.data == challenge
                    ):
                        deadline = time.monotonic() + 7
                        challenge = None
                    continue
                if packet.type not in (WSMsgType.TEXT, WSMsgType.BINARY):
                    break
                if packet.type == WSMsgType.BINARY:
                    if first or not req.secure or not POLICY["microphone"]:
                        break
                    await audio.write(packet.data)
                    continue
                released = False
                msg = json.loads(packet.data)
                if not isinstance(msg, dict):
                    break
                if msg.get("end"):
                    reason = "client-end"
                    break
                if msg.get("events") or msg.get("edit"):
                    last_input = time.monotonic()
                if not access_policy.filter_message(msg, POLICY):
                    await ws.send_json(
                        {"edit": {"error": "policy-denied"}}
                    )
                    continue
                if msg == {"background": True}:
                    if first or background:
                        break
                    background = True
                    previous = None
                    next_check = 0
                    await audio.set(False, False)
                    continue
                if background:
                    if msg != {"background": False}:
                        break
                    background = False
                    challenge = None
                    await ws.send_str("resumed")
                    continue
                if msg.get("inputOnly"):
                    probe = msg.pop("probe", None)
                    if probe is not None and (
                        type(probe) is not int or not 1 <= probe <= 2147483647
                    ):
                        break
                    if (
                        first
                        or set(msg) - {"inputOnly", "events", "generation", "edit"}
                        or type(msg.get("generation")) is not int
                        or not isinstance(msg.get("events"), list)
                        or any(
                            not isinstance(e, list)
                            or len(e) != 3
                            or e[0] not in ("key", "move", "button", "release")
                            for e in msg["events"]
                        )
                        or (
                            "edit" in msg
                            and (
                                not isinstance(msg["edit"], dict)
                                or msg["edit"].get("op") != "commit"
                            )
                        )
                    ):
                        break
                    sent = time.monotonic()
                    if last_packet_ms is not None and (sent - waiting) * 1000 < 1:
                        stats.add("behind", last_packet_ms)
                    ack = await asyncio.wait_for(back.packet(msg), 9)
                    last_packet_ms = (time.monotonic() - sent) * 1000
                    stats.add("input", last_packet_ms)
                    stats.flush()
                    if error := ack.get("edit", {}).get("error"):
                        await ws.send_str("input-error:" + error)
                    if probe is not None:
                        await ws.send_str(f"input-ack:{probe}")
                    continue
                delta = msg.pop("changedDisplays", False) is True
                skip_unchanged = msg.pop("skipUnchanged", False) is True
                if not first and "sound" in msg:
                    await audio.set(
                        msg.pop("sound") is True,
                        msg.pop("mic", False) is True,
                        msg.pop("music", False) is True,
                        msg.pop("quiet", False) is True,
                    )
                switching = bool(msg.get("switch"))
                if switching:
                    if (
                        first
                        or back.mode != "normal"
                        or CONFIG.get("protection") is False
                    ):
                        break
                    back.mode = "protected"
                    msg = {"switch": True}
                elif not set(msg) <= {
                    "generation",
                    "quality",
                    "events",
                    "display",
                    "resolution",
                    "edit",
                    "offer",
                    "fallback",
                    "pressure",
                    "videoSettings",
                    "fast",
                    "imageEpoch",
                    "pasteEpoch",
                    "videoRestart",
                    "fallbackReason",
                    "videoStats",
                }:
                    break
                if "offer" in msg:
                    msg["local"] = req.transport.get_extra_info("sockname")[0]
                sent = time.monotonic()
                frame = await asyncio.wait_for(
                    back.packet({} if first else msg), 15 if first or switching else 9
                )
                last_packet_ms = (time.monotonic() - sent) * 1000
                stats.add("frame", last_packet_ms)
                if isinstance(frame, dict):
                    await ws.send_json(frame)
                    previous = None
                    deadline = time.monotonic() + 7
                    continue
                if first or switching:
                    if ws.closed:
                        break
                    first = False
                    audit(back.mode, peer[0])
                    publish(
                        back.mode,
                        req.remote,
                        started=int(time.time() - (time.monotonic() - started)),
                    )
                if switching:
                    await ws.send_str("protected")
                if (
                    skip_unchanged
                    and not switching
                    and "edit" not in msg
                    and frame == previous
                ):
                    await ws.send_str("unchanged")
                elif delta and previous and skip_unchanged and not switching:
                    await ws.send_bytes(changed_displays(frame, previous))
                else:
                    await ws.send_bytes(frame)
                previous = None if "edit" in msg else frame
                deadline = time.monotonic() + 7
        except asyncio.CancelledError as exc:
            if exc.args == ("local-end",):
                reason = "local-end"
            raise
        except (OSError, ValueError, RuntimeError, EOFError, TimeoutError):
            if not ws.closed:
                with contextlib.suppress(OSError):
                    await ws.send_str(
                        back.interrupted
                        if back.mode == "protected"
                        else back.unavailable
                    )
        finally:
            req.app[TRANSFERS].pop(peer, None)
            closing = asyncio.gather(back.close(), audio.set(False, False))
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError:
                await closing
                raise
            finally:
                recovered = False
                with contextlib.suppress(
                    OSError, RuntimeError, subprocess.SubprocessError
                ):
                    marker = recover_lock.pending()
                    if marker and marker.exists():
                        recovered = await asyncio.to_thread(recover_lock.recover)
                if not first:
                    confirmed = (back.folder / ".lock-confirmed").exists()
                    outcome = {
                        "lastLock": "confirmed"
                        if confirmed
                        else "recovered"
                        if recovered
                        else "unconfirmed",
                        "lastEnd": reason,
                    }
                    audit(reason, peer[0], outcome["lastLock"])
                    print(
                        f"RD session closed mode={back.mode} reason={reason} seconds={int(time.monotonic() - started)} lock={outcome['lastLock']}",
                        file=sys.stderr,
                        flush=True,
                    )
                staging.cleanup()
                await ws.close()
    finally:
        sessions.discard(task)
        publish("ready" if LISTENING else "offline", **outcome)
    return ws

def disconnect(app):
    app[AUTH].tickets.clear()
    for task in tuple(app[SESSIONS]):
        if not task.cancelling():
            task.cancel("local-end")

async def stop_sessions(app):
    app[STOPPING].set()
    sessions = tuple(app[SESSIONS])
    for task in sessions:
        task.cancel()
    if sessions:
        await asyncio.gather(*sessions, return_exceptions=True)

async def public_ca(req):
    try:
        data = ssl.PEM_cert_to_DER_cert((TLS_DIR / "ca.crt").read_text())
    except FileNotFoundError:
        raise web.HTTPNotFound() from None
    return web.Response(
        body=data,
        content_type="application/pkix-cert",
        headers={
            "Content-Disposition": 'attachment; filename="rd-web-ca.cer"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )

def tls_context(folder):
    cert = folder / "server.crt"

    authority = (
        (folder / "client-ca.crt").read_text() if POLICY["clientCertificate"] else None
    )

    def context():
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        if authority is not None:
            ctx.load_verify_locations(cadata=authority)
            ctx.verify_mode = ssl.CERT_REQUIRED
            ctx.verify_flags |= ssl.VERIFY_X509_STRICT
        return ctx

    def load():
        stamp = cert.stat()
        ctx = context()
        ctx.load_cert_chain(cert, folder / "server.key")
        return stamp, ctx

    stamp, active = load()

    def select(connection, name, context):
        nonlocal stamp, active
        try:
            if cert.stat() != stamp:
                stamp, active = load()
        except OSError as exc:
            print(f"Keeping previous HTTPS certificate: {exc}", file=sys.stderr)
        connection.context = active

    initial = context()
    initial.sni_callback = select
    return initial

def make_app():
    app = web.Application(middlewares=[guard], client_max_size=4096)
    app[AUTH] = Logins()
    app.router.add_get("/rd-web-ca.cer", public_ca)
    app.router.add_post("/login", app[AUTH].login)
    app[TRANSFERS] = {}
    app.router.add_post("/upload", exchange)
    app.router.add_post("/download", exchange)
    for url in ("/save", "/progress", "/cancel"):
        app.router.add_post(url, exchange)
    app[SESSIONS] = set()
    app[STOPPING] = asyncio.Event()
    app.on_shutdown.append(stop_sessions)
    for url in (
        "/",
        "/style.css",
        "/app.js",
        "/mic.js",
        "/scene.js",
        "/stream.js",
        "/icon.svg",
        "/icon.png",
    ):
        app.router.add_get(url, page)
    app.router.add_get("/session/{mode:normal|protected}", session)
    return app

def active_addresses():
    rows = json.loads(
        subprocess.check_output(
            ["/usr/sbin/ip", "-j", "-4", "addr", "show", "up"], timeout=3
        )
    )
    return {ip["local"] for row in rows for ip in row["addr_info"]}

async def reconcile(sites, active, runner, context):
    desired = set(CONFIG["addresses"]) & active
    for address in set(sites) - desired:
        await sites.pop(address).stop()
    for address in desired - sites.keys():
        site = web.TCPSite(runner, address, PORT, ssl_context=context)
        try:
            await site.start()
        except OSError as exc:
            await site.stop()
            print(f"Cannot listen on {address}: {exc}", file=sys.stderr)
        else:
            sites[address] = site
    if LISTENING != sites.keys():
        LISTENING.clear()
        LISTENING.update(sites)
        if not runner.app[SESSIONS]:
            publish("ready" if sites else "offline")

async def retry_lock(app):
    if app[SESSIONS] or not lock_pending():
        return
    try:
        recovered = await asyncio.to_thread(recover_lock.recover)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return
    if not app[SESSIONS]:
        publish(
            "ready" if LISTENING else "offline",
            lastLock="recovered" if recovered else "unconfirmed",
        )

async def serve():
    runner = web.AppRunner(
        make_app(),
        auto_decompress=False,
        access_log=None,
        shutdown_timeout=8,
        handler_cancellation=True,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    loop.add_signal_handler(signal.SIGUSR1, disconnect, runner.app)
    await runner.setup()
    try:
        context = tls_context(TLS_DIR)
        sites = {}
        LISTENING.clear()
        publish("offline")
        while not stop.is_set():
            await retry_lock(runner.app)
            try:
                active = await asyncio.to_thread(active_addresses)
            except (subprocess.SubprocessError, OSError, ValueError, KeyError):
                print("Interface inspection failed", file=sys.stderr)
            else:
                await reconcile(sites, active, runner, context)
            try:
                await asyncio.wait_for(stop.wait(), 5)
            except TimeoutError:
                pass
    finally:
        await runner.cleanup()

if __name__ == "__main__":
    asyncio.run(serve())
