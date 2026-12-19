"""Bounded real Chromium checks with a fresh profile and no external packages."""

import base64
import contextlib
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

MAX_MESSAGE = 16 * 1024 * 1024
READINESS_SECONDS = 12


class Browser:
    """Own a fresh browser and one local DevTools session; never attach to a user."""

    def __init__(self, directory: Path, seconds: float = 45, *, headless: bool = True) -> None:
        if (type(headless) is not bool or type(seconds) not in {int, float}
                or not 0 < seconds <= 7200):
            raise ValueError("Choose a browser mode and a positive deadline of at most two hours")
        self.directory = directory
        self.headless = headless
        self.deadline = time.monotonic() + seconds
        self.process = None
        self.socket = None
        self.sequence = 0
        self.session = None
        self.errors = []
        executable = next((shutil.which(name, path=os.defpath) for name in
                           ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")
                           if shutil.which(name, path=os.defpath)), None)
        if not executable:
            raise ValueError("Install Chromium to qualify a visible interface change")
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.profile = Path(tempfile.mkdtemp(prefix="browser-profile-", dir=directory))
        # Chromium places its singleton Unix socket under TMPDIR. Session paths
        # can exceed the kernel socket-name bound; only this owned socket area
        # uses a short runtime path. Profiles, caches and evidence stay above.
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
        if not runtime.is_dir() or len(str(runtime)) > 50:
            runtime = Path("/tmp")
        self.socket_area = Path(tempfile.mkdtemp(prefix="oi-browser-", dir=runtime))
        self.log = (directory / "chromium.private.log").open("wb")
        try:
            self.process = subprocess.Popen([executable, *(["--headless=new"] if headless else ["--new-window"]), "--no-first-run",
                "--no-default-browser-check", "--disable-background-networking", "--disable-extensions",
                "--disable-component-update", "--disable-sync", *(["--hide-scrollbars"] if headless else []), "--mute-audio",
                "--window-size=1440,1000",
                "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
                "--user-data-dir=" + str(self.profile), "about:blank"],
                stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, start_new_session=True,
                env={**os.environ, "TMPDIR": str(self.socket_area)})
            active = self.profile / "DevToolsActivePort"
            while not active.is_file():
                if self.process.poll() is not None:
                    raise ValueError("Chromium did not start; inspect its private diagnostic log")
                self.remaining()
                time.sleep(.05)
            lines = active.read_text().splitlines()
            self.socket = socket.create_connection(("127.0.0.1", int(lines[0])), timeout=self.remaining())
            key = base64.b64encode(secrets.token_bytes(16)).decode()
            path = lines[1]
            if not path.startswith("/devtools/browser/") or "\r" in path or "\n" in path:
                raise ValueError("Unexpected local browser debugging address")
            request = (f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{lines[0]}\r\nUpgrade: websocket\r\n"
                       f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
            self.socket.sendall(request.encode())
            header = bytearray()
            while not header.endswith(b"\r\n\r\n"):
                header.extend(self._exact(1))
                if len(header) > 8192:
                    raise ValueError("Browser debugging handshake exceeded its limit")
            expected = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            fields = {name.lower(): value for name, value in
                      (line.split(b":", 1) for line in bytes(header).split(b"\r\n")[1:] if b":" in line)}
            if not bytes(header).startswith(b"HTTP/1.1 101") or fields.get(b"sec-websocket-accept", b"").strip() != expected:
                raise ValueError("Chromium debugging handshake failed")
            target = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
            self.session = self.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
            self.call("Page.enable")
            self.call("Runtime.enable")
        except BaseException:
            self.close()
            raise

    def remaining(self) -> float:
        """Apply one wall-clock ceiling to startup, navigation and every command."""
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Browser qualification reached its deadline")
        return min(remaining, 15)

    def _exact(self, length: int) -> bytes:
        result = bytearray()
        self.socket.settimeout(self.remaining())
        while len(result) < length:
            piece = self.socket.recv(length - len(result))
            if not piece:
                raise ValueError("Chromium debugging connection closed")
            result.extend(piece)
        return bytes(result)

    def _send(self, body: bytes, opcode: int = 1) -> None:
        mask = secrets.token_bytes(4)
        length = len(body)
        header = bytes([0x80 | opcode, 0x80 | length]) if length < 126 else (
            bytes([0x80 | opcode, 0x80 | 126]) + struct.pack("!H", length) if length <= 65535 else
            bytes([0x80 | opcode, 0x80 | 127]) + struct.pack("!Q", length))
        self.socket.settimeout(self.remaining())
        self.socket.sendall(header + mask + bytes(value ^ mask[index % 4] for index, value in enumerate(body)))

    def _receive(self) -> dict:
        fragments = bytearray()
        while True:
            first, second = self._exact(2)
            length = second & 127
            if length == 126:
                length = struct.unpack("!H", self._exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._exact(8))[0]
            if length > MAX_MESSAGE or len(fragments) + length > MAX_MESSAGE:
                raise ValueError("Chromium debugging reply exceeded its bound")
            mask = self._exact(4) if second & 128 else None
            body = self._exact(length)
            if mask:
                body = bytes(value ^ mask[index % 4] for index, value in enumerate(body))
            opcode = first & 15
            if opcode == 8:
                raise ValueError("Chromium debugging session closed")
            if opcode == 9:
                self._send(body, 10)
                continue
            if opcode == 10:
                continue
            if opcode not in {0, 1}:
                raise ValueError("Unexpected Chromium debugging frame")
            fragments.extend(body)
            if first & 0x80:
                return json.loads(fragments)

    def call(self, method: str, params: dict | None = None) -> dict:
        """Send one command and retain actual JavaScript exception events."""
        self.sequence += 1
        identity = self.sequence
        payload = {"id": identity, "method": method, "params": params or {}}
        if self.session:
            payload["sessionId"] = self.session
        self._send(json.dumps(payload).encode())
        while True:
            reply = self._receive()
            if reply.get("method") == "Runtime.exceptionThrown":
                details = reply.get("params", {}).get("exceptionDetails", {})
                self.errors.append((details.get("exception", {}).get("description") or details.get("text", "JavaScript exception"))[:1000])
            if reply.get("id") != identity:
                continue
            if "error" in reply:
                raise ValueError("Chromium command failed: " + method)
            return reply.get("result", {})

    def evaluate(self, expression: str) -> object:
        """Evaluate only controller-owned inspection code in the fresh browser."""
        reply = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
        if reply.get("exceptionDetails"):
            raise ValueError("Browser inspection script failed")
        return reply.get("result", {}).get("value")

    def close(self, *, preserve_profile: bool = False) -> None:
        """Close only the browser process group and temporary profile we created."""
        if self.socket:
            self.socket.close()
            self.socket = None
        if self.process and self.process.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=3)
        if getattr(self, "log", None):
            self.log.close()
        if getattr(self, "profile", None) and not preserve_profile:
            shutil.rmtree(self.profile, ignore_errors=True)
        if getattr(self, "socket_area", None):
            shutil.rmtree(self.socket_area, ignore_errors=True)


