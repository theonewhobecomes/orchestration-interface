"""Desktop grants use fake adapters only; tests never read or drive a real desktop."""

import base64
import copy
import ctypes
import json
import os
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
import zlib
from unittest.mock import patch

from orchestration_interface.desktop import (
    MAX_FRAME_HEIGHT, MAX_FRAME_WIDTH, DesktopController,
    DesktopUnavailable, X11DesktopAdapter, _NativeX11, _Event, _input_lease, _run,
)


def png(width, height):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    pixels = b"\0" + bytes(width * 3)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(pixels * height)) + chunk(b"IEND", b""))


class FakeDesktop:
    def __init__(self):
        self.layout = [
            {"id": "left", "name": "left", "x": 0, "y": 0, "width": 1920,
             "height": 1080, "primary": True},
            {"id": "right", "name": "right", "x": 1920, "y": 0, "width": 1600,
             "height": 900, "primary": False},
        ]
        self.window = {"id": "42", "x": 1940, "y": 20, "width": 1000, "height": 750}
        self.actions = []
        self.capture_calls = []
        self.input_available = True
        self.available = True
        self.invalid_png = None
        self.reconfigure_during_capture = False

    def capabilities(self):
        return {"available": self.available, "input_available": self.input_available,
                "reason": None if self.available else "No local desktop", "backend": "fake"}

    def monitors(self):
        return copy.deepcopy(self.layout)

    def foreground(self):
        return dict(self.window)

    def capture(self, monitor):
        self.capture_calls.append(dict(monitor))
        if self.reconfigure_during_capture:
            self.layout[0]["width"] += 1
        scale = min(1, MAX_FRAME_WIDTH / monitor["width"], MAX_FRAME_HEIGHT / monitor["height"])
        return self.invalid_png if self.invalid_png is not None else png(
            round(monitor["width"] * scale), round(monitor["height"] * scale))

    def pointer(self, window, action, x, y, button):
        self.actions.append((dict(window), action, x, y, button))


