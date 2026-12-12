"""Bind an explicit project role and owner request to one visible desktop action."""

import hashlib
import re
import threading
import time
import uuid
from typing import Any

from .codex import CodexRPC
from .coordination_native import NativeManagers, observed
from .desktop import DesktopController
from .rollcall import MODEL


class DesktopSessions:
    def __init__(self, workspace: Any):
        self.workspace = workspace
        self.native: NativeManagers = workspace.native_managers
        self.lock = threading.RLock()
        self.grant: dict | None = None
        self.controller = DesktopController(authorize=self.authorized, audit=workspace.ledger.record)

    def authorized(self, role: str, session: str) -> bool:
        grant = self.grant
        if not grant or grant["role"] != role or grant["worker"] != session or grant["cancel"].is_set():
            return False
        with self.workspace.ledger.connect() as db:
            row = db.execute("SELECT status,expires,role_id,session_id FROM coord_sessions WHERE id=?",
                             (grant["lease"].id,)).fetchone()
        return bool(row and row["status"] == "registered" and row["expires"] > time.time() and
                    row["role_id"] == role and row["session_id"] == session)

    def snapshot(self) -> dict:
        with self.lock:
            state = self.controller.snapshot()
            profile = self.grant["profile"] if self.grant else None
            return {**self.controller.capabilities(), "sessions": [
                {**r, "role_id": profile or r["role_id"], "monitor_id": r["monitor"]["id"]}
                for r in state["sessions"] if r["status"] == "active"]}

    def start(self, role_id: str, monitor_id: str, mode: str) -> dict:
        ws = self.workspace
        profile = ws.role(role_id)
        if (ws.director.executable == "/provider-disabled" or role_id in {"owner", "assessor"}
                or mode not in ("safe", "full-send") or profile["desktop"] == "off"
                or (mode == "full-send" and profile["desktop"] != mode)):
            raise ValueError("Enable this desktop mode in the selected agent's profile first")
        with self.lock:
            if self.controller.snapshot()["enabled"]:
                raise ValueError("Stop the current desktop session first")
            if self.grant:
                self._drop()
            caps = self.controller.capabilities()
            if not caps.get("available") or not any(m["id"] == monitor_id for m in caps["monitors"]):
                raise ValueError(caps.get("reason") or "Choose an available monitor")
            rpc = CodexRPC(ws.director.executable, lambda *_: None, startup_timeout=5)
            try:
                health = observed(rpc)
            finally:
                rpc.close(timeout=.2)
            worker = str(uuid.uuid4())
            team = profile["team_id"] or "execution"
            # Managers keep their existing project subscription. Desktop work has a distinct lease.
            lease_role = "desktop." + role_id if role_id.startswith("manager.") else role_id
            lease = ws.coordination.controller.register_worker(lease_role, worker, team, health, ttl_seconds=300)
            self.grant = {"role": lease_role, "profile": role_id, "team": team, "worker": worker,
                          "lease": lease, "cancel": threading.Event(), "requests": {}}
            try:
                opened = self.controller.start(monitor_id=monitor_id, role_id=lease_role, worker_session_id=worker,
                                               mode=mode, owner_consent=True, duration_seconds=300)
                self.grant.update(id=opened["id"], capability=opened.pop("capability"), mode=mode)
                return {**opened, "role_id": role_id, "monitor_id": monitor_id}
            except Exception:
                self._drop()
                raise

    def _drop(self) -> None:
        grant, self.grant = self.grant, None
        if grant:
            grant["cancel"].set()
            if grant.get("id"):
                self.controller.revoke(grant["id"])
            self.workspace.coordination.controller.revoke(grant["lease"])

    def stop(self, identifier: str) -> dict:
        with self.lock:
            self._current(identifier)
            self._drop()
        return {"stopped": True}

    def _current(self, identifier: str) -> dict:
        if not self.grant or not isinstance(identifier, str) or self.grant.get("id") != identifier:
            raise ValueError("Choose an active role-bound desktop session")
        return self.grant

    def frame(self, identifier: str) -> dict:
        with self.lock:
            g = self._current(identifier)
            frame = self.controller.capture(identifier, g["capability"], g["role"], g["worker"])
            return {**frame, "mime": frame["mime_type"]}

    def step(self, identifier: str, task: str, request_id: str) -> dict:
        if (not isinstance(task, str) or not 1 <= len(task.strip()) <= 600 or
                not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}", request_id)):
            raise ValueError("Supply one short desktop instruction and a unique request ID")
        digest = hashlib.sha256(task.encode()).hexdigest()
        with self.workspace.capacity() as available:
            if not available:
                raise ValueError("The project controller is handling another turn")
            with self.lock:
                g = self._current(identifier)
                previous = g["requests"].get(request_id)
                if previous:
                    if previous["digest"] != digest or "result" not in previous:
                        raise ValueError("This desktop instruction already has an attempt")
                    return previous["result"]
                if len(g["requests"]) >= 12:
                    raise ValueError("Session turn limit reached")
                g["requests"][request_id] = {"digest": digest}
                try:
                    frame = self.frame(identifier)
                except (ValueError, OSError):
                    g["requests"].pop(request_id, None)
                    raise
            actions = ["observe"]
            command = re.match(r"^(?:please\s+)?(click|move)\b", task.strip(), re.IGNORECASE)
            if command and g["mode"] == "full-send":
                if not frame["input_ready"]:
                    with self.lock:
                        g["requests"].pop(request_id, None)
                    raise ValueError(frame["input_reason"] or "Focus the target window on this monitor")
                actions.append(command.group(1).lower())
            props = {"summary": {"type": "string", "minLength": 1, "maxLength": 600},
                     "action": {"type": "string", "enum": actions},
                     "x": {"type": "integer", "minimum": 0, "maximum": frame["width"]-1},
                     "y": {"type": "integer", "minimum": 0, "maximum": frame["height"]-1}}
            schema = {"type": "object", "additionalProperties": False, "properties": props, "required": list(props)}
            packet = {"id": request_id, "workflow_id": identifier, "alias": g["team"], "phase": "desktop",
                      "role_id": g["profile"], "session_id": g["worker"], "model": MODEL, "effort": "low",
                      "nonce": uuid.uuid4().hex, "max_seconds": 30, "deadline_at": time.time()+30,
                      "input": {"owner_task": task.strip(), "mode": g["mode"], "frame_width": frame["width"],
                                "frame_height": frame["height"], "monitor_width": frame["monitor"]["width"],
                                "monitor_height": frame["monitor"]["height"], "input_bounds_in_monitor_pixels": frame["input_bounds"],
                                "policy": "Use frame-relative pixels. Choose observe unless "
                                "the owner explicitly requests the nominated pointer action. Only one action."},
                      "output_schema": schema}
            ledger = self.workspace.ledger
            ledger.record("desktop.step.requested", identifier, {"request_id": request_id, "role": g["profile"],
                          "frame_sha256": frame["sha256"], "task_sha256": digest})
            try:
                response = self.native.dispatch(packet, g["cancel"], frame=frame["data"],
                                                authorize=lambda: self.authorized(g["role"], g["worker"]))
                result = response["output"]
                if (not isinstance(result, dict) or set(result) != set(props)
                        or result["action"] not in props["action"]["enum"]
                        or not isinstance(result["summary"], str) or not 1 <= len(result["summary"]) <= 600
                        or type(result["x"]) is not int or not 0 <= result["x"] < frame["width"]
                        or type(result["y"]) is not int or not 0 <= result["y"] < frame["height"]):
                    raise ValueError("The agent returned an invalid desktop action")
                with self.lock:
                    if self._current(identifier) is not g or not self.authorized(g["role"], g["worker"]):
                        raise ValueError("This desktop grant ended before the action")
                    if result["action"] != "observe":
                        result["pointer"] = self.controller.pointer(identifier, g["capability"], g["role"], g["worker"],
                            action=result["action"], x=result["x"]*frame["monitor"]["width"]//frame["width"],
                            y=result["y"]*frame["monitor"]["height"]//frame["height"], frame_id=frame["frame_id"])
                    ledger.record("desktop.step.finished", identifier, {"request_id": request_id,
                                  "receipt": response["receipt"], "action": result["action"], "summary": result["summary"]})
                    g["requests"][request_id]["result"] = result
                return result
            except Exception as exc:
                ledger.record("desktop.step.failed", identifier, {"request_id": request_id, "reason": str(exc)[:300]})
                raise

    def close(self) -> None:
        with self.lock:
            self._drop()
            self.controller.close()
