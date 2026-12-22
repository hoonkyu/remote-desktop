import ctypes as c
import mmap
import os
import re
import select
import struct
from dataclasses import dataclass

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst

def eligible(portal):
    return (
        os.environ.get("XDG_SESSION_TYPE") == "x11"
        and re.fullmatch(r":[0-9]+(?:\.0)?", os.environ.get("DISPLAY", ""))
        and portal.cursor is not None
        and len(portal.layout) == len(portal.streams) == len(portal.outputs) == 1
        and portal.selected == portal.primary
        and portal.layout[portal.primary] == (0, 0, True, 1.0, 0)
        and next(iter(portal.outputs.values())) == portal.size == portal.device.size
        and portal.size == tuple(portal.device.logical)
        and 0 < portal.size[0] * portal.size[1] <= 4096 * 2160
    )

P, U, H, B, I = c.c_void_p, c.c_uint32, c.c_uint16, c.c_uint8, c.c_int

class Iterator(c.Structure):
    _fields_ = [("data", P), ("remaining", I), ("offset", I)]

def bind(lib, name, restype, *types):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = restype, types
    return fn

class Protocol:

    def __init__(self):
        x = c.CDLL("libxcb.so.1")
        shm = c.CDLL("libxcb-shm.so.0")
        damage = c.CDLL("libxcb-damage.so.0")
        self.free = bind(c.CDLL(None), "free", None, P)
        self.connect = bind(x, "xcb_connect", P, c.c_char_p, c.POINTER(I))
        self.disconnect = bind(x, "xcb_disconnect", None, P)
        self.error = bind(x, "xcb_connection_has_error", I, P)
        self.fd = bind(x, "xcb_get_file_descriptor", I, P)
        self.setup = bind(x, "xcb_get_setup", P, P)
        self.roots = bind(x, "xcb_setup_roots_iterator", Iterator, P)
        self.depths = bind(x, "xcb_screen_allowed_depths_iterator", Iterator, P)
        self.next_depth = bind(x, "xcb_depth_next", None, c.POINTER(Iterator))
        self.visuals = bind(x, "xcb_depth_visuals_iterator", Iterator, P)
        self.next_visual = bind(x, "xcb_visualtype_next", None, c.POINTER(Iterator))
        self.xid = bind(x, "xcb_generate_id", U, P)
        self.poll = bind(x, "xcb_poll_for_event", P, P)
        self.check = bind(x, "xcb_request_check", P, P, U)
        self.geometry = bind(x, "xcb_get_geometry", U, P, U)
        self.geometry_reply = bind(x, "xcb_get_geometry_reply", P, P, U, P)
        self.attach = bind(shm, "xcb_shm_attach_fd_checked", U, P, U, I, B)
        self.image = bind(shm, "xcb_shm_get_image", U, P, U, H, H, H, H, U, B, U, U)
        self.image_reply = bind(shm, "xcb_shm_get_image_reply", P, P, U, P)
        self.version = bind(damage, "xcb_damage_query_version", U, P, U, U)
        self.version_reply = bind(damage, "xcb_damage_query_version_reply", P, P, U, P)
        self.create = bind(damage, "xcb_damage_create_checked", U, P, U, U, B)
        self.subtract = bind(damage, "xcb_damage_subtract", U, P, U, U, U)

    def bgrx(self, screen, visual):
        depths = self.depths(screen)
        while depths.remaining:
            if B.from_address(depths.data).value == 24:
                visuals = self.visuals(depths.data)
                while visuals.remaining:
                    row = struct.unpack("<IB3xIII", c.string_at(visuals.data, 20))
                    if row == (visual, 4, 0xFF0000, 0xFF00, 0xFF):
                        return True
                    self.next_visual(c.byref(visuals))
            self.next_depth(c.byref(depths))
        return False

@dataclass(frozen=True, slots=True)
class Snapshot:

    data: bytes
    caps: Gst.Caps
    pts: int

    def get_caps(self):
        return self.caps

    def get_buffer(self):
        return Gst.Buffer.new_wrapped(self.data)

