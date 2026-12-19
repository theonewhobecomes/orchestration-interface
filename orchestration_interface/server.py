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

from . import __version__, watch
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
from .live_frontend import ASSET_NAME, prepare_html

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
    if host != "127.0.0.1":
        raise ValueError("The interface requires a loopback listener")
    csrf = secrets.token_urlsafe(32)
    workflow = workflow or Workflow(ledger, director.project, director.executable)
    projects = Projects(ledger, director, workflow)
    control_lock = projects.control_lock

    class ProjectServer(ThreadingHTTPServer):
        # Simultaneous role handoffs and their retries need room in the TCP
        # accept queue. Workflow, provider and model admission stay independent.
        request_queue_size = 128

        def server_close(self) -> None:
            projects.close()
            super().server_close()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *args: Any) -> None:
            pass  # Do not put prompts, request bodies or private URLs in console logs.

        def _allowed(self, mutation: bool = False) -> bool:
            if mutation and "X-OI-Share" in self.headers:
                return False
            current_port = self.server.server_address[1]
            allowed = {f"127.0.0.1:{current_port}", f"localhost:{current_port}"}
            host_header = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            if host_header not in allowed:
                return False
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                # A deliberate click in a downloaded guide opens only the home
                # document. Never admit an embedded view, data request or write.
                if not (self.command == "GET" and not mutation and self.path == "/"
                        and self.headers.get("Sec-Fetch-Mode") == "navigate"
                        and self.headers.get("Sec-Fetch-Dest") == "document"
                        and self.headers.get("Sec-Fetch-User") == "?1"
                        and origin is None):
                    return False
            if origin and origin not in {"http://" + h for h in allowed}:
                return False
            if mutation and not secrets.compare_digest(self.headers.get("X-OI-Token", ""), csrf):
                return False
            return True

        def _reply(self, status: int, body: bytes, content_type: str,
                   attachment: str | None = None, revision: str | None = None) -> None:
            if getattr(self, "_share", None) is not None:
                from .delegation import complete
                try:
                    permitted = complete(self._share, status, body)
                except (ValueError, OSError, sqlite3.Error):
                    permitted = False
                if not permitted:
                    status, body = 403, b'{"error":"Share unavailable"}'
                    content_type, attachment, revision = "application/json", None, None
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if revision:
                self.send_header("X-OI-Revision", revision)
            if attachment:
                self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-src http://127.0.0.1:*; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, status: int, payload: Any) -> None:
            if getattr(self, "_share", None) is not None:
                from .delegation import project_response
                status, payload = project_response(self._share, status, payload)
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
            self._share = None
            if not self._allowed():
                self._json(403, {"error": "This interface accepts local same-origin requests only"})
                return
            try:
                path, current, ws = self._route()
            except (KeyError, ValueError, OSError):
                self._json(404, {"error": "Project unavailable"})
                return
            ledger, director, workflow, assembly = ws.ledger, ws.director, ws.workflow, ws.assembly
            ws.origin = f"http://127.0.0.1:{self.server.server_port}"
            ws.url = ws.origin + ("/" if current == "home" else "/p/" + current + "/")
            if "X-OI-Share" in self.headers:
                from .delegation import authorize
                try:
                    token, = self.headers.get_all("X-OI-Share")
                    self._share = authorize(ledger, token, ws.url, path, urlsplit(self.path).query)
                except (ValueError, OSError, sqlite3.Error):
                    self._json(403, {"error": "Share unavailable"})
                    return
                if path == "/api/delegation/tools":
                    self._json(200, {"tools": self._share["tools"]})
                    return
            if path in {"/api/manifest", "/api/manifest/brief", "/api/routines", "/api/routines/brief",
                        "/api/delegation"}:
                from . import delegation, manifest, routines
                try:
                    query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if query and (path != "/api/manifest" or set(query) - {"before", "limit", "thread"}
                                  or any(len(v) != 1 or (k != "thread" and not re.fullmatch(r"[0-9]{1,18}", v[0]))
                                         for k, v in query.items())):
                        raise ValueError("Choose a thread, numeric Manifest cursor and page size")
                    if path == "/api/manifest":
                        options = {k: v[0] if k == "thread" else int(v[0]) for k, v in query.items()}
                        page = manifest.snapshot(ledger, **options)
                        value = {**page, "observer": ws.onboarding.snapshot()["observer"]}
                    elif path == "/api/manifest/brief":
                        value = manifest.brief(ledger)
                    elif path == "/api/routines":
                        value = routines.snapshot(ws)
                    elif path == "/api/routines/brief":
                        value = routines.brief(ws)
                    else:
                        value = delegation.snapshot(ledger)
                    self._json(200, value)
                except ValueError as exc:
                    self._json(400, {"error": str(exc)[:300]})
                except (OSError, sqlite3.Error):
                    self._json(503, {"error": "Local coordination records unavailable"})
                return
            if path == "/api/workshop":
                from .workshop import plan
                self._json(200, plan())
                return
            if path == "/api/missions":
                self._json(200, ws.missions.snapshot())
                return
            if path == "/api/performance":
                from .performance import performance_snapshot
                self._json(200, performance_snapshot(ws, projects))
                return
            if path == "/api/pipeline":
                try:
                    board = ws.environment_board(ws.origin)
                    value = ws.pipeline_projection(board)
                except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
                    from .pipeline import project_pipeline
                    value = project_pipeline({"configured": True, "authority_valid": False,
                        "last_error": "Environment observation failed; inspect environment details.", "lanes": []})
                self._json(200, value)
                return
            if path == "/api/memory":
                from .memory import recall
                query = parse_qs(urlsplit(self.path).query).get("query", [""])[0]
                if len(query) > 500:
                    self._json(400, {"error": "Use a retrieval query of up to 500 characters"})
                else:
                    self._json(200, {**recall(ledger, query), "source_health": ws.missions.source_health()})
                return
            if path in {"/api/knowledge", "/api/knowledge/lesson", "/api/graph", "/api/runbooks", "/api/operations"}:
                try:
                    query = parse_qs(urlsplit(self.path).query)
                    if path == "/api/graph":
                        from .memory import graph_view
                        result = graph_view(ledger, query.get("focus", [None])[0],
                                            depth=int(query.get("depth", ["2"])[0]),
                                            limit=int(query.get("limit", ["80"])[0]))
                    elif path == "/api/runbooks":
                        from .runbooks import runbook_catalog
                        result = runbook_catalog(ws)
                    elif path == "/api/operations":
                        from .operations import operation_registry
                        result = operation_registry(ws)
                    else:
                        from .knowledge import lesson_review, snapshot
                        result = lesson_review(ledger, query.get("id", [""])[0]) if path.endswith("/lesson") else snapshot(ledger)
                        with ledger.connect() as db:
                            checks = [dict(row) for row in db.execute("""SELECT sequence AS id,subject AS mission_id,
                                json_extract(payload,'$.step') AS step FROM events
                                WHERE kind='mission.step.verified' AND json_extract(payload,'$.step') IN
                                ('rapid-test','stage','live','independent_review') ORDER BY sequence DESC LIMIT 100""")]
                        result["available_checks"] = checks
                    self._json(200, result)
                except (ValueError, TypeError, KeyError, OSError) as exc:
                    self._json(400, {"error": str(exc)[:500]})
                return
            if path == "/api/missions/records":
                mission_id = parse_qs(urlsplit(self.path).query).get("id", [""])[0]
                try:
                    ws.missions.get(mission_id)
                    with ledger.connect() as db:
                        records = [json.loads(r[0]) for r in db.execute(
                            "SELECT data FROM mission_records WHERE mission_id=? ORDER BY id", (mission_id,))]
                    self._json(200, {"records": records})
                except ValueError as exc:
                    self._json(404, {"error": str(exc)})
                return
            if path == "/api/missions/example":
                mission_id = parse_qs(urlsplit(self.path).query).get("id", [""])[0]
                try:
                    mission = ws.missions.get(mission_id)
                    if not re.fullmatch(r"[a-f0-9-]{36}", mission_id) or not mission.get("archive"):
                        raise ValueError("The workflow example has not been archived")
                    location = ws.missions.directory / mission_id / "archive" / "example.md"
                    if location.is_symlink() or location.resolve() != location:
                        raise ValueError("The workflow example changed location")
                    self._reply(200, location.read_bytes(), "text/markdown; charset=utf-8")
                except (ValueError, OSError) as exc:
                    self._json(404, {"error": str(exc)})
                return
            if path == "/api/release":
                frontend = getattr(ws, "live_frontend", None)
                self._json(200, frontend.snapshot() if frontend else
                           {"sha": None, "previous_sha": None, "ready": False, "mode": "bootstrap"})
                return
            if path == "/api/onboarding":
                self._json(200, ws.onboarding.snapshot())
                return
            if path == "/api/environments":
                try:
                    board = ws.environment_board(f"http://127.0.0.1:{self.server.server_port}")
                    self._json(200, {**board, "pipeline": ws.pipeline_projection(board)})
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
                    "mission": ws.missions.snapshot()["active"] or ws.missions.snapshot()["latest"],
                    "release": ws.live_frontend.snapshot(),
                    "fleet": fleet_manifest(), "version": __version__,
                    "capabilities": {"codex_chat": "workflow_proposals", "team_dispatch": "approved_provider_neutral_workflows",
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
            elif path == "/" or ASSET_NAME.fullmatch(path.removeprefix("/")):
                name = "index.html" if path == "/" else path[1:]
                frontend = getattr(ws, "live_frontend", None)
                release = frontend.snapshot() if frontend else {"sha": None, "ready": False}
                query = parse_qs(urlsplit(self.path).query)
                revision = release["sha"] if name == "index.html" else query.get("v", [None])[0] or release["sha"]
                try:
                    if frontend and (release["ready"] or revision):
                        content = frontend.content(name, revision)
                    else:
                        target = STATIC / name
                        content = target.read_bytes() if target.is_file() and not target.is_symlink() else None
                    if content is None:
                        self._json(404, {"error": "Presentation asset unavailable in this release"})
                        return
                    if name == "index.html":
                        content = prepare_html(content, csrf, revision,
                                               preview=director.executable == "/provider-disabled",
                                               asset_prefix="/" if current == "home" else "/p/" + current + "/")
                    types = {".html": "text/html", ".js": "text/javascript", ".css": "text/css",
                             ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png",
                             ".webp": "image/webp", ".ico": "image/x-icon"}
                    self._reply(200, content, types[Path(name).suffix] + "; charset=utf-8", revision=revision)
                except (ValueError, OSError, json.JSONDecodeError):
                    self._json(503, {"error": "The accepted presentation release failed readback; inspect its retained receipt"})
            else:
                self._json(404, {"error": "Not found"})

        def _handoff(self) -> None:
            """The only share-authorized write never enters the operator action dispatcher."""
            from .delegation import handoff
            from .workspace_mcp import HANDOFF_PATH
            if (not self._allowed() or "Origin" in self.headers or "X-OI-Token" in self.headers
                    or not re.fullmatch(r"(?:/p/[0-9a-f]{32})?" + HANDOFF_PATH, self.path)
                    or len(self.headers.get_all("X-OI-Share")) != 1):
                self._json(403, {"error": "Shared action unavailable"})
                return
            try:
                if ("Transfer-Encoding" in self.headers or self.headers.get_content_type() != "application/json"
                        or len(self.headers.get_all("Content-Length", [])) != 1):
                    raise ValueError("Invalid handoff")
                length = int(self.headers["Content-Length"])
                if not 0 < length <= 16384:
                    raise ValueError("Invalid handoff")
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("Incomplete handoff")
                _, current, ws = self._route()
                if ws.director.executable == "/provider-disabled":
                    raise PermissionError("Preview unavailable")
                url = f"http://127.0.0.1:{self.server.server_port}" + ("" if current == "home" else "/p/" + current)
                receipt = handoff(ws.ledger, self.headers["X-OI-Share"], url, json.loads(raw))
                self._json(200, receipt)
            except (KeyError, PermissionError):
                self._json(403, {"error": "Shared action unavailable"})
            except (ValueError, RecursionError):
                self._json(400, {"error": "Invalid handoff or conflicting request key"})
            except (OSError, sqlite3.Error):
                self._json(503, {"error": "Handoff unavailable. Retry with the same request key."})

        def do_POST(self) -> None:
            self._share = None
            if "X-OI-Share" in self.headers:
                self._handoff()
                return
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
                ws.origin = f"http://127.0.0.1:{self.server.server_port}"
                ws.url = ws.origin + ("/" if current == "home" else "/p/" + current + "/")
                if path in {"/api/manifest", "/api/routines", "/api/delegation", "/api/installer/heartbeat",
                            "/api/installer/poll", "/api/installer/reply", "/api/installer/leave",
                            "/api/installer/disconnect"}:
                    from . import delegation, manifest, routines
                    if director.executable == "/provider-disabled":
                        raise ValueError("Use the controller to manage this project")
                    with control_lock:
                        if path == "/api/manifest":
                            if "watch_started" in payload:
                                expected = payload.pop("watch_started")
                                observer = ws.onboarding.snapshot()["observer"] or {}
                                active = (observer.get("assist") and observer.get("status") == "watching")
                                if (payload.get("thread") != "installer" or
                                        expected != (observer.get("started_at") if active else None)):
                                    raise ValueError("The installer changed. Refresh and review the recipient.")
                            if not {"text"} <= set(payload) <= {"text", "kind", "thread", "request_key"}:
                                raise ValueError("Provide a note, kind and target thread")
                            result = manifest.post(ledger, **payload)
                        elif path == "/api/routines":
                            if payload.get("action") == "prepare" and ws.onboarding.busy():
                                raise ValueError("Finish setup before preparing a proposal")
                            result = routines.command(ws, payload)
                        elif path == "/api/delegation":
                            result = delegation.apply(ledger, payload, ws.url)
                        else:
                            result = watch.observe(ws, path.rsplit("/", 1)[-1], payload)
                    self._json(200, result)
                    return
                if path == "/api/workshop/rehearse":
                    if payload:
                        raise ValueError("The workshop accepts only its synthetic fixture")
                    from .workshop import rehearsal
                    with control_lock:
                        exercise = rehearsal()
                        if director.executable != "/provider-disabled":
                            from . import routines
                            ledger.record("workshop.rehearsed", "restore-001",
                                          {"decision": exercise["decision"], **exercise["result"]["observation"]})
                            routines.tick(ws)
                    self._json(200, exercise)
                    return
                if path.startswith("/api/performance/"):
                    if director.executable == "/provider-disabled":
                        raise ValueError("Use the main controller to change scheduling policy")
                    with control_lock:
                        if path == "/api/performance/controller-capacity" and set(payload) == {"max_concurrency", "previous"}:
                            result = projects.set_capacity(payload["max_concurrency"], payload["previous"])
                        elif path == "/api/performance/route-capacity" and set(payload) == {"route_id", "max_concurrency"}:
                            capacity = projects.shared_model_slots.snapshot()
                            if projects.running() or capacity["active"] or capacity.get("queued"):
                                raise ValueError("Wait for active, held and queued work before changing route limits")
                            result = ws.missions.providers.update_capacity(payload["route_id"], payload["max_concurrency"])
                        elif path == "/api/performance/reconcile" and set(payload) == {"receipt_id", "evidence", "owner_confirmed"}:
                            owner = projects.capacity_owner(payload["receipt_id"])
                            result = owner.reconcile(payload["receipt_id"], payload["evidence"],
                                                                   owner_confirmed=payload["owner_confirmed"])
                        else:
                            raise ValueError("Unknown scheduling operation or fields")
                    self._json(200, result)
                    return
                if path.startswith("/api/knowledge/"):
                    from .knowledge import adopt_lesson, lesson_review, propose_lesson, verify_lesson
                    if director.executable == "/provider-disabled":
                        raise ValueError("Use the project controller to change operating memory")
                    action = path.rsplit("/", 1)[-1]
                    with control_lock:
                        if action == "propose" and {"experience_id", "statement", "limits"} <= set(payload) <= {
                                "experience_id", "statement", "limits", "counterexamples", "contradicts", "supersedes", "fact"}:
                            result = propose_lesson(ledger, **payload)
                        elif action == "verify" and set(payload) == {"id", "receipt_id"}:
                            if type(payload["receipt_id"]) is not int:
                                raise ValueError("Choose an original controller-check receipt")
                            result = verify_lesson(ledger, payload["id"], payload["receipt_id"])
                        elif action == "adopt" and set(payload) == {"id", "sha256", "decision"} and payload["decision"] == "adopt":
                            if projects.running() or ws.missions.busy():
                                raise ValueError("Finish current work before adopting guidance for future workflows")
                            lesson = lesson_review(ledger, payload["id"])
                            if (lesson["sha256"] != payload["sha256"] or not lesson["source_health"]["valid"]
                                    or lesson["state"] not in {"evidence_verified", "adopted"}):
                                raise ValueError("Review this lesson's checked evidence and current exact version before adoption")
                            decision = {"actor": "owner", "decision": "adopt", "lesson_id": lesson["id"],
                                        "lesson_sha256": lesson["sha256"]}
                            with ledger.connect() as db:
                                db.execute("BEGIN IMMEDIATE")
                                previous = next((row["sequence"] for row in db.execute(
                                    "SELECT sequence,payload FROM events WHERE kind='knowledge.owner_decision' AND subject=? ORDER BY sequence",
                                    (lesson["id"],)) if json.loads(row["payload"]) == decision), None)
                                if previous is None:
                                    ledger._event(db, "knowledge.owner_decision", lesson["id"], decision)
                                    previous = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                            result = adopt_lesson(ledger, lesson["id"], previous)
                        else:
                            raise ValueError("Unknown knowledge operation or unsupported fields")
                    self._json(200, result)
                    return
                if path == "/api/runbooks/validate" and set(payload) == {"definition"}:
                    from .runbooks import validate_runbook
                    self._json(200, {"valid": True, "definition": validate_runbook(payload["definition"]),
                                     "approved": False, "execution_started": False})
                    return
                if path.startswith("/api/missions/"):
                    action = path.rsplit("/", 1)[-1]
                    with control_lock:
                        if director.executable == "/provider-disabled":
                            raise ValueError("Open the main interface to approve workspace workflows")
                        if action == "review" and {"workflow"} <= set(payload) <= {"workflow", "objective", "acceptance", "bounds", "priority"}:
                            result = ws.missions.review(**payload)
                        elif action == "refine" and set(payload) == {"id", "bounds"}:
                            result = ws.missions.refine(payload["id"], payload["bounds"])
                        elif action == "start" and set(payload) == {"id"}:
                            existing = ws.missions.get(payload["id"])
                            if not existing["approved"] and not projects.mission_available(ws):
                                raise ValueError("Wait for this project's workflow or an exclusive legacy operation")
                            result = ws.missions.start(payload["id"])
                        elif action == "stop" and set(payload) == {"id"}:
                            result = ws.missions.stop(payload["id"])
                        elif action == "providers" and set(payload) == {"routes"}:
                            if ws.missions.busy() or projects.running():
                                raise ValueError("Wait for current work before changing provider routes")
                            result = ws.missions.providers.configure(payload["routes"])
                        else:
                            raise ValueError("Unknown workflow operation or fields")
                    self._json(202 if action == "start" else 200, result)
                    return
                if ws.onboarding.busy() and path != "/api/onboarding/stop":
                    raise ValueError("Setup is running; wait for its result or stop setup")
                if path.startswith("/api/onboarding/"):
                    action = path.rsplit("/", 1)[-1]
                    with control_lock:
                        if director.executable == "/provider-disabled":
                            raise ValueError("Use the controller to configure this installation")
                        if action == "review" and set(payload) <= {"name", "hosting", "identity"}:
                            result = ws.onboarding.review(**payload)
                        elif action in {"start", "resume"} and set(payload) == {"id"}:
                            if projects.running():
                                raise ValueError("Wait for current work before setup")
                            result = ws.onboarding.start(payload["id"], f"http://127.0.0.1:{self.server.server_port}", resume=action == "resume")
                        elif action == "stop" and not payload:
                            result = ws.onboarding.stop()
                        elif action == "login" and not payload:
                            result = ws.onboarding.login()
                        elif action == "identity" and set(payload) == {"name", "context"}:
                            result = ws.onboarding.identity(**payload)
                        elif action == "provider" and {"provider"} <= set(payload) <= {"provider", "model", "key", "endpoint"}:
                            result = director.configure_chat(**payload)
                            ws.onboarding.connection_changed()
                        elif action == "discover" and not payload:
                            from .providers import discover_local
                            result = {"servers": discover_local()}
                        else:
                            raise ValueError("Unknown setup action or fields")
                    self._json(200, result)
                    return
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
                        if not projects.chat_available(ws):
                            raise ValueError("Wait for the run or stop it before chatting")
                        if "priority" in payload:
                            director.chat(payload.get("text"), priority=payload["priority"])
                        else:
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
            except watch.WatchEnded as exc:
                self._json(400, {"code": "watch_ended", "error": str(exc)})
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
