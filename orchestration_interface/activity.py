"""Read-only, role-specific activity derived from controller-owned evidence."""

from __future__ import annotations

import json
import time
from typing import Any


STARTED = ("worker.turn.started", "operation.step.started", "director.turn.started")
SUBMITTED = ("worker.turn.submitted", "operation.step.submitted", "director.turn.submitted")
FINISHED = ("worker.turn.finished", "operation.step.finished", "director.turn.finished")
EVENT_KINDS = (*STARTED, *SUBMITTED, *FINISHED)
TERMINAL = {"completed", "failed", "needs_attention", "uncertain", "stopped",
            "timed_out", "cancelled", "expired", "escalated"}


def _data(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return {}
    return value if isinstance(value, dict) else {}


def _text(value: Any, limit: int = 240) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _number(value: Any) -> float | None:
    return float(value) if type(value) in {int, float} else None


def _receipt(record: dict) -> dict:
    return {**record, **_data(record.get("receipt"))}


def _checking(role_id: str, phase: Any) -> bool:
    return (any(word in str(phase).lower() for word in
                ("review", "check", "verify", "validat", "test")) or
            role_id == "reviewer" or role_id.startswith("verification.") or
            role_id.endswith((".verifier", ".reviewer", ".checker")))


def _observation(role_id: str, status: str, value: dict, created: float,
                 evidence: dict, *, operation: str, run_id: str | None = None,
                 phase: Any = None, active: bool = False) -> dict:
    result = {"state": status, "active": active, "as_of": created,
              "operation": operation, "run_id": _text(run_id),
              "task_id": _text(value.get("task_id") or value.get("step_id")),
              "receipt_id": _text(value.get("id") or value.get("receipt_id")),
              "provider": _text(value.get("provider"), 80),
              "model": _text(value.get("model"), 120),
              "activity_kind": _text(value.get("activity"), 80),
              "remote_execution_confirmed": value.get("remote_execution_confirmed") is True,
              "evidence": [evidence], "last_result": None,
              "counts": {"completed": 0, "failed": 0, "uncertain": 0}}
    if active and _checking(role_id, phase):
        result["state"] = "checking"
    return result


def _terminal_state(status: Any, value: dict) -> str:
    if status in {"stopped", "cancelled"}:
        return "idle"
    if status in {"uncertain", "timed_out", "expired"}:
        return "uncertain"
    if status in {"completed", "verified", "succeeded"}:
        return "completed"
    return "blocked"


def project_activity(ws: Any) -> dict[str, dict]:
    """Project real activity for each configured seat without starting any work.

    A submitted receipt means admitted/queued, not inference. Only a started
    receipt with a still-live run/deadline can light a role. HTTP submission is
    an in-flight provider request, never proof of remote model execution.
    Aggregate capacity counters and registered leases cannot light a model.
    """
    now = time.time()
    roles = {**getattr(getattr(ws, "roster", None), "roles", {}),
             **getattr(getattr(ws, "managers", None), "roles", {})}
    result = {key: {"state": "configured", "active": False, "as_of": None,
                    "operation": "Configured; no observed operation", "run_id": None,
                    "task_id": None, "receipt_id": None, "provider": None, "model": None,
                    "activity_kind": None, "remote_execution_confirmed": False,
                    "evidence": [], "last_result": None,
                    "counts": {"completed": 0, "failed": 0, "uncertain": 0}}
              for key in roles}
    candidates: dict[str, list[dict]] = {key: [] for key in roles}
    assignments: dict[str, dict] = {}
    run_states: dict[str, dict] = {}
    operation_states: dict[str, str] = {}
    with ws.ledger.connect() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "missions" in tables:
            for row in db.execute("SELECT id,status,data FROM missions"):
                run_states[row["id"]] = {**_data(row["data"]), "status": row["status"]}
        if "operation_runs" in tables:
            operation_states = {row["run_id"]: row["status"] for row in
                                db.execute("SELECT run_id,status FROM operation_runs")}
        if "mission_records" in tables:
            rows = db.execute("""SELECT * FROM mission_records WHERE id IN
                (SELECT max(id) FROM mission_records GROUP BY role_id) ORDER BY id""")
            for row in rows:
                key = row["role_id"]
                if key not in roles:
                    continue
                record = _data(row["data"])
                value = _receipt(record)
                created = float(row["created"])
                run_id = row["mission_id"]
                run = run_states.get(run_id, {})
                phase = row["phase"]
                evidence = {"kind": "mission_record", "id": "mission_record:" + str(row["id"]),
                            "created": created}
                if record.get("status") == "assigned":
                    assignments[key] = {"run_id": run_id, "created": created, "phase": phase}
                    live = run.get("status") == "running" and (
                        not _number(run.get("deadline_at")) or run["deadline_at"] > now)
                    state = "queued" if live else "blocked"
                    operation = "Assigned; awaiting worker admission" if live else "Assignment no longer has a live run"
                elif record.get("status") in {"completed", "verified", "failed", "uncertain", "observed"}:
                    if record.get("status") == "observed" and value.get("provider") != "controller":
                        continue
                    state = _terminal_state(value.get("status", record["status"]), value)
                    if record.get("status") == "observed":
                        state = "completed"
                    operation = ("Provider analysis returned; execution acceptance is separate"
                                 if value.get("inference_verified") else "Recorded controller/human decision")
                    if state != "completed":
                        operation = "Assignment outcome uncertain" if state == "uncertain" else "Assignment blocked; inspect its receipt"
                else:
                    continue
                item = _observation(key, state, value, created, evidence,
                                    operation=operation, run_id=run_id, phase=phase)
                if state != "queued" and record.get("status") != "assigned":
                    item["last_result"] = {
                        "status": state, "receipt_id": item["receipt_id"] or evidence["id"],
                        "created": created, "verification": "inference" if value.get("inference_verified") is True else
                        "controller" if value.get("provider") in {"controller", "human"} else "unverified",
                        "evidence": evidence}
                candidates[key].append(item)
        # Latest per role plus unfinished starts retain simultaneous work without
        # replaying the entire event history on each board refresh.
        role_expr = "COALESCE(json_extract(payload,'$.role_id'),json_extract(payload,'$.receipt.role_id'))"
        kinds = ",".join("?" for _ in EVENT_KINDS)
        terminal_kinds = ",".join("?" for _ in FINISHED)
        event_rows = list(db.execute(f"""SELECT sequence,created,kind,subject,payload FROM events e
            WHERE kind IN ({kinds}) AND (sequence IN
              (SELECT max(sequence) FROM events WHERE kind IN ({kinds}) GROUP BY {role_expr})
              OR (kind NOT IN ({terminal_kinds}) AND NOT EXISTS
                (SELECT 1 FROM events f WHERE f.kind IN ({terminal_kinds})
                 AND f.subject=e.subject AND f.sequence>e.sequence
                 AND COALESCE(json_extract(f.payload,'$.task_id'),'')=
                     COALESCE(json_extract(e.payload,'$.task_id'),''))))
            ORDER BY sequence""", (*EVENT_KINDS, *EVENT_KINDS, *FINISHED, *FINISHED)))
        counts = db.execute(f"""SELECT {role_expr} AS role_id,
            COALESCE(json_extract(payload,'$.receipt.status'),json_extract(payload,'$.status')) AS status,
            count(DISTINCT COALESCE(json_extract(payload,'$.receipt.id'),
              json_extract(payload,'$.id'),subject||':'||COALESCE(json_extract(payload,'$.task_id'),''))) AS total
            FROM events WHERE kind IN ({terminal_kinds}) GROUP BY role_id,status""", FINISHED)
        for row in counts:
            if row["role_id"] in result:
                state = _terminal_state(row["status"], {})
                if state == "idle":
                    continue
                key = "completed" if state == "completed" else "uncertain" if state == "uncertain" else "failed"
                result[row["role_id"]]["counts"][key] += row["total"]
        leases = list(db.execute("SELECT id,role_id,session_id,expires FROM coord_sessions WHERE status='registered'")) if "coord_sessions" in tables else []
        legacy = list(db.execute("SELECT id,status,created,data FROM runs ORDER BY created")) if "runs" in tables else []
    setup = _data(ws.ledger.get("onboarding"))
    provider_instance = getattr(getattr(getattr(ws, "missions", None), "providers", None), "instance_id", None)
    director_instance = getattr(getattr(ws, "director", None), "instance_id", None)
    active_operations: set[str] = set()
    if operation_states:
        from .runbooks import active_run_ids
        active_operations = active_run_ids(ws.ledger)
    for row in event_rows:
        outer = _data(row["payload"])
        value = _receipt(outer)
        key = value.get("role_id")
        if key not in roles:
            continue
        created = float(row["created"])
        kind = row["kind"]
        evidence = {"kind": kind, "id": "event:" + str(row["sequence"]), "created": created}
        run_id = value.get("run_id") or value.get("mission_id")
        assigned = assignments.get(key, {})
        if not run_id and assigned.get("created", float("inf")) <= created:
            run_id = assigned["run_id"]
        phase = value.get("operation") if kind.startswith("operation.") else value.get("phase") or assigned.get("phase")
        if kind in FINISHED:
            status = _terminal_state(value.get("status"), value)
            operation = "Controller operation completed" if kind.startswith("operation.") else "Provider turn completed; acceptance is separate"
            if status != "completed":
                operation = ("Outcome uncertain; no replay" if status == "uncertain" else
                             "Operation stopped; no active request" if status == "idle" else
                             "Operation blocked; inspect its receipt")
            item = _observation(key, status, value, created, evidence,
                                operation=operation, run_id=run_id, phase=phase)
            item["last_result"] = {"status": value.get("status") if status == "idle" else status,
                                   "receipt_id": item["receipt_id"] or row["subject"],
                                   "created": created, "verification": "controller" if kind.startswith("operation.") else
                                   "inference" if value.get("inference_verified") is True or
                                   (kind.startswith("director.") and status == "completed") else "unverified",
                                   "evidence": evidence}
        else:
            run = run_states.get(run_id, {})
            deadline = _number(value.get("deadline_at")) or _number(run.get("deadline_at"))
            setup_live = setup.get("status") == "running" and created >= (setup.get("started_at") or now)
            live = (run.get("status") == "running" or setup_live or
                    (not run and deadline is not None and deadline > now))
            if kind.startswith("operation."):
                live = run_id in active_operations and deadline is not None and deadline > now
            current_owner = director_instance if kind.startswith("director.") else provider_instance
            if (not kind.startswith("operation.") and value.get("controller_instance") is not None and
                    value.get("controller_instance") != current_owner):
                live = False
            if deadline is not None and deadline <= now:
                live = False
            if kind in SUBMITTED:
                status = "queued" if live else "uncertain"
                operation = "Worker admitted; provider request not yet observed" if live else "Admission has no observed live owner"
                active = False
            elif not live:
                status, operation, active = "uncertain", "Unfinished receipt has no observed live owner", False
            else:
                status, active = "working", True
                if kind.startswith("operation."):
                    value["activity"] = "controller_operation"
                    operation = _text(value.get("operation")) or "Controller operation in progress"
                elif value.get("activity") == "provider_request" and not value.get("remote_execution_confirmed"):
                    operation = "Awaiting provider response; remote execution unconfirmed"
                elif value.get("activity") == "model_turn" and value.get("remote_execution_confirmed") is True:
                    operation = "Native model turn in progress"
                else:
                    operation = "Provider request in progress; execution unconfirmed"
            item = _observation(key, status, value, created, evidence, operation=operation,
                                run_id=run_id, phase=phase, active=active)
        item["receipt_id"] = item["receipt_id"] or _text(row["subject"])
        candidates[key].append(item)
    for row in legacy:
        run = _data(row["data"])
        for value in run.get("agents", []):
            key = value.get("role")
            if key not in roles:
                continue
            created = _number(value.get("finished")) or _number(value.get("started")) or float(row["created"])
            status = value.get("status")
            active = (row["status"] not in TERMINAL and status == "running" and
                      bool(value.get("thread_id")) and bool(value.get("turn_id")))
            if active:
                state, operation = "working", "Native workflow turn in progress"
            elif status in {"starting", "running"}:
                state = "queued" if row["status"] not in TERMINAL else "uncertain"
                operation = "Awaiting native turn acknowledgement" if state == "queued" else "Interrupted workflow turn; no replay"
            else:
                state = _terminal_state(status, value)
                operation = "Legacy workflow turn " + state
            evidence = {"kind": "legacy_session", "id": str(value.get("id") or row["id"]), "created": created}
            item = _observation(key, state, value, created, evidence, operation=operation,
                                run_id=row["id"], phase=key, active=active)
            candidates[key].append(item)
    for key, choices in candidates.items():
        if not choices:
            lease = next((row for row in leases if row["role_id"] == key and row["expires"] > now), None)
            if lease:
                result[key].update(state="idle", operation="Registered session; no observed operation",
                                   evidence=[{"kind": "session_lease", "id": lease["id"], "expires_at": lease["expires"]}])
            elif key == "director" and callable(getattr(getattr(ws, "director", None), "snapshot", None)):
                director = ws.director.snapshot()
                if director.get("status") == "ready":
                    result[key].update(state="idle", operation="Director available; no observed active request")
            continue
        active = [item for item in choices if item["active"]]
        selected = max(active or choices, key=lambda item: item["as_of"])
        terminal = [item["last_result"] for item in choices if item.get("last_result")]
        if terminal:
            selected["last_result"] = max(terminal, key=lambda item: item["created"])
        selected["counts"] = result[key]["counts"]
        result[key] = selected
    return result
