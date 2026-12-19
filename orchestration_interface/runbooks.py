"""Bounded runbook DAGs with durable claims and no replay of unknown work."""

from __future__ import annotations

import copy
import json
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .capacity import MAX_CAPACITY
from .operations import OperationContext, canonical, fingerprint, invoke_operation, operation_registry
from .provider_workers import validate_schema

_ACTIVE: set[tuple[str, str]] = set()
_LOCK = threading.RLock()
CONTROLLER_INSTANCE = str(uuid.uuid4())
STEPS = [
    {"id": "validate", "operation": "runbook.validate", "version": 1, "needs": [], "parameters": {}},
    {"id": "workspace", "operation": "workspace.inspect", "version": 1, "needs": ["validate"], "parameters": {}},
    {"id": "environments", "operation": "environments.inspect", "version": 1, "needs": ["workspace"], "parameters": {}},
    {"id": "archives", "operation": "archives.verify", "version": 1, "needs": ["workspace"], "parameters": {}},
    {"id": "retrieval", "operation": "memory.recall", "version": 1, "needs": ["archives"], "parameters": {}},
    {"id": "experience", "operation": "experience.review", "version": 1, "needs": ["retrieval"], "parameters": {}},
    {"id": "baseline", "operation": "baseline.compare", "version": 1,
     "needs": ["workspace", "environments", "archives"], "parameters": {}},
    {"id": "next_work", "operation": "next_work.propose", "version": 1,
     "needs": ["baseline", "experience"], "parameters": {}},
    {"id": "report", "operation": "report.compose", "version": 1, "needs": ["next_work"], "parameters": {}},
]
DEFAULT_RUNBOOK = {"schema_version": 1, "id": "operational_review", "version": 1,
                   "name": "Review this operating workspace", "writes": [], "steps": STEPS}


def active_run_ids(ledger: Any) -> set[str]:
    """Return only runs owned by this controller instance, without DB mutation."""
    with _LOCK:
        return {run_id for directory, run_id in _ACTIVE if directory == str(ledger.directory)}