INSPECT = r"""(() => {
  const prompt = document.querySelector('#prompt'), send = document.querySelector('#send');
  const visible = e => {
    if (!e || !(e.offsetWidth || e.offsetHeight || e.getClientRects().length)) return false;
    for (let parent = e; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      if (style.display === 'none' || ['hidden','collapse'].includes(style.visibility) || Number(style.opacity) <= .01) return false;
    }
    const rect = e.getBoundingClientRect();
    return rect.right > 0 && rect.bottom > 0 && rect.left < innerWidth && rect.top < innerHeight;
  };
  const colors = new Set();
  for (const element of [document.documentElement, document.body, ...document.querySelectorAll('body *')].slice(0, 1500)) {
    if (!visible(element)) continue;
    const style = getComputedStyle(element);
    for (const property of ['color', 'backgroundColor', 'borderTopColor']) colors.add(style[property]);
  }
  return {title: document.title, ready: document.readyState, documentTimeOrigin: performance.timeOrigin,
    width: innerWidth, height: innerHeight,
    overflow: document.documentElement.scrollWidth > innerWidth + 1,
    prompt: visible(prompt), send: visible(send), nestedFrames: document.querySelectorAll('iframe[src]').length,
    preview: document.querySelector('meta[name="oi-preview"]')?.content === 'true',
    revision: document.querySelector('meta[name="oi-revision"]')?.content || null,
    colors: [...colors].slice(0, 100)};
})()"""


