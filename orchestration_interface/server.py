"""Single-user local HTTP interface; no public listener by default."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .projects import Projects
from .coordination import MANAGERS
from .mentions import addressed_manager
from .readiness import current_report
from .delivery import bind
from .change import prepare
from .contracts import fleet_manifest
from .ledger import Ledger
from .runtime import Director
from .workflow import Workflow

STATIC = Path(__file__).with_name("static")


def read_artifact(ledger: Ledger, run_id: str, name: str) -> bytes:
    """Read a recorded artifact beneath the pinned run directory."""
    if not re.fullmatch(r"[a-f0-9-]{36}", run_id):
        raise ValueError("Invalid run")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", name):
        raise ValueError("Invalid artifact name")
    run = ledger.get_run(run_id)
    if name not in {a["name"] for a in run.get("artifacts", [])}:
        raise ValueError("Artifact not recorded")
    # Refuse symlink components; generated HTML is download-only
    # and never runs with the controller origin or its CSRF token.
    directory = os.open(ledger.directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in ("runs", run_id):
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
        with os.fdopen(fd, "rb") as artifact:
            body = artifact.read(524289)
        if len(body) > 524288:
            raise ValueError("Artifact is too large")
    finally:
        os.close(directory)
    return body


def make_server(ledger: Ledger, director: Director, port: int = 8765,
                host: str = "127.0.0.1", workflow: Workflow | None = None) -> ThreadingHTTPServer:
    """Build the local server with strict host, origin and per-launch CSRF checks."""
    csrf = secrets.token_urlsafe(32)
    workflow = workflow or Workflow(ledger, director.project, director.executable)
    projects = Projects(ledger, director, workflow)
    control_lock = projects.control_lock

    class ProjectServer(ThreadingHTTPServer):
        def server_close(self) -> None:
            projects.close()
            super().server_close()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *args: Any) -> None:
            pass  # Do not put prompts, request bodies or private URLs in console logs.

        def _allowed(self, mutation: bool = False) -> bool:
            current_port = self.server.server_address[1]
            allowed = {f"127.0.0.1:{current_port}", f"localhost:{current_port}"}
            host_header = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            if host_header not in allowed or self.headers.get("Sec-Fetch-Site") == "cross-site":
                return False
            if origin and origin not in {"http://" + h for h in allowed}:
                return False
            if mutation and not secrets.compare_digest(self.headers.get("X-OI-Token", ""), csrf):
                return False
            return True

        def _reply(self, status: int, body: bytes, content_type: str,
                   attachment: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if attachment:
                self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-src http://127.0.0.1:*; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, status: int, payload: Any) -> None:
            self._reply(status, json.dumps(payload).encode(), "application/json; charset=utf-8")

        def _route(self):
            path = urlsplit(self.path).path
            if not path.startswith("/p/"):
                return path, "home", projects.home
            match = re.fullmatch(r"/p/([a-f0-9]{32})(/.*)", path)
            if not match:
                raise KeyError("Unknown project")
            return match[2], match[1], projects.workspace(match[1])

        def do_GET(self) -> None:
            if not self._allowed():
                self._json(403, {"error": "This interface accepts local same-origin requests only"})
                return
            try:
                path, current, ws = self._route()
            except (KeyError, ValueError, OSError):
                self._json(404, {"error": "Project unavailable"})
                return
            ledger, director, workflow, assembly = ws.ledger, ws.director, ws.workflow, ws.assembly
            if path == "/api/environments":
                try:
                    self._json(200, ws.environment_board(f"http://127.0.0.1:{self.server.server_port}"))
                except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    self._json(400, {"error": str(exc)[:500]})
                return
            if path in {"/api/workspace/calendar", "/api/workspace/findings", "/api/workspace/report", "/workspace/report"}:
                query = parse_qs(urlsplit(self.path).query)
                try:
                    if path.endswith("/calendar"):
                        self._json(200, ws.calendar(query.get("month", [None])[0]))
                    elif path.endswith("/findings"):
                        self._json(200, ws.planning.findings(query.get("run_id", [None])[0]))
                    else:
                        report = current_report(director.project)
                        if path == "/workspace/report":
                            self._reply(200 if "text" in report else 404, report.get("text", "Report unavailable").encode(),
                                        "text/plain; charset=utf-8")
                        else:
                            self._json(200, report if report.get("status") == "available" else
                                       json.loads(ledger.get("workspace_report") or '{"status":"unavailable"}'))
                except (ValueError, TypeError) as exc:
                    self._json(400, {"error": str(exc)[:250]})
                return
            if path == "/api/projects":
                self._json(200, projects.listing(current, ledger))
            elif path == "/api/coordination":
                query = parse_qs(urlsplit(self.path).query)
                try:
                    self._json(200, ws.coordination.read(query["id"][0]) if "id" in query else ws.coordination.snapshot())
                except (ValueError, KeyError):
                    self._json(404, {"error": "Unknown coordination record"})
            elif path == "/api/workspace/coordination":
                data = ws.coordination.snapshot()
                self._json(200, {"summary": data["summary"], "watching": data["watching"],
                    "managers": [{k: row[k] for k in ("alias", "registered", "queued")} for row in data["aliases"]],
                    "meetings": [{"id": m["id"], "status": m["status"], "decision": (m.get("result") or {}).get("decision")}
                                 for m in data["meetings"]]})
            elif path == "/api/fleet/role":
                try:
                    self._json(200, ws.role(parse_qs(urlsplit(self.path).query).get("id", [""])[0]))
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
            elif path == "/api/desktop":
                self._json(200, ws.desktop.snapshot())
            elif path == "/api/fleet-board":
                self._json(200, ws.board())
            elif path == "/api/state":
                self._json(200, {**ledger.snapshot(), "director": director.snapshot(),
                    "workflow": workflow.snapshot(),
                    "fleet": fleet_manifest(), "version": __version__,
                    "capabilities": {"codex_chat": "planning", "team_dispatch": "artifact_workflows",
                                     "dollar_budgets": "not_supported", "repository_edits": "reviewed_feature_orders",
                                     "gitlab_delivery": "separate_scoped_worker",
                                     "chatgpt_project": "not_connected", "desktop": "explicit_role_monitor_session"}})
            elif path == "/api/assembly":
                self._json(200, assembly.snapshot())
            elif path == "/api/assembly/receipts":
                plan_id = parse_qs(urlsplit(self.path).query).get("id", [""])[0]
                if not re.fullmatch(r"[a-f0-9-]{36}", plan_id):
                    self._json(400, {"error": "A reviewed build ID is required"})
                    return
                self._json(200, [e for e in ledger.receipts(subject=plan_id)
                                 if e["kind"].startswith("assembly.")])
            elif path == "/api/artifacts":
                try:
                    query = parse_qs(urlsplit(self.path).query)
                    run_id, name = query["run_id"][0], query["name"][0]
                    body = read_artifact(ledger, run_id, name)
                    self._reply(200, body, "application/octet-stream", attachment=name)
                except (ValueError, KeyError, IndexError, OSError):
                    self._json(404, {"error": "Artifact unavailable"})
            elif path in {"/", "/app.js", "/projects.js", "/assembly.js", "/style.css", "/panels.css"}:
                name = "index.html" if path == "/" else path[1:]
                content = (STATIC / name).read_bytes()
                if path == "/":
                    content = content.replace(b"__OI_CSRF__", csrf.encode())
                types = {"index.html": "text/html", "app.js": "text/javascript", "assembly.js": "text/javascript", "projects.js": "text/javascript", "style.css": "text/css", "panels.css": "text/css"}
                self._reply(200, content, types[name] + "; charset=utf-8")
            else:
                self._json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._allowed(mutation=True):
                self._json(403, {"error": "Invalid local request token or origin"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 65536:
                    raise ValueError("Request body must contain 1–65536 bytes")
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("Use application/json")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Request must be a JSON object")
                path, current, ws = self._route()
                ledger, director, workflow, assembly = ws.ledger, ws.director, ws.workflow, ws.assembly
                if path.startswith("/api/coordination/"):
                    action = path.removeprefix("/api/coordination/")
                    if action == "watch" and set(payload) in (set(), {"enabled"}):
                        with control_lock:
                            result = ws.watch_managers(payload.get("enabled", True))
                    elif action == "intake" and set(payload) in ({"enabled"}, {"enabled", "context"}):
                        context = payload.get("context")
                        if director.executable == "/provider-disabled":
                            raise ValueError("Open the controller to configure project intake")
                        if "context" in payload and (not isinstance(context, str) or len(context) > 24000):
                            raise ValueError("Owner context must be at most 24000 characters")
                        if type(payload["enabled"]) is not bool:
                            raise ValueError("Choose whether to watch sprint intake")
                        if payload["enabled"] and not ws.coordination.watching():
                            with control_lock:
                                ws.watch_managers(True)
                        result = ws.coordination.configure_intake(**payload)
                    elif action == "intake-retry" and set(payload) == {"id"}:
                        if director.executable == "/provider-disabled" or not isinstance(payload["id"], str):
                            raise ValueError("Open the controller and choose a failed intake")
                        result = ws.coordination.intake.retry(payload["id"])
                    elif action == "review":
                        result = ws.coordination.review(payload)
                    elif action == "start" and set(payload) == {"id"}:
                        result = ws.coordination.start(payload["id"])
                    else:
                        raise ValueError("Unknown coordination action or fields")
                    self._json(200, result)
                    return
                if path.startswith("/api/environments/"):
                    action = path.removeprefix("/api/environments/")
                    with control_lock:
                        if projects.running():
                            raise ValueError("Wait for the active team to finish before changing environments")
                        body = None
                        if action == "change":
                            body = read_artifact(ledger, payload.get("run_id", ""), "change.json")
                        board = ws.environment_action(action, payload, f"http://127.0.0.1:{self.server.server_port}", body)
                        self._json(200, board)
                    return
                if path in {"/api/onboard/review", "/api/workspace/review", "/api/workspace/analyze"}:
                    with control_lock:
                        if path == "/api/onboard/review" and set(payload) == {"name"}:
                            result = assembly.quick_review(payload["name"])
                        elif path == "/api/workspace/review" and not payload:
                            result = {**ws.planning.review(), "estimate": assembly.fleet_estimate()}
                        elif path == "/api/workspace/analyze" and set(payload) == {"id"}:
                            if projects.running() and (ws.rollcall.snapshot()["active"] or {}).get("plan_id") != "analysis:" + str(payload["id"]):
                                raise ValueError("Wait for active work before analysis")
                            result = ws.analyze(payload["id"])
                        else:
                            raise ValueError("Unexpected workspace request fields")
                        self._json(200, result)
                    return
                if path == "/api/fleet/role" and set(payload) == {"id", "name", "instructions", "desktop"}:
                    self._json(200, ws.configure_role(**payload))
                    return
                if path.startswith("/api/desktop/"):
                    if director.executable == "/provider-disabled":
                        raise ValueError("Open the controller to use a desktop session")
                    action = path.rsplit("/", 1)[1]
                    if action == "start" and set(payload) == {"role_id", "monitor_id", "mode"}:
                        with control_lock, projects.lock:
                            if any(other.desktop.controller.snapshot()["enabled"] for other in projects.opened.values()):
                                raise ValueError("Stop the active desktop session first")
                            result = ws.desktop.start(**payload)
                    elif action == "frame" and set(payload) == {"id"}:
                        result = ws.desktop.frame(payload["id"])
                    elif action == "step" and set(payload) == {"id", "task", "request_id"}:
                        result = ws.desktop.step(payload["id"], payload["task"], payload["request_id"])
                    elif action == "stop" and set(payload) == {"id"}:
                        result = ws.desktop.stop(payload["id"])
                    else:
                        raise ValueError("Unexpected desktop action or fields")
                    self._json(200, result)
                    return
                if path == "/api/agents/open":
                    if set(payload) != {"id"} or not isinstance(payload["id"], str):
                        raise ValueError("Choose an agent")
                    roster = ws.managers if payload["id"] in ws.managers.roles else ws.roster
                    self._json(200, roster.open(payload["id"]))
                    return
                if path in {"/api/fleet/stop", "/api/fleet/usage"}:
                    if payload:
                        raise ValueError("Unexpected fleet command fields")
                    if path.endswith("/stop"):
                        ws.rollcall.stop()
                    else:
                        ws.usage.refresh()
                    self._json(202, {"accepted": True})
                    return
                if path == "/api/projects":
                    if set(payload) != {"path"}:
                        raise ValueError("Provide the project path")
                    self._json(200, projects.register(payload["path"]))
                    return
                if path == "/api/delivery/prepare":
                    if set(payload) != {"run_id", "lane"}:
                        raise ValueError("Supply a completed run and delivery lane")
                    run = ledger.get_run(payload["run_id"])
                    if (run["status"] != "completed" or run["proposal"]["workflow"] != "feature"
                            or run.get("result", {}).get("review", {}).get("passed") is not True):
                        raise ValueError("A completed feature review is required")
                    artifact = next((a for a in run["artifacts"] if a["name"] == "change.json"), None)
                    body = read_artifact(ledger, run["id"], "change.json")
                    if not artifact or hashlib.sha256(body).hexdigest() != artifact["sha256"]:
                        raise ValueError("Reviewed change no longer matches its receipt")
                    order = prepare(ledger, payload["lane"], json.loads(body))
                    ledger.record("feature.staged", run["id"], {"order_id": order["id"], "lane": order["lane"]})
                    self._json(200, order)
                    return
                if path == "/api/delivery/bind":
                    if set(payload) != {"lane", "origin", "project_id", "branch"}:
                        raise ValueError("Supply lane, origin, project ID and branch")
                    self._json(200, bind(ledger, **payload))
                    return
                if path == "/api/project/brief":
                    brief = payload.get("text")
                    if set(payload) != {"text"} or not isinstance(brief, str) or len(brief) > 1600:
                        raise ValueError("Use up to 1600 characters of project context")
                    with ledger.connect() as db:
                        db.execute("INSERT OR REPLACE INTO metadata VALUES ('project_brief',?)", (brief.strip(),))
                        ledger._event(db, "project.brief.saved", "setup", {"actor": "owner"})
                    self._json(200, {"saved": True})
                    return
                if path.startswith("/api/assembly/"):
                    action = path.removeprefix("/api/assembly/")
                    operations = {"open": (set(), assembly.open),
                                  "choice": ({"key", "value", "revision"}, assembly.choice),
                                  "host-request": (set(), assembly.host_request),
                                  "host-read": ({"id"}, lambda id: assembly.host_read(id)),
                                  "review": ({"revision"}, assembly.review),
                                  "build": ({"id"}, lambda id: ws.build(id))}
                    if action not in operations:
                        self._json(404, {"error": "Unknown setup operation"})
                        return
                    fields, operation = operations[action]
                    if set(payload) != fields:
                        raise ValueError("Unexpected setup fields")
                    with control_lock:
                        if (action == "build" and projects.running()
                                and (ws.rollcall.snapshot()["active"] or {}).get("plan_id") != payload.get("id")):
                            raise ValueError("Wait for the active work before building")
                        self._json(200, operation(**payload))
                    return
                if path == "/api/connect":
                    with control_lock:
                        if projects.running():
                            raise ValueError("Wait for the run or stop it before connecting chat")
                        director.check()
                        ws.usage.refresh()
                elif path == "/api/chat":
                    prompt = payload.get("text")
                    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.strip()) > 12000:
                        raise ValueError("Enter a message of up to 12000 characters")
                    alias, body = addressed_manager(prompt, list(MANAGERS))
                    if alias:
                        if not body:
                            raise ValueError("Add a message after the manager alias")
                        mail = ws.coordination.send(alias, body, request_id=payload.get("request_id"))
                        self._json(202, {"accepted": True, "mail": mail, "addressed":
                            {"alias": alias, "id": mail["id"], "status": mail["status"]}})
                        return
                    with control_lock:
                        if projects.running():
                            raise ValueError("Wait for the run or stop it before chatting")
                        director.chat(payload.get("text"))
                elif path == "/api/stop":
                    director.stop()
                elif path == "/api/orders":
                    order = ledger.submit(payload.get("contract"), payload.get("request_key"))
                    self._json(201, order)
                    return
                elif path == "/api/orders/cancel":
                    ledger.cancel(payload.get("id"), payload.get("revision"))
                elif path == "/api/runs/assess":
                    source = ws.assembly.environment_source() if payload.get("workflow") == "feature" and ledger.get("environment_source") else None
                    self._json(201, workflow.assess(payload, source=source))
                    return
                elif path == "/api/runs/start":
                    if set(payload) != {"proposal_id"}:
                        raise ValueError("Approve a saved proposal_id without changing its fields")
                    with control_lock:
                        if projects.running() and not workflow.snapshot()["active"]:
                            raise ValueError("Wait for the conversation to finish before starting a run")
                        run = workflow.start(payload["proposal_id"])
                    self._json(202, run)
                    return
                elif path == "/api/runs/stop":
                    workflow.stop()
                else:
                    self._json(404, {"error": "Not found"})
                    return
                self._json(202, {"accepted": True})
            except (ValueError, TypeError, KeyError) as exc:
                self._json(400, {"error": str(exc)[:600]})
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                self._json(503, {"error": str(exc)[:600]})
            except sqlite3.Error:
                self._json(503, {"error": "Ledger operation failed; no successful submission is confirmed"})

    server = ProjectServer((host, port), Handler)
    server.daemon_threads = True
    server.workflow = workflow
    return server
