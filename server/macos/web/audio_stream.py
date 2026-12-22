import asyncio
import contextlib

send = None
current = None

class Audio:
    def __init__(self, ws, secure):
        global current
        self.ws = ws
        self.state = (False, False, False)
        self.told = False
        self.queue = asyncio.Queue(25)
        self.player = None
        current = self

    async def play(self):
        while True:
            item = await self.queue.get()
            with contextlib.suppress(OSError):
                if self.ws.closed:
                    return
                if isinstance(item, str):
                    await self.ws.send_str(item)
                else:
                    await self.ws.send_bytes(b"RDau" + item)

    def feed(self, item):
        if isinstance(item, bytes) and not self.state[0]:
            return
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(item)

    async def set(self, speaker, microphone, music=False, quiet=False):
        if microphone and not self.told and not self.ws.closed:
            await self.ws.send_str("mic-error")
        self.told = microphone
        state = (speaker, speaker and music, quiet)
        if state != self.state:
            self.state = state
            if self.player is None:
                self.player = asyncio.create_task(self.play())
            await send({"audio": {"on": speaker, "rate": 48000 if state[1] else 24000, "quiet": quiet}})
        if not (speaker or quiet) and self.player:
            self.player.cancel()
            self.player = None

    async def write(self, data):
        pass