class Capture:

    def __init__(self, size):
        self.size = size
        self.pixels = self.last = self.conn = None
        self.dirty = True
        self.refresh = 0
        self.x = Protocol()
        try:
            self.open()
        except BaseException:
            self.close()
            raise

    def reply(self, fn, cookie):
        ptr = fn(self.conn, cookie, None)
        if not ptr:
            raise OSError("X11 capture reply failed")
        try:
            return c.string_at(ptr, 32)
        finally:
            self.x.free(ptr)

    def checked(self, cookie):
        error = self.x.check(self.conn, cookie)
        if error:
            self.x.free(error)
            raise OSError("X11 capture request rejected")

    def open(self):
        x = self.x
        index = I()
        conn = self.conn = x.connect(None, c.byref(index))
        if not conn or x.error(conn) or index.value:
            raise OSError("Cannot connect to local X11 screen")
        self.fd = x.fd(conn)
        setup = x.setup(conn)
        screens = x.roots(setup)
        if screens.remaining != 1 or B.from_address(setup + 30).value != 0:
            raise OSError("Unsupported root count or byte order")
        root, w, h, visual, depth = struct.unpack("<I16xHH8xI2xB", c.string_at(screens.data, 39))
        if (w, h) != self.size or depth != 24 or not x.bgrx(screens.data, visual):
            raise OSError("Unsupported root geometry or visual")
        self.root = root
        self.caps = Gst.Caps.from_string(
            f"video/x-raw,format=BGRx,width={w},height={h},framerate=60/1,pixel-aspect-ratio=1/1"
        )
        self.reply(x.version_reply, x.version(conn, 1, 1))
        self.damage, self.segment = x.xid(conn), x.xid(conn)
        self.checked(x.create(conn, self.damage, root, 3))
        length = w * h * 4
        fd = os.memfd_create("rd-web-frame")
        try:
            os.ftruncate(fd, length)
            self.pixels = mmap.mmap(fd, length, access=mmap.ACCESS_READ)
            self.checked(x.attach(conn, self.segment, os.dup(fd), 0))
        finally:
            os.close(fd)

    def events(self):
        while event := self.x.poll(self.conn):
            try:
                if not B.from_address(event).value:
                    raise OSError("X11 capture event error")
                self.dirty = True
            finally:
                self.x.free(event)
        if self.x.error(self.conn):
            raise OSError("X11 connection lost")

    def pull(self, now):
        self.events()
        if not self.dirty and now < self.refresh:
            return None
        x, conn = self.x, self.conn
        self.dirty = False
        self.refresh = now + 0.25
        x.subtract(conn, self.damage, 0, 0)
        geometry = x.geometry(conn, self.root)
        image = x.image(conn, self.root, 0, 0, *self.size, 0xFFFFFFFF, 2, self.segment, 0)
        if struct.unpack_from("<HH", self.reply(x.geometry_reply, geometry), 16) != self.size:
            raise EOFError("X11 root changed during capture")
        reply = self.reply(x.image_reply, image)
        if reply[1] != 24 or struct.unpack_from("<I", reply, 12)[0] != len(self.pixels):
            raise OSError("Unexpected X11 pixel format")
        self.last = Snapshot(self.pixels[:], self.caps, int(now * Gst.SECOND))
        self.events()
        return self.last

    def wait(self, source, delay):
        if self.last is None:
            return bool(select.select([source], [], [], 0.012)[0])
        if delay > 0 or self.dirty:
            return bool(select.select([source], [], [], min(0.012, max(0, delay)))[0])
        return source in select.select([source, self.fd], [], [], 0.012)[0]

    def close(self):
        if self.conn:
            self.x.disconnect(self.conn)
            self.conn = None
        if self.pixels is not None:
            self.pixels.close()
            self.pixels = None
        self.last = None
