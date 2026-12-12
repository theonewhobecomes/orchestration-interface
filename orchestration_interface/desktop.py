"""Opt-in local desktop observations and bounded, role-bound pointer leases.

The owner-facing controller creates/revokes grants. Worker calls must supply an
opaque grant AND a role/session identity obtained from the authenticated native
transport, never identity fields copied from model arguments. Grants live only
in memory; a restart revokes them. This module opens no network listener, accepts
no commands, and does not support keyboard input.
"""

import base64
import copy
import ctypes
import ctypes.util
import hashlib
import json
import os
import re
import secrets
import selectors
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
import uuid
import zlib
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

MAX_FRAME_WIDTH = 1280
MAX_FRAME_HEIGHT = 800
MAX_FRAME_BYTES = 4 * 1024 * 1024
MAX_CAPTURE_PIXELS = 33_554_432
MAX_SESSION_SECONDS = 600
MAX_CAPTURES = 300
MAX_POINTER_ACTIONS = 120
OBSERVATION_SECONDS = 30
COMMAND_SECONDS = 4
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,160}\Z")


class DesktopUnavailable(ValueError):
    """The selected desktop cannot provide the requested bounded capability."""


class DesktopAdapter(Protocol):
    """A local implementation; injected adapters are useful for isolated tests."""

    def capabilities(self) -> dict[str, Any]: ...

    def monitors(self) -> list[dict[str, Any]]: ...

    def capture(self, monitor: dict[str, Any]) -> bytes: ...

    def foreground(self) -> dict[str, Any]: ...

    def pointer(self, window: dict[str, Any], action: str,
                x: int, y: int, button: int) -> None: ...


def _checked_helper(name: str) -> str | None:
    """Use an installed executable, excluding a writable PATH or current folder."""
    found = shutil.which(name, path=os.defpath)
    if not found:
        return None
    try:
        path = Path(found).resolve()
        info = path.stat()
    except OSError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
            or info.st_uid not in {0, getattr(os, "geteuid", lambda: -1)()}):
        return None
    return str(path)


def _run(argv: list[str], env: dict[str, str], *, limit: int = 65536) -> bytes:
    """Run fixed local helper arguments with bounded output, time and cleanup."""
    try:
        process = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True)
    except OSError as exc:
        raise DesktopUnavailable("Desktop helper could not start") from exc
    output = bytearray()
    errors = bytearray()
    deadline = time.monotonic() + COMMAND_SECONDS
    completed = False
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, output)
            selector.register(process.stderr, selectors.EVENT_READ, errors)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DesktopUnavailable("Desktop helper timed out")
                for key, _ in selector.select(min(remaining, 0.1)):
                    block = os.read(key.fd, 65536)
                    if not block:
                        selector.unregister(key.fileobj)
                        continue
                    target = key.data
                    target.extend(block)
                    if len(target) > (limit if target is output else 8192):
                        raise DesktopUnavailable("Desktop helper exceeded its output limit")
            if process.wait(timeout=max(0.01, deadline - time.monotonic())):
                raise DesktopUnavailable("Desktop helper failed; check local display permissions")
        completed = True
        return bytes(output)
    except subprocess.TimeoutExpired as exc:
        raise DesktopUnavailable("Desktop helper timed out") from exc
    finally:
        if not completed or process.poll() is None:
            # Helpers have no intended children. Kill their process group too,
            # including any unexpectedly spawned image-format delegate.
            try:
                import signal
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait()
        process.stdout.close()
        process.stderr.close()


