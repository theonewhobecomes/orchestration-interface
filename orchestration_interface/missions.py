"""Reviewed, provider-neutral workflows from conversation to one local live release."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from pathlib import Path
from contextlib import closing
from typing import Any

from .capacity import DEFAULT_CAPACITY, MAX_CAPACITY
from .ledger import Ledger
from .memory import recall
from .organization import COMMON_OPERATING_POLICY, actors, materialize, team_index, validate_contract
from .readiness import _git

RECIPES = Path(__file__).with_name("workflows.json")
TERMINAL = {"completed", "needs_attention", "stopped", "uncertain", "superseded"}
OPERATIONS = {
    "assemble_environment": (["observe", "scope", "managers", "specialists", "assemble", "independent_review", "rapid-dev", "rapid-test", "stage", "live"],
                             ["orchestration_interface/static/team_plan.json"]),
    "interface_change": (["scope", "build", "independent_review", "rapid-dev", "rapid-test", "stage", "live"],
                         ["orchestration_interface/static/theme.css"]),
    "environment_check": (["observe", "independent_review", "report"], []),
    "operational_review": (["scope", "validate", "workspace", "environments", "archives", "retrieval", "experience", "baseline", "next_work", "report"], []),
    "capacity_probe": (["scope", "providers", "probe", "report"], []),
}


def canonical(value: Any) -> str:
    """Serialize a contract consistently for its immutable approval fingerprint."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def recipes() -> list[dict]:
    """Load versioned workflows with a fixed set of controller operations."""
    value = json.loads(RECIPES.read_text())
    if value.get("schema_version") != 1 or not isinstance(value.get("workflows"), list):
        raise ValueError("Unsupported workflow template catalog")
    output, seen = [], set()
    for recipe in value["workflows"]:
        key = recipe.get("id")
        handler = recipe.get("handler", key)
        if (not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) or key in seen
                or handler not in OPERATIONS
                or recipe.get("operations") != OPERATIONS[handler][0]
                or recipe.get("writes") != OPERATIONS[handler][1]
                or not isinstance(recipe.get("acceptance"), list) or not recipe["acceptance"]
                or any(not isinstance(c, str) or not c.strip() for c in recipe["acceptance"])):
            raise ValueError("A workflow template has no admitted handler or changes its capability boundary")
        seen.add(key)
        output.append({**recipe, "handler": handler})
    return output


