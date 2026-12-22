import base64
import ctypes as c
import io

from PIL import Image

class CursorImage(c.Structure):
    _fields_ = [
        ("x", c.c_short),
        ("y", c.c_short),
        ("width", c.c_ushort),
        ("height", c.c_ushort),
        ("xhot", c.c_ushort),
        ("yhot", c.c_ushort),
        ("serial", c.c_ulong),
        ("pixels", c.POINTER(c.c_ulong)),
    ]

def sprite(image):
    width, height = image.width, image.height
    if not (0 < width <= 256 and 0 < height <= 256 and image.pixels):
        return None
    pixels = image.pixels[: width * height]
    data = b"".join(int(value & 0xFFFFFFFF).to_bytes(4, "little") for value in pixels)
    rgba = Image.frombytes("RGBA", (width, height), data, "raw", "BGRA")
    rgba = Image.frombytes("RGBa", (width, height), rgba.tobytes()).convert("RGBA")
    if max(width, height) > 96:
        rgba.thumbnail((96, 96))
    out = io.BytesIO()
    rgba.save(out, format="PNG")
    return {
        "png": base64.b64encode(out.getvalue()).decode("ascii"),
        "hot": [image.xhot * rgba.width / width, image.yhot * rgba.height / height],
    }

class XCursor:
    def __init__(self):
        self.x = c.CDLL("libX11.so.6")
        self.fix = c.CDLL("libXfixes.so.3")
        self.x.XOpenDisplay.argtypes = [c.c_char_p]
        self.x.XOpenDisplay.restype = c.c_void_p
        self.x.XCloseDisplay.argtypes = [c.c_void_p]
        self.x.XFree.argtypes = [c.c_void_p]
        self.fix.XFixesGetCursorImage.argtypes = [c.c_void_p]
        self.fix.XFixesGetCursorImage.restype = c.POINTER(CursorImage)
        self.display = self.x.XOpenDisplay(None)
        self.serial = None
        if not self.display:
            raise OSError("X11 cursor display unavailable")

    def close(self):
        if self.display:
            self.x.XCloseDisplay(self.display)
            self.display = None

    def read(self, screen):
        ptr = self.fix.XFixesGetCursorImage(self.display)
        if not ptr:
            return {"cursor": None}
        try:
            image = ptr.contents
            for name, x, y, w, h, _ in screen.tiles:
                left, top = screen.layout[name][:2]
                sw, sh = screen.streams[name].size
                dx, dy = image.x - left, image.y - top
                if 0 <= dx < sw and 0 <= dy < sh:
                    result = {"x": x + dx * w / sw, "y": y + dy * h / sh}
                    if self.serial != image.serial:
                        icon = sprite(image)
                        if not icon:
                            return {"cursor": None}
                        result.update(icon)
                        self.serial = image.serial
                    return {"cursor": result}
            return {"cursor": None}
        finally:
            self.x.XFree(ptr)
