"""A small stdio client for the supported Codex App Server protocol."""

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any

from . import __version__


class CodexRPC:
    """Own one app-server process without modifying global configuration."""

    def __init__(self, executable: str, notify: Callable[[str, dict], None],
                 startup_timeout: float = 30):
        binary = shutil.which(executable)
        if not binary:
            raise RuntimeError("Codex executable was not found. Install Codex and sign in on the host.")
        self.process = subprocess.Popen(
            [binary, "app-server", "--listen", "stdio://",
             "-c", "agents.enabled=false", "-c", "features.shell_tool=false",
             "-c", "features.apps=false", "-c", "features.plugins=false",
             "-c", 'web_search="disabled"'],
            env={k: v for k, v in os.environ.items()
                 if not (k.startswith(("OI_SYSTEM_", "OI_TARGET_")) and k.endswith("_TOKEN"))},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", bufsize=1,
        )
        self.notify = notify
        self.pending: dict[int, queue.Queue] = {}
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.serial = 0
        self.closed = False
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self.request("initialize", {"clientInfo": {
                "name": "orchestration_interface", "title": "Orchestration Interface", "version": __version__
            }}, timeout=startup_timeout)
            self._send({"method": "initialized"})
        except Exception:
            self.close(timeout=.2)
            raise

    def _send(self, message: dict) -> None:
        with self.write_lock:
            if self.closed or self.process.poll() is not None:
                raise RuntimeError("Codex connection closed")
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()

    def _read(self) -> None:
        try:
            while line := self.process.stdout.readline(4 * 1024 * 1024):
                if not line.endswith("\n"):
                    raise RuntimeError("Codex protocol message exceeded the size limit")
                message = json.loads(line)
                if "id" in message and "method" not in message:
                    with self.lock:
                        receiver = self.pending.get(message["id"])
                    if receiver:
                        receiver.put(message)
                elif "id" in message:
                    # This planning-only client cannot approve tools or answer elicitation.
                    self._send({"id": message["id"], "error": {
                        "code": -32601, "message": "Interactive tool approval is unavailable in planning mode"
                    }})
                else:
                    self.notify(message.get("method", ""), message.get("params", {}))
        except (OSError, ValueError, RuntimeError):
            pass
        finally:
            with self.lock:
                for receiver in self.pending.values():
                    receiver.put({"error": {"message": "Codex connection ended"}})
            self.notify("connection/closed", {})

    def request(self, method: str, params: dict, timeout: float = 30) -> dict:
        """Send one request and wait for its correlated response."""
        with self.lock:
            self.serial += 1
            request_id = self.serial
            receiver: queue.Queue = queue.Queue()
            self.pending[request_id] = receiver
        try:
            self._send({"id": request_id, "method": method, "params": params})
            try:
                reply = receiver.get(timeout=timeout)
            except queue.Empty as exc:
                raise RuntimeError(f"Codex {method} timed out") from exc
            if "error" in reply:
                raise RuntimeError(str(reply["error"].get("message", "Codex request failed"))[:600])
            return reply.get("result", {})
        finally:
            with self.lock:
                self.pending.pop(request_id, None)

    def models(self, timeout: float = 30) -> list[dict[str, Any]]:
        """Enumerate model metadata without starting an inference turn."""
        models, cursor = [], None
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Codex model listing timed out")
            result = self.request("model/list", {"limit": 100, "cursor": cursor, "includeHidden": True},
                                  timeout=remaining)
            models.extend(result.get("data", []))
            cursor = result.get("nextCursor")
            if not cursor:
                return models

    def close(self, timeout: float = 3) -> None:
        """Stop only the app-server process owned by this client."""
        if self.closed:
            return
        self.closed = True
        if self.process.stdin:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=max(timeout, 0.1))
        self.reader.join(timeout=min(timeout, 1))
        if self.process.stdout:
            self.process.stdout.close()