class Missions:
    """Own an attributable workflow, its bounded role work, checks and deployment."""

    def __init__(self, workspace: Any):
        from .provider_workers import ProviderWorkers

        self.ws, self.ledger = workspace, workspace.ledger
        self.providers = ProviderWorkers(self.ledger, workspace.director.executable)
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.worker: threading.Thread | None = None
        with self.ledger.connect() as db:
            db.execute("DROP TRIGGER IF EXISTS mission_contract_no_rewrite")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS missions (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mission_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL,
                    role_id TEXT NOT NULL, phase TEXT NOT NULL, data TEXT NOT NULL,
                    created REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mission_intents (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS mission_records_actor ON mission_records(role_id,id);
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_mission ON missions(status) WHERE status='running';
                CREATE TRIGGER IF NOT EXISTS mission_contract_no_rewrite BEFORE UPDATE ON missions
                WHEN json_extract(NEW.data,'$.contract_sha256') IS NOT json_extract(OLD.data,'$.contract_sha256')
                  OR json_extract(NEW.data,'$.workflow') IS NOT json_extract(OLD.data,'$.workflow')
                  OR json_extract(NEW.data,'$.handler') IS NOT json_extract(OLD.data,'$.handler')
                  OR json_extract(NEW.data,'$.objective') IS NOT json_extract(OLD.data,'$.objective')
                  OR json_extract(NEW.data,'$.acceptance') IS NOT json_extract(OLD.data,'$.acceptance')
                  OR json_extract(NEW.data,'$.bounds') IS NOT json_extract(OLD.data,'$.bounds')
                  OR json_extract(NEW.data,'$.base_sha') IS NOT json_extract(OLD.data,'$.base_sha')
                  OR json_extract(NEW.data,'$.source') IS NOT json_extract(OLD.data,'$.source')
                  OR json_extract(NEW.data,'$.source_identity') IS NOT json_extract(OLD.data,'$.source_identity')
                  OR json_extract(NEW.data,'$.writes') IS NOT json_extract(OLD.data,'$.writes')
                  OR json_extract(NEW.data,'$.visual_checks') IS NOT json_extract(OLD.data,'$.visual_checks')
                  OR json_extract(NEW.data,'$.provider_revision') IS NOT json_extract(OLD.data,'$.provider_revision')
                  OR json_extract(NEW.data,'$.source_message') IS NOT json_extract(OLD.data,'$.source_message')
                  OR json_extract(NEW.data,'$.adopted_guidance') IS NOT json_extract(OLD.data,'$.adopted_guidance')
                  OR json_extract(NEW.data,'$.runbook') IS NOT json_extract(OLD.data,'$.runbook')
                  OR json_extract(NEW.data,'$.probe') IS NOT json_extract(OLD.data,'$.probe')
                  OR (json_extract(OLD.data,'$.approved')=1 AND json_extract(NEW.data,'$.approved') IS NOT 1)
                BEGIN SELECT RAISE(ABORT,'workflow contract and approval are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS mission_no_delete BEFORE DELETE ON missions
                BEGIN SELECT RAISE(ABORT,'workflow history is retained'); END;
                CREATE TRIGGER IF NOT EXISTS mission_record_no_update BEFORE UPDATE ON mission_records
                BEGIN SELECT RAISE(ABORT,'mission evidence is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS mission_record_no_delete BEFORE DELETE ON mission_records
                BEGIN SELECT RAISE(ABORT,'mission evidence is immutable'); END;
            """)
            interrupted = db.execute("SELECT data FROM missions WHERE status='running'").fetchall()
            for row in interrupted:
                value = json.loads(row[0])
                value.update(status="uncertain", error="The controller stopped during this workflow. Its submitted model turns and deployment receipts must be reconciled; nothing was replayed.")
                db.execute("UPDATE missions SET status=?,data=? WHERE id=?",
                           (value["status"], canonical(value), value["id"]))
        self.directory = self.ledger.directory / "missions"
        self.directory.mkdir(mode=0o700, exist_ok=True)
        materialize(self.ledger.directory / "teams", self._team_plan())

    def _team_plan(self) -> dict | None:
        saved = self.ledger.get("accepted_team_plan")
        return json.loads(saved) if saved else None

    def busy(self) -> bool:
        """Report a live controller thread, rather than configured role folders."""
        return bool(self.worker and self.worker.is_alive())

    def _save(self, item: dict) -> None:
        item["updated_at"] = time.time()
        with self.ledger.connect() as db:
            db.execute("INSERT INTO missions VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,data=excluded.data",
                       (item["id"], item["status"], canonical(item)))

    def get(self, mission_id: str) -> dict:
        """Read one durable workflow without generating or replaying work."""
        with self.ledger.connect() as db:
            row = db.execute("SELECT data FROM missions WHERE id=?", (mission_id,)).fetchone()
        if not row:
            raise ValueError("Choose a reviewed workflow")
        return json.loads(row[0])

    def snapshot(self) -> dict:
        """Return a small default view; detailed evidence remains separately addressable."""
        with self.ledger.connect() as db:
            # An older proposal may have been selected from its own routine. Keep
            # the sole running mission (and its stop control) in the primary slot.
            values = [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM missions ORDER BY (status='running') DESC, rowid DESC LIMIT 12")]
            queued = [json.loads(row[0]) for row in db.execute("SELECT data FROM mission_intents WHERE status='queued' ORDER BY rowid")]
            if values:
                slots = self.ws.model_slots.snapshot() if values[0]["status"] == "running" else values[0].get("capacity", {"active": 0})
                values[0]["progress"].update({"active": slots.get("active", 0), "peak": slots.get("peak"), "limit": slots.get("limit")})
                values[0]["results"] = [{"role_id": row["role_id"], "phase": row["phase"],
                    "status": (record := json.loads(row["data"])).get("status"),
                    "output": {"finding": record.get("output", {}).get("finding")},
                    "receipt": {k: record.get("receipt", {}).get(k) for k in
                                ("provider", "model", "status", "duration_seconds", "usage")}}
                    for row in db.execute("SELECT role_id,phase,data FROM mission_records WHERE mission_id=? ORDER BY id",
                                          (values[0]["id"],))]
        setup = json.loads(self.ledger.get("onboarding") or "{}")
        return {"recipes": recipes(), "organization": team_index(self._team_plan()),
                "latest": values[0] if values else None,
                "active": next((r for r in values if r["status"] == "running"), None),
                "recent": [{k: r.get(k) for k in ("id", "workflow", "objective", "status", "phase", "release")}
                           for r in values],
                "provider_routes": self.providers.configuration(),
                "queued_intents": queued,
                "setup_ready": setup.get("status") == "ready",
                "attention": "The conversation prepares proposals. Only your recorded approval starts model work or deployment."}

    def context(self) -> dict:
        """Give any chat provider concise actionable workflow and retrieval context."""
        state = self.snapshot()
        return {"observed_at": time.time(),
                "setup_ready": state["setup_ready"],
                "workflows": [{k: r[k] for k in ("id", "name", "description")} for r in state["recipes"]],
                "latest": {k: state["latest"].get(k) for k in
                           ("id", "workflow", "objective", "approved", "status", "phase", "error",
                            "bounds", "approved_at", "deadline_at", "progress")}
                          if state["latest"] else None,
                "default_team": ["Build", "Check", "Release"],
                "follow_up_policy": {"supported": True, "approval_required": True,
                    "running_scope_immutable": True,
                    "behavior": "Proposals received during a running workflow become queued unapproved intents; after it finishes the next review uses the resulting live base."},
                "catalog_counts": state["organization"]["totals"],
                "allowed_interface_paths": ["orchestration_interface/static/theme.css"],
                "source_health": self.source_health(),
                "adopted_guidance": self.knowledge_context(),
                "live": self.ws.live_frontend.snapshot()}

    def knowledge_context(self) -> dict:
        """Return current bounded adopted guidance without promoting opinions."""
        from .knowledge import applicable_lessons, lesson_scope

        with self.ledger.connect() as db:
            row = db.execute("SELECT data FROM missions ORDER BY rowid DESC LIMIT 1").fetchone()
        latest = json.loads(row[0]) if row else None
        if not latest:
            return {"lessons": [], "authority": "Owner-selected guidance within the current grant."}
        scope = lesson_scope(self.ledger, {**latest, "provider_revision": self.providers.configuration()["revision"]})
        return {"lessons": applicable_lessons(self.ledger, "", scope),
                "authority": "Evidence-checked, owner-selected guidance; not new permissions or proof of general truth."}

    def source_health(self) -> dict:
        """Resolve retained sources again; cached model output is not source availability."""
        from .provenance import check_archive

        plan = self._team_plan() or {}
        current_ids = {value for value in (plan.get("mission_id"), self.ledger.get("last_released_mission")) if value}
        results = []
        for mission_id in sorted(current_ids):
            if not re.fullmatch(r"[a-f0-9-]{36}", mission_id):
                return {"valid": False, "reason": "An accepted source has an invalid identity", "archives": []}
            saved = self.ledger.get("mission_archive:" + mission_id)
            if not saved:
                item = self.get(mission_id)
                if item["status"] == "running":
                    results.append({"mission_id": mission_id, "valid": True, "state": "current archive pending"})
                    continue
                results.append({"mission_id": mission_id, "valid": False, "state": "retained source seal missing"})
                continue
            checked = check_archive(self.directory / mission_id / "archive", json.loads(saved))
            results.append({"mission_id": mission_id, **checked})
        return {"valid": all(r["valid"] for r in results), "archives": results,
                "checked_count": len(results), "state": "retained references checked" if results else "no retained references yet"}

    def _assert_sources(self, item: dict) -> None:
        """Fail closed when a cited observation vanished or changed after collection."""
        from .provenance import validate_observations

        validate_observations(item["observations"])
        stored = self.get(item["id"])
        validate_observations(stored["observations"])
        if canonical(stored["observations"]) != canonical(item["observations"]):
            raise ValueError("The cited source observations changed while this workflow was running")
        if not self.source_health()["valid"]:
            raise ValueError("A cited retained source no longer resolves or matches its seal; cached outputs cannot qualify a new release")

    def observe(self, host_facts: bool) -> list[dict]:
        """Collect only installation facts and the explicitly selected small host fact set."""
        origin = self.ws.origin
        board = self.ws.environment_board(origin)
        source = Path(board["source"]) if board.get("source") else None
        observations = {
            "installation": {"python": platform.python_version(), "workspace_available": self.ws.director.project.is_dir(),
                             "source_available": bool(source), "workspace_free_bytes": shutil.disk_usage(self.ws.director.project).free},
            "environments": {"qualification_sha": board.get("qualification_sha"),
                             "lanes": [{k: row.get(k) for k in ("name", "sha", "status", "healthy")}
                                       for row in board["lanes"]]},
            "role_catalog": {"teams": team_index()["totals"], "actors": len(actors()),
                             "roles": [{"id": r["id"], "team": r["team_id"], "checker": r["independent_check_role_id"],
                                        "execution": r["execution"]} for r in actors()]},
            "capabilities": {"git": bool(shutil.which("git")), "isolated_lanes": bool(shutil.which("bwrap")),
                             "browser": bool(shutil.which("chromium") or shutil.which("chromium-browser")),
                             "grant": "workspace application copies only; no host services, identity migration, model loading, public deployment or desktop input"},
            "provider_routes": {"configuration": self.providers.configuration(),
                                "health": self.providers.observe()},
            "evidence_integrity": self.source_health(),
        }
        if host_facts:
            observations["host"] = {"os_family": platform.system(), "cpu_architecture": platform.machine(),
                                    "logical_cpus": os.cpu_count()}
        output = []
        stamp = time.time()
        for kind, data in observations.items():
            fingerprint = hashlib.sha256(canonical(data).encode()).hexdigest()
            comparison = dict(data)
            if kind == "installation":
                comparison["workspace_free_bytes"] = "sufficient" if data["workspace_free_bytes"] >= 256 * 1024**2 else "low"
            if kind == "provider_routes":
                comparison["health"] = {k: v for k, v in data["health"].items() if k != "observed_at"}
                comparison["health"]["routes"] = [{k: v for k, v in row.items() if k != "checked_at"}
                                                  for row in data["health"].get("routes", [])]
            output.append({"id": "observation:" + kind + ":" + fingerprint[:16], "kind": kind,
                           "observed_at": stamp, "sha256": fingerprint, "data": data,
                           "comparison_sha256": hashlib.sha256(canonical(comparison).encode()).hexdigest()})
        return output

    def review(self, workflow: str, objective: str = "", acceptance: list[str] | None = None,
               bounds: dict | None = None, source_message: int | None = None,
               priority: str | None = None) -> dict:
        """Freeze observed scope, model routes, time/capacity and the complete release path."""
        with self.lock:
            if self.busy() and threading.current_thread() is not self.worker:
                raise ValueError("Finish or stop the active workflow before preparing another")
            recipe = next((r for r in recipes() if r["id"] == workflow), None)
            if recipe is None:
                raise ValueError("Choose a registered workflow template")
            if not isinstance(objective, str) or len(objective) > 12000:
                raise ValueError("Use a bounded objective")
            criteria = recipe["acceptance"] if acceptance is None else acceptance
            if (not isinstance(criteria, list) or not 1 <= len(criteria) <= 12 or
                    any(not isinstance(c, str) or not 1 <= len(c.strip()) <= 1000 for c in criteria)):
                raise ValueError("Provide one to twelve observable acceptance criteria")
            selected = dict(bounds or {})
            if set(selected) - {"max_seconds", "max_agents", "host_facts", "repair_budget", "review_rounds", "priority", "adaptive", "route_ids"}:
                raise ValueError("Unknown workflow bounds")
            if priority is not None:
                if "priority" in selected and selected["priority"] != priority:
                    raise ValueError("The proposed priority conflicts with the reviewed bounds")
                selected["priority"] = priority
            selected.setdefault("max_seconds", recipe["default_seconds"])
            selected.setdefault("max_agents", recipe["default_concurrency"])
            selected.setdefault("host_facts", False)
            selected.setdefault("priority", recipe.get("default_priority", "normal"))
            selected.setdefault("adaptive", True)
            selected.setdefault("repair_budget", 8 if recipe["handler"] == "assemble_environment" else 0)
            selected.setdefault("review_rounds", 2 if recipe["handler"] == "assemble_environment" else 1)
            probe = None
            if recipe["handler"] == "capacity_probe":
                available = [row["id"] for row in self.providers.configuration()["routes"]]
                route_ids = selected.get("route_ids", available[:8])
                if (not isinstance(route_ids, list) or not 1 <= len(route_ids) <= 8
                        or any(not isinstance(key, str) or key not in available for key in route_ids)
                        or len(set(route_ids)) != len(route_ids)):
                    raise ValueError("Select one to eight distinct configured routes for the capacity check")
                selected["route_ids"] = list(route_ids)
                if type(selected["max_agents"]) is int:
                    # Preserve the existing small probe budget through eight.
                    # Above that the owner requests one check per parallel slot.
                    slots = selected["max_agents"]
                    checks = slots if slots > DEFAULT_CAPACITY else min(DEFAULT_CAPACITY, 2 * slots)
                    probe = {"route_ids": list(route_ids), "count": max(len(route_ids), checks)}
            elif "route_ids" in selected:
                raise ValueError("Route selection is specific to the capacity-check workflow")
            if (type(selected["max_seconds"]) is not int or not 60 <= selected["max_seconds"] <= 3600 or
                    type(selected["max_agents"]) is not int or not 1 <= selected["max_agents"] <= MAX_CAPACITY or
                    type(selected["host_facts"]) is not bool or type(selected["adaptive"]) is not bool or
                    not isinstance(selected["priority"], str) or selected["priority"] not in {"high", "normal", "background"} or
                    type(selected["repair_budget"]) is not int or not 0 <= selected["repair_budget"] <= 8 or
                    type(selected["review_rounds"]) is not int or not 1 <= selected["review_rounds"] <= 3):
                raise ValueError(f"Choose 1–{MAX_CAPACITY} concurrent roles, 1–60 minutes and an explicit host-facts choice")
            selected["controller_limit"] = getattr(getattr(self.ws, "shared_model_slots", None), "limit", DEFAULT_CAPACITY)
            selected.update(scope="workspace", max_turns=sum(r["execution"] == "model" for r in actors()) + selected["review_rounds"] + selected["repair_budget"]
                            if recipe["handler"] == "assemble_environment" else probe["count"] if probe else 4 if recipe["writes"] else 0,
                            automatic_retries=0, deployment="local live" if recipe["writes"] else "none")
            observed = self.observe(selected["host_facts"])
            board = self.ws.environment_board(self.ws.origin)
            live = next(row for row in board["lanes"] if row["name"] == "live")
            if recipe["writes"] and (not board.get("source") or not live.get("healthy") or not live.get("sha")):
                raise ValueError("Finish the installation setup before proposing a deployed change")
            revision = self.providers.configuration().get("revision")
            frozen = {"workflow": workflow, "handler": recipe["handler"], "objective": objective.strip() or recipe["name"],
                      "acceptance": list(dict.fromkeys(c.strip() for c in criteria)),
                      "bounds": selected, "base_sha": live.get("sha"),
                      "source": board.get("source"), "source_identity": None,
                      "writes": recipe["writes"], "provider_revision": revision,
                      "provider_routes": self.providers.configuration(), "source_message": source_message}
            if recipe["handler"] == "operational_review":
                from .runbooks import DEFAULT_RUNBOOK, validate_runbook

                frozen["runbook"] = validate_runbook(DEFAULT_RUNBOOK)
            if probe is not None:
                frozen["probe"] = probe
            frozen["visual_checks"] = []
            from .knowledge import applicable_lessons, lesson_scope
            guidance = applicable_lessons(self.ledger, frozen["objective"], lesson_scope(self.ledger, frozen))
            if len(canonical(guidance[:4]).encode()) > 8192:
                raise ValueError("Adopted guidance exceeds the 8 KiB context budget; supersede it with concise bounded guidance")
            frozen["adopted_guidance"] = [{"id": row["id"], "sha256": row["sha256"]} for row in guidance[:4]]
            if recipe["handler"] == "interface_change":
                palette = (objective + " " + " ".join(criteria)).lower()
                colors = list(dict.fromkeys(re.findall(r"#[a-f0-9]{6}(?![a-f0-9])|#[a-f0-9]{3}(?![a-f0-9])", palette)))
                if re.search(r"\bcyan\b", palette) and re.search(r"\bmagenta\b", palette):
                    colors.extend(color for color in ("cyan", "magenta") if color not in colors)
                if len(colors) > 8:
                    raise ValueError("Choose up to eight explicit palette colors for this bounded browser check")
                frozen["visual_checks"] = [{"kind": "color", "value": color} for color in colors]
            if board.get("source"):
                stat = Path(board["source"]).stat()
                frozen["source_identity"] = [stat.st_dev, stat.st_ino]
            digest = hashlib.sha256(canonical(frozen).encode()).hexdigest()
            existing = self.snapshot()["latest"]
            if existing and existing["status"] == "reviewed" and existing["contract_sha256"] == digest:
                return existing
            item = {**frozen, "id": str(uuid.uuid4()), "contract_sha256": digest,
                    "approved": False, "status": "reviewed", "phase": "scope", "error": "",
                    "created_at": time.time(), "steps": [{"name": p, "status": "pending"} for p in recipe["operations"]],
                    "progress": {"completed": 0, "total": len(actors()) if recipe["handler"] == "assemble_environment" else 2 if recipe["handler"] == "interface_change" else probe["count"] if probe else 0,
                                 "actual_model_calls": 0}, "observations": observed, "release": None}
            self._save(item)
            self.ledger.record("mission.reviewed", item["id"], {"contract_sha256": digest, "workflow": workflow,
                               "objective": item["objective"], "source_message": source_message})
            return item

    def refine(self, mission_id: str, bounds: dict) -> dict:
        """Prepare a replacement proposal; never edit an approved contract in place."""
        with self.lock:
            old = self.get(mission_id)
            if old["approved"] or old["status"] != "reviewed":
                raise ValueError("Only an unapproved reviewed workflow can be refined")
            merged = {key: old["bounds"][key] for key in ("max_seconds", "max_agents", "host_facts", "repair_budget", "review_rounds", "priority", "adaptive", "route_ids")
                      if key in old["bounds"]}
            merged.update(bounds)
            new = self.review(old["workflow"], old["objective"], old["acceptance"], merged, old["source_message"])
            if new["id"] != old["id"]:
                old["status"] = "superseded"
                old["replacement"] = new["id"]
                self._save(old)
            return new

    def from_chat(self, action: dict, source_message: int) -> dict:
        """Treat model suggestions as unapproved draft data, never execution authority."""
        if (not isinstance(action, dict) or "workflow" not in action
                or set(action) - {"workflow", "objective", "acceptance", "priority"}
                or action["workflow"] not in {r["id"] for r in recipes()}):
            raise ValueError("The conversation proposed an unsupported workflow contract")
        if self.busy():
            intent = {"id": str(uuid.uuid4()), "source_message": source_message,
                      "workflow": action["workflow"], "action": action, "created_at": time.time(), "status": "queued"}
            with self.ledger.connect() as db:
                db.execute("INSERT INTO mission_intents VALUES (?,?,?)", (intent["id"], "queued", canonical(intent)))
            self.ledger.record("mission.intent.queued", intent["id"],
                               {"source_message": source_message, "workflow": action["workflow"], "approved": False})
            return intent
        return self.review(**action, source_message=source_message)

    def start(self, mission_id: str) -> dict:
        """Record one owner's approval and dispatch the frozen workflow exactly once."""
        with self.lock:
            item = self.get(mission_id)
            if item["approved"]:
                return item
            if self.busy() or item["status"] != "reviewed":
                raise ValueError("Review an idle workflow before starting it")
            if self.providers.configuration().get("revision") != item["provider_revision"]:
                raise ValueError("Provider routes changed. Review their exact configuration again")
            controller = getattr(self.ws, "shared_model_slots", None)
            if controller and controller.limit != item["bounds"].get("controller_limit", DEFAULT_CAPACITY):
                raise ValueError("Controller capacity changed. Review the new limits before starting")
            self._source_unchanged(item)
            self.ws.model_slots.configure(item["bounds"]["max_agents"], adaptive=item["bounds"].get("adaptive", False))
            item.update(approved=True, status="running", approved_at=time.time(),
                        deadline_at=time.time() + item["bounds"]["max_seconds"])
            self._save(item)
            self.ledger.record("mission.approved", mission_id, {"actor": "owner", "contract_sha256": item["contract_sha256"],
                               "source_message": item["source_message"], "scope": item["bounds"]})
            self.cancel.clear()
            self.worker = threading.Thread(target=self._run, args=(mission_id,), name="workspace-mission", daemon=True)
            self.worker.start()
            return item

    def _check(self, item: dict) -> None:
        if self.cancel.is_set():
            raise RuntimeError("Workflow stopped by the owner")
        if time.time() >= item["deadline_at"]:
            raise RuntimeError("The approved workflow deadline was reached")
        if self.providers.configuration()["revision"] != item["provider_revision"]:
            raise ValueError("Provider routing changed during approved work; review its new scope")
        if item.get("adopted_guidance"):
            from .knowledge import lesson_review
            for reference in item["adopted_guidance"]:
                lesson = lesson_review(self.ledger, reference["id"])
                if (lesson["state"] != "adopted" or not lesson["source_health"]["valid"]
                        or lesson["sha256"] != reference["sha256"]):
                    raise ValueError("Approved guidance is unavailable or changed; review the workflow again")

    def _source_unchanged(self, item: dict) -> None:
        if not item.get("source"):
            return
        path = Path(item["source"])
        stat = path.stat()
        if path.resolve() != path or [stat.st_dev, stat.st_ino] != item["source_identity"]:
            raise ValueError("The approved source directory changed identity")
        if item["handler"] in {"operational_review", "capacity_probe"}:
            return  # This read-only playbook must be able to diagnose an unhealthy live lane.
        board = self.ws.environment_board(self.ws.origin)
        live = next(row for row in board["lanes"] if row["name"] == "live")
        if live.get("sha") != item["base_sha"] or not live.get("healthy"):
            raise ValueError("Live changed after this proposal. Review a new proposal against the current release")

    def _step(self, mission_id: str, name: str, status: str = "running", evidence: dict | None = None) -> None:
        with self.lock:
            item = self.get(mission_id)
            self._check(item)
            item["phase"] = name
            row = next((s for s in item["steps"] if s["name"] == name), None)
            if row is not None:
                row["status"] = status
                if evidence is not None:
                    row["evidence"] = evidence
            self._save(item)
        self.ledger.record("mission.step." + status, mission_id, {"step": name, "evidence": evidence})

    def _record(self, mission_id: str, record: dict) -> None:
        with self.lock:
            item = self.get(mission_id)
            if record.get("status") == "assigned":
                self._check(item)
            with self.ledger.connect() as db:
                db.execute("INSERT INTO mission_records(mission_id,role_id,phase,data,created) VALUES (?,?,?,?,?)",
                           (mission_id, record.get("role_id", "controller"), record.get("phase", "assessment"),
                            canonical(record), time.time()))
            if record.get("status") in {"completed", "verified"} and record.get("phase") not in {"integrated_review", "repair"}:
                item["progress"]["completed"] += 1
            if record.get("status") == "completed" and record.get("phase") == "repair":
                item["progress"]["repair_turns_used"] = item["progress"].get("repair_turns_used", 0) + 1
            receipt = record.get("receipt") or {}
            if receipt.get("provider") not in {None, "controller", "human"} and receipt.get("provider_request_attempted", True):
                item["progress"]["actual_model_calls"] += 1
            phase = record.get("phase")
            stages = ("managers", "specialists", "independent_review")
            if phase in stages:
                item["phase"] = phase
                for step in item["steps"]:
                    if step["name"] == phase and step["status"] == "pending":
                        step["status"] = "running"
                    if step["name"] in stages[:stages.index(phase)] and step["status"] == "running":
                        step["status"] = "verified"
            self._save(item)
        self.ledger.record("mission.role.result", mission_id, {"role_id": record.get("role_id"),
                           "phase": record.get("phase"), "status": record.get("status"),
                           "provider": receipt.get("provider"), "model": receipt.get("model")})

    def _turn(self, item: dict, role: dict, task: dict, deadline: float, phase: str) -> dict:
        """Keep failed or uncertain provider attempts in this mission as well as its ledger."""
        try:
            return self.providers.run(role, {**task, "execution_context": {
                "run_id": item["id"], "task_id": item["id"] + ":" + role["id"] + ":" + phase,
                "priority": item["bounds"].get("priority", "normal")}}, self.cancel, deadline)
        except Exception as exc:
            receipt = getattr(exc, "receipt", None)
            if receipt:
                self._record(item["id"], {"role_id": role["id"], "phase": phase,
                                         "status": receipt.get("status", "failed"), "receipt": receipt,
                                         "error": "The provider outcome did not qualify; no transport replay was made."})
            raise

    def _assemble(self, item: dict, deadline: float) -> dict[str, str]:
        from .assessment import assemble_contracts

        mission_id = item["id"]
        self._assert_sources(item)
        contracts = assemble_contracts(actors(), item["observations"], item["bounds"], self.providers,
                                       self.cancel, deadline, lambda row: self._record(mission_id, row),
                                       execution_context={"run_id": item["id"], "priority": item["bounds"].get("priority", "normal")})
        expected = {role["id"] for role in actors()}
        if set(contracts) != expected:
            raise ValueError("The workflow did not return a contract for every manager and role")
        ids = {o["id"] for o in item["observations"]}
        for role in actors():
            validate_contract(contracts[role["id"]], role, ids)
        self._step(mission_id, "managers", "verified", {"count": sum(r["kind"] == "manager" for r in actors())})
        self._step(mission_id, "specialists", "verified", {"count": sum(r["kind"] == "role" for r in actors())})
        plan = {"schema_version": 1, "mission_id": mission_id, "contract_sha256": item["contract_sha256"],
                "common_policy": COMMON_OPERATING_POLICY,
                "contracts": contracts, "coverage": {
                    "managers": sum(role["kind"] == "manager" for role in actors()),
                    "roles": sum(role["kind"] != "manager" for role in actors())},
                "scope": "Workspace operating procedures; no capability grant is created by this file."}
        return {"orchestration_interface/static/team_plan.json": json.dumps(plan, indent=2) + "\n"}

    def _review_contracts(self, item: dict, files: dict[str, str], candidate: dict, deadline: float) -> None:
        """Review real candidate material at the contract stage, before runtime qualification."""
        from .contract_review import ReviewHeld, review_task, validate_verdict

        self._step(item["id"], "independent_review")
        plan = json.loads(files["orchestration_interface/static/team_plan.json"])
        task = review_task(plan["contracts"], actors(), item["observations"], item, candidate)
        self._record(item["id"], {"role_id": "assessor", "phase": "operating_contract_proof", "status": "observed",
                                 "evidence": [task["controller_proof"]], "candidate": candidate,
                                 "receipt": {"provider": "controller", "model_turn": False, "provider_request_attempted": False}})
        reviewer = next(r for r in actors() if r["id"] == "verification.adversarial_reviewer")
        if self.get(item["id"])["progress"]["actual_model_calls"] >= item["bounds"]["max_turns"]:
            raise ValueError("The frozen model-turn budget is exhausted before contract review")
        result = self._turn(item, reviewer, task, deadline, "integrated_review")
        self._record(item["id"], {"role_id": reviewer["id"], "phase": "integrated_review", "status": "completed",
                                 "output": result["output"], "receipt": result["receipt"]})
        try:
            verdict = validate_verdict(result["output"], task)
        except ReviewHeld as held:
            held.task = task
            raise
        self._step(item["id"], "independent_review", "verified",
                   {"model_review": verdict, "candidate": candidate, "runtime_checks_pending": True})

    def _interface(self, item: dict, deadline: float) -> dict[str, str]:
        """Generate real CSS inside the small approved presentation scope."""
        from html.parser import HTMLParser
        from .change import read_base

        self._assert_sources(item)
        original = read_base(Path(item["source"]), item["base_sha"], item["writes"], deadline, lambda: self._check(item))
        path = "orchestration_interface/static/index.html"
        source = Path(item["source"])
        self._check(item)
        entry = _git(source, "--no-replace-objects", "--literal-pathspecs", "ls-tree", "-z", item["base_sha"], "--", path)
        if not entry or entry.count(b"\0") != 1:
            raise ValueError("The approved interface has no ordinary tracked HTML source")
        header, actual = entry.rstrip(b"\0").split(b"\t", 1)
        mode, kind, blob = header.decode().split()
        if actual.decode() != path or kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError("The approved interface HTML must be an ordinary tracked blob")
        size = int(_git(source, "--no-replace-objects", "cat-file", "-s", blob))
        if not 1 <= size <= 128 * 1024:
            raise ValueError("The approved interface HTML exceeds its 128 KiB selector-context bound")
        body = _git(source, "--no-replace-objects", "cat-file", "blob", blob)
        if len(body) != size or b"\0" in body:
            raise ValueError("The approved interface HTML is not bounded text")

        class Selectors(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids, self.classes = set(), set()
                self.stack, self.labels, self.controls = [], [], {}

            def handle_starttag(self, tag, attrs):
                values = dict(attrs)
                identifier = values.get("id") or ""
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,95}", identifier):
                    self.ids.add(identifier)
                self.classes.update(value for value in (values.get("class") or "").split()
                                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,95}", value))
                frame = {"tag": tag, "ignored": values.get("aria-hidden") == "true"}
                if tag == "label":
                    label = {"for": values.get("for"), "text": [], "ids": []}
                    self.labels.append(label)
                    frame["label"] = label
                if identifier in self.ids and tag in {"button", "input", "select", "textarea"}:
                    control = {"tag": tag, "aria_label": values.get("aria-label") or "", "text": []}
                    if tag == "input":
                        control["input_type"] = (values.get("type") or "text").lower()[:32]
                    self.controls[identifier] = control
                    if tag == "button":
                        frame["button"] = control
                    for parent in reversed(self.stack):
                        if "label" in parent:
                            parent["label"]["ids"].append(identifier)
                            break
                if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
                    self.stack.append(frame)

            def handle_endtag(self, tag):
                for index in range(len(self.stack) - 1, -1, -1):
                    if self.stack[index]["tag"] == tag:
                        del self.stack[index:]
                        break

            def handle_data(self, value):
                if any(frame["tag"] in {"script", "style", "option", "textarea"} or frame["ignored"] for frame in self.stack):
                    return
                for frame in self.stack:
                    if "label" in frame:
                        frame["label"]["text"].append(value)
                    if "button" in frame:
                        frame["button"]["text"].append(value)

            def control_labels(self, names):
                bindings = {}
                for label in self.labels:
                    text = " ".join(" ".join(label["text"]).split())[:160]
                    for identifier in ([label["for"]] if label["for"] else label["ids"]):
                        if identifier not in bindings and text:
                            bindings[identifier] = text
                result = {}
                for identifier in sorted(names & self.controls.keys()):
                    control = self.controls[identifier]
                    label = control["aria_label"] or bindings.get(identifier) or " ".join(control["text"])
                    result[identifier] = {"tag": control["tag"], "label": " ".join(label.split())[:160]}
                    if "input_type" in control:
                        result[identifier]["input_type"] = control["input_type"]
                return result

        selectors = Selectors()
        selectors.feed(body.decode("utf-8"))
        selectors.close()
        core = {"performance-open", "operating-open", "mission-priority", "mission-agents", "mission-adaptive", "prompt", "send",
                "mission-open", "mission-start", "mission-review", "mission-workflow"}
        terms = set(re.findall(r"[a-z]{3,}", (item["objective"] + " " + " ".join(item["acceptance"])).lower()))
        def rank(value):
            return (-sum(term in value.lower() for term in terms), value)
        manifest = {"path": path, "base_sha": item["base_sha"], "sha256": hashlib.sha256(body).hexdigest(),
                    "bytes": size, "ids": [], "classes": [], "total_ids": len(selectors.ids),
                    "total_classes": len(selectors.classes), "truncated": True,
                    "controls": selectors.control_labels(core),
                    "scope": "Committed static HTML only; runtime-created elements are not indexed. Omitted selectors are not proven absent."}
        candidates = ([("ids", name) for name in sorted(selectors.ids & core)] +
                      [("classes", name) for name in sorted(selectors.classes, key=rank)] +
                      [("ids", name) for name in sorted(selectors.ids - core, key=rank)])
        for field, name in candidates:
            manifest[field].append(name)
            if len(canonical(manifest).encode()) > 8191:
                manifest[field].pop()
                break
        manifest["truncated"] = (len(manifest["ids"]) < len(selectors.ids) or
                                 len(manifest["classes"]) < len(selectors.classes))
        self._check(item)
        builder = next(r for r in actors() if r["id"] == "builder")
        schema = {"type": "object", "properties": {"content": {"type": "string"}},
                  "required": ["content"], "additionalProperties": False}
        result = self._turn(item, builder, {"objective": item["objective"], "acceptance": item["acceptance"],
            "original": original, "selector_manifest": manifest,
            "request": "Implement the requested interface presentation as real CSS. The stylesheet is loaded last. The bounded selector_manifest lists actual committed element IDs (use #id), class names (use .class), and core controls with their public label, HTML tag and input type. Match the user's visible control label and control type to these bindings before choosing selectors; similar ID spellings do not establish the same control. Coverage counts and any truncation are explicit. Use these and ordinary :root/body/header selectors. Do not invent selectors from control labels or prose names. Use readable contrast and responsive layout. Return complete CSS, not instructions. No remote imports, URLs or hidden interface controls.",
            "output_schema": schema}, deadline, "build")
        self._record(item["id"], {"role_id": builder["id"], "phase": "build", "status": "completed", **result})
        content = result["output"].get("content")
        if (not isinstance(content, str) or not 1 <= len(content.encode()) <= 32000 or
                re.search(r"@import|url\s*\(|expression\s*\(", content, re.I)):
            raise ValueError("The worker did not return a bounded local CSS implementation")
        reviewer = next(r for r in actors() if r["id"] == "reviewer")
        checked = self._turn(item, reviewer, {"phase": "implementation_review",
            "objective": "Independently review the supplied CSS implementation before its candidate is committed and runtime-qualified.",
            "frozen_mission": {key: item[key] for key in ("id", "objective", "acceptance", "bounds")},
            "phase_acceptance": [
                "The supplied stylesheet implements the requested presentation and preserves usable contrast and responsive controls.",
                "The implementation stays within the one approved local stylesheet and introduces no remote resources or hidden controls."],
            "css": content, "css_sha256": hashlib.sha256(content.encode()).hexdigest(),
            "selector_manifest": manifest,
            "later_mandatory_gates": [{"gate": gate, "status": "pending"} for gate in
                ("candidate commit", "rapid-dev", "rapid-test", "stage browser", "live promotion", "main browser", "archive")],
            "request": "Judge CSS implementation quality for the original frozen objective, not final mission acceptance. Check selectors against the supplied committed selector_manifest: IDs use #id and classes use .class. Independently match the requested visible control label AND control type to the core control bindings; an existing selector for a differently labeled control or a checkbox instead of a numeric input does not implement that request. Hold concrete stylesheet defects, including invented selectors that cannot affect the requested controls. The candidate commit, real browsers, deployment environments and release receipt are mandatory controller gates AFTER this phase and are honestly pending; their absence here is not an implementation defect. A passed model verdict cannot stand in for those later checks. Return passed and concrete CSS issues only.",
            "output_schema": {"type": "object", "properties": {"passed": {"type": "boolean"},
                "issues": {"type": "array", "items": {"type": "string"}}},
                "required": ["passed", "issues"], "additionalProperties": False}}, deadline, "independent_review")
        self._record(item["id"], {"role_id": reviewer["id"], "phase": "independent_review", "status": "completed", **checked})
        if checked["output"].get("passed") is not True or checked["output"].get("issues"):
            raise ValueError("Independent implementation review needs attention")
        self._step(item["id"], "build", "verified", {"bytes": len(content.encode())})
        self._step(item["id"], "independent_review", "verified", {"model_review": True, "browser_pending": True})
        return {item["writes"][0]: content}

    def _commit(self, item: dict, files: dict[str, str], revision: int = 0) -> dict:
        """Create an exact public candidate without changing the checkout or its index."""
        self._assert_sources(item)
        self._source_unchanged(item)
        if set(files) != set(item["writes"]):
            raise ValueError("Generated files differ from the approved workflow write scope")
        source = Path(item["source"])
        if type(revision) is not int or not 0 <= revision <= item["bounds"]["review_rounds"]:
            raise ValueError("Candidate repair revision exceeds the approved review budget")
        branch = "mission/" + item["id"] + ("-repair-" + str(revision) if revision else "")
        with tempfile.TemporaryDirectory(dir=self.ledger.directory) as scratch:
            index = str(Path(scratch) / "index")
            _git(source, "read-tree", item["base_sha"], index=index)
            for path, content in files.items():
                if not isinstance(content, str) or len(content.encode()) > 1024 * 1024:
                    raise ValueError("A generated file exceeded its approved size")
                blob = _git(source, "hash-object", "-w", "--stdin", data=content.encode()).decode().strip()
                _git(source, "update-index", "--add", "--cacheinfo", "100644," + blob + "," + path, index=index)
            tree = _git(source, "write-tree", index=index).decode().strip()
        changed = set(_git(source, "diff-tree", "-r", "--no-renames", "--name-only", "-z", item["base_sha"], tree).decode().rstrip("\0").split("\0"))
        if changed != set(files):
            raise ValueError("The candidate has no change or differs from its approved files")
        sha = _git(source, "commit-tree", tree, "-p", item["base_sha"], "-m", "Apply approved workflow " + item["id"]).decode().strip()
        _git(source, "update-ref", "refs/heads/" + branch, sha, "0" * len(sha))
        result = {"sha": sha, "branch": branch, "base": item["base_sha"],
                  "files": {p: hashlib.sha256(c.encode()).hexdigest() for p, c in files.items()}}
        self.ledger.record("mission.candidate.created", item["id"], result)
        return result

    def _deploy(self, item: dict, candidate: dict) -> dict:
        from .browser_checks import browser_check

        origin = self.ws.origin
        self._step(item["id"], "rapid-dev")
        board = self.ws.environment_action("start", {"lane": "rapid-dev", "branch": candidate["branch"]}, origin)
        self._step(item["id"], "rapid-dev", "verified", {"sha": candidate["sha"]})
        self._step(item["id"], "rapid-test")
        board = self.ws.environment_action("test", {"sha": candidate["sha"]}, origin)
        if not board.get("last_test", {}).get("passed"):
            raise ValueError("Independent application qualification failed")
        self._step(item["id"], "rapid-test", "verified", board["last_test"])
        self._step(item["id"], "stage")
        if item["deadline_at"] - time.time() < 30:
            raise ValueError("Insufficient approved time remains for stage browser checks")
        board = self.ws.environment_action("promote", {"lane": "stage", "sha": candidate["sha"]}, origin)
        staged = next(l for l in board["lanes"] if l["name"] == "stage")
        checks = browser_check(staged["url"], self.directory / item["id"] / "stage-browser", item.get("visual_checks", []))
        if checks.get("passed") is not True:
            raise ValueError("Independent staged browser checks failed")
        self._step(item["id"], "stage", "verified", {"sha": candidate["sha"], "browser": checks})
        self._step(item["id"], "live")
        self._check(item)
        self._assert_sources(item)
        board = self.ws.environment_action("promote", {"lane": "live", "sha": candidate["sha"], "confirmation": "live"}, origin)
        if any(l.get("sha") != candidate["sha"] or not l.get("healthy") for l in board["lanes"]):
            raise ValueError("Not all four environments run the approved revision")
        live = self.ws.live_frontend.snapshot()
        if live.get("sha") != candidate["sha"]:
            raise ValueError("The main application did not activate the approved live frontend")
        live_checks = item.get("visual_checks", [])
        if item["handler"] == "assemble_environment":
            live_checks = [{"kind": "text", "selector": "#team-summary", "contains": "assembled"}]
        main = browser_check(self.ws.url, self.directory / item["id"] / "live-browser", live_checks)
        if (main.get("passed") is not True or not main.get("viewports") or
                any(viewport.get("revision") != candidate["sha"] for viewport in main["viewports"])):
            raise ValueError("The promoted main interface failed independent browser verification")
        self._step(item["id"], "live", "verified", {**live, "browser": main})
        return live

    def _archive(self, mission_id: str, candidate: dict | None, release: dict | None) -> dict:
        """Save an operational example and exercise source-linked retrieval and archival."""
        item = self.get(mission_id)
        with self.ledger.connect() as db:
            records = [json.loads(row[0]) for row in db.execute("SELECT data FROM mission_records WHERE mission_id=? ORDER BY id", (mission_id,))]
        archive = self.directory / mission_id / "archive"
        archive.mkdir(mode=0o700, parents=True, exist_ok=True)
        report = {"mission": item, "records": records, "candidate": candidate, "release": release,
                  "limits": "Actual scoped role consultations and controller/browser checks; not proof of every domain's future host tools or universal provider reliability."}
        (archive / "report.private.json").write_text(json.dumps(report, indent=2) + "\n")
        approval_step = ("4. Approve the workflow once. Follow real role receipts and the four environment gates."
                         if item["writes"] else
                         "4. Approve the read-only workflow once. Follow its recorded controller operations and report; no deployment is authorized.")
        if item["handler"] == "capacity_probe":
            approval_step = ("4. Review the exact configured route IDs and maximum inference-call count, then approve once. "
                             "Follow actual provider receipts and the saved timing report; no deployment or model loading is authorized.")
        text = "\n".join(["# Workflow example: " + item["workflow"], "", item["objective"], "",
            "1. Open a clean installation and finish its provider setup.",
            "2. Send the objective above to the main conversation.",
            "3. Review the exact workspace, observations, provider routes, time and concurrency bounds.",
            approval_step,
            ("5. Refresh the same main page after live promotion; reopen this workflow's evidence."
             if release else "5. Read the recorded report and this workflow's evidence; no live release is claimed."),
            "6. Ask what changed, or run the read-only environment-check workflow to detect drift.", "",
            "Mission: " + mission_id, "Contract: " + item["contract_sha256"],
            "Reviewed bounds: " + canonical(item["bounds"]),
            "Candidate: " + (candidate or {}).get("sha", "not created"),
            "Live: " + (release or {}).get("sha", "not promoted"), "",
            "Private observations and provider receipts stay in the installation archive. Reusable public templates contain no private state."])
        (archive / "example.md").write_text(text + "\n")
        self.ledger.save_mission_lesson(mission_id, "Observed workflow " + mission_id + ": " + item["objective"] +
                                ". Live revision " + (release or {}).get("sha", "not promoted") +
                                ". Role participation and independent runtime qualification are separate receipts.")
        self.ledger.record("mission.archived", mission_id, {"example": "missions/" + mission_id + "/archive/example.md",
                           "report_sha256": hashlib.sha256((archive / "report.private.json").read_bytes()).hexdigest(),
                           "objective": item["objective"], "release_sha": (release or {}).get("sha")})
        retrieved = recall(self.ledger, item["objective"])
        with self.ledger.connect() as db:
            count = db.execute("SELECT count(*) FROM mission_records WHERE mission_id=?", (mission_id,)).fetchone()[0]
        return {"path": str(archive), "records": count, "retrieved_sources": [r["source"] for r in retrieved["matches"]],
                "example_url": "/api/missions/example?id=" + mission_id}

    def _run(self, mission_id: str) -> None:
        item = self.get(mission_id)
        candidate = release = None
        deadline = time.monotonic() + item["bounds"]["max_seconds"]
        try:
            self._step(mission_id, "scope", "verified", {"contract_sha256": item["contract_sha256"], "actor": "owner"})
            if item["handler"] in {"assemble_environment", "environment_check"}:
                self._step(mission_id, "observe")
                observed = self.observe(item["bounds"]["host_facts"])
                # Installation facts are dated again at execution; the frozen approved base remains separate.
                item = self.get(mission_id)
                item["observations"] = observed
                self._save(item)
                self._step(mission_id, "observe", "verified", {"sources": [o["id"] for o in observed]})
                self._assert_sources(item)
            if item["handler"] == "assemble_environment":
                self._step(mission_id, "managers")
                files = self._assemble(item, deadline)
                self._step(mission_id, "assemble", "verified", {"contracts": len(actors())})
            elif item["handler"] == "interface_change":
                self._step(mission_id, "build")
                files = self._interface(item, deadline)
            elif item["handler"] == "capacity_probe":
                from .capacity_probe import execute_capacity_probe

                self._step(mission_id, "providers", "verified", {"provider_revision": item["provider_revision"],
                           "route_ids": item["probe"]["route_ids"], "max_model_calls": item["probe"]["count"]})
                self._step(mission_id, "probe")
                report = execute_capacity_probe(self.ws, item, deadline, self.cancel,
                                                lambda record: self._record(mission_id, record))
                current = self.get(mission_id)
                current["capacity_report"] = report
                self._save(current)
                if report["status"] != "completed":
                    raise RuntimeError("Capacity check " + report["status"] + "; inspect its original request receipts")
                self._step(mission_id, "probe", "verified", {"completed": report["completed"],
                           "attempted_requests": report["attempted_requests"], "peak": report["peak"]})
                self._step(mission_id, "report", "verified", report)
                files = {}
            elif item["handler"] == "operational_review":
                from .runbooks import execute_runbook

                current = self.get(mission_id)
                current["progress"]["total"] = len(item["runbook"]["steps"])
                self._save(current)

                def operation_result(record: dict) -> None:
                    state = record["status"]
                    self._record(mission_id, record)
                    projected = "verified" if state == "completed" else "running" if state in {"submitted", "started"} else state
                    evidence = record.get("output") or {"receipt": record["receipt"]}
                    with self.lock:
                        observed = self.get(mission_id)
                        observed["phase"] = record["step_id"]
                        step = next(row for row in observed["steps"] if row["name"] == record["step_id"])
                        step.update(status=projected, evidence=evidence)
                        self._save(observed)
                    self.ledger.record("mission.step." + projected, mission_id,
                                       {"step": record["step_id"], "evidence": evidence})

                result = execute_runbook(self.ws, item, deadline, self.cancel, operation_result)
                current = self.get(mission_id)
                current["operation_report"] = result
                current["attention_required"] = result["status"] == "needs_attention"
                self._save(current)
                if result["status"] not in {"completed", "needs_attention"}:
                    raise RuntimeError("Operational review " + result["status"] + ": inspect its retained step report")
                files = {}
            else:
                previous = self.ledger.get("accepted_environment_observations")
                old = {r["kind"]: r.get("comparison_sha256", r["sha256"]) for r in json.loads(previous or "[]")}
                drift = [r["kind"] for r in item["observations"] if old.get(r["kind"]) != r.get("comparison_sha256", r["sha256"])]
                self._step(mission_id, "independent_review", "verified", {"comparison": "content fingerprints", "drift": drift})
                self._step(mission_id, "report", "verified", {"drift": drift, "writes": False})
                files = {}
            if files:
                candidate = self._commit(item, files)
                if item["handler"] == "assemble_environment":
                    from .assessment import repair_contracts
                    from .contract_review import ReviewHeld, affected_roles

                    remaining_repairs = item["bounds"]["repair_budget"]
                    for review_round in range(1, item["bounds"]["review_rounds"] + 1):
                        current = self.get(mission_id)
                        current["progress"]["review_round"] = review_round
                        self._save(current)
                        try:
                            self._review_contracts(item, files, candidate, deadline)
                            break
                        except ReviewHeld as held:
                            if review_round >= item["bounds"]["review_rounds"] or not remaining_repairs:
                                raise
                            targets = affected_roles(held.verdict, actors(), remaining_repairs)
                            if (self.get(mission_id)["progress"]["actual_model_calls"] + len(targets) + 1
                                    > item["bounds"]["max_turns"]):
                                raise ValueError("The frozen budget cannot cover these repairs and another independent review") from None
                            self._step(mission_id, "assemble")
                            plan = json.loads(files["orchestration_interface/static/team_plan.json"])
                            proof = held.task["controller_proof"]
                            repair_evidence = [proof if entry["id"] == proof["id"] else entry
                                               for entry in held.task["evidence"]]
                            repaired = repair_contracts(targets, actors(), plan["contracts"], held.verdict["issues"],
                                                        repair_evidence, item["bounds"], self.providers,
                                                        self.cancel, deadline, lambda record: self._record(mission_id, record),
                                                        candidate=candidate,
                                                        execution_context={"run_id": item["id"], "priority": item["bounds"].get("priority", "normal")},
                                                        contract_evidence_ids={o["id"] for o in item["observations"]})
                            plan["contracts"] = repaired
                            plan["repair_round"] = review_round
                            files = {"orchestration_interface/static/team_plan.json": json.dumps(plan, indent=2) + "\n"}
                            remaining_repairs -= len(targets)
                            self.ledger.record("mission.contracts.repaired", mission_id,
                                               {"roles": targets, "review_round": review_round, "previous_candidate": candidate})
                            candidate = self._commit(item, files, revision=review_round)
                            self._step(mission_id, "assemble", "verified",
                                       {"targeted_repairs": len(targets), "candidate": candidate})
                release = self._deploy(item, candidate)
            archive = self._archive(mission_id, candidate, release)
            with self.lock:
                current = self.get(mission_id)
                current.update(phase="archive", release=release, candidate=candidate,
                               archive=archive, capacity=self.ws.model_slots.snapshot())
                self._save(current)
            completion = self.directory / mission_id / "archive" / "completion.private.json"
            completion.write_text(json.dumps({**current, "status": "runtime_verified",
                                             "final_status_source": "The append-only mission.completed receipt follows successful source sealing."}, indent=2) + "\n")
            recall(self.ledger, item["objective"])
            self._memory_proof(mission_id)
            self._seal(mission_id)
            with self.lock:
                current = self.get(mission_id)
                current.update(status="completed", phase="completed", completed_at=time.time())
                self._save(current)
            self.ledger.add_message("assistant", "Workflow completed: " + item["objective"] +
                                    (". The checked revision is live; refresh this page to use it." if release else
                                     ". Its read-only report found items needing attention; no repair was deployed." if current.get("attention_required") else
                                     ". Its read-only report is ready."))
            self.ledger.record("mission.completed", mission_id, {"objective": item["objective"], "sha": (release or {}).get("sha")})
            recall(self.ledger, item["objective"])
            if release:
                self.ledger.set("accepted_environment_observations", canonical(self.observe(item["bounds"]["host_facts"])))
        except Exception as exc:
            with self.lock:
                current = self.get(mission_id)
                actual_live = self.ws.live_frontend.snapshot()
                if actual_live.get("sha") != item.get("base_sha") and candidate and actual_live.get("sha") == candidate["sha"]:
                    release = actual_live
                current.update(status="stopped" if self.cancel.is_set() else "needs_attention",
                               error=str(exc)[:800], candidate=candidate, release=release,
                               capacity=self.ws.model_slots.snapshot())
                current["error_summary"] = "This workflow paused at " + current["phase"].replace("_", " ") + ". Open Evidence for the recorded reason; completed assignments were kept."
                step = next((s for s in current["steps"] if s["name"] == current["phase"]), None)
                if step is not None:
                    step["status"] = "needs_attention"
                    step["error"] = current["error"]
                self._save(current)
            self.ledger.record("mission.held", mission_id, {"phase": current["phase"], "error": current["error"],
                               "candidate": candidate, "release": release})
            self.ledger.add_message("system", current["error_summary"] +
                                    (" The promoted revision is recorded, with the failed check still visible." if release else " The existing live release is retained.") +
                                    " Submitted turns were not replayed.")
            try:
                archive = self._archive(mission_id, candidate, release)
                current = self.get(mission_id)
                current["archive"] = archive
                self._save(current)
                self._seal(mission_id)
            except (ValueError, RuntimeError, OSError):
                self.ledger.record("mission.archive.held", mission_id, {"records_retained": True})
        finally:
            from .knowledge import record_experience
            try:
                experience = record_experience(self.ledger, self.get(mission_id))
                current = self.get(mission_id)
                current["experience"] = {key: experience[key] for key in ("id", "sha256", "outcome")}
                self._save(current)
            except (ValueError, OSError, sqlite3.Error) as exc:
                self.ledger.record("knowledge.capture.held", mission_id, {"reason": str(exc)[:300]})
            self.ws.model_slots.configure(DEFAULT_CAPACITY, adaptive=True)
            self._prepare_queued()

    def _prepare_queued(self) -> None:
        """Prepare the latest follow-up against the new live base, without approving it."""
        with self.ledger.connect() as db:
            rows = db.execute("SELECT id,data FROM mission_intents WHERE status='queued' ORDER BY rowid").fetchall()
        if not rows:
            return
        latest = json.loads(rows[-1]["data"])
        try:
            proposal = self.review(**latest["action"], source_message=latest["source_message"])
            with self.ledger.connect() as db:
                db.execute("UPDATE mission_intents SET status='superseded' WHERE status='queued'")
                db.execute("UPDATE mission_intents SET status='proposed' WHERE id=?", (latest["id"],))
            self.ledger.record("mission.intent.proposed", proposal["id"],
                               {"source_intent": latest["id"], "earlier_intents": [r["id"] for r in rows[:-1]], "approved": False})
        except (ValueError, RuntimeError, OSError):
            self.ledger.record("mission.intent.held", latest["id"], {"approved": False})

    def _memory_proof(self, mission_id: str) -> dict:
        """Retain actual retrieval, relationship and archival readback for this workflow."""
        query = recall(self.ledger, "manager.security operating contract")
        absent = recall(self.ledger, "absent" + uuid.uuid4().hex)
        with closing(sqlite3.connect((self.ledger.directory / "memory.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            relations = dict(db.execute("SELECT rel,count(*) FROM edges WHERE src=? OR src IN (SELECT dst FROM edges WHERE src=? AND rel='produced') GROUP BY rel",
                                        ("mission:" + mission_id, "mission:" + mission_id)))
            role_nodes = db.execute("SELECT count(DISTINCT dst) FROM edges WHERE rel='assigned_to' AND src IN (SELECT dst FROM edges WHERE src=? AND rel='produced')",
                                    ("mission:" + mission_id,)).fetchone()[0]
        proof = {"mission_id": mission_id, "role_nodes": role_nodes, "relations": relations,
                 "retrieved_sources": [r["source"] for r in query["matches"]],
                 "absent_source_returns_empty": not absent["matches"]}
        path = self.directory / mission_id / "archive" / "memory-proof.private.json"
        path.write_text(json.dumps(proof, indent=2) + "\n")
        self.ledger.record("mission.memory.verified", mission_id, proof)
        return proof

    def _seal(self, mission_id: str) -> dict:
        """Bind retained sources after the final report, completion and memory proof exist."""
        from .provenance import seal_archive

        seal = seal_archive(self.directory / mission_id / "archive")
        self.ledger.set("mission_archive:" + mission_id, canonical(seal))
        current = self.get(mission_id)
        if current.get("archive"):
            current["archive"]["manifest_sha256"] = seal["manifest_sha256"]
            self._save(current)
        if current.get("release"):
            self.ledger.set("last_released_mission", mission_id)
        self.ledger.record("mission.archive.sealed", mission_id, {"manifest_sha256": seal["manifest_sha256"], "files": len(seal["files"])})
        return seal

    def stop(self, mission_id: str) -> dict:
        """Stop only the current installation's workflow and its owned turns."""
        with self.lock:
            item = self.get(mission_id)
            if item["status"] == "running":
                self.cancel.set()
            return item

    def close(self) -> None:
        """Release owned workflow activity without replaying unfinished work."""
        self.cancel.set()
        if self.worker and self.worker is not threading.current_thread():
            self.worker.join(timeout=5)
