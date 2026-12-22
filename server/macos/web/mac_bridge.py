import asyncio
import contextlib
import itertools
import json
import os
import re
import signal
import struct
import subprocess
import sys
from pathlib import Path

import audio_stream
import bridge
import certificates
import transfers

HOST = os.environ["RD_HOST_BINARY"]
CLOSE_LIMIT = 12
CLIP_LIMIT = 60
CLIP_FAILED = "transfer-failed"
TEXT = (
    ("Ubuntu 24.04 <b>·</b> GNOME", "macOS"),
    ("Ubuntu 24.04", "Mac"),
    ("Ubuntu", "Mac"),
    ("Super key", "Spotlight"),
)

def take_pipes():
    pipes = os.dup(0), os.dup(1)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)
    return pipes

class Link:

    def __init__(self):
        self.replies = asyncio.Queue()
        self.push = None
        self.writer = self.reading = None

    async def start(self, source, target, lost):
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(source, "rb", 0)
        )
        transport, protocol = await loop.connect_write_pipe(
            asyncio.streams.FlowControlMixin, os.fdopen(target, "wb", 0)
        )
        self.writer = asyncio.StreamWriter(transport, protocol, None, loop)
        self.reading = asyncio.create_task(self.read(reader, lost))

    async def read(self, reader, lost):
        try:
            while True:
                head = await reader.readexactly(8)
                meta, size = struct.unpack("!II", head)
                if not 0 < meta <= 65536 or size > 16777216:
                    raise ValueError("invalid packet")
                raw = await reader.readexactly(meta)
                data = await reader.readexactly(size)
                info = json.loads(raw)
                if "push" in info:
                    if self.push:
                        self.push(info, data)
                    continue
                self.replies.put_nowait((info, head + raw + data, size))
        except (EOFError, OSError, ValueError) as exc:
            print("Host app disconnected:", type(exc).__name__, file=sys.stderr)
            self.replies.put_nowait(None)
            lost()

    async def send(self, msg, data=b""):
        raw = json.dumps(msg, ensure_ascii=False).encode()
        self.writer.write(struct.pack("!II", len(raw), len(data)) + raw + data)
        await self.writer.drain()

    async def reply(self):
        item = await self.replies.get()
        if item is None:
            self.replies.put_nowait(None)
            raise EOFError("host app")
        return item

LINK = Link()

class Refused(Exception):
    pass

def received(request):
    path = transfers.item(transfers.directory(), request["id"], ".in")
    if path.stat().st_size > transfers.IMAGE:
        raise ValueError
    raw = path.read_bytes()
    path.unlink()
    if request["kind"] == transfers.PNG:
        return {"public.png": transfers.png(raw)}
    if request["kind"] != "text/plain" or not 0 < len(raw) <= transfers.TEXT or b"\0" in raw:
        raise ValueError
    if request.get("rich") is True:
        plain, rich = transfers.formatted(raw)
        return {"public.utf8-plain-text": plain, "public.html": b'<meta charset="utf-8">' + rich}
    raw.decode()
    return {"public.utf8-plain-text": raw}