class X11DesktopAdapter:
    """Capability-detected X11 only; Wayland/Xwayland and remote displays decline."""

    def __init__(self) -> None:
        self.display = os.environ.get("DISPLAY", "")
        self.session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
        self.wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        self.helpers = {name: _checked_helper(name)
                        for name in ("xrandr", "import", "xdotool", "ffmpeg")}
        self.x11_library = ctypes.util.find_library("X11") if os.name == "posix" else None
        self.env = {"PATH": os.defpath, "LC_ALL": "C", "DISPLAY": self.display}
        for name in ("XAUTHORITY", "HOME"):
            if os.environ.get(name):
                self.env[name] = os.environ[name]

    def capabilities(self) -> dict[str, Any]:
        """Describe installed local capability without taking a screenshot."""
        reason = None
        if os.name != "posix" or not re.fullmatch(r":[0-9]+(?:\.[0-9]+)?", self.display):
            reason = "A local X11 display is required; remote display addresses are refused"
        elif self.session_type == "wayland" or (self.wayland and self.session_type != "x11"):
            reason = "Wayland needs an approved portal backend; Xwayland is not a whole-monitor boundary"
        elif not self.helpers["xrandr"] or not (self.helpers["import"] or self.helpers["ffmpeg"]):
            reason = "Install trusted xrandr and ffmpeg or ImageMagick import for X11 observation"
        return {"available": reason is None, "backend": "x11" if reason is None else None,
                "capture_backend": "ffmpeg" if self.helpers["ffmpeg"] else "imagemagick",
                "input_backend": "libX11" if self.x11_library else "xdotool",
                "input_available": reason is None and bool(self.x11_library or self.helpers["xdotool"]),
                "reason": reason, "read_only": True,
                "max_frame_width": MAX_FRAME_WIDTH, "max_frame_height": MAX_FRAME_HEIGHT}

    def _require(self) -> None:
        status = self.capabilities()
        if not status["available"]:
            raise DesktopUnavailable(status["reason"])

    def monitors(self) -> list[dict[str, Any]]:
        """Enumerate actual active RandR rectangles; names are opaque UI labels."""
        self._require()
        output = _run([self.helpers["xrandr"], "--listactivemonitors"], self.env)
        lines = output.decode("utf-8", errors="replace").splitlines()
        if not lines or not re.fullmatch(r"Monitors: [0-9]+", lines[0]):
            raise DesktopUnavailable("Unrecognized active-monitor enumeration")
        count = int(lines[0].split()[-1])
        if not 1 <= count <= 32:
            raise DesktopUnavailable("No bounded active-monitor layout is available")
        rows = []
        pattern = re.compile(r"\s*[0-9]+: ([+*]*)([^\s]+) ([0-9]+)(?:/[0-9]+)?"
                             r"x([0-9]+)(?:/[0-9]+)?([+-][0-9]+)([+-][0-9]+)(?:\s+.*)?")
        for line in lines[1:]:
            match = pattern.fullmatch(line)
            if not match:
                raise DesktopUnavailable("Unrecognized active-monitor rectangle")
            flags, name, width, height, x, y = match.groups()
            row = {"id": name, "name": name, "width": int(width), "height": int(height),
                   "x": int(x), "y": int(y), "primary": "*" in flags}
            # ImageMagick negative crop offsets are edge-relative, so decline
            # such layouts rather than accidentally capture a different region.
            if (row["width"] < 1 or row["height"] < 1 or row["x"] < 0 or row["y"] < 0
                    or row["width"] * row["height"] > MAX_CAPTURE_PIXELS):
                raise DesktopUnavailable("Monitor rectangle exceeds supported capture bounds")
            rows.append(row)
        if len(rows) != count or len({row["id"] for row in rows}) != count:
            raise DesktopUnavailable("Active-monitor enumeration is incomplete")
        return rows

    def capture(self, monitor: dict[str, Any]) -> bytes:
        """Return only the chosen rectangle as a size-limited PNG in memory."""
        self._require()
        if self.helpers["ffmpeg"]:
            ratio = min(1, MAX_FRAME_WIDTH / monitor["width"], MAX_FRAME_HEIGHT / monitor["height"])
            width, height = round(monitor["width"] * ratio), round(monitor["height"] * ratio)
            source = f"{self.display}+{monitor['x']},{monitor['y']}"
            return _run([self.helpers["ffmpeg"], "-nostdin", "-loglevel", "error",
                         "-f", "x11grab", "-draw_mouse", "0", "-video_size",
                         f"{monitor['width']}x{monitor['height']}", "-i", source,
                         "-frames:v", "1", "-vf", f"scale={width}:{height}",
                         "-c:v", "png", "-pix_fmt", "rgb24", "-threads", "1",
                         "-f", "image2pipe", "pipe:1"], self.env, limit=MAX_FRAME_BYTES)
        geometry = "{width}x{height}+{x}+{y}".format(**monitor)
        return _run([self.helpers["import"], "-limit", "memory", "128MiB",
                     "-limit", "map", "0", "-limit", "disk", "0", "-limit", "thread", "1",
                     "-window", "root", "-crop", geometry, "+repage",
                     "-resize", f"{MAX_FRAME_WIDTH}x{MAX_FRAME_HEIGHT}>",
                     "-depth", "8", "-define", "png:color-type=2", "png:-"],
                    self.env, limit=MAX_FRAME_BYTES)

    def _xdotool(self, *args: str) -> bytes:
        if not self.capabilities()["input_available"]:
            raise DesktopUnavailable("Trusted xdotool is required for bounded pointer input")
        return _run([self.helpers["xdotool"], *args], self.env)

    def _idle_pointer(self) -> None:
        """Refuse to convert an owner's held mouse button into a desktop drag."""
        try:
            library = ctypes.util.find_library("X11")
            if not library:
                raise DesktopUnavailable("X11 pointer state inspection is unavailable")
            x11 = ctypes.CDLL(library)
            x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x11.XOpenDisplay.restype = ctypes.c_void_p
            x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            x11.XDefaultRootWindow.restype = ctypes.c_ulong
            x11.XQueryPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_uint)]
            x11.XQueryPointer.restype = ctypes.c_int
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            display = x11.XOpenDisplay(self.display.encode("ascii"))
            if not display:
                raise DesktopUnavailable("Local X11 pointer state is unavailable")
            try:
                root, child = ctypes.c_ulong(), ctypes.c_ulong()
                coordinates = [ctypes.c_int() for _ in range(4)]
                mask = ctypes.c_uint()
                present = x11.XQueryPointer(display, x11.XDefaultRootWindow(display),
                    ctypes.byref(root), ctypes.byref(child),
                    *(ctypes.byref(value) for value in coordinates), ctypes.byref(mask))
                # Buttons 1-5 and modifiers are part of core X11's state mask.
                # Caps/NumLock alone do not alter pointer semantics.
                if not present or mask.value & (0x1f00 | 0x0d):
                    raise DesktopUnavailable("Release held mouse buttons and modifiers before desktop input")
            finally:
                x11.XCloseDisplay(display)
        except (OSError, AttributeError) as exc:
            raise DesktopUnavailable("X11 pointer state inspection is unavailable") from exc

    def foreground(self) -> dict[str, Any]:
        """Read the active window's numeric identity and root-relative bounds."""
        if self.x11_library:
            return self._native("foreground", {})
        window = self._xdotool("getactivewindow").decode("ascii").strip()
        if not re.fullmatch(r"[1-9][0-9]{0,19}", window):
            raise DesktopUnavailable("A foreground application window is required")
        data = self._xdotool("getwindowgeometry", "--shell", window).decode("ascii")
        values = dict(re.findall(r"^(X|Y|WIDTH|HEIGHT)=(-?[0-9]+)$", data, re.MULTILINE))
        if set(values) != {"X", "Y", "WIDTH", "HEIGHT"}:
            raise DesktopUnavailable("Foreground window geometry is unavailable")
        return {"id": window, "x": int(values["X"]), "y": int(values["Y"]),
                "width": int(values["WIDTH"]), "height": int(values["HEIGHT"])}

    def pointer(self, window: dict[str, Any], action: str,
                x: int, y: int, button: int) -> None:
        """Move to an absolute bounded point; clicks are addressed to the pinned window.

        Window-directed button events avoid clicking another application if a
        physical user moves the pointer. Applications rejecting synthetic window
        events simply do not react; we never retry using unscoped global clicks.
        """
        if self.x11_library:
            self._native("pointer", {"window": window, "action": action,
                                     "x": x, "y": y, "button": button})
            return
        if self.foreground() != window:
            raise DesktopUnavailable("Foreground window changed; request a new desktop grant")
        self._idle_pointer()
        self._xdotool("mousemove", "--sync", str(x), str(y))
        if self.foreground() != window:
            raise DesktopUnavailable("Foreground window changed during pointer movement")
        if action == "click":
            self._idle_pointer()
            self._xdotool("click", "--window", window["id"], str(button))

    def _native(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        # Keep Xlib errors and a potentially wedged X server outside the HTTP
        # process. The fixed, isolated stdlib helper owns no long-lived process.
        data = _run([sys.executable, "-I", str(Path(__file__).resolve()), "--native-x11",
                     operation, json.dumps(payload, separators=(",", ":"))], self.env)
        try:
            result = json.loads(data)
            if not isinstance(result, dict):
                raise ValueError("Invalid X11 result")
            return result
        except (ValueError, UnicodeError) as exc:
            raise DesktopUnavailable("Native X11 returned an invalid observation") from exc


def _stamp(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def _input_lease(display: str) -> int:
    """Hold one stable owner-private per-display inode across controller processes."""
    import fcntl
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.geteuid()}"))
    if (not runtime.is_absolute() or runtime.resolve() != runtime or not runtime.is_dir()
            or runtime.stat().st_uid != os.geteuid() or runtime.stat().st_mode & 0o077):
        raise DesktopUnavailable("Full-send requires an owner-private local runtime directory")
    key = hashlib.sha256(display.split(".")[0].encode()).hexdigest()[:16]
    fd = os.open(runtime / f"oi-desktop-{key}.lock",
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise DesktopUnavailable("Desktop input lease inode is not owner-private")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError as exc:
        os.close(fd)
        raise DesktopUnavailable("Another controller owns this display's pointer lease") from exc
    except BaseException:
        os.close(fd)
        raise


def _fingerprint(monitors: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(monitors, sort_keys=True).encode()).hexdigest()


def _within(inner: dict[str, Any], outer: dict[str, Any]) -> bool:
    return (inner["width"] > 0 and inner["height"] > 0
            and inner["x"] >= outer["x"] and inner["y"] >= outer["y"]
            and inner["x"] + inner["width"] <= outer["x"] + outer["width"]
            and inner["y"] + inner["height"] <= outer["y"] + outer["height"])


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (max(a["x"], b["x"]) < min(a["x"] + a["width"], b["x"] + b["width"])
            and max(a["y"], b["y"]) < min(a["y"] + a["height"], b["y"] + b["height"]))


def _png_dimensions(data: bytes, monitor: dict[str, Any]) -> tuple[int, int]:
    if (not isinstance(data, bytes) or not 45 <= len(data) <= MAX_FRAME_BYTES
            or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        raise DesktopUnavailable("Desktop helper did not return a bounded PNG")
    if zlib.crc32(data[12:29]) & 0xffffffff != struct.unpack(">I", data[29:33])[0]:
        raise DesktopUnavailable("Desktop PNG header failed integrity validation")
    width, height = struct.unpack(">II", data[16:24])
    if (not 1 <= width <= min(monitor["width"], MAX_FRAME_WIDTH)
            or not 1 <= height <= min(monitor["height"], MAX_FRAME_HEIGHT)):
        raise DesktopUnavailable("Desktop PNG dimensions exceed the selected monitor")
    # A truncated or unexpectedly recropped image is unsafe for coordinate
    # mapping, even when its individual dimensions are below the limits.
    ratio = min(1, MAX_FRAME_WIDTH / monitor["width"], MAX_FRAME_HEIGHT / monitor["height"])
    if abs(width - monitor["width"] * ratio) > 1 or abs(height - monitor["height"] * ratio) > 1:
        raise DesktopUnavailable("Desktop PNG does not match the selected monitor's aspect ratio")
    return width, height


class _ButtonEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong), ("root", ctypes.c_ulong),
                ("subwindow", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("x", ctypes.c_int), ("y", ctypes.c_int),
                ("x_root", ctypes.c_int), ("y_root", ctypes.c_int),
                ("state", ctypes.c_uint), ("button", ctypes.c_uint),
                ("same_screen", ctypes.c_int)]


class _Event(ctypes.Union):
    _fields_ = [("button", _ButtonEvent), ("padding", ctypes.c_long * 24)]


class _NativeX11:
    """Fixed Xlib operations used only in the bounded disposable child process."""

    def __init__(self) -> None:
        display_name = os.environ.get("DISPLAY", "")
        if not re.fullmatch(r":[0-9]+(?:\.[0-9]+)?", display_name):
            raise DesktopUnavailable("Only a local X11 display is accepted")
        library = ctypes.util.find_library("X11")
        if not library:
            raise DesktopUnavailable("The local X11 library is unavailable")
        self.lib = ctypes.CDLL(library)
        pointer, window = ctypes.c_void_p, ctypes.c_ulong
        integer = ctypes.c_int
        functions = {
            "XOpenDisplay": ([ctypes.c_char_p], pointer),
            "XCloseDisplay": ([pointer], integer),
            "XDefaultRootWindow": ([pointer], window),
            "XInternAtom": ([pointer, ctypes.c_char_p, integer], window),
            "XGetWindowProperty": ([pointer, window, window, ctypes.c_long, ctypes.c_long,
                integer, window, ctypes.POINTER(window), ctypes.POINTER(integer),
                ctypes.POINTER(window), ctypes.POINTER(window), ctypes.POINTER(pointer)], integer),
            "XGetInputFocus": ([pointer, ctypes.POINTER(window), ctypes.POINTER(integer)], integer),
            "XGetGeometry": ([pointer, window, ctypes.POINTER(window), ctypes.POINTER(integer),
                ctypes.POINTER(integer), *(ctypes.POINTER(ctypes.c_uint) for _ in range(4))], integer),
            "XTranslateCoordinates": ([pointer, window, window, integer, integer,
                ctypes.POINTER(integer), ctypes.POINTER(integer), ctypes.POINTER(window)], integer),
            "XQueryPointer": ([pointer, window, ctypes.POINTER(window), ctypes.POINTER(window),
                *(ctypes.POINTER(integer) for _ in range(4)), ctypes.POINTER(ctypes.c_uint)], integer),
            "XWarpPointer": ([pointer, window, window, integer, integer,
                              ctypes.c_uint, ctypes.c_uint, integer, integer], integer),
            "XSendEvent": ([pointer, window, integer, ctypes.c_long, ctypes.POINTER(_Event)], integer),
            "XGrabServer": ([pointer], integer), "XUngrabServer": ([pointer], integer),
            "XFlush": ([pointer], integer), "XSync": ([pointer, integer], integer),
            "XFree": ([pointer], integer),
        }
        for name, (args, result) in functions.items():
            function = getattr(self.lib, name)
            function.argtypes, function.restype = args, result
        self.display = self.lib.XOpenDisplay(display_name.encode("ascii"))
        if not self.display:
            raise DesktopUnavailable("Unable to open the selected local X11 display")
        self.root = self.lib.XDefaultRootWindow(self.display)

    def close(self) -> None:
        self.lib.XCloseDisplay(self.display)

    def foreground(self) -> dict[str, Any]:
        """Read EWMH active window, falling back to actual X11 input focus."""
        active = 0
        atom = self.lib.XInternAtom(self.display, b"_NET_ACTIVE_WINDOW", True)
        if atom:
            actual, count, after = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_ulong()
            form, data = ctypes.c_int(), ctypes.c_void_p()
            result = self.lib.XGetWindowProperty(self.display, self.root, atom, 0, 1,
                False, 33, ctypes.byref(actual), ctypes.byref(form), ctypes.byref(count),
                ctypes.byref(after), ctypes.byref(data))
            try:
                if result == 0 and actual.value == 33 and form.value == 32 and count.value == 1 and data:
                    active = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))[0]
            finally:
                if data:
                    self.lib.XFree(data)
        if not active:
            focused, revert = ctypes.c_ulong(), ctypes.c_int()
            self.lib.XGetInputFocus(self.display, ctypes.byref(focused), ctypes.byref(revert))
            active = focused.value
        if active in {0, 1, self.root}:
            raise DesktopUnavailable("Focus a foreground application on the chosen monitor")
        root = ctypes.c_ulong()
        x, y = ctypes.c_int(), ctypes.c_int()
        width, height, border, depth = (ctypes.c_uint() for _ in range(4))
        if not self.lib.XGetGeometry(self.display, active, ctypes.byref(root), ctypes.byref(x),
                ctypes.byref(y), ctypes.byref(width), ctypes.byref(height),
                ctypes.byref(border), ctypes.byref(depth)):
            raise DesktopUnavailable("Foreground application geometry is unavailable")
        child = ctypes.c_ulong()
        if not self.lib.XTranslateCoordinates(self.display, active, self.root, 0, 0,
                ctypes.byref(x), ctypes.byref(y), ctypes.byref(child)):
            raise DesktopUnavailable("Foreground application is on another X11 screen")
        return {"id": str(active), "x": x.value, "y": y.value,
                "width": width.value, "height": height.value}

    def pointer(self, payload: dict[str, Any]) -> dict[str, Any]:
        window, action = payload.get("window"), payload.get("action")
        x, y, button = payload.get("x"), payload.get("y"), payload.get("button")
        if (not isinstance(window, dict) or set(window) != {"id", "x", "y", "width", "height"}
                or not isinstance(window["id"], str) or not re.fullmatch(r"[1-9][0-9]{0,19}", window["id"])
                or any(type(window[key]) is not int for key in ("x", "y", "width", "height"))
                or not isinstance(action, str) or action not in {"move", "click"}
                or type(x) is not int or type(y) is not int or type(button) is not int
                or button not in {1, 3} or not _within({"x": x, "y": y, "width": 1, "height": 1}, window)):
            raise DesktopUnavailable("Invalid bounded native pointer operation")
        # Keep window/focus changes from another X11 client outside this tiny
        # transaction. If the child times out, its disconnection releases this
        # server grab; the controller never retains a global desktop lock.
        self.lib.XGrabServer(self.display)
        try:
            if self.foreground() != window:
                raise DesktopUnavailable("Foreground application changed before native input")
            root, child, mask = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_uint()
            coords = [ctypes.c_int() for _ in range(4)]
            present = self.lib.XQueryPointer(self.display, self.root, ctypes.byref(root),
                ctypes.byref(child), *(ctypes.byref(value) for value in coords), ctypes.byref(mask))
            if not present or mask.value & (0x1f00 | 0x4d):
                raise DesktopUnavailable("Release held mouse buttons and modifiers before input")
            self.lib.XWarpPointer(self.display, 0, 0, 0, 0, 0, 0, x, y)
            if action == "click":
                for event_type, event_mask in ((4, 1 << 2), (5, 1 << 3)):
                    event = _Event()
                    event.button = _ButtonEvent(type=event_type, display=self.display,
                        window=int(window["id"]), root=self.root, x=x - window["x"],
                        y=y - window["y"], x_root=x, y_root=y,
                        state=(1 << (button + 7)) if event_type == 5 else 0,
                        button=button, same_screen=True)
                    if not self.lib.XSendEvent(self.display, int(window["id"]),
                                              False, event_mask, ctypes.byref(event)):
                        raise DesktopUnavailable("The scoped application event could not be sent")
            self.lib.XSync(self.display, False)
            return {"status": "sent"}
        finally:
            self.lib.XUngrabServer(self.display)
            self.lib.XFlush(self.display)