def _requested_checks(browser: Browser, state: dict, checks: list[dict]) -> list[dict]:
    """Read explicit acceptance conditions without changing application state."""
    results = []
    for check in checks:
        kind = check.get("kind")
        if kind in {"selector", "text"}:
            selector = check.get("selector")
            if not isinstance(selector, str) or not 1 <= len(selector) <= 240:
                raise ValueError("Use a bounded CSS selector for the browser check")
            expression = "document.querySelector(" + json.dumps(selector) + ")"
            if kind == "selector":
                actual = browser.evaluate("Boolean(" + expression + ")")
            else:
                text = check.get("contains")
                if not isinstance(text, str) or not 1 <= len(text) <= 1000:
                    raise ValueError("Use a bounded text expectation")
                actual = browser.evaluate("Boolean(" + expression + "?.textContent.includes(" + json.dumps(text) + "))")
        elif kind == "color":
            value = check.get("value")
            if not isinstance(value, str) or len(value) > 40:
                raise ValueError("Use a bounded CSS color expectation")
            if browser.evaluate("CSS.supports('color'," + json.dumps(value) + ")") is not True:
                raise ValueError("Requested browser color is invalid")
            normalized = browser.evaluate("(() => { const e=document.createElement('span'); e.style.color=" + json.dumps(value) + "; document.body.append(e); const c=getComputedStyle(e).color; e.remove(); return c; })()")
            actual = normalized in state["colors"]
        else:
            raise ValueError("Unknown browser acceptance check")
        results.append({"id": "requested_" + kind, "width": state["width"],
                        "passed": actual is True, "expectation": check})
    return results


def browser_check(url: str, artifacts: Path, checks: list[dict] | None = None) -> dict:
    """Check the actual page at two sizes, retaining screenshots and honest failure."""
    target = urlsplit(url)
    if (target.scheme != "http" or target.hostname not in {"localhost", "127.0.0.1"}
            or not target.port or target.username or target.password):
        raise ValueError("Browser checks require an explicit local installation URL")
    artifacts = Path(artifacts)
    artifacts.mkdir(parents=True, mode=0o700, exist_ok=True)
    report = {"passed": False, "url": url, "viewports": [], "checks": [], "errors": [],
              "screenshots": [], "mutations_performed": False, "browser": "Chromium", "checked_at": time.time()}
    browser = None
    try:
        browser = Browser(artifacts)
        for width, height in ((1440, 900), (390, 844)):
            browser.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                         "deviceScaleFactor": 1, "mobile": width < 600})
            previous_document = browser.evaluate("performance.timeOrigin")
            navigation = browser.call("Page.navigate", {"url": url})
            if navigation.get("errorText"):
                raise ValueError("The browser could not load the requested interface")
            deadline = min(browser.deadline, time.monotonic() + READINESS_SECONDS)
            while True:
                # Same-URL navigation initially leaves the prior document usable.
                # Its DOM cannot qualify the next viewport's actual page load.
                try:
                    state = browser.evaluate(INSPECT)
                except ValueError:
                    state = None  # A navigation may replace its execution context.
                if (isinstance(state, dict) and state.get("documentTimeOrigin") != previous_document
                        and state.get("ready") == "complete"
                        and ((state.get("prompt") and state.get("send")) or state.get("overflow"))):
                    break
                if time.monotonic() >= deadline:
                    raise ValueError("The conversation did not become usable in the browser")
                time.sleep(.1)
            while True:
                state = browser.evaluate(INSPECT)
                requested = _requested_checks(browser, state, checks or [])
                if (state["overflow"] or browser.errors or
                        all(check["passed"] for check in requested) or time.monotonic() >= deadline):
                    break
                time.sleep(.1)
            state["overflow"] = state["overflow"] or state["width"] > width + 1
            screenshot = artifacts / f"interface-{width}.png"
            screenshot.write_bytes(base64.b64decode(browser.call("Page.captureScreenshot", {"format": "png"})["data"], validate=True))
            report["screenshots"].append(str(screenshot))
            report["viewports"].append(state)
            for name, passed in (("conversation_visible", state["prompt"] and state["send"]),
                                 ("no_horizontal_overflow", not state["overflow"]),
                                 ("no_nested_live_interface", state["nestedFrames"] == 0)):
                report["checks"].append({"id": name, "width": width, "passed": bool(passed)})
            report["checks"].extend(requested)
        report["errors"] = list(browser.errors)
        report["checks"].append({"id": "no_javascript_exceptions", "passed": not browser.errors})
        report["passed"] = all(check["passed"] for check in report["checks"])
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)[:600]
    finally:
        if browser:
            browser.close()
        (artifacts / "browser-check.json").write_text(json.dumps(report, indent=2) + "\n")
    return report
