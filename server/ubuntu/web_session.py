import contextlib
import os
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

import dbus
import recover_lock
import timing
import x_capture
from curtain import Curtain, Gate, InputReleased, Protected
from host import Console, Control, SessionChanged, interrupted
from mutter import NoOutputs
from mutter import Screens as Desktop
from portal import MissingCaptureTarget
from rtc import Media, nvenc
from text_input import ImageWatch, edit
from wire import receive, send

def disable_curtain():
    try:
        result = subprocess.run(
            ["gnome-extensions", "disable", "curtain@rd.local"],
            stdout=sys.stderr,
            timeout=1.5,
            check=False,
        )
        if not result.returncode:
            return
    except subprocess.TimeoutExpired:
        pass
    print("Extension deactivation deferred until startup", file=sys.stderr)

def start_capture(portal, console):
    retried = False
    expires = time.monotonic() + 15

    def reopen():
        nonlocal retried
        if retried or time.monotonic() >= expires:
            raise MissingCaptureTarget("Monitor target unavailable after retry")
        retried = True
        print("PipeWire target lost during startup; reopening monitor", file=sys.stderr)
        portal.close_streams()
        console.check()
        portal.wait_original_layout()
        console.check()
        portal.open_streams()
        portal.frame(75)
        console.check()
        portal.check_layout()

    try:
        portal.frame(75)
    except MissingCaptureTarget:
        reopen()
    return reopen

def restore_video(control, portal, media, reopen):
    if control.held or len(portal.streams) != 1 or portal.selected != portal.primary:
        raise EOFError("Cannot replace active input or secondary display")
    size = portal.size
    screen = control.screen
    if isinstance(screen, Protected):
        if screen.output is not None:
            raise EOFError("X11 protected monitor unavailable")
        screen.check()
        with screen.gate.changing_output() as confirmed:
            reopen()
            before = screen.curtain.pulse()
            confirmed()
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                time.sleep(0.04)
                local, remote = screen.curtain.pulse()
                if local > before[0] and remote > before[1]:
                    break
            else:
                raise InputReleased("Cannot confirm replacement stream")
        screen.check()
    else:
        reopen()
    if portal.size != size:
        raise EOFError("Capture geometry changed")
    if media.stream:
        media.stream.rebind(portal.device)
    print("Original monitor capture restored", file=sys.stderr)

def x11_output_enabled():
    return os.environ.get("RD_X11_OUTPUT", "1") != "0"

def protect(stack, portal, *, recover=None):
    subprocess.run(
        ["gnome-extensions", "enable", "curtain@rd.local"],
        check=True,
        stdout=sys.stderr,
    )
    stack.callback(disable_curtain)
    curtain = Curtain()
    stack.callback(curtain.close)
    gate = Gate(enrolled=True)
    stack.callback(gate.close)
    protected = Protected(portal, curtain, gate, recover=recover,
                          background=os.environ.get("RD_CURTAIN_WATCH", "1") != "0")
    stack.callback(protected.stop_watch)
    protected.allow_resize = bool(portal.manager and curtain.covers(portal.size))
    if (portal.local_x11 and x11_output_enabled()
            and os.environ.get("RD_X11_CAPTURE") != "0"
            and x_capture.eligible(portal)
            and not (portal.manager and portal.manager.changed)):
        protected.try_output(stack)
    if protected.allow_resize:
        stack.callback(portal.restore_protected)
    return protected

def direct_tile(stream, generation):
    still = stream.still
    if not (stream.allow_direct and still and still.direct and still.pending):
        return {"video": True, "probe": True}, b""
    data, still.pending = still.pending, None
    return {
        "video": True, "probe": True, "still": "png", "generation": generation,
        "directPatch": True, "stillBase": still.base, "stillRect": still.rect,
        "stillParent": still.parent,
        "rtc": {"confirmedBase": still.base, "stillStatus": "sent"},
    }, data

VIDEO_STATS = ("received", "decoded", "dropped", "keyframes", "pli", "nack", "lost",
               "freezes", "sinceFrameMs")

