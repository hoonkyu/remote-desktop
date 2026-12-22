import asyncio
import contextlib
import os
import re
import subprocess
from pathlib import Path
from asyncio.subprocess import DEVNULL, PIPE

OUTPUT = (
    "/usr/bin/gst-launch-1.0",
    "-q",
    "pulsesrc",
    "device=@DEFAULT_MONITOR@",
    "buffer-time=60000",
    "latency-time=10000",
    "!",
    "audioconvert",
    "!",
    "audioresample",
    "!",
    "audio/x-raw,format=S16LE,channels=2,rate=24000",
    "!",
    "fdsink",
    "fd=1",
)
INPUT = (
    "/usr/bin/pw-cat",
    "-p",
    "--target",
    "0",
    "--rate",
    "24000",
    "--channels",
    "1",
    "--latency",
    "40ms",
    "--format",
    "s16",
    "--properties",
    '{ media.class = Audio/Source node.name = rd_web_mic node.description = "RD Web Microphone" node.virtual = true priority.session = 1 }',
    "-",
)

async def stop(process):
    if process and process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.communicate(), 1)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()

def output_command(*args):
    return subprocess.check_output(
        ["/usr/bin/wpctl", *args],
        timeout=2,
        text=True,
        env=dict(os.environ, LC_ALL="C"),
        stderr=subprocess.DEVNULL,
    )

def identity(node):
    info = output_command("inspect", node)
    match = re.search(r"^id (\d+),", info)
    serial = re.search(r'object\.serial = "(\d+)"', info)
    if not match or not serial:
        raise ValueError("Unknown audio output")
    return match[1], serial[1]

def local_mute(enabled):
    path = Path(os.environ["RUNTIME_DIRECTORY"]) / "muted-output"
    if enabled:
        if path.exists():
            raise ValueError("Previous output still pending")
        node, serial = identity("@DEFAULT_AUDIO_SINK@")
        if "[MUTED]" in output_command("get-volume", node):
            return
        path.write_text(node + " " + serial)
        output_command("set-mute", node, "1")
    elif path.exists():
        node, serial = path.read_text().split()
        if node.isdigit() and serial.isdigit() and identity(node) == (node, serial):
            output_command("set-mute", node, "0")
        path.unlink(missing_ok=True)

class Audio:
    def __init__(self, ws, secure):
        self.ws = ws
        self.secure = secure
        self.mic = self.player = None
        self.music = False
        self.muted = False
        self.mute_lock = asyncio.Lock()

    async def play(self):
        proc = None
        try:
            output = (
                tuple(item.replace("rate=24000", "rate=48000") for item in OUTPUT)
                if self.music
                else OUTPUT
            )
            proc = await asyncio.create_subprocess_exec(
                *output, stdin=DEVNULL, stdout=PIPE
            )
            while True:
                pcm = await proc.stdout.readexactly(3840 if self.music else 1920)
                await self.ws.send_bytes(b"RDau" + pcm)
        except (OSError, EOFError):
            if not self.ws.closed:
                await self.ws.send_str("audio-error")
        finally:
            await stop(proc)

    async def change_output(self, enabled):
        async with self.mute_lock:
            if self.muted == enabled:
                return
            try:
                await asyncio.to_thread(local_mute, enabled)
                self.muted = enabled
            except (OSError, KeyError, ValueError, subprocess.SubprocessError):
                if enabled:
                    with contextlib.suppress(
                        OSError, KeyError, ValueError, subprocess.SubprocessError
                    ):
                        await asyncio.to_thread(local_mute, False)
                if not self.ws.closed:
                    await self.ws.send_str("output-error")

    async def set(self, speaker, microphone, music=False, quiet=False):
        if quiet != self.muted or self.mute_lock.locked():
            await asyncio.shield(self.change_output(quiet))
        if self.player and (not speaker or self.music != music):
            self.player.cancel()
            await asyncio.gather(self.player, return_exceptions=True)
            self.player = None
        self.music = music
        if speaker and self.player is None:
            self.player = asyncio.create_task(self.play())
        if microphone and not self.secure:
            raise ValueError("HTTPS required for microphone")
        if microphone and not self.mic:
            try:
                self.mic = await asyncio.create_subprocess_exec(
                    *INPUT, stdin=PIPE, stdout=DEVNULL
                )
            except OSError:
                await self.ws.send_str("mic-error")
        if not microphone and self.mic:
            await stop(self.mic)
            self.mic = None

    async def write(self, data):
        if not data or len(data) % 2 or len(data) > 8192:
            raise ValueError("Invalid microphone packet")
        if self.mic:
            if self.mic.returncode is not None or self.mic.stdin.is_closing():
                await self.ws.send_str("mic-error")
                await stop(self.mic)
                self.mic = None
            elif self.mic.stdin.transport.get_write_buffer_size() < 9600:
                self.mic.stdin.write(data)

if __name__ == "__main__":
    local_mute(False)