def _native_main() -> int:
    if len(sys.argv) != 4 or sys.argv[1] != "--native-x11" or len(sys.argv[3]) > 4096:
        return 2
    connection = None
    try:
        payload = json.loads(sys.argv[3])
        if not isinstance(payload, dict):
            return 2
        connection = _NativeX11()
        if sys.argv[2] == "foreground" and not payload:
            result = connection.foreground()
        elif sys.argv[2] == "pointer":
            result = connection.pointer(payload)
        else:
            return 2
        print(json.dumps(result), flush=True)
        return 0
    except (ValueError, OSError, AttributeError) as exc:
        print(str(exc)[:200], file=sys.stderr)
        return 2
    finally:
        if connection is not None:
            connection.close()


class DesktopController:
    """Default-off in-memory desktop grants with one exclusive local lease.

    `authorize` must check that the native role/session pair is currently live.
    `audit` should be the project's append-only Ledger.record method. A missing
    authorizer or audit sink disables grants. Browser/owner authorization belongs
    at the existing loopback HTTP/CSRF boundary, before calling start/revoke.
    """

    def __init__(self, *, authorize: Callable[[str, str], bool] | None = None,
                 audit: Callable[[str, str, dict[str, Any]], None] | None = None,
                 adapter: DesktopAdapter | None = None,
                 monotonic: Callable[[], float] = time.monotonic,
                 wallclock: Callable[[], float] = time.time) -> None:
        self.adapter = adapter if adapter is not None else X11DesktopAdapter()
        self.authorize = authorize
        self.audit = audit
        self.monotonic = monotonic
        self.wallclock = wallclock
        self.lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._closed = False

    def capabilities(self) -> dict[str, Any]:
        """Observe monitor capability without capturing pixels or enabling input."""
        with self.lock:
            self._expire()
            result = dict(self.adapter.capabilities())
            result.update({"enabled": False, "monitors": [], "default_mode": "safe",
                           "max_session_seconds": MAX_SESSION_SECONDS,
                           "max_observation_seconds": OBSERVATION_SECONDS,
                           "pointer_actions": ["move", "click"], "buttons": [1, 3]})
            if result.get("available"):
                try:
                    result["monitors"] = self.adapter.monitors()
                except (ValueError, OSError) as exc:
                    result.update(available=False, input_available=False, reason=str(exc))
            result["enabled"] = any(row["status"] == "active" for row in self._sessions.values())
            return result

    @staticmethod
    def _public(row: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy({key: value for key, value in row.items() if not key.startswith("_")})

    def _event(self, kind: str, row: dict[str, Any], payload: dict[str, Any]) -> None:
        if self.audit is None:
            raise DesktopUnavailable("Desktop grants require an append-only audit sink")
        try:
            self.audit("desktop." + kind, row["id"], {
                "role_id": row["role_id"], "worker_session_id": row["worker_session_id"],
                "mode": row["mode"], "monitor_id": row["monitor"]["id"], **payload})
        except Exception as exc:
            raise DesktopUnavailable("Desktop audit recording is unavailable") from exc

    def _revoke(self, row: dict[str, Any], reason: str) -> None:
        if row["status"] != "active":
            return
        # Revocation must succeed even when the audit store is failing.
        row.update(status="revoked", reason=reason, stopped_at=_stamp(self.wallclock()))
        row["_capability"] = ""
        row["_frame_id"] = None
        if row.get("_lease_fd") is not None:
            os.close(row["_lease_fd"])
            row["_lease_fd"] = None
        if row.get("_expiry_timer") is not None:
            row["_expiry_timer"].cancel()
        self._event("revoked", row, {"reason": reason})

    def _timer_expire(self) -> None:
        with self.lock:
            try:
                self._expire()
            except DesktopUnavailable:
                # State and the OS lease were revoked before recording failed.
                pass

    def _expire(self) -> None:
        for row in self._sessions.values():
            if row["status"] == "active" and self.monotonic() >= row["_deadline"]:
                self._revoke(row, "expired")

    def snapshot(self) -> dict[str, Any]:
        """Return public grant state; capabilities and frame bytes are never listed."""
        with self.lock:
            self._expire()
            return {"enabled": any(row["status"] == "active" for row in self._sessions.values()),
                    "sessions": [self._public(row) for row in self._sessions.values()]}

    def start(self, *, monitor_id: str, role_id: str, worker_session_id: str,
              mode: str = "safe", owner_consent: bool = False,
              duration_seconds: int = 300) -> dict[str, Any]:
        """Create one owner-consented grant and return its secret exactly once."""
        with self.lock:
            self._expire()
            if self._closed:
                raise DesktopUnavailable("Desktop controller is closed")
            if owner_consent is not True:
                raise ValueError("Explicit owner consent is required for desktop access")
            if not isinstance(mode, str) or mode not in {"safe", "full-send"}:
                raise ValueError("Choose safe or full-send desktop mode")
            if type(duration_seconds) is not int or not 15 <= duration_seconds <= MAX_SESSION_SECONDS:
                raise ValueError("Choose a desktop expiry between 15 and 600 seconds")
            for value in (role_id, worker_session_id):
                if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
                    raise ValueError("Choose a valid authenticated role and worker session")
            if self.authorize is None or self.authorize(role_id, worker_session_id) is not True:
                raise ValueError("Desktop access requires a live authenticated role session")
            if self.audit is None:
                raise DesktopUnavailable("Desktop grants require an append-only audit sink")
            if any(row["status"] == "active" for row in self._sessions.values()):
                raise ValueError("Stop the current desktop session before granting another")
            status = self.adapter.capabilities()
            if not status.get("available"):
                raise DesktopUnavailable(status.get("reason") or "Desktop observation unavailable")
            monitors = self.adapter.monitors()
            selected = next((dict(row) for row in monitors if row["id"] == monitor_id), None)
            if selected is None:
                raise ValueError("Choose an active monitor explicitly")
            window = None
            if mode == "full-send":
                if not status.get("input_available"):
                    raise DesktopUnavailable("Bounded pointer input is unavailable on this desktop")
                if any(_overlap(selected, row) for row in monitors if row["id"] != monitor_id):
                    raise DesktopUnavailable("Overlapping or mirrored monitors cannot isolate pointer input")
            now = self.wallclock()
            token = secrets.token_urlsafe(32)
            row = {"id": str(uuid.uuid4()), "role_id": role_id,
                   "worker_session_id": worker_session_id, "mode": mode,
                   "monitor": selected, "status": "active", "started_at": _stamp(now),
                   "expires_at": _stamp(now + duration_seconds),
                   "input_available": mode == "full-send", "window_bound": False,
                   "captures": 0, "pointer_actions": 0,
                   "_capability": token, "_deadline": self.monotonic() + duration_seconds,
                   "_layout": _fingerprint(monitors), "_window": window,
                   "_last_capture": None, "_last_pointer": None, "_frame_id": None}
            row["_lease_fd"] = None
            if mode == "full-send" and isinstance(self.adapter, X11DesktopAdapter):
                row["_lease_fd"] = _input_lease(self.adapter.display)
            try:
                self._event("granted", row, {"owner_consent": True, "expires_at": row["expires_at"],
                                             "monitor": selected, "window_id": window["id"] if window else None})
            except BaseException:
                if row["_lease_fd"] is not None:
                    os.close(row["_lease_fd"])
                raise
            # Retain bounded recent state without persisting grant secrets.
            if len(self._sessions) >= 32:
                self._sessions.pop(next(iter(self._sessions)))
            self._sessions[row["id"]] = row
            if row["_lease_fd"] is not None:
                timer = threading.Timer(duration_seconds + 0.01, self._timer_expire)
                timer.daemon = True
                row["_expiry_timer"] = timer
                timer.start()
            return {**self._public(row), "capability": token}

    def _session(self, session_id: str, capability: str, role_id: str,
                 worker_session_id: str) -> dict[str, Any]:
        row = self._sessions.get(session_id) if isinstance(session_id, str) else None
        if (row is None or not isinstance(capability, str) or not 20 <= len(capability) <= 256
                or not capability.isascii()
                or not secrets.compare_digest(row["_capability"], capability)
                or row["role_id"] != role_id or row["worker_session_id"] != worker_session_id):
            raise ValueError("Invalid desktop session capability or authenticated identity")
        if row["status"] != "active":
            raise ValueError("Desktop session has been revoked")
        if self.monotonic() >= row["_deadline"]:
            self._revoke(row, "expired")
            raise ValueError("Desktop session expired")
        if self.authorize is None or self.authorize(role_id, worker_session_id) is not True:
            self._revoke(row, "worker_session_ended")
            raise ValueError("Desktop worker session is no longer authenticated")
        try:
            monitors = self.adapter.monitors()
            if _fingerprint(monitors) != row["_layout"]:
                raise DesktopUnavailable("Monitor layout changed; request a new desktop grant")
        except (ValueError, OSError):
            self._revoke(row, "monitor_layout_unavailable_or_changed")
            raise
        return row

    def capture(self, session_id: str, capability: str, role_id: str,
                worker_session_id: str) -> dict[str, Any]:
        """Capture a role-bound observation; never write screenshots to the checkout."""
        with self.lock:
            row = self._session(session_id, capability, role_id, worker_session_id)
            now = self.monotonic()
            if row["captures"] >= MAX_CAPTURES:
                self._revoke(row, "capture_limit")
                raise ValueError("Desktop observation limit reached")
            if row["_last_capture"] is not None and now - row["_last_capture"] < 0.5:
                raise ValueError("Wait briefly before another desktop observation")
            self._event("capture_requested", row, {"sequence": row["captures"] + 1})
            try:
                data = self.adapter.capture(row["monitor"])
                width, height = _png_dimensions(data, row["monitor"])
                # A display reconfiguration during capture also invalidates it.
                self._session(session_id, capability, role_id, worker_session_id)
            except (ValueError, OSError):
                self._revoke(row, "capture_failed")
                raise
            row["captures"] += 1
            row["_last_capture"] = self.monotonic()
            row["_frame_id"] = secrets.token_urlsafe(18)
            digest = hashlib.sha256(data).hexdigest()
            input_ready = False
            input_reason = "Safe mode permits observation only"
            if row["mode"] == "full-send":
                try:
                    foreground = self.adapter.foreground()
                    if not _within(foreground, row["monitor"]):
                        raise DesktopUnavailable("Focus the target application wholly inside the selected monitor and capture again")
                    if row["_window"] is None:
                        self._event("window_bound", row, {"window_id": foreground["id"],
                                                          "bounds": foreground})
                        row["_window"] = dict(foreground)
                        row["window_bound"] = True
                    if foreground != row["_window"]:
                        raise DesktopUnavailable("The pinned application changed; request a new desktop grant")
                    input_ready, input_reason = True, None
                except (ValueError, OSError) as exc:
                    input_reason = str(exc)
            self._event("captured", row, {"sha256": digest, "width": width, "height": height,
                                          "sequence": row["captures"]})
            return {"session_id": row["id"], "frame_id": row["_frame_id"],
                    "mime_type": "image/png", "data": base64.b64encode(data).decode("ascii"),
                    "width": width, "height": height, "monitor": dict(row["monitor"]),
                    "captured_at": _stamp(self.wallclock()), "sha256": digest,
                    "input_ready": input_ready, "input_reason": input_reason,
                    "input_bounds": ({"x": row["_window"]["x"] - row["monitor"]["x"],
                        "y": row["_window"]["y"] - row["monitor"]["y"],
                        "width": row["_window"]["width"], "height": row["_window"]["height"]}
                        if row["_window"] else None)}

    def pointer(self, session_id: str, capability: str, role_id: str,
                worker_session_id: str, *, frame_id: str, action: str,
                x: int, y: int, button: int = 1) -> dict[str, Any]:
        """Perform one observed pointer action at native monitor-relative pixels.

        `frame_id` is single-use and must be at most thirty seconds old. Map a
        scaled frame coordinate using floor(x * monitor.width / frame.width).
        The caller supplies no executable, window id, absolute coordinate, key,
        shortcut, text, repeat count, delay or arbitrary action sequence.
        """
        with self.lock:
            row = self._session(session_id, capability, role_id, worker_session_id)
            if row["mode"] != "full-send":
                raise ValueError("Safe desktop mode permits observation only")
            if (not isinstance(action, str) or action not in {"move", "click"}
                    or type(button) is not int or button not in {1, 3}):
                raise ValueError("Choose one pointer move or ordinary left/right click")
            if (type(x) is not int or type(y) is not int
                    or not 0 <= x < row["monitor"]["width"]
                    or not 0 <= y < row["monitor"]["height"]):
                raise ValueError("Pointer coordinates must stay inside the selected monitor")
            if (not isinstance(frame_id, str) or frame_id != row["_frame_id"]
                    or row["_last_capture"] is None
                    or self.monotonic() - row["_last_capture"] > OBSERVATION_SECONDS):
                raise ValueError("Capture a fresh desktop observation before this pointer action")
            absolute_x, absolute_y = x + row["monitor"]["x"], y + row["monitor"]["y"]
            if row["_window"] is None:
                raise ValueError("Focus the target application on the selected monitor and capture again before input")
            if not _within({"x": absolute_x, "y": absolute_y, "width": 1, "height": 1}, row["_window"]):
                raise ValueError("Pointer target must stay inside the pinned foreground application")
            if row["pointer_actions"] >= MAX_POINTER_ACTIONS:
                self._revoke(row, "pointer_limit")
                raise ValueError("Desktop pointer action limit reached")
            if row["_last_pointer"] is not None and self.monotonic() - row["_last_pointer"] < 0.15:
                raise ValueError("Wait briefly before another pointer action")
            try:
                if self.adapter.foreground() != row["_window"]:
                    raise DesktopUnavailable("Foreground application changed; request a new desktop grant")
                self._event("pointer_requested", row, {"action": action, "x": x, "y": y,
                                                        "button": button, "frame_id": frame_id})
                if self.monotonic() >= row["_deadline"]:
                    raise DesktopUnavailable("Desktop session expired before pointer input")
                if self.monotonic() - row["_last_capture"] > OBSERVATION_SECONDS:
                    raise DesktopUnavailable("Desktop observation expired before pointer input")
                # Consume before touching the host. Partial failures cannot be
                # replayed with a previous image or silently retried.
                row["_frame_id"] = None
                self.adapter.pointer(row["_window"], action, absolute_x, absolute_y, button)
            except (ValueError, OSError):
                self._revoke(row, "pointer_failed_or_foreground_changed")
                raise
            row["pointer_actions"] += 1
            row["_last_pointer"] = self.monotonic()
            self._event("pointer_completed", row, {"action": action, "x": x, "y": y, "button": button})
            return {"session_id": row["id"], "action": action, "x": x, "y": y,
                    "button": button, "status": "sent", "application_result_verified": False}

    def revoke(self, session_id: str, reason: str = "owner") -> dict[str, Any]:
        """Stop an owner-selected session without moving the physical pointer."""
        with self.lock:
            row = self._sessions.get(session_id) if isinstance(session_id, str) else None
            if row is None:
                raise ValueError("Unknown desktop session")
            if (not isinstance(reason, str)
                    or reason not in {"owner", "worker_session_ended", "controller_stopped"}):
                raise ValueError("Unknown desktop revocation reason")
            self._revoke(row, reason)
            return self._public(row)

    def close(self) -> None:
        """Permanently stop this controller's grants; no desktop process is owned."""
        with self.lock:
            self._closed = True
            for row in self._sessions.values():
                if row["status"] == "active":
                    self._revoke(row, "controller_stopped")


if __name__ == "__main__":
    raise SystemExit(_native_main())
