import json
import struct

def send(out, meta, data=b""):
    raw = json.dumps(meta, separators=(",", ":")).encode()
    out.write(struct.pack("!II", len(raw), len(data)) + raw + data)
    out.flush()

def receive(src, frames=False):
    def read(n):
        b = src.read(n)
        if len(b) != n:
            raise EOFError
        return b

    n, size = struct.unpack("!II", read(8))
    if n > 65536 or size > (16777216 if frames else 0):
        raise ValueError("packet too large")
    return json.loads(read(n)), read(size)