class MacBackend(bridge.Backend):
    async def open(self):
        self.jobs = set()
        self.waiting = {}
        self.ids = itertools.count(1)
        self.extra = {}
        os.environ["RD_TRANSFER_DIR"] = str(self.folder)
        LINK.push = self.pushed
        await LINK.send({"open": self.mode})

    def job(self, work):
        task = asyncio.create_task(work)
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)

    def pushed(self, info, data):
        kind = info["push"]
        if kind == "clip":
            answer = self.waiting.pop(info.get("id"), None)
            if answer and not answer.done():
                answer.set_result((info, data))
        elif kind == "image":
            self.job(self.new_image(info["epoch"], info["mime"], data))
        elif audio_stream.current:
            audio_stream.current.feed(data if kind == "pcm" else kind)

    async def clip(self, generation, op, data=b"", **fields):
        number = next(self.ids)
        answer = self.waiting[number] = asyncio.get_running_loop().create_future()
        try:
            await LINK.send({"clip": {"id": number, "generation": generation, "op": op, **fields}}, data)
            info, body = await asyncio.wait_for(answer, CLIP_LIMIT)
        finally:
            self.waiting.pop(number, None)
        if "error" in info:
            raise Refused(info["error"])
        return info, body

    async def new_image(self, epoch, mime, data):
        try:
            result = await asyncio.to_thread(transfers.export, mime, data)
            self.extra["newImage"] = {"epoch": epoch, "id": result["files"][0]["id"]}
        except (OSError, ValueError):
            self.extra["newImage"] = {"epoch": epoch, "error": True}

    async def edit(self, generation, request):
        try:
            self.extra["edit"] = await self.transfer(generation, request)
        except (Refused, transfers.Refused) as exc:
            print("Clipboard request refused:", exc, file=sys.stderr)
            self.extra["edit"] = {"error": str(exc)}
        except (OSError, ValueError, KeyError, TypeError, IndexError, RuntimeError, TimeoutError) as exc:
            print("Clipboard request failed:", type(exc).__name__, file=sys.stderr)
            self.extra["edit"] = {"error": CLIP_FAILED}

    async def transfer(self, generation, request):
        op = request["op"]
        if op == "prepare":
            await self.clip(generation, "check")
            return transfers.permit()
        if op == "drop":
            await self.clip(generation, "check")
            return {"saved": len(await asyncio.to_thread(transfers.save_files, request["files"], True))}
        if op in ("selection", "collect"):
            info, data = await self.clip(
                generation, "fetch", copy=op == "selection", kinds=request.get("kinds"),
                rich=request.get("rich") is True, interrupt=request.get("interrupt") is True,
            )
            if not info["mime"]:
                return {"kind": "none", "files": []}
            return await asyncio.to_thread(transfers.export, info["mime"], data)
        if op == "paste":
            parts = {"public.utf8-plain-text": request["text"].encode()}
            if not 0 < len(parts["public.utf8-plain-text"]) <= 8192:
                raise ValueError
        elif op == "import" and request["kind"] == "files":
            files = await asyncio.to_thread(transfers.save_files, request["files"], False)
            await self.clip(generation, "put", files=[str(f) for f in files])
            return {}
        elif op == "import":
            parts = await asyncio.to_thread(received, request)
        else:
            raise ValueError
        await self.clip(generation, "put", b"".join(parts.values()), parts=[[k, len(v)] for k, v in parts.items()])
        return {}

    async def packet(self, msg):
        request = msg.get("edit")
        if isinstance(request, dict) and request.get("op") != "commit":
            msg = {k: v for k, v in msg.items() if k != "edit"}
        else:
            request = None
        await LINK.send(msg)
        info, raw, size = await LINK.reply()
        if request:
            self.job(self.edit(msg.get("generation"), request))
            await asyncio.sleep(0)
        if self.extra and not msg.get("inputOnly") and "failed" not in info:
            info |= self.extra
            self.extra = {}
            meta = json.dumps(info, ensure_ascii=False).encode()
            raw = struct.pack("!II", len(meta), size) + meta + raw[len(raw) - size :]
        if "failed" in info:
            self.unavailable = self.interrupted = str(info["failed"])
            print("RD session failed:", self.interrupted, file=sys.stderr)
            raise ValueError("session failed")
        if msg.get("inputOnly"):
            if size:
                raise ValueError("invalid input acknowledgement")
            return info
        if not size:
            if info.get("video"):
                return info
            raise ValueError("missing frame")
        return raw

    async def close(self):
        for task in self.jobs:
            task.cancel()
        try:
            async with asyncio.timeout(CLOSE_LIMIT):
                await LINK.send({"end": True})
                while True:
                    info, _, _ = await LINK.reply()
                    if info.get("closed"):
                        break
        except (TimeoutError, EOFError, OSError):
            print("Host app did not close the session", file=sys.stderr)
            os.kill(os.getpid(), signal.SIGTERM)
            return
        LINK.push = None
        for line in info.get("notes") or []:
            print("RD", line, file=sys.stderr)
        if info.get("locked") is True:
            (self.folder / ".lock-confirmed").touch()

async def check_password(password):
    proc = await asyncio.create_subprocess_exec(
        HOST,
        "--verify-password",
        stdin=asyncio.subprocess.PIPE,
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

def active_addresses():
    out = subprocess.check_output(["/sbin/ifconfig", "-u"], timeout=3, text=True)
    return set(re.findall(r"^\s+inet (\d+\.\d+\.\d+\.\d+) ", out, re.MULTILINE))

shared_page = bridge.page

async def page(req):
    response = await shared_page(req)
    if req.path == "/":
        text = response.body.decode()
        for old, new in TEXT:
            text = text.replace(old, new)
        response.body = text.replace("<body", '<body data-host="mac"', 1).encode()
    return response

def install(tls):
    for name, value in dict(
        Backend=MacBackend,
        check_password=check_password,
        active_addresses=active_addresses,
        page=page,
        TLS_DIR=tls,
    ).items():
        if not hasattr(bridge, name):
            raise RuntimeError("bridge.py no longer has " + name)
        setattr(bridge, name, value)

async def serve(pipes):
    stop = lambda: os.kill(os.getpid(), signal.SIGTERM)
    server = asyncio.create_task(bridge.serve())
    await asyncio.sleep(0)
    await LINK.start(*pipes, stop)
    await server

def main():
    pipes = take_pipes()
    os.umask(0o077)
    tls = Path(os.environ["RD_TLS_DIRECTORY"])
    certificates.issue(tls, os.getuid(), sorted(bridge.CONFIG["addresses"]))
    install(tls)
    audio_stream.send = LINK.send
    asyncio.run(serve(pipes))

if __name__ == "__main__":
    main()