class DesktopControllerTests(unittest.TestCase):
    def setUp(self):
        self.adapter = FakeDesktop()
        self.clock = 100.0
        self.events = []
        self.live = {("builder", "worker-1")}
        self.desktop = DesktopController(adapter=self.adapter,
            authorize=lambda role, session: (role, session) in self.live,
            audit=lambda kind, subject, payload: self.events.append((kind, subject, payload)),
            monotonic=lambda: self.clock, wallclock=lambda: 1_700_000_000 + self.clock)

    def start(self, **kw):
        return self.desktop.start(monitor_id="right", role_id="builder", worker_session_id="worker-1",
                                  owner_consent=True, **kw)

    def capture(self, grant):
        return self.desktop.capture(grant["id"], grant["capability"], "builder", "worker-1")

    def pointer(self, grant, frame, **kw):
        args = {"action": "click", "x": 30, "y": 30, "frame_id": frame["frame_id"], **kw}
        return self.desktop.pointer(grant["id"], grant["capability"], "builder", "worker-1", **args)

    def test_default_off_requires_consent_live_role_and_audit(self):
        self.assertFalse(self.desktop.snapshot()["enabled"])
        self.assertEqual(self.adapter.capture_calls, [])
        with self.assertRaisesRegex(ValueError, "consent"):
            self.desktop.start(monitor_id="right", role_id="builder", worker_session_id="worker-1")
        with self.assertRaisesRegex(ValueError, "authenticated"):
            DesktopController(adapter=self.adapter).start(monitor_id="right", role_id="builder",
                worker_session_id="worker-1", owner_consent=True)
        with self.assertRaisesRegex(ValueError, "audit"):
            DesktopController(adapter=self.adapter, authorize=lambda *_: True).start(
                monitor_id="right", role_id="builder", worker_session_id="worker-1", owner_consent=True)
        self.live.clear()
        with self.assertRaisesRegex(ValueError, "authenticated"):
            self.start()
        self.assertEqual(self.adapter.capture_calls, [])

    def test_explicit_monitor_modes_and_expiry_are_validated(self):
        for args in ({"monitor_id": "missing"}, {"mode": "root"}, {"mode": {}},
                     {"duration_seconds": True}, {"duration_seconds": 601}, {"duration_seconds": 0}):
            options = {"monitor_id": "right", "role_id": "builder", "worker_session_id": "worker-1",
                       "owner_consent": True, **args}
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.desktop.start(**options)

    def test_selected_scaled_frame_and_public_state_have_no_secrets(self):
        grant = self.start()
        frame = self.capture(grant)
        self.assertEqual(frame["monitor"]["id"], "right")
        self.assertEqual((frame["width"], frame["height"]), (1280, 720))
        self.assertEqual(self.adapter.capture_calls[0]["x"], 1920)
        self.assertTrue(base64.b64decode(frame["data"]).startswith(b"\x89PNG"))
        self.assertIn("desktop.captured", [event[0] for event in self.events])
        public = json.dumps(self.desktop.snapshot())
        self.assertNotIn(grant["capability"], public)
        self.assertNotIn(frame["data"], json.dumps(self.events))
        self.assertNotIn("capability", public)

    def test_return_values_cannot_mutate_internal_monitor_bounds(self):
        grant = self.start()
        grant["monitor"]["width"] = 999999
        self.desktop.snapshot()["sessions"][0]["monitor"]["x"] = -1
        frame = self.capture(grant)
        self.assertEqual(frame["monitor"]["width"], 1600)
        self.assertEqual(frame["monitor"]["x"], 1920)

    def test_capability_identity_and_session_are_all_required(self):
        grant = self.start()
        attempts = [(grant["id"], "x" * 43, "builder", "worker-1"),
                    (grant["id"], grant["capability"], "reviewer", "worker-1"),
                    (grant["id"], grant["capability"], "builder", "worker-2"),
                    ("another", grant["capability"], "builder", "worker-1")]
        for args in attempts:
            with self.assertRaisesRegex(ValueError, "capability"):
                self.desktop.capture(*args)
        self.assertEqual(self.adapter.capture_calls, [])
        self.capture(grant)

    def test_safe_mode_has_no_pointer_input(self):
        grant = self.start()
        frame = self.capture(grant)
        with self.assertRaisesRegex(ValueError, "observation only"):
            self.pointer(grant, frame)
        self.assertEqual(self.adapter.actions, [])

    def test_full_send_sends_one_relative_bounded_window_action(self):
        grant = self.start(mode="full-send")
        frame = self.capture(grant)
        receipt = self.pointer(grant, frame)
        self.assertEqual(self.adapter.actions, [(self.adapter.window, "click", 1950, 30, 1)])
        self.assertEqual(receipt["status"], "sent")
        self.assertFalse(receipt["application_result_verified"])
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.pointer(grant, frame)
        self.assertEqual(len(self.adapter.actions), 1)

    def test_input_requires_fresh_frame_and_exact_frame_id(self):
        grant = self.start(mode="full-send")
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.pointer(grant, {"frame_id": "never-issued"})
        frame = self.capture(grant)
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.pointer(grant, {"frame_id": "wrong"})
        self.clock += 31
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.pointer(grant, frame)
        self.assertEqual(self.adapter.actions, [])

    def test_pointer_rejects_outside_monitor_window_and_other_actions(self):
        grant = self.start(mode="full-send")
        frame = self.capture(grant)
        for args in ({"x": -1}, {"x": 1600}, {"y": 900}, {"x": True}, {"x": 1.5},
                     {"x": 2, "y": 2}, {"action": "type"}, {"action": {}}, {"button": 2}, {"button": True}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.pointer(grant, frame, **args)
        self.assertEqual(self.adapter.actions, [])

    def test_full_send_refuses_cross_monitor_window_and_mirrored_layout(self):
        self.adapter.window["x"] = 1800
        grant = self.start(mode="full-send")
        frame = self.capture(grant)
        self.assertFalse(frame["input_ready"])
        self.assertIn("wholly inside", frame["input_reason"])
        with self.assertRaisesRegex(ValueError, "Focus the target"):
            self.pointer(grant, frame)
        self.desktop.revoke(grant["id"])
        self.adapter.window["x"] = 1940
        self.adapter.layout[0]["width"] = 2000
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            self.start(mode="full-send")

    def test_foreground_or_window_geometry_change_revokes_before_input(self):
        grant = self.start(mode="full-send")
        frame = self.capture(grant)
        self.adapter.window["id"] = "another-window"
        with self.assertRaisesRegex(ValueError, "Foreground"):
            self.pointer(grant, frame)
        self.assertEqual(self.adapter.actions, [])
        self.assertFalse(self.desktop.snapshot()["enabled"])

    def test_layout_changes_and_capture_time_reconfiguration_revoke(self):
        grant = self.start()
        self.adapter.layout[0]["height"] += 1
        with self.assertRaisesRegex(ValueError, "layout changed"):
            self.capture(grant)
        self.assertFalse(self.desktop.snapshot()["enabled"])
        self.assertEqual(self.adapter.capture_calls, [])
        grant = self.start()
        self.adapter.reconfigure_during_capture = True
        with self.assertRaisesRegex(ValueError, "layout changed"):
            self.capture(grant)
        self.assertFalse(self.desktop.snapshot()["enabled"])

    def test_expiry_stop_close_and_ended_worker_invalidate_grants(self):
        grant = self.start(duration_seconds=15)
        self.clock += 15
        with self.assertRaisesRegex(ValueError, "expired"):
            self.capture(grant)
        grant = self.start()
        self.live.clear()
        with self.assertRaisesRegex(ValueError, "authenticated"):
            self.capture(grant)
        self.live.add(("builder", "worker-1"))
        grant = self.start()
        self.desktop.revoke(grant["id"])
        with self.assertRaises(ValueError):
            self.capture(grant)
        self.start()
        self.desktop.close()
        self.assertFalse(self.desktop.snapshot()["enabled"])
        with self.assertRaisesRegex(ValueError, "closed"):
            self.start()

    def test_exclusive_lease_and_capture_rate_limit(self):
        grant = self.start()
        with self.assertRaisesRegex(ValueError, "Stop the current"):
            self.start()
        self.capture(grant)
        with self.assertRaisesRegex(ValueError, "Wait briefly"):
            self.capture(grant)
        self.clock += 0.5
        self.capture(grant)
        self.assertEqual(len(self.adapter.capture_calls), 2)

    def test_expiry_is_checked_again_after_slow_audit_before_input(self):
        grant = self.start(mode="full-send", duration_seconds=15)
        frame = self.capture(grant)
        original = self.desktop.audit

        def slow_audit(kind, subject, payload):
            original(kind, subject, payload)
            if kind == "desktop.pointer_requested":
                self.clock += 20

        self.desktop.audit = slow_audit
        with self.assertRaisesRegex(DesktopUnavailable, "expired"):
            self.pointer(grant, frame)
        self.assertEqual(self.adapter.actions, [])
        self.assertFalse(self.desktop.snapshot()["enabled"])

    def test_bad_png_or_wrong_capture_aspect_revokes(self):
        for data in (b"not a PNG", png(1279, 1), png(1281, 720)):
            with self.subTest(data_length=len(data)):
                grant = self.start()
                self.adapter.invalid_png = data
                with self.assertRaises(DesktopUnavailable):
                    self.capture(grant)
                self.assertFalse(self.desktop.snapshot()["enabled"])

    def test_audit_failure_prevents_grant_and_input_but_cannot_prevent_revocation(self):
        def failed(*_):
            raise OSError("fixture audit unavailable")
        original = self.desktop.audit
        self.desktop.audit = failed
        with self.assertRaisesRegex(ValueError, "audit"):
            self.start()
        self.assertFalse(self.desktop.snapshot()["enabled"])
        self.desktop.audit = original
        grant = self.start(mode="full-send")
        frame = self.capture(grant)
        self.desktop.audit = failed
        with self.assertRaisesRegex(ValueError, "audit"):
            self.pointer(grant, frame)
        self.assertEqual(self.adapter.actions, [])
        self.assertFalse(self.desktop.snapshot()["enabled"])

    def test_unavailable_backend_and_missing_input_are_honest(self):
        self.adapter.available = False
        self.assertFalse(self.desktop.capabilities()["available"])
        with self.assertRaisesRegex(ValueError, "No local desktop"):
            self.start()
        self.adapter.available = True
        self.adapter.input_available = False
        with self.assertRaisesRegex(ValueError, "pointer input"):
            self.start(mode="full-send")
        self.start()


class X11AdapterTests(unittest.TestCase):
    def adapter(self):
        with patch.dict(os.environ, {"DISPLAY": ":123", "XDG_SESSION_TYPE": "x11"}), \
                patch("orchestration_interface.desktop.ctypes.util.find_library", return_value=None), \
                patch("orchestration_interface.desktop._checked_helper", side_effect=lambda name: "/usr/bin/" + name):
            return X11DesktopAdapter()

    def test_remote_and_wayland_are_unavailable_without_running_helpers(self):
        adapter = self.adapter()
        for display, session in (("host:0", "x11"), (":0", "wayland"), ("", "")):
            adapter.display, adapter.session_type = display, session
            with self.subTest(display=display, session=session), patch("orchestration_interface.desktop._run") as run:
                self.assertFalse(adapter.capabilities()["available"])
                run.assert_not_called()

    def test_randr_parser_uses_exact_rectangles_and_rejects_ambiguous_layouts(self):
        adapter = self.adapter()
        sample = b"Monitors: 2\n 0: +*DP-0 1920/531x1080/299+0+0 DP-0\n 1: +HDMI-1 1600/500x900/280+1920+0 HDMI-1\n"
        with patch("orchestration_interface.desktop._run", return_value=sample):
            rows = adapter.monitors()
        self.assertEqual(rows[1]["x"], 1920)
        self.assertTrue(rows[0]["primary"])
        for invalid in (sample.replace(b"Monitors: 2", b"Monitors: 3"),
                        sample.replace(b"+1920+0", b"-1920+0"),
                        b"Monitors: 1\nunparsed content\n"):
            with patch("orchestration_interface.desktop._run", return_value=invalid), self.assertRaises(DesktopUnavailable):
                adapter.monitors()

    def test_capture_command_is_cropped_scaled_bounded_and_not_a_shell(self):
        adapter = self.adapter()
        adapter.helpers["ffmpeg"] = None
        monitor = FakeDesktop().layout[1]
        with patch("orchestration_interface.desktop._run", return_value=b"fixture") as run:
            self.assertEqual(adapter.capture(monitor), b"fixture")
        argv, env = run.call_args.args
        self.assertEqual(argv[argv.index("-crop") + 1], "1600x900+1920+0")
        self.assertEqual(argv[argv.index("-resize") + 1], "1280x800>")
        self.assertEqual(argv[-1], "png:-")
        self.assertEqual(env["DISPLAY"], ":123")
        self.assertIn("limit", run.call_args.kwargs)

    def test_ffmpeg_capture_addresses_only_chosen_rectangle(self):
        adapter = self.adapter()
        monitor = FakeDesktop().layout[1]
        with patch("orchestration_interface.desktop._run", return_value=b"fixture") as run:
            adapter.capture(monitor)
        argv, env = run.call_args.args
        self.assertEqual(argv[argv.index("-i") + 1], ":123+1920,0")
        self.assertEqual(argv[argv.index("-video_size") + 1], "1600x900")
        self.assertEqual(argv[argv.index("-vf") + 1], "scale=1280:720")
        self.assertIn("pipe:1", argv)

    def test_libx11_uses_only_fixed_isolated_child_operations(self):
        adapter = self.adapter()
        adapter.x11_library = "libX11.so.6"
        window = FakeDesktop().window
        with patch("orchestration_interface.desktop._run", return_value=json.dumps(window).encode()) as run:
            self.assertEqual(adapter.foreground(), window)
        argv, env = run.call_args.args
        self.assertEqual(argv[:2], [sys.executable, "-I"])
        self.assertEqual(argv[3:5], ["--native-x11", "foreground"])
        with patch("orchestration_interface.desktop._run", return_value=b'{"status":"sent"}') as run:
            adapter.pointer(window, "click", 1950, 30, 1)
        argv = run.call_args.args[0]
        self.assertEqual(argv[4], "pointer")
        self.assertEqual(json.loads(argv[5]), {"window": window, "action": "click", "x": 1950, "y": 30, "button": 1})

    @unittest.skipUnless(os.name == "posix", "Runtime leases require POSIX flock")
    def test_display_lease_is_exclusive_and_retains_stable_inode(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"XDG_RUNTIME_DIR": folder}):
            first = _input_lease(":789.0")
            inode = os.fstat(first).st_ino
            try:
                with self.assertRaisesRegex(DesktopUnavailable, "Another controller"):
                    _input_lease(":789.1")
            finally:
                os.close(first)
            second = _input_lease(":789")
            try:
                self.assertEqual(os.fstat(second).st_ino, inode)
            finally:
                os.close(second)

    def test_pointer_window_addressing_and_foreground_recheck(self):
        adapter = self.adapter()
        window = FakeDesktop().window
        with patch.object(adapter, "foreground", return_value=window), \
                patch.object(adapter, "_idle_pointer"), patch.object(adapter, "_xdotool") as run:
            adapter.pointer(window, "click", 1950, 30, 1)
        self.assertEqual(run.call_args_list[0].args, ("mousemove", "--sync", "1950", "30"))
        self.assertEqual(run.call_args_list[1].args, ("click", "--window", "42", "1"))
        with patch.object(adapter, "foreground", return_value={**window, "id": "99"}), \
                patch.object(adapter, "_xdotool") as run, self.assertRaises(DesktopUnavailable):
            adapter.pointer(window, "click", 1950, 30, 1)
        run.assert_not_called()

    def test_fixed_helper_runner_limits_output_time_and_propagates_failure(self):
        env = {"PATH": os.defpath}
        self.assertEqual(_run([sys.executable, "-c", "print('bounded')"], env), b"bounded\n")
        for code in ("print('x'*10000)", "raise SystemExit(2)"):
            with self.assertRaises(DesktopUnavailable):
                _run([sys.executable, "-c", code], env, limit=100)
        with patch("orchestration_interface.desktop.COMMAND_SECONDS", 0.05), self.assertRaisesRegex(DesktopUnavailable, "timed out"):
            _run([sys.executable, "-c", "import time; time.sleep(1)"], env)

    @unittest.skipUnless(os.name == "posix", "Process-group isolation is POSIX only")
    def test_helper_timeout_closes_a_descendant_left_by_an_exited_helper(self):
        # The helper exits before its child, which retains inherited pipes.
        # Timeout must kill that group even though the helper has already exited.
        code = ("import subprocess,sys; subprocess.Popen([sys.executable, '-c', "
                "'import time; time.sleep(20)'])")
        started = time.monotonic()
        with patch("orchestration_interface.desktop.COMMAND_SECONDS", 0.1), self.assertRaisesRegex(DesktopUnavailable, "timed out"):
            _run([sys.executable, "-c", code], {"PATH": os.defpath})
        self.assertLess(time.monotonic() - started, 1)