def video_report(msg):
    reason = msg.get("fallbackReason")
    stats = msg.get("videoStats") if isinstance(msg.get("videoStats"), dict) else {}
    parts = [f"reason={reason}"] if reason in (
        "nodata", "failed", "error", "freeze", "manual") else []
    parts += [f"{k}={stats[k]}" for k in VIDEO_STATS
              if type(stats.get(k)) is int and 0 <= stats[k] < 10**9]
    return " ".join(parts)

def run(mode):
    nvenc.start()
    console = Console()
    if (
        os.environ.get("RD_DESKTOP_SESSION")
        and console.sid != os.environ["RD_DESKTOP_SESSION"]
    ):
        raise SessionChanged("New desktop requires a new readiness check")
    if console.kind not in ("x11", "wayland"):
        raise PermissionError("Requires GNOME on X11 or Wayland")
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGALRM):
        signal.signal(sig, interrupted)
    with contextlib.ExitStack() as stack:
        portal = Desktop()
        stack.callback(portal.close)
        reopen = start_capture(portal, console)
        portal.local_x11 = console.kind == "x11"
        portal.direct_x11 = portal.local_x11 and mode == "normal"
        control = Control(portal, True)
        allow_resize = True
        shared = False
        checked = 0
        media = Media()
        images = ImageWatch()
        stats = media.timing = timing.Window("session")
        watch = timing.Stopwatch(stats)
        msg, began = {}, time.monotonic()

        def reply(meta, *data):
            send(sys.stdout.buffer, meta, *data)
            stats.add("input" if msg.get("inputOnly") else "frame",
                      (time.monotonic() - began) * 1000)
            stats.flush()

        try:
            while True:
                signal.alarm(10)
                if media.stream:
                    try:
                        media.wait(
                            sys.stdin.buffer,
                            portal.device,
                            control.screen.check if mode == "protected" else None,
                        )
                    except MissingCaptureTarget:
                        restore_video(control, portal, media, reopen)
                msg, _ = receive(sys.stdin.buffer)
                began = time.monotonic()
                if msg.get("fallback"):
                    print("WebRTC viewer fallback", video_report(msg), file=sys.stderr)
                if "offer" in msg:
                    reason = msg.get("videoRestart")
                    print("WebRTC offer", reason if reason in (
                        "start", "freeze", "manual", "retry", "resume") else "start",
                          video_report(msg), file=sys.stderr)
                if any(
                    k in msg for k in ("switch", "resolution", "display", "fallback")
                ):
                    media.close()
                if msg.get("end"):
                    return
                if (mode == "protected" and not shared) or msg.get("switch"):
                    control.release()
                    portal.direct_x11 = False
                    control = Control(
                        protect(stack, portal, recover=None if shared else reopen), True
                    )
                    control.screen.timing = stats
                    allow_resize = control.screen.allow_resize
                    mode = "protected"
                    checked = 0
                    msg = {}
                if time.monotonic() >= checked:
                    console.check()
                    try:
                        portal.check_layout()
                    except NoOutputs:
                        restore_video(control, portal, media, reopen)
                    checked = time.monotonic() + 1
                if msg.get("releaseIdle"):
                    if mode == "protected":
                        control.screen.check()
                    control.release()
                    reply({})
                    continue
                if msg.get("background"):
                    images.baseline = None
                    media.close()
                    if mode == "protected":
                        control.screen.check()
                    control.release()
                    reply({})
                    continue
                if msg == {"generation": control.generation, "videoSettings": {"tileProbe": True}}:
                    if mode == "protected":
                        control.screen.check()
                    if media.stream and media.stream.video_ready:
                        reply(*direct_tile(media.stream, control.generation))
                    else:
                        reply({"video": True, "rtc": {"fallback": True}})
                    continue
                if mode == "protected" and (
                    not shared
                    or msg.get("events")
                    or any(key in msg for key in ("edit", "display", "resolution"))
                ):
                    with watch("guard"):
                        control.screen.check()
                if any(event[0] == "resize" for event in msg.get("events", [])):
                    raise ValueError("Fixed geometry")
                if msg.get("generation") == control.generation and (
                    "display" in msg or "resolution" in msg
                ):
                    control.release()
                    if mode == "protected":
                        control.screen.configure(msg)
                    else:
                        portal.configure(msg, allow_resize=True)
                    control.generation += 1
                events = msg.get("events") or []
                if events:
                    stats.count("events", len(events))
                    stats.count("wheel", sum(1 for e in events
                                             if e[0] == "button" and e[1] in (4, 5, 6, 7) and e[2]))
                with watch("inject"):
                    control.apply(msg, batch_wheel=True)
                if media.stream and msg.get("generation") == control.generation:
                    media.stream.note_input(msg, time.monotonic())
                result = {}
                if "edit" in msg and msg.get("generation") == control.generation:
                    result["edit"] = edit(console, portal, control, msg["edit"])
                elif isinstance(msg.get("edit"), dict) and msg["edit"].get("op") in (
                    "prepare",
                    "import",
                    "drop",
                    "selection",
                    "collect",
                ):
                    result["edit"] = {"error": "screen-changed"}
                if msg.get("inputOnly"):
                    reply(result)
                    continue
                result.update(
                    images.poll(
                        console,
                        portal.device,
                        msg.get("imageEpoch"),
                        msg.get("edit", {}).get("op")
                        in ("collect", "selection", "import", "paste")
                        if isinstance(msg.get("edit"), dict)
                        else False,
                        paste_epoch=msg.get("pasteEpoch"),
                    )
                )
                rtc = media.update(msg, portal, control.quality)
                if rtc:
                    result["rtc"] = rtc
                if media.stream and media.stream.video_ready:
                    if mode == "protected":
                        control.screen.check()
                    still = media.stream.still
                    data = b""
                    if still and still.pending:
                        data, still.pending = still.pending, None
                        if still.direct:
                            result["directPatch"] = True
                        result.update(stillBase=still.base, stillRect=still.rect,
                                      stillParent=still.parent)
                        result.update(
                            still="png" if data.startswith(b"\x89PNG") else "jpeg",
                            generation=control.generation,
                        )
                    reply(
                        {"video": True, **portal.cursor_metadata(), **result},
                        data,
                    )
                    continue
                try:
                    jpeg = control.screen.frame(control.quality)
                except MissingCaptureTarget:
                    restore_video(control, portal, media, reopen)
                    jpeg = control.screen.frame(control.quality)
                if not shared:
                    recover_lock.arm(console.sid)
                shared = True
                control.screen.size = portal.size
                reply(
                    {
                        "size": portal.size,
                        "generation": control.generation,
                        **portal.metadata(allow_resize),
                        **result,
                    },
                    jpeg,
                )
        finally:
            signal.alarm(0)
            try:
                try:
                    media.close()
                finally:
                    control.release()
            finally:
                if shared:
                    try:
                        console.lock()
                        recover_lock.disarm()
                        if folder := os.environ.get("RD_TRANSFER_DIR"):
                            with contextlib.suppress(OSError):
                                (Path(folder) / ".lock-confirmed").touch()
                    except SessionChanged:
                        print(
                            "Desktop no longer active; lock not confirmed",
                            file=sys.stderr,
                        )
                    except (subprocess.SubprocessError, RuntimeError) as exc:
                        print("Lock failed:", exc, file=sys.stderr)
                        raise

def main(mode):
    try:
        run(mode)
    except (
        EOFError,
        BrokenPipeError,
        InterruptedError,
        SessionChanged,
        InputReleased,
    ) as exc:
        origin = exc.__cause__ or exc
        point = traceback.extract_tb(origin.__traceback__)[-1]
        print(
            "Session ended:",
            type(exc).__name__,
            type(origin).__name__,
            point.name,
            point.lineno,
            file=sys.stderr,
        )
    except dbus.DBusException as exc:
        name = exc.get_dbus_name()
        if name not in {
            "org.freedesktop.DBus.Error.NoReply",
            "org.freedesktop.DBus.Error.Disconnected",
            "org.freedesktop.DBus.Error.ServiceUnknown",
            "org.freedesktop.DBus.Error.NameHasNoOwner",
        }:
            raise
        calls = " > ".join(
            frame.name for frame in traceback.extract_tb(exc.__traceback__)
        )
        print("Desktop connection lost:", name, calls, file=sys.stderr)
        return 1
    except (
        BlockingIOError,
        subprocess.SubprocessError,
        ValueError,
    ) as exc:
        print("Desktop unavailable:", exc, file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
