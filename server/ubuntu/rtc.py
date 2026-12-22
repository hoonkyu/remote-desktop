import gc
import io
import itertools
import os
import re
import select
import socket
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import gi
import x_capture
from PIL import Image, ImageChops
from portal import capture_error

gi.require_version("Gst", "1.0")

from gi.repository import GLib, Gst

def payload(offer):
    if not isinstance(offer, str) or len(offer) > 16000 or "\0" in offer:
        raise ValueError("invalid offer")
    lines = offer.splitlines()
    if [line.split()[0] for line in lines if line.startswith("m=")] != [
        "m=video"
    ] or "a=recvonly" not in lines:
        raise ValueError("expected one receive-only video track")
    for line in lines:
        match = re.fullmatch(r"a=rtpmap:(\d{1,3}) H264/90000", line, re.IGNORECASE)
        if not match or not 96 <= int(match[1]) <= 127:
            continue
        for fmt in lines:
            if (
                fmt.startswith(f"a=fmtp:{match[1]} ")
                and "packetization-mode=1" in fmt
                and "profile-level-id=42" in fmt
            ):
                return int(match[1])
    raise ValueError("H264 baseline missing")

HARDWARE = ("nvcudah264enc", "vaapih264enc")

def unsignal_ssrc(sdp):
    return "".join(line for line in sdp.splitlines(keepends=True)
                   if not line.startswith(("a=ssrc:", "a=ssrc-group:")))

class EncoderProbe:

    patience = 3

    def __init__(self):
        self.thread = None
        self.result = None
        self.abandoned = False

    def start(self):
        if (self.thread is not None
                or os.environ.get("RD_ENCODER", "auto") not in ("auto", "nvenc")
                or not Gst.ElementFactory.find("nvcudah264enc")):
            return
        self.thread = threading.Thread(target=self.run, name="nvenc-probe", daemon=True)
        self.thread.start()

    def run(self):
        result = self.probe()
        gc.collect()
        self.result = result

    @staticmethod
    def probe():
        pipe = msg = None
        try:
            pipe = Gst.parse_launch(
                "videotestsrc num-buffers=2 ! video/x-raw,format=NV12,width=640,height=360 ! "
                "nvcudah264enc preset=p1 ! fakesink"
            )
            pipe.set_state(Gst.State.PLAYING)
            msg = pipe.get_bus().timed_pop_filtered(
                5 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR
            )
            if msg and msg.type == Gst.MessageType.EOS:
                return True
            detail = msg.parse_error()[1].splitlines()[-1] if msg else "timeout"
            print("NVENC probe failed:", detail, file=sys.stderr)
            return False
        except GLib.Error as error:
            print("NVENC probe failed:", error.message, file=sys.stderr)
            return False
        finally:
            if pipe is not None:
                pipe.set_state(Gst.State.NULL)
                pipe.get_state(Gst.CLOCK_TIME_NONE)
            pipe = msg = None

    def running(self):
        return (self.thread is not None and self.thread.is_alive()
                and not self.abandoned)

    def abandon(self):
        print("NVENC probe abandoned", file=sys.stderr)
        self.abandoned = True

    def usable(self, timeout=3):
        self.start()
        if self.abandoned:
            return False
        if self.thread is not None and self.thread.is_alive():
            began = time.monotonic()
            self.thread.join(timeout)
            print(f"NVENC probe wait {round((time.monotonic() - began) * 1000)} ms",
                  file=sys.stderr)
        return bool(self.result)

def release(*objects):
    del objects
    gc.collect()

nvenc = EncoderProbe()

def choose_encoder(find=None):
    find = find or Gst.ElementFactory.find
    choice = os.environ.get("RD_ENCODER", "auto")
    if choice in ("auto", "nvenc") and nvenc.usable():
        return "nvcudah264enc"
    if choice != "x264" and find("vaapih264enc"):
        return "vaapih264enc"
    return "x264enc"

def encoder_launch(encoder, rate, qp):
    share = 55 if qp == 26 else 70
    if encoder == "nvcudah264enc":
        cap = qp if qp < 51 else -1
        return (
            "nvcudah264enc name=encoder preset=p1 tune=ultra-low-latency rate-control=vbr "
            "b-frames=0 gop-size=150 zero-reorder-delay=true aud=false "
            f"max-qp-i={cap} max-qp-p={cap} bitrate={rate * share // 100} max-bitrate={rate}"
        )
    if encoder == "vaapih264enc":
        return (
            "vaapih264enc name=encoder rate-control=vbr max-bframes=0 keyframe-period=150 "
            f"tune=high-compression max-qp={qp} target-percentage={share} bitrate={rate}"
        )
    return (
        "x264enc name=encoder tune=zerolatency speed-preset=ultrafast key-int-max=60 "
        f"bframes=0 bitrate={rate}"
    )