_XVFB = os.environ.get("OI_XVFB_TEST_BINARY") or shutil.which("Xvfb", path=os.defpath)


@unittest.skipUnless(_XVFB and shutil.which("xauth", path=os.defpath)
                     and shutil.which("ffmpeg", path=os.defpath)
                     and shutil.which("xrandr", path=os.defpath),
                     "Isolated Xvfb/xauth/ffmpeg/xrandr integration tools unavailable")
class IsolatedNativeDesktopTests(unittest.TestCase):
    """Only a new cookie-protected, TCP-disabled virtual display is ever touched."""

    def test_real_selected_frame_and_scoped_window_click_then_revocation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            number = next(number for number in range(200 + secrets.randbelow(500), 2000)
                          if not Path(f"/tmp/.X11-unix/X{number}").exists()
                          and not Path(f"/tmp/.X{number}-lock").exists())
            display = f":{number}"
            authority = root / "authority"
            authority.touch(mode=0o600)
            subprocess.run([shutil.which("xauth", path=os.defpath), "-f", str(authority),
                            "add", display, ".", secrets.token_hex(16)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
            with (root / "xvfb.log").open("wb") as log:
                server = subprocess.Popen([_XVFB, display, "-screen", "0", "800x600x24",
                    "-nolisten", "tcp", "-auth", str(authority), "-noreset"],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                try:
                    for _ in range(100):
                        if server.poll() is not None:
                            self.fail("Isolated Xvfb failed to start: " + (root / "xvfb.log").read_text()[:500])
                        if Path(f"/tmp/.X11-unix/X{number}").exists():
                            break
                        time.sleep(0.02)
                    else:
                        self.fail("Isolated Xvfb startup timed out")
                    with patch.dict(os.environ, {"DISPLAY": display, "XAUTHORITY": str(authority),
                                                "XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": "",
                                                "XDG_RUNTIME_DIR": str(root)}):
                        self._exercise_owned_display(root)
                finally:
                    server.terminate()
                    try:
                        server.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(timeout=3)

    def _exercise_owned_display(self, root):
        native = _NativeX11()
        controller = None
        try:
            library, display = native.lib, native.display
            library.XCreateSimpleWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
                ctypes.c_uint, ctypes.c_ulong, ctypes.c_ulong]
            library.XCreateSimpleWindow.restype = ctypes.c_ulong
            library.XMapWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            library.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
            library.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            library.XPending.argtypes, library.XPending.restype = [ctypes.c_void_p], ctypes.c_int
            library.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Event)]
            window = library.XCreateSimpleWindow(display, native.root, 30, 30, 240, 180, 0, 0, 0xc01020)
            other = library.XCreateSimpleWindow(display, native.root, 400, 30, 240, 180, 0, 0, 0x2040c0)
            for target in (window, other):
                library.XSelectInput(display, target, (1 << 2) | (1 << 3))
                library.XMapWindow(display, target)
            library.XSetInputFocus(display, window, 2, 0)
            library.XSync(display, False)
            events = []
            controller = DesktopController(authorize=lambda role, session: (role, session) == ("fixture", "native-1"),
                audit=lambda kind, subject, payload: events.append((kind, subject, payload)))
            caps = controller.capabilities()
            self.assertTrue(caps["available"], caps)
            self.assertTrue(caps["input_available"], caps)
            self.assertEqual(caps["capture_backend"], "ffmpeg")
            self.assertEqual(caps["input_backend"], "libX11")
            monitor = caps["monitors"][0]
            self.assertEqual((monitor["width"], monitor["height"]), (800, 600))
            grant = controller.start(monitor_id=monitor["id"], role_id="fixture", worker_session_id="native-1",
                                     owner_consent=True, mode="full-send", duration_seconds=30)
            self.assertFalse(grant["window_bound"])
            frame = controller.capture(grant["id"], grant["capability"], "fixture", "native-1")
            self.assertEqual((frame["width"], frame["height"]), (800, 600))
            self.assertTrue(frame["input_ready"], frame)
            png_path = root / "isolated-frame.png"
            png_path.write_bytes(base64.b64decode(frame["data"]))
            decoded = subprocess.run([shutil.which("ffmpeg", path=os.defpath), "-nostdin", "-loglevel", "error",
                "-i", str(png_path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=4).stdout
            self.assertEqual(decoded[(60 * 800 + 60) * 3:(60 * 800 + 60) * 3 + 3], b"\xc0\x10\x20")
            self.assertEqual(decoded[(60 * 800 + 420) * 3:(60 * 800 + 420) * 3 + 3], b"\x20\x40\xc0")
            with self.assertRaises(ValueError):
                controller.pointer(grant["id"], grant["capability"], "fixture", "native-1",
                                   frame_id=frame["frame_id"], action="click", x=420, y=60)
            result = controller.pointer(grant["id"], grant["capability"], "fixture", "native-1",
                                        frame_id=frame["frame_id"], action="click", x=60, y=60)
            self.assertEqual(result["status"], "sent")
            library.XSync(display, False)
            observed = []
            while library.XPending(display):
                event = _Event()
                library.XNextEvent(display, ctypes.byref(event))
                if event.button.type in {4, 5}:
                    observed.append({"type": event.button.type, "window": event.button.window,
                                     "x": event.button.x, "y": event.button.y, "button": event.button.button})
            self.assertEqual(observed, [
                {"type": 4, "window": window, "x": 30, "y": 30, "button": 1},
                {"type": 5, "window": window, "x": 30, "y": 30, "button": 1}])
            controller.revoke(grant["id"])
            with self.assertRaises(ValueError):
                controller.capture(grant["id"], grant["capability"], "fixture", "native-1")
            receipt = {"passed": True, "backend": "ffmpeg/libX11", "virtual_display_only": True,
                       "tcp_disabled": True, "cookie_authenticated": True,
                       "frame": {"width": frame["width"], "height": frame["height"], "sha256": frame["sha256"]},
                       "scoped_button_events": observed, "outside_window_rejected": True,
                       "revoked_capability_rejected": True, "audit_kinds": [row[0] for row in events]}
            if os.environ.get("OI_DESKTOP_TEST_RECEIPT"):
                path = Path(os.environ["OI_DESKTOP_TEST_RECEIPT"])
                with path.open("x") as stream:
                    json.dump(receipt, stream, indent=2)
        finally:
            if controller is not None:
                controller.close()
            native.close()


if __name__ == "__main__":
    unittest.main()
