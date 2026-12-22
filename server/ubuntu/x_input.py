import ctypes as c

class XTestInput:
    def __init__(self):
        self.x = c.CDLL("libX11.so.6")
        self.xt = c.CDLL("libXtst.so.6")
        self.x.XOpenDisplay.argtypes = [c.c_char_p]
        self.x.XOpenDisplay.restype = c.c_void_p
        self.x.XCloseDisplay.argtypes = [c.c_void_p]
        self.x.XFlush.argtypes = [c.c_void_p]
        self.xt.XTestQueryExtension.argtypes = [c.c_void_p] + [c.POINTER(c.c_int)] * 4
        self.xt.XTestFakeMotionEvent.argtypes = [c.c_void_p, c.c_int, c.c_int, c.c_int, c.c_ulong]
        self.xt.XTestFakeButtonEvent.argtypes = [c.c_void_p, c.c_uint, c.c_int, c.c_ulong]
        self.xt.XTestFakeKeyEvent.argtypes = [c.c_void_p, c.c_uint, c.c_int, c.c_ulong]
        self.display = self.x.XOpenDisplay(None)
        if not self.display:
            raise OSError("X11 display unavailable")
        info = [c.c_int() for _ in range(4)]
        if not self.xt.XTestQueryExtension(self.display, *map(c.byref, info)):
            self.close()
            raise OSError("XTEST unavailable")

    def move(self, x, y):
        self.xt.XTestFakeMotionEvent(self.display, -1, int(round(x)), int(round(y)), 0)
        self.x.XFlush(self.display)

    def button(self, number, pressed):
        self.xt.XTestFakeButtonEvent(self.display, number, int(bool(pressed)), 0)
        self.x.XFlush(self.display)

    def wheel(self, number, steps):
        for _ in range(steps):
            self.xt.XTestFakeButtonEvent(self.display, number, 1, 0)
            self.xt.XTestFakeButtonEvent(self.display, number, 0, 0)
        self.x.XFlush(self.display)

    def key(self, keycode, pressed):
        self.xt.XTestFakeKeyEvent(self.display, keycode, int(bool(pressed)), 0)
        self.x.XFlush(self.display)

    def close(self):
        if self.display:
            self.x.XCloseDisplay(self.display)
            self.display = None