def encoder_settings(element, encoder, rate, qp):
    share = 55 if qp == 26 else 70
    if encoder == "nvcudah264enc":
        cap = qp if qp < 51 else -1
        element.set_property("max-qp-i", cap)
        element.set_property("max-qp-p", cap)
        element.set_property("max-bitrate", rate)
        element.set_property("bitrate", rate * share // 100)
    elif encoder == "vaapih264enc":
        element.set_property("max-qp", qp)
        element.set_property("target-percentage", share)
        element.set_property("bitrate", rate)
    else:
        element.set_property("bitrate", rate)

def conversion_threads(size, encoder):
    w, h = size
    if encoder not in HARDWARE or w * h < 1920 * 1080 or w % 2 or h % 2:
        return 1
    try:
        available = len(os.sched_getaffinity(0))
    except OSError:
        return 1
    return 4 if available >= 8 else 2 if available >= 4 else 1

def padding(size):
    w, h = size
    return (
        f"videoconvert ! videobox right={-(w % 2)} bottom={-(h % 2)} ! "
        if w % 2 or h % 2
        else ""
    )

def target(quality, pressure, fast=False):
    quality = max(30, min(92, int(quality)))
    pressure = max(0, min(4, int(pressure)))
    fps = (60, 40, 25, 15, 10) if fast else (30, 25, 20, 15, 10)
    return int((1200 + (quality - 30) * 140) * 0.68**pressure), fps[pressure]

def video_plan(size, quality, msg):
    opts = msg.get("videoSettings")
    if not isinstance(opts, dict):
        rate, fps = target(quality, msg.get("pressure", 0), msg.get("fast") is True)
        return rate, rate, fps, False, 0, 0

    def bounded(key, default, high):
        v = opts.get(key)
        return max(0, min(high, v)) if type(v) is int else default

    fps = bounded("fps", 30, 60)
    if fps not in (15, 30, 45, 60):
        fps = 30
    profile = opts.get("profile")
    if profile not in ("auto", "sharp", "balanced", "latency", "custom"):
        profile = "sharp"
    manual = bounded("mbps", 0, 100)
    pixels = size[0] * size[1]
    factor = min(1, max(0, (fps - 30) / 30))
    anchors = [
        (0, 0, 0),
        (1280 * 720, 5000, 8000),
        (1920 * 1080, 10000, 16000),
        (2560 * 1440, 18000, 28000),
        (3840 * 2160, 35000, 55000),
    ]
    for (x, a, b), (y, c, d) in itertools.pairwise(anchors):
        if pixels <= y:
            break
    ratio = (pixels - x) / (y - x)
    base = (a + (c - a) * ratio) * (1 - factor) + (b + (d - b) * ratio) * factor
    if fps == 15:
        base *= 0.75
    sharp = profile == "sharp" or (profile == "auto" and fps <= 30)
    if profile == "latency":
        base *= 0.72
    elif profile == "balanced":
        base *= 0.9
    nominal = (
        manual * 1000 if manual else min(100000, max(1000, round(base * quality / 75)))
    )
    network = bounded("network", 0, 4) if opts.get("adapt") is not False else 0
    decode = bounded("decode", 0, 4) if opts.get("adapt") is not False else 0
    decline = (1, 1, 0.87, 0.72, 0.55) if sharp else (1, 0.86, 0.72, 0.58, 0.44)
    floor = 0.65 if opts.get("floor") is not False else 0
    rate = round(nominal * max(floor, decline[network]))
    steps = (1, 0.8, 0.65, 0.5, 0.35) if sharp else (1, 0.95, 0.85, 0.70, 0.5)
    limit = max(10, round(fps * min(steps[network], (1, 0.8, 0.6, 0.45, 0.3)[decode])))
    return (
        nominal,
        rate,
        limit,
        opts.get("refine") is True and network == 0,
        network,
        decode,
    )

_refiner = ThreadPoolExecutor(max_workers=1, thread_name_prefix="still")

def still_budget(size, rate, patch_only):
    if patch_only:
        return min(16_384, rate * 90)
    cap = 3_200_000 if size[0] * size[1] > 2560 * 1440 else 2_000_000
    return min(cap, rate * 90)

def encode_still(data, size, order, budget, reference=None, *, patch_only=False):
    image = Image.frombytes("RGB", size, data, "raw", order[:3] + "X")
    if reference is not None and reference.size == size:
        rect = ImageChops.difference(image, reference).getbbox() or (0, 0, 1, 1)
        x, y, r, b = rect
        area = (r - x) * (b - y)
        if patch_only and area > min(65536, size[0] * size[1] // 16):
            return None
        if area < size[0] * size[1] * 0.75:
            out = io.BytesIO()
            image.crop(rect).save(out, "PNG", compress_level=1)
            if out.tell() <= budget:
                return out.getvalue(), image, rect
    if patch_only:
        return None
    out = io.BytesIO()
    image.save(out, "PNG", compress_level=4 if budget > 2_000_000 else 1)
    if out.tell() > budget:
        budget = min(budget, 2_000_000)
        out = io.BytesIO()
        image.save(out, "JPEG", quality=94, subsampling=0)
        image = None
    return (out.getvalue(), image, None) if out.tell() <= budget else (None, None, None)

def changed_strip(previous, data, size, order, reference):
    width, height = size
    stride = width * 4
    if (order not in ("BGRA", "BGRx", "RGBA", "RGBx")
            or len(data) != stride * height or len(previous) != len(data)
            or (reference is not None and reference.size != size)):
        return None
    block = stride * 8
    top, end = 0, len(data)
    while top < end and data.startswith(previous[top:top + block], top):
        top += block
    while end > top:
        pos = max(top, end - block)
        if not data.startswith(previous[pos:end], pos):
            break
        end = pos
    if top >= end or end - top > min(256 * stride, 2 * 1024 * 1024):
        return None
    y, bottom = top // stride, end // stride
    strip = Image.frombytes("RGB", (width, bottom - y), data[top:end],
                            "raw", order[:3] + "X")
    before = (reference.crop((0, y, width, bottom)) if reference is not None else
              Image.frombytes("RGB", strip.size, previous[top:end], "raw", order[:3] + "X"))
    rect = ImageChops.difference(strip, before).getbbox()
    if rect:
        x, t, right, b = rect
        if (right - x) * (b - t) <= min(65536, width * height // 16):
            return strip.crop(rect), (x, t + y, right, b + y)
    return None

class Still:

    frames = itertools.count(1)
    blink_delay = 0.06

    def __init__(self):
        self.reference = self.ack = self.base = self.rect = self.parent = None
        self.task = None
        self.suppress = False
        self.previous = None
        self.cached_pts = None
        self.signature = 0
        self.layout = None
        self.direct = False
        self.since = self.probe = 0
        self.quick = False
        self.bootstrap = False
        self.bootstrap_after = 0
        self.retry = None
        self.retry_at = None
        self.retried = False
        self.done = False
        self.pending = None
        self.status = "waiting"

    def acknowledge(self, base, now):
        self.ack = base
        if self.base == base or (self.rect and self.parent != base):
            if self.retried:
                self.pending = None
            self.retry = self.retry_at = None
        elif self.retry and self.pending is None and self.retry_at is None:
            self.retry_at = now + 0.75

    def retry_due(self, now):
        return self.retry_at is not None and now >= self.retry_at

    def idle_delay(self):
        if self.bootstrap:
            return self.blink_delay
        return 0.18 if self.quick or self.task else 0.68

    def try_direct(self, patch, rate):
        tile, rect = patch
        output = io.BytesIO()
        tile.save(output, "PNG", compress_level=1)
        if output.tell() > min(8192, rate):
            return False
        self.reference.paste(tile, rect)
        self.pending, self.rect = output.getvalue(), rect
        self.parent, self.base = self.base, self.signature
        self.status = "sent"
        self.done = self.direct = True
        return True

    def check(self, sample, now, rate, *, idle=False, interactive=False, direct_ready=False):
        if not idle:
            self.cached_pts = None
        if not self.suppress and now < self.probe:
            return False
        changed = False
        if idle:
            if self.previous is None or (self.task and not self.task.done()):
                return False
            data = self.previous
        elif isinstance(sample, x_capture.Snapshot):
            data = sample.data
            changed = self.previous != data
            self.cached_pts = sample.pts
        else:
            buf = sample.get_buffer()
            compared = (self.suppress and self.previous is not None
                        and buf.n_memory() == 1 and buf.get_size() == len(self.previous))
            if compared and buf.memcmp(0, self.previous) == 0:
                data = self.previous
            else:
                ok, mapped = buf.map(Gst.MapFlags.READ)
                if not ok:
                    return False
                try:
                    data = bytes(mapped.data)
                finally:
                    buf.unmap(mapped)
                changed = compared or self.previous != data
            if buf.pts != Gst.CLOCK_TIME_NONE:
                self.cached_pts = buf.pts
        try:
            if not idle:
                fmt = sample.get_caps().get_structure(0)
                layout = ((fmt.get_value("width"), fmt.get_value("height")),
                          fmt.get_value("format"))
                changed |= self.layout is not None and layout != self.layout
            if changed:
                old, prior_layout = self.previous, self.layout
                paused = now - self.since >= 0.32
                self.previous = data
                self.layout = layout
                self.direct = False
                self.bootstrap = False
                self.retry = self.retry_at = None
                self.retried = False
                if self.task:
                    self.task.cancel()
                    self.task = None
                self.signature = next(self.frames)
                self.since = now
                self.pending = None
                self.status = "waiting"
                self.done = False
                established = (
                    self.suppress
                    and self.reference is not None
                    and self.ack is not None
                    and self.ack == self.base
                )
                self.quick = established and self.base == self.signature - 1
                self.probe = now + (0.2 if established else 0.12)
                if prior_layout == self.layout and old is not None:
                    if self.quick and (interactive or (direct_ready and paused)):
                        patch = changed_strip(old, data, *layout, self.reference)
                        if (patch and (interactive or self.tiny(patch))
                                and self.try_direct(patch, rate)):
                            return True
                    elif not self.quick and paused and now >= self.bootstrap_after:
                        self.bootstrap = self.tiny(changed_strip(old, data, *layout, None))
                return False
            if self.task:
                if not self.task.done():
                    return True
                task, self.task = self.task, None
                result = task.result()
                if result is not None:
                    self.done = True
                    self.pending, self.reference, self.rect = result
                    self.parent = self.base if self.rect else None
                    self.base = self.signature if self.reference is not None else None
                    self.status = "sent" if self.pending else "budget"
                    if self.base is not None:
                        self.retry = self.pending
                else:
                    self.status = "waiting"
            if self.done:
                if self.retry_due(now):
                    if (self.base == self.signature and self.base != self.ack
                            and (not self.rect or self.ack == self.parent)
                            and self.pending is None and len(self.retry) <= rate * 90):
                        self.pending = self.retry
                        self.retried = True
                    self.retry = self.retry_at = None
                return self.status == "sent"
            early = now - self.since < (self.blink_delay if self.bootstrap else 0.65)
            if early and not (
                self.quick and self.suppress and now - self.since >= 0.18
                and self.ack is not None and self.ack == self.base
            ):
                if not self.suppress:
                    self.probe = now + 0.1
                    return False
                if now >= self.probe:
                    self.probe = now + 0.65
                    return False
                return True
            self.done = True
            self.status = "unsupported"
            fmt = sample.get_caps().get_structure(0)
            w, h = [fmt.get_value(k) for k in ("width", "height")]
            order = fmt.get_value("format")
            if order in ("BGRx", "BGRA", "RGBx", "RGBA") and len(data) == w * h * 4:
                if self.bootstrap:
                    self.bootstrap_after = now + 5
                    self.bootstrap = False
                self.quick = False
                self.status = "encoding"
                self.done = False
                self.task = _refiner.submit(
                    encode_still,
                    data,
                    (w, h),
                    order,
                    still_budget((w, h), rate, early),
                    self.reference
                    if self.ack is not None and self.ack == self.base
                    else None,
                    patch_only=early,
                )
                return True
            return False
        except (ValueError, OSError, TypeError):
            self.status = "unsupported"
            self.done = True
            return False

    @staticmethod
    def tiny(patch):
        if not patch:
            return False
        w, h = patch[0].size
        return max(w, h) <= 128 and w * h <= 4096

class MediaError(RuntimeError):
    pass

def desktop_qp_limit(size, quality, msg, network):
    opts = msg.get("videoSettings")
    if not isinstance(opts, dict) or opts.get("mbps") or network or quality < 75:
        return 51
    if opts.get("profile") != "sharp" or not opts.get("refine"):
        return 51
    if size[0] * size[1] < 1280 * 720:
        return 51
    return 26

def frame_metrics(encoding, ages, conversion=()):
    result = {}
    for name, window in (("encode", encoding), ("captureAge", ages), ("conversion", conversion)):
        values = sorted(tuple(window))
        if values:
            result[name + "Ms"] = round(sum(values) / len(values), 1)
            result[name + "P95Ms"] = round(values[(95 * len(values) - 1) // 100], 1)
    return result

class PollWake:

    def wait(self, source, delay):
        return bool(select.select([source], [], [], min(0.012, max(0.002, delay)))[0])

    def close(self):
        pass

class FrameWake:

    def __init__(self, raw):
        self.reader, self.writer = socket.socketpair()
        self.reader.setblocking(False)
        self.writer.setblocking(False)
        self.raw = raw
        self.handler = None
        try:
            self.handler = raw.connect("new-sample", self.notify)
            raw.set_property("emit-signals", True)
        except BaseException:
            self.reader.close()
            self.writer.close()
            if self.handler is not None:
                raw.disconnect(self.handler)
            raise

    @classmethod
    def create(cls, raw):
        try:
            return cls(raw)
        except (OSError, TypeError, GLib.Error):
            return PollWake()

    def notify(self, raw):
        try:
            self.writer.send(b"1")
        except OSError:
            pass
        return Gst.FlowReturn.OK

    def wait(self, source, delay):
        if delay > 0:
            return bool(select.select([source], [], [], min(delay, 0.012))[0])
        ready = select.select([source, self.reader], [], [], 0.012)[0]
        if self.reader in ready:
            self.reader.recv(4096)
        return source in ready

    def close(self):
        self.raw.set_property("emit-signals", False)
        self.raw.disconnect(self.handler)
        self.reader.close()
        self.writer.close()

class Stream:
    native = None
    rebinding = False
    native_video = False

    @property
    def video_ready(self):
        return self.active or self.rebinding

    def enable_x11(self, portal):
        if (not getattr(portal, "direct_x11", False)
                or os.environ.get("RD_X11_CAPTURE") == "0"
                or not x_capture.eligible(portal)):
            return
        try:
            capture = x_capture.Capture(self.device.size)
        except InterruptedError:
            raise
        except (OSError, AttributeError, ValueError) as error:
            print("X11 capture unavailable", type(error).__name__, file=sys.stderr)
            return
        self.wake.close()
        self.native = self.wake = capture
        print("X11 capture enabled (SHM + Damage)", file=sys.stderr)

    def pull(self, now):
        if self.native:
            try:
                return self.native.pull(now)
            except InterruptedError:
                raise
            except OSError:
                print("X11 capture lost, returning to Mutter", file=sys.stderr)
                self.rebinding = self.active
                self.rebind(self.device)
                self.raw.emit("try-pull-sample", 0)
                return None
        return self.raw.emit("try-pull-sample", 0)

    def last_sample(self):
        if self.native:
            return self.native.last
        return self.raw.get_property("last-sample")

    def __init__(self, device, offer, address, quality, msg):
        gi.require_version("GstWebRTC", "1.0")
        gi.require_version("GstSdp", "1.0")
        from gi.repository import GstSdp, GstWebRTC

        pt = payload(offer)
        self.device = device
        self.valve = device.pipe.get_by_name("jpeg_gate")
        self.raw = device.pipe.get_by_name("raw")
        self.next = self.interactive_until = 0
        self.allow_direct = self.replay = False
        self.last = time.monotonic()
        self.active = False
        self.sent = False
        _, self.rate, self.fps, _, network, _ = video_plan(device.size, quality, msg)
        self.qp_limit = desktop_qp_limit(device.size, quality, msg, network)
        self.still = None
        self.encoder = choose_encoder()
        self.pipe = Gst.parse_launch(
            "appsrc name=feed is-live=true format=time do-timestamp=true max-buffers=1 leaky-type=downstream ! "
            f"{padding(device.size)}videoconvert "
            f"n-threads={conversion_threads(device.size, self.encoder)} ! "
            "video/x-raw,format=NV12 ! "
            f"{encoder_launch(self.encoder, self.rate, self.qp_limit)} ! video/x-h264,profile=constrained-baseline ! "
            f"h264parse ! rtph264pay config-interval=-1 mtu=1120 pt={pt} ! "
            f"application/x-rtp,media=video,encoding-name=H264,payload={pt},clock-rate=90000,packetization-mode=(string)1 ! "
            "webrtcbin name=peer bundle-policy=max-bundle latency=20"
        )
        pending = deque(maxlen=16)
        counts = self.counts = [0, 0, 0]
        self.reported = [0, 0, 0]
        self.created = time.monotonic()
        self.capture_format = None
        self.ages = deque(maxlen=30)
        self.encoding = samples = deque(maxlen=30)
        self.conversion = conversion = deque(maxlen=30)
        before_conversion = None

        def measure(pad, info, entering):
            nonlocal before_conversion
            now = time.monotonic()
            if entering is None:
                before_conversion = now
            elif entering:
                if before_conversion is not None:
                    conversion.append((now - before_conversion) * 1000)
                    before_conversion = None
                pending.append(now)
            elif pending:
                samples.append((now - pending.popleft()) * 1000)
                counts[1] += 1
            return Gst.PadProbeReturn.OK

        def keyframe_request(pad, info, _):
            event = info.get_event()
            structure = event.get_structure() if event else None
            if structure and structure.get_name() == "GstForceKeyUnit":
                counts[2] += 1
            return Gst.PadProbeReturn.OK

        encoder = self.pipe.get_by_name("encoder")
        self.pipe.get_by_name("feed").get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, measure, None
        )
        for name in ("sink", "src"):
            encoder.get_static_pad(name).add_probe(
                Gst.PadProbeType.BUFFER, measure, name == "sink"
            )
        encoder.get_static_pad("src").add_probe(
            Gst.PadProbeType.EVENT_UPSTREAM, keyframe_request, None
        )
        self.peer = self.pipe.get_by_name("peer")
        self.feed = self.pipe.get_by_name("feed")
        self.wake = None
        try:
            transceiver = self.peer.emit("get-transceiver", 0)
            transceiver.set_property(
                "direction", GstWebRTC.WebRTCRTPTransceiverDirection.SENDONLY
            )
            self.rtx_enabled = os.environ.get("RD_RTX", "1") != "0"
            transceiver.set_property("do-nack", self.rtx_enabled)
            rtx = self.rtx = []

            def added(_bin, _sub, element):
                factory = element.get_factory()
                if factory and factory.get_name() == "rtprtxsend":
                    element.set_property("max-size-packets", 0)
                    element.set_property("max-size-time", 1000)
                    rtx.append(element)

            self.peer.connect("deep-element-added", added)
            self.ice = self.peer.get_property("ice-agent")
            if self.ice.__grefcount__ == 1:
                self.ice._ref()
            self.ice.get_property("agent").set_property("upnp", False)
            self.ice.set_property("ice-tcp", False)
            if not self.ice.emit("add-local-ip-address", address):
                raise ValueError("invalid local address")
            self.pipe.set_state(Gst.State.PLAYING)
            safe = (
                "\r\n".join(
                    line
                    for line in offer.splitlines()
                    if not line.strip()
                    .lower()
                    .startswith(
                        ("a=candidate:", "a=remote-candidates:", "a=end-of-candidates")
                    )
                )
                + "\r\n"
            )
            _, sdp = GstSdp.SDPMessage.new()
            if (
                GstSdp.sdp_message_parse_buffer(safe.encode(), sdp)
                != GstSdp.SDPResult.OK
            ):
                raise ValueError("SDP parse")
            desc = GstWebRTC.WebRTCSessionDescription.new(
                GstWebRTC.WebRTCSDPType.OFFER, sdp
            )
            self.call("set-remote-description", desc)
            reply = self.call("create-answer", None)
            answer = reply.get_value("answer")
            if not answer or "a=sendonly" not in answer.sdp.as_text():
                raise ValueError("incompatible codec")
            print("WebRTC RTX", "on" if self.rtx_enabled and " rtx/90000" in answer.sdp.as_text()
                  else "off", file=sys.stderr)
            self.call("set-local-description", answer)
            self.wake = FrameWake.create(self.raw)
        except BaseException:
            self.close()
            raise

    def rtx_counts(self):
        elements = getattr(self, "rtx", [])
        return (sum(e.get_property("num-rtx-requests") for e in elements),
                sum(e.get_property("num-rtx-packets") for e in elements))

    def call(self, method, arg):
        promise = Gst.Promise.new()
        timeout = threading.Timer(0.45, promise.interrupt)
        timeout.start()
        try:
            self.peer.emit(method, arg, promise)
            if promise.wait() != Gst.PromiseResult.REPLIED:
                raise RuntimeError(method)
        finally:
            timeout.cancel()
        reply = promise.get_reply()
        if reply and reply.has_field("error"):
            raise RuntimeError(method)
        return reply

    def update(self, quality, msg):
        nominal, rate, self.fps, refine, network, decode = video_plan(
            self.device.size, quality, msg
        )
        limit = desktop_qp_limit(self.device.size, quality, msg, network)
        if self.encoder in HARDWARE and (limit != self.qp_limit or rate != self.rate):
            encoder_settings(self.pipe.get_by_name("encoder"), self.encoder, rate, limit)
            self.qp_limit, self.rate = limit, rate
        opts = msg.get("videoSettings") if refine else {}
        self.allow_direct = (
            opts.get("patchV1") is True and not decode
            and self.encoder in HARDWARE and limit == 26
        )
        if self.still and self.still.direct:
            if opts.get("stillBase") == self.still.base:
                self.still.direct = False
            elif (not self.allow_direct or time.monotonic() > self.still.since + 0.35):
                self.still = None
                self.replay = True
        if refine and self.still is None:
            self.still = Still()
        if not refine:
            self.still = None
        if self.still:
            self.still.suppress = self.encoder in HARDWARE and self.qp_limit == 26
            self.still.acknowledge(msg["videoSettings"].get("stillBase"), time.monotonic())
        if rate != self.rate:
            encoder_settings(self.pipe.get_by_name("encoder"), self.encoder, rate, self.qp_limit)
            self.rate = rate
        result = {
            "encoder": self.encoder,
            "kbps": rate,
            "fps": self.fps,
            "baseKbps": nominal,
            "network": network,
            "decode": decode,
            "skipDuplicates": bool(self.still and self.still.suppress),
        }
        result["stillStatus"] = (
            self.still.status if self.still else ("network" if network else "off")
        )
        if self.still and self.still.status == "sent":
            result["confirmedBase"] = self.still.base
        result["tileProbe"] = self.allow_direct
        result["frameWake"] = isinstance(self.wake, (FrameWake, x_capture.Capture))
        result["captureFormat"] = self.capture_format
        result.update(frame_metrics(self.encoding, self.ages, self.conversion))
        if (
            not self.sent
            and self.peer.get_property("ice-gathering-state").value_nick == "complete"
        ):
            sdp = self.peer.get_property("local-description").sdp.as_text()
            if "a=candidate:" not in sdp:
                raise ValueError("no local route")
            result["answer"] = unsignal_ssrc(sdp) if self.rtx_enabled else sdp
            self.sent = True
        if self.active and time.monotonic() - self.last > 0.5:
            result["idle"] = True
        return result

    def rebind(self, device):
        self.still = None
        self.device = device
        self.valve = device.pipe.get_by_name("jpeg_gate")
        self.raw = device.pipe.get_by_name("raw")
        self.replay = self.allow_direct = False
        self.interactive_until = 0
        self.wake.close()
        self.native = self.capture_format = None
        self.wake = FrameWake.create(self.raw)
        self.ages.clear()
        self.next = 0
        self.active = False
        self.last = time.monotonic()

    def note_input(self, msg, now):
        if not (self.active and self.still and self.still.suppress
                and self.still.done and self.still.status == "sent"):
            return
        pressed = any(
            down and (kind == "key" or kind == "button" and code <= 3)
            for kind, code, down in msg.get("events", [])
        )
        edit = msg.get("edit")
        if not pressed and not (isinstance(edit, dict) and edit.get("op") == "commit"):
            return
        self.interactive_until = now + 0.12
        self.next = min(self.next, max(now, self.last + 1 / self.fps))

    def tick(self, guard):
        now = time.monotonic()
        msg = self.pipe.get_bus().pop_filtered(
            Gst.MessageType.ERROR | Gst.MessageType.EOS
        )
        if msg:
            detail = (msg.parse_error()[1] or "").splitlines()[-1:] if msg.type == Gst.MessageType.ERROR else ["EOS"]
            msg = None
            raise MediaError("encoder error: " + " ".join(detail)[:200])
        state = self.peer.get_property("connection-state").value_nick
        if state in ("failed", "closed") or (
            (not self.active or state != "connected") and now - self.last > 6
        ):
            raise MediaError("media timeout")
        if state != "connected" or now < self.next:
            return
        sample = self.pull(now)
        if self.replay:
            self.replay = False
            if sample is None:
                sample = self.last_sample()
        if sample is None:
            if (
                self.active
                and self.still
                and (not self.still.done or self.still.retry_due(now))
                and (not self.still.task or self.still.task.done())
                and now - self.last > self.still.idle_delay()
            ):
                last = self.last_sample()
                if last is not None:
                    if guard:
                        guard()
                    pts = last.pts if self.native else last.get_buffer().pts
                    self.still.check(
                        last, now, self.rate, idle=self.still.cached_pts == pts,
                    )
            return
        caps = sample.get_caps().copy()
        fmt = caps.get_structure(0)
        if tuple(fmt.get_value(k) for k in ("width", "height")) != self.device.size:
            raise ValueError("capture resized")
        if guard:
            guard()
        if self.native:
            self.ages.append(max(0, (time.monotonic_ns() - sample.pts) / Gst.MSECOND))
        else:
            pts = sample.get_buffer().pts
            clock = self.device.pipe.get_clock()
            if clock and pts != Gst.CLOCK_TIME_NONE:
                age = clock.get_time() - self.device.pipe.get_base_time() - pts
                if 0 <= age < 10 * Gst.SECOND:
                    self.ages.append(age / Gst.MSECOND)
        if not self.active:
            features = caps.get_features(0)
            memory = "DMA-BUF" if features and features.contains("memory:DMABuf") else "raw"
            if self.native:
                memory = "X11 SHM · output palette" if guard else "X11 SHM"
            self.capture_format = f"{fmt.get_value('format')} · {memory}"
            caps = Gst.Caps.from_string(
                re.sub(
                    r"framerate=\(fraction\)\d+/\d+",
                    "framerate=(fraction)60/1",
                    caps.to_string(),
                )
            )
            self.feed.set_property("caps", caps)
            self.valve.set_property("drop", True)
            self.active = True
            self.rebinding = False
            if self.native:
                self.native_video = True
            print("WebRTC H264 connected", self.encoder, file=sys.stderr)
        if self.still and self.still.check(
            sample, now, self.rate,
            interactive=self.allow_direct and now < self.interactive_until,
            direct_ready=self.allow_direct,
        ):
            if now < self.interactive_until:
                self.next = max(now, self.last + 1 / self.fps)
            else:
                self.next = now + (
                    1 / self.fps if self.still.done else max(0.016, 0.45 / self.fps)
                )
            return
        self.next = max(self.next + 1 / self.fps, now + 0.5 / self.fps)
        self.last = now
        buf = sample.get_buffer()
        if not self.native:
            buf = buf.copy_region(
                Gst.BufferCopyFlags.MEMORY | Gst.BufferCopyFlags.META,
                0, buf.get_size(),
            )
        if self.feed.emit("push-buffer", buf) != Gst.FlowReturn.OK:
            raise MediaError("encoder stopped")
        self.counts[0] += 1

    def close(self):
        if self.wake:
            self.wake.close()
            self.wake = self.native = None
        self.pipe.set_state(Gst.State.NULL)
        if self.native_video and not self.device.closed:
            self.device.last = None
            self.device.pipe.get_by_name("frames").emit("try-pull-sample", 0)
        self.rebinding = self.native_video = False
        self.valve.set_property("drop", False)

class Media:

    def __init__(self):
        self.stream = None
        self.failed = False
        self.retry = False
        self.timing = None
        self.pending = None
        nvenc.start()

    def close(self):
        self.pending = None
        if self.stream:
            stream, self.stream = self.stream, None
            counts = getattr(stream, "counts", None)
            if isinstance(counts, list):
                requests, resent = stream.rtx_counts()
                print(f"WebRTC stream closed {stream.encoder} "
                      f"seconds={time.monotonic() - stream.created:.1f} pushed={counts[0]} "
                      f"encoded={counts[1]} keyreq={counts[2]} "
                      f"rtxreq={requests} rtx={resent}", file=sys.stderr)
            stream.close()
            nv = stream.encoder == "nvcudah264enc"
            del stream
            if nv:
                release()

    def fail(self, error):
        print("WebRTC fallback", type(error).__name__,
              str(error)[:200] if isinstance(error, MediaError) else "", file=sys.stderr)
        if (self.stream and self.stream.encoder == "nvcudah264enc"
                and (not self.stream.active or str(error).startswith("encoder"))):
            print("NVENC unavailable, next offer uses VA-API", file=sys.stderr)
            nvenc.result = False
            self.retry = True
        self.close()
        self.failed = True

    def wait(self, source, device, guard):
        if select.select([source], [], [], 0)[0]:
            return
        until = time.monotonic() + 0.8
        while self.stream and time.monotonic() < until:
            ctx = GLib.MainContext.default()
            while ctx.pending():
                ctx.iteration(False)
            if device.closed:
                raise EOFError
            if self.stream.active:
                msg = device.pipe.get_bus().pop_filtered(
                    Gst.MessageType.ERROR | Gst.MessageType.EOS
                )
                if msg and msg.type == Gst.MessageType.ERROR:
                    capture_error(msg)
                if msg:
                    raise EOFError
            try:
                began = time.monotonic()
                self.stream.tick(guard)
                if getattr(self, "timing", None) is not None and self.stream:
                    self.timing.add("tick", (time.monotonic() - began) * 1000)
                    counts = self.stream.counts[:3] + list(self.stream.rtx_counts())
                    last = self.stream.reported + [0] * (5 - len(self.stream.reported))
                    for key, now, before in zip(("pushed", "encoded", "keyreq", "rtxreq", "rtx"),
                                                counts, last):
                        if now > before:
                            self.timing.count(key, now - before)
                    self.stream.reported = list(counts)
            except (
                ValueError,
                GLib.Error,
                TypeError,
                AttributeError,
                MediaError,
            ) as error:
                self.fail(error)
                return
            if self.stream.wake.wait(source, self.stream.next - time.monotonic()):
                return

    def update(self, msg, portal, quality):
        if self.failed:
            self.failed = False
            retry, self.retry = self.retry, False
            return {"fallback": True, "retry": True} if retry else {"fallback": True}
        try:
            if "offer" in msg:
                self.close()
                w, h = portal.size
                if len(portal.streams) != 1 or (w + w % 2) * (h + h % 2) > 4096 * 2160:
                    return {"fallback": True}
                self.pending = (msg["offer"], msg["local"], time.monotonic())
            if self.pending:
                offer, local, since = self.pending
                if nvenc.running():
                    if time.monotonic() - since < nvenc.patience:
                        return None
                    nvenc.abandon()
                self.pending = None
                waited = round((time.monotonic() - since) * 1000)
                if waited >= 20:
                    print(f"WebRTC offer deferred {waited} ms for NVENC probe", file=sys.stderr)
                self.stream = Stream(portal.device, offer, local, quality, msg)
                self.stream.enable_x11(portal)
            if self.stream:
                return self.stream.update(quality, msg)
        except (
            ImportError,
            ValueError,
            TypeError,
            GLib.Error,
            RuntimeError,
            AttributeError,
        ) as error:
            self.fail(error)
            self.failed = False
            retry, self.retry = self.retry, False
            return {"fallback": True, "retry": True} if retry else {"fallback": True}
        return None