def validate_runbook(value: Any) -> dict:
    """Validate typed operations and a finite acyclic dependency graph before work."""
    if (not isinstance(value, dict) or set(value) != {"schema_version", "id", "version", "name", "writes", "steps"}
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or type(value["version"]) is not int or value["version"] != 1
            or not isinstance(value["id"], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value["id"])
            or not isinstance(value["name"], str) or not 1 <= len(value["name"]) <= 120
            or value["writes"] != [] or not isinstance(value["steps"], list) or not 1 <= len(value["steps"]) <= 32):
        raise ValueError("Runbook schema, identity or read-only boundary is invalid")
    registry = {row["id"]: row for row in operation_registry()["operations"]}
    known, operations = {}, set()
    for step in value["steps"]:
        if (not isinstance(step, dict) or set(step) != {"id", "operation", "version", "needs", "parameters"}
                or not isinstance(step["id"], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", step["id"])
                or step["id"] in known or not isinstance(step["operation"], str)
                or step["operation"] not in registry
                or step["operation"] in operations
                or type(step["version"]) is not int or step["version"] != registry[step["operation"]]["version"]
                or not registry[step["operation"]]["implemented"] or not registry[step["operation"]]["read_only"]
                or not isinstance(step["needs"], list) or len(step["needs"]) > 16
                or any(not isinstance(key, str) for key in step["needs"])
                or len(set(step["needs"])) != len(step["needs"]) or step["id"] in step["needs"]
                or not isinstance(step["parameters"], dict)):
            raise ValueError("A runbook step changes an admitted typed operation")
        validate_schema(step["parameters"], registry[step["operation"]]["parameters"])
        known[step["id"]] = step
        operations.add(step["operation"])
    if any(set(step["needs"]) - set(known) for step in known.values()):
        raise ValueError("A runbook dependency does not exist")
    done, ordered = set(), []
    while len(done) < len(known):
        ready = next((step for step in value["steps"] if step["id"] not in done and set(step["needs"]) <= done), None)
        if ready is None:
            raise ValueError("Runbook dependency graph contains a cycle")
        done.add(ready["id"])
        ordered.append(copy.deepcopy(ready))
    ancestors = {}
    for step in ordered:
        ancestors[step["id"]] = set(step["needs"]) | set().union(*(ancestors[key] for key in step["needs"]))
        provided = {known[key]["operation"] for key in ancestors[step["id"]]}
        if set(registry[step["operation"]]["requires_operations"]) - provided:
            raise ValueError("An operation is missing a required typed dependency")
    return {**copy.deepcopy(value), "steps": ordered}


def runbook_catalog(ws: Any | None = None) -> dict:
    """Describe callable operations and their exact built-in dependency graph."""
    book = validate_runbook(DEFAULT_RUNBOOK)
    return {"schema_version": 1, "runbooks": [{**book, "definition_sha256": fingerprint(book)}],
            "registry": operation_registry(ws), "automatic_mutation": False}


def _initialize(ledger: Any) -> None:
    with ledger.connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS operation_runs (
                run_id TEXT PRIMARY KEY, contract_sha256 TEXT NOT NULL,
                status TEXT NOT NULL, report TEXT, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS operation_claims (
                run_id TEXT NOT NULL, step_id TEXT NOT NULL, receipt_id TEXT NOT NULL,
                PRIMARY KEY(run_id,step_id));
            CREATE TABLE IF NOT EXISTS operation_step_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                step_id TEXT NOT NULL, operation_id TEXT NOT NULL, status TEXT NOT NULL,
                data TEXT NOT NULL, created REAL NOT NULL);
            CREATE TRIGGER IF NOT EXISTS operation_event_no_update BEFORE UPDATE ON operation_step_events
                BEGIN SELECT RAISE(ABORT,'operation receipts are append only'); END;
            CREATE TRIGGER IF NOT EXISTS operation_event_no_delete BEFORE DELETE ON operation_step_events
                BEGIN SELECT RAISE(ABORT,'operation receipts are retained'); END;
            CREATE TRIGGER IF NOT EXISTS operation_claim_no_update BEFORE UPDATE ON operation_claims
                BEGIN SELECT RAISE(ABORT,'operation claims are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS operation_claim_no_delete BEFORE DELETE ON operation_claims
                BEGIN SELECT RAISE(ABORT,'operation claims are retained'); END;
            CREATE TRIGGER IF NOT EXISTS operation_run_contract BEFORE UPDATE ON operation_runs
                WHEN NEW.contract_sha256 IS NOT OLD.contract_sha256
                BEGIN SELECT RAISE(ABORT,'runbook approval is immutable'); END;
        """)


def execute_runbook(ws: Any, item: dict, deadline: float, cancel: threading.Event,
                    on_step: Callable[[dict], None]) -> dict:
    """Execute a frozen read-only playbook once, retaining every step transition.

    The caller owns mission approval and archival. ``deadline`` is the original
    absolute monotonic deadline. A new invocation of an interrupted run does not
    repeat a claimed operation, even though these operations have no host writes.
    """
    if item.get("handler") == "operational_review" and "runbook" not in item:
        raise ValueError("This mission has no frozen runbook; prepare a new review before execution")
    definition = validate_runbook(item["runbook"] if "runbook" in item else DEFAULT_RUNBOOK)
    bounds = item.get("bounds", {})
    if (not isinstance(item.get("id"), str) or not re.fullmatch(r"[a-f0-9-]{36}", item["id"])
            or item.get("approved") is not True or item.get("writes", []) != [] or bounds.get("automatic_retries", 0) != 0
            or bounds.get("scope", "workspace") != "workspace" or not callable(on_step)
            or type(bounds.get("max_seconds")) is not int or not 1 <= bounds["max_seconds"] <= 3600
            or type(bounds.get("max_agents", 1)) is not int or not 1 <= bounds.get("max_agents", 1) <= MAX_CAPACITY
            or not isinstance(cancel, threading.Event) or type(deadline) not in (int, float)
            or not math.isfinite(deadline) or deadline > time.monotonic() + bounds.get("max_seconds", 0) + 1):
        raise ValueError("Runbook execution requires a bounded workspace read-only grant")
    registry = {row["id"]: row for row in operation_registry(ws)["operations"]}
    project = Path(ws.director.project).absolute()
    identity = project.stat() if project.exists() else None
    bindings = {"workspace": str(project), "state": str(ws.ledger.directory),
                "workspace_identity": [identity.st_dev, identity.st_ino] if identity else None,
                "source": item.get("source"), "source_identity": item.get("source_identity")}
    contract = fingerprint({"runbook": definition, "bounds": bounds, "base_sha": item.get("base_sha"),
                            "objective": item.get("objective"), "bindings": bindings,
                            "operations": {s["operation"]: registry[s["operation"]]["definition_sha256"]
                                           for s in definition["steps"]}})
    ledger, run_id = ws.ledger, item["id"]
    _initialize(ledger)
    active_key = (str(ledger.directory), run_id)
    with _LOCK, ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT * FROM operation_runs WHERE run_id=?", (run_id,)).fetchone()
        if old and old["contract_sha256"] != contract:
            raise ValueError("An existing run ID cannot change its runbook, bounds or bindings")
        if old and old["report"]:
            return {**json.loads(old["report"]), "reused": True}
        if old and active_key in _ACTIVE:
            return {"run_id": run_id, "status": "in_progress", "model_calls": 0, "deployments": 0,
                    "reused": True, "reason": "The original execution still owns its operation claims"}
        interrupted = bool(old)
        if not old:
            db.execute("INSERT INTO operation_runs VALUES (?,?,?,NULL,?)", (run_id, contract, "running", time.time()))
        _ACTIVE.add(active_key)
    results = {}

    def emit(step: dict, status: str, receipt: dict, **extra: Any) -> dict:
        spec = registry[step["operation"]]
        record = {"run_id": run_id, "step_id": step["id"], "task_id": run_id + ":" + step["id"],
                  "role_id": spec["owner_role_id"], "team_id": spec["owner_team_id"],
                  "manager_role_id": spec["manager_role_id"], "phase": "operation", "status": status,
                  "operation": step["operation"], "version": step["version"], "receipt": receipt, **extra}
        with ledger.connect() as db:
            db.execute("INSERT INTO operation_step_events(run_id,step_id,operation_id,status,data,created) VALUES (?,?,?,?,?,?)",
                       (run_id, step["id"], step["operation"], status, canonical(record), time.time()))
        event = "started" if status == "started" else "submitted" if status == "submitted" else "finished"
        ledger.record("operation.step." + event, receipt["id"], record)
        on_step(copy.deepcopy(record))
        return record

    def receipt_for(step: dict, receipt_id: str) -> dict:
        spec = registry[step["operation"]]
        return {"id": receipt_id, "run_id": run_id, "step_id": step["id"],
                "task_id": run_id + ":" + step["id"], "role_id": spec["owner_role_id"],
                "provider": "controller", "executor": "controller", "model_turn": False,
                "provider_request_attempted": False, "inference_verified": False,
                "owner_pid": os.getpid(), "controller_instance": CONTROLLER_INSTANCE,
                "deadline_at": time.time() + max(0, deadline - time.monotonic()),
                "operation_definition_sha256": spec["definition_sha256"],
                "idempotency_key": fingerprint({"run_id": run_id, "step_id": step["id"], "contract": contract}),
                "local_execution_confirmed": False, "resource_bindings": []}

    try:
        failed, stopped = None, False
        if interrupted:
            with ledger.connect() as db:
                rows = db.execute("SELECT step_id,receipt_id FROM operation_claims WHERE run_id=?", (run_id,)).fetchall()
                previous = db.execute("SELECT step_id,status,data FROM operation_step_events WHERE run_id=? ORDER BY sequence", (run_id,)).fetchall()
            claimed = {row["step_id"]: row["receipt_id"] for row in rows}
            completed = {row["step_id"]: json.loads(row["data"]) for row in previous if row["status"] in {"completed", "failed", "stopped"}}
        else:
            claimed = {}
        for step in definition["steps"]:
            if interrupted:
                if step["id"] in completed:
                    results[step["id"]] = {**completed[step["id"]], "reused": True}
                    continue
                receipt = receipt_for(step, claimed.get(step["id"], str(uuid.uuid4())))
                results[step["id"]] = emit(step, "uncertain" if step["id"] in claimed else "blocked", receipt,
                    error="The prior execution stopped before its outcome was reconciled; no operation was replayed")
                continue
            if failed or stopped or cancel.is_set() or time.monotonic() >= deadline:
                stopped = stopped or cancel.is_set() or time.monotonic() >= deadline
                results[step["id"]] = emit(step, "stopped" if stopped else "blocked",
                    receipt_for(step, str(uuid.uuid4())), blocked_by=[failed] if failed else [],
                    error="The original deadline/cancellation or an earlier operation prevents dispatch")
                continue
            receipt = receipt_for(step, str(uuid.uuid4()))
            with ledger.connect() as db:
                db.execute("INSERT INTO operation_claims VALUES (?,?,?)", (run_id, step["id"], receipt["id"]))
            emit(step, "submitted", receipt)
            started = time.monotonic()
            try:
                receipt.update(started_at=time.time(), status="started",
                               input_source_ids=list(dict.fromkeys(ref for dep in step["needs"]
                                   for ref in results[dep].get("output", {}).get("source_ids", []))))
                emit(step, "started", receipt)
                if cancel.is_set() or time.monotonic() >= deadline:
                    stopped = True
                    results[step["id"]] = emit(step, "stopped", receipt,
                        error="The original deadline or cancellation stopped dispatch")
                    continue
                output = invoke_operation(step["operation"], OperationContext(ws, item, definition, results), step["parameters"])
                receipt.update(status="completed", local_execution_confirmed=True,
                               duration_seconds=round(time.monotonic() - started, 6),
                               output_sha256=fingerprint(output), source_ids=output["source_ids"],
                               resource_bindings=[{"source_id": s["id"], "sha256": s["sha256"]} for s in output["sources"]])
                if cancel.is_set() or time.monotonic() >= deadline:
                    stopped = True
                    receipt["status"] = "stopped"
                results[step["id"]] = emit(step, receipt["status"], receipt, output=output)
            except Exception as exc:
                failed = step["id"]
                receipt.update(status="failed", error_type=type(exc).__name__,
                               duration_seconds=round(time.monotonic() - started, 6))
                results[step["id"]] = emit(step, "failed", receipt,
                    error="The controller operation failed; inspect its receipt and sources before new work")
        final = next((r.get("output", {}).get("data", {}) for r in results.values()
                      if r["operation"] == "report.compose"), {})
        status = ("uncertain" if interrupted else "stopped" if stopped else "needs_attention"
                  if failed or final.get("state") in {"blocked", "needs_attention"} else "completed")
        report = {"schema_version": 1, "run_id": run_id, "runbook_id": definition["id"],
                  "runbook_version": definition["version"], "contract_sha256": contract, "status": status,
                  "findings": final.get("findings", []), "proposals": final.get("proposals", []),
                  "experience_candidates": final.get("experience_candidates", []),
                  "steps": list(results.values()), "model_calls": 0, "deployments": 0,
                  "source_ids": list(dict.fromkeys(ref for r in results.values()
                      for ref in r.get("output", {}).get("source_ids", []))),
                  "policy_changes": [], "reused": False}
        with ledger.connect() as db:
            db.execute("UPDATE operation_runs SET status=?,report=? WHERE run_id=?", (status, canonical(report), run_id))
        ledger.record("operation.run.finished", run_id, {"status": status, "contract_sha256": contract,
                                                        "model_calls": 0, "deployments": 0})
        return report
    finally:
        with _LOCK:
            _ACTIVE.discard(active_key)
