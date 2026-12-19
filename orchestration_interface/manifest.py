"""Manifest is one coordination thread per project, indexed by ledger receipt."""

from __future__ import annotations

import json
import sqlite3
from functools import cache
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .ledger import Ledger

_NOTES = ("handoff", "blocker", "decision", "lesson")
_LANES = {
    "project": ("workshop.rehearsed", "order.queued", "order.cancelled"),
    "director": ("director.turn.submitted", "director.turn.started", "director.turn.finished",
                 "director.workflow.proposed", "director.error"),
    "capacity": ("controller.capacity.changed", "capacity.recovery.unavailable",
                 "workers.capacity.quarantined", "workers.capacity.terminal",
                 "workers.capacity.owner_reconciled"),
    "missions": ("mission.reviewed", "mission.approved", "mission.intent.queued", "mission.intent.proposed",
                 "mission.intent.held", "mission.step.running", "mission.step.verified", "mission.role.result",
                 "mission.step.failed", "mission.step.blocked", "mission.step.stopped", "mission.step.uncertain",
                 "mission.contracts.repaired", "mission.memory.verified", "mission.candidate.created",
                 "mission.held", "mission.completed", "mission.archive.held", "mission.archive.sealed"),
    "workflows": ("proposal.prepared", "run.approved", "run.progress", "run.finished",
                  "run.recovered_uncertain", "session.finished", "worker.turn.submitted",
                  "worker.turn.started", "worker.turn.finished", "operation.step.submitted",
                  "operation.step.started", "operation.step.finished", "operation.run.finished",
                  "attempt.failed", "archivist.failed", "artifact.save_failed"),
    "roll_call": ("roll_call.approved", "roll_call.recovered", "roll_call.role.requested",
                  "roll_call.role.connected", "roll_call.role.finished", "roll_call.role.escalated",
                  "roll_call.handoff.verified", "roll_call.finding.recorded", "roll_call.calendar.validated",
                  "roll_call.local.checked", "roll_call.director.checked", "roll_call.finished",
                  "roll_call.persistence.failed"),
    "planning": ("planning.reviewed", "planning.approved", "planning.finished", "planning.interrupted",
                 "intake.configured", "intake.frozen", "intake.requested", "intake.observed",
                 "intake.finished", "intake.recovered", "intake.retry_approved", "intake.calendar.published"),
    "lessons": ("lesson.filed", "knowledge.capture.held", "knowledge.owner_decision",
                "knowledge.experience.recorded", "knowledge.lesson.candidate",
                "knowledge.lesson.evidence_verified", "knowledge.lesson.adopted",
                "knowledge.lesson.invalidated", "knowledge.lesson.superseded"),
    "coordination": ("coordination.session.registered", "coordination.resume.unavailable",
                     "coordination.mail.queued", "coordination.manager.handoff", "coordination.reviewed",
                     "coordination.approved", "coordination.native.requested", "coordination.native.observed",
                     "coordination.native.failed", "coordination.finished", "coordination.interrupted"),
    "routines": ("routine.created", "routine.ready", "routine.advanced", "routine.completed",
                 "routine.stopped", "routine.repeated", "routine.proposed"),
    "delegation": ("delegation.granted", "delegation.delegated", "delegation.revoked",
                   "delegation.promoted", "delegation.used"),
    "installer": ("onboarding.reviewed", "onboarding.approved", "onboarding.resumed",
                  "onboarding.step.verified", "onboarding.held"),
}
_EVENTS = {event: lane for lane, events in _LANES.items() for event in events}
_TOOL_ACTIONS = {
    "workspace_manifest": "Read Manifest",
    "workspace_routines": "Read routines",
    "workspace_coordination": "Read manager status",
    "workspace_environments": "Read environments",
    "workspace_calendar": "Read the calendar",
    "workspace_findings": "Read findings",
    "workspace_report": "Read the readiness report",
    "workspace_handoff": "Post to Manifest",
}
_SHARE_ACTIONS = {
    "delegation.granted": "Granted tools to",
    "delegation.delegated": "Delegated tools to",
    "delegation.promoted": "Expanded tools for",
    "delegation.revoked": "Revoked tools from",
}
_STATUS = frozenset("""
    queued assigned submitted running awaiting_provider started verified observed completed
    failed needs_attention uncertain stopped timed_out cancelled interrupted escalated
    expired rejected blocked held ready waiting warning pending reused
""".split())
_PHASE = frozenset("""
    scope observe managers specialists assessment independent_review integrated_review repair
    implementation implementation_review rapid-dev rapid-test stage live archive discussion ballot
    peer_review planning intake review inspect handoff custom manual timer completed attention
    decomposer planner validator truthsayer teacher scheduler connection team-check build
    operation operating_contract_proof probe report
""".split())


@cache
def _roles() -> frozenset[str]:
    from .roster import manager_roles
    from .seed import catalog
    return frozenset(row["id"] for row in [*manager_roles(), *catalog()["roles"]])


@cache
def authors() -> frozenset[str]:
    """List the managers and model specialists eligible for a role-bound share."""
    from .organization import team_index
    teams = team_index()["teams"]
    return frozenset(team["manager"] for team in teams) | frozenset(
        role["id"] for team in teams for role in team["roles"] if role["execution"] == "model")


def _target(thread: str) -> bool:
    return isinstance(thread, str) and (thread in _LANES or thread in _roles())


def _summary(kind: str, data: dict) -> str:
    """Construct from a closed vocabulary. Never forward event text or tool output."""
    status = data.get("status")
    label = kind.replace(".", " ").replace("_", " ").capitalize()
    if kind == "delegation.used":
        role, tool = data.get("role_id"), data.get("tool")
        actor = role if isinstance(role, str) and role in _roles() else "Adapter"
        action = _TOOL_ACTIONS[tool] if isinstance(tool, str) and tool in _TOOL_ACTIONS else "Tool request"
        outcome = "unconfirmed"
        if type(status) is int and 100 <= status <= 599:
            outcome = "success" if status == 200 else f"failed (HTTP {status})"
        return f"{actor} · {action} · {outcome}"
    if kind in _SHARE_ACTIONS:
        role = data.get("specialist") or data.get("manager")
        if isinstance(role, str) and role in _roles():
            return f"{_SHARE_ACTIONS[kind]} {role}."
    if kind.endswith(".turn.started"):
        if status == "awaiting_provider":
            return "Provider request sent. Execution unconfirmed."
        return "Model turn started." if data.get("remote_execution_confirmed") is True else "Turn start recorded."
    if kind.endswith(".turn.submitted"):
        return "Turn queued." if status == "queued" else "Turn submitted. Awaiting start."
    if kind == "coordination.manager.handoff":
        target = data.get("to")
        if isinstance(target, str) and "manager." + target in _roles():
            return f"Handoff queued for manager.{target}."
    if kind == "coordination.native.observed":
        return "Manager replied. Advisory only."
    if kind == "workers.capacity.terminal":
        return "Provider execution ended. Output acceptance is separate."
    if kind == "workers.capacity.owner_reconciled":
        return "Owner reconciled capacity. Execution end remains unverified."
    if kind == "intake.calendar.published":
        return "Proposed calendar published locally."
    if kind == "workshop.rehearsed":
        return "Simulated restore found missing records. Review before promotion."
    if kind == "lesson.filed":
        return "Candidate lesson filed for review."
    if kind.startswith("routine."):
        trigger = data.get("trigger")
        if trigger in ("manual", "timer", "completed", "attention", "rehearsal", "role_blocker", "role_handoff"):
            label += " · " + trigger.replace("_", " ")
        step, total = data.get("step"), data.get("total")
        if type(step) is int and type(total) is int and 1 <= step <= total <= 8:
            label += f" · step {step} of {total}"
        if kind == "routine.completed" and data.get("lesson_status") == "candidate":
            label += " · candidate lesson"
    phase = data.get("phase") or data.get("step")
    if isinstance(phase, str) and phase in _PHASE:
        label += " · " + phase.replace("_", " ")
    if isinstance(status, str) and status in _STATUS:
        label += " · " + status.replace("_", " ")
    return label


def index_event(db: sqlite3.Connection, sequence: int, kind: str, subject: str, payload: Any) -> None:
    """Index the observation in the same transaction as the canonical event."""
    thread = _EVENTS.get(kind)
    if not thread:
        return
    data = payload if isinstance(payload, dict) else {}
    actor = "controller"
    role = data.get("role_id") or data.get("role")
    if kind.startswith("coordination."):
        alias = data.get("alias") or data.get("from")
        if isinstance(alias, str):
            role = "manager." + alias
    if kind.startswith("director."):
        actor = "director"
    elif kind == "delegation.used":
        if isinstance(role, str) and role in _roles():
            actor = role
    elif isinstance(role, str) and role in _roles():
        actor = thread = role
    elif (data.get("actor") == "owner" or kind == "workers.capacity.owner_reconciled"
          or kind.startswith("routine.") and kind != "routine.ready"):
        actor = "owner"
    if kind in ("coordination.mail.queued", "coordination.session.registered",
                "roll_call.local.checked", "roll_call.director.checked"):
        actor = "owner" if data.get("actor") == "owner" else "controller"
    # A coincident ID in another subsystem cannot make that activity part of an assignment.
    run_id = None
    if kind.startswith("mission.") or kind == "operation.run.finished":
        run_id = subject
    elif kind.startswith(("worker.turn.", "operation.step.")):
        run_id = data.get("run_id")
    db.execute("INSERT INTO manifest_index VALUES (?,?,?,?,?)",
               (sequence, thread, actor, _summary(kind, data), run_id if isinstance(run_id, str) else None))


def initialize(db: sqlite3.Connection) -> None:
    """Upgrade existing project ledgers once without duplicating or editing receipts."""
    present = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manifest_index'").fetchone()
    db.execute("""CREATE TABLE IF NOT EXISTS manifest_index (
        sequence INTEGER PRIMARY KEY REFERENCES events(sequence), thread TEXT NOT NULL,
        actor TEXT NOT NULL, summary TEXT NOT NULL, run_id TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS manifest_thread ON manifest_index(thread,sequence)")
    db.execute("CREATE INDEX IF NOT EXISTS manifest_run ON manifest_index(run_id,sequence) WHERE run_id IS NOT NULL")
    db.execute("""CREATE TABLE IF NOT EXISTS manifest_notes (
        sequence INTEGER PRIMARY KEY REFERENCES events(sequence), actor TEXT NOT NULL,
        request_key TEXT, kind TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(actor,request_key))""")
    for table in ("manifest_index", "manifest_notes"):
        for action in ("UPDATE", "DELETE"):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} "
                       f"BEFORE {action} ON {table} BEGIN "
                       "SELECT RAISE(ABORT,'Manifest is append only'); END")
    if not present:
        marks = ",".join("?" for _ in _EVENTS)
        for row in db.execute(f"SELECT sequence,kind,subject,payload FROM events WHERE kind IN ({marks})", tuple(_EVENTS)):
            index_event(db, row[0], row[1], row[2], json.loads(row[3]))


_VIEW = """SELECT i.sequence,e.created,i.thread,i.actor,coalesce(n.kind,e.kind) AS kind,
    coalesce(n.body,i.summary) AS summary,
    CASE WHEN n.actor='installer' AND n.request_key GLOB 'watch-[0-9]*'
         THEN CAST(substr(n.request_key, 7) AS INTEGER) END AS reply_to FROM manifest_index i
    JOIN events e USING(sequence) LEFT JOIN manifest_notes n USING(sequence)"""


def _heads(db: sqlite3.Connection) -> list[dict]:
    # Last evidence per role remains available even during a burst on another thread.
    return [dict(row) for row in db.execute("""
        SELECT i.thread,i.sequence,i.actor,e.kind,i.summary FROM manifest_index i JOIN events e USING(sequence)
        WHERE i.sequence IN (SELECT max(sequence) FROM manifest_index GROUP BY thread)
        ORDER BY i.sequence DESC""")]


def brief(ledger: Ledger) -> dict:
    """Return the latest controller summaries for chat, watch and MCP. Exclude note bodies."""
    with ledger.connect() as db:
        heads = _heads(db)
    return _bounded(heads, 32768)


def _bounded(heads: list[dict], budget: int, *, compact: bool = False) -> dict:
    # Preserve recent receipts first, even if a future catalog grows well beyond this one.
    used = 192
    result = []
    fields = ["sequence", "thread", "summary"]
    for row in heads:
        item = [row[key] for key in fields] if compact else row
        used += len(json.dumps(item)) + 2
        if used > budget:
            break
        result.append(item)
    return {"name": "Manifest", "latest": heads[0]["sequence"] if heads else 0,
            "threads": result, "truncated": len(result) < len(heads),
            **({"fields": fields} if compact else {})}


def context(ledger: Ledger) -> dict:
    """Compact current per-thread receipts for the director on either provider path."""
    with ledger.connect() as db:
        heads = _heads(db)
    return _bounded(heads, 16384, compact=True)


def assignment(ledger: Ledger, run_id: str) -> list[dict]:
    """Share recent same-mission activity only. Omit notes, verdict text and other work."""
    with ledger.connect() as db:
        rows = db.execute("""
            SELECT i.sequence,i.actor,e.kind,i.summary FROM manifest_index i JOIN events e USING(sequence)
            WHERE i.sequence IN (SELECT max(sequence) FROM manifest_index WHERE run_id=? GROUP BY thread)
            ORDER BY i.sequence DESC LIMIT 8""", (run_id,))
        return [dict(row) for row in rows]


def snapshot(ledger: Ledger, *, before: int | None = None, limit: int = 60,
             thread: str | None = None) -> dict:
    """Page local entries backwards by exclusive receipt cursor, oldest first in each page."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Choose from 1 to 100 Manifest entries")
    if before is not None and (type(before) is not int or not 0 < before < 2**63):
        raise ValueError("Choose a positive Manifest receipt cursor")
    if thread is not None and not _target(thread):
        raise ValueError("Choose an existing Manifest thread")
    where = " AND i.thread=?" if thread else ""
    params = (thread,) if thread else ()
    with ledger.connect() as db:
        db.execute("BEGIN")
        heads = _heads(db)
        entries = [dict(row) for row in db.execute(
            _VIEW + " WHERE i.sequence<?" + where + " ORDER BY i.sequence DESC LIMIT ?",
            (before or 2**63 - 1, *params, limit + 1))]
    more = len(entries) > limit
    page = entries[:limit][::-1]
    return {"name": "Manifest", "latest": heads[0]["sequence"] if heads else 0,
            "entries": page, "threads": heads, "more": more, "next_before": page[0]["sequence"] if more else None,
            "targets": [*_LANES, *sorted(_roles().difference(_LANES))]}


def note(ledger: Ledger, sequence: int) -> dict:
    """Resolve one explicitly chosen owner note for a reviewable local draft."""
    if type(sequence) is not int or not 0 < sequence < 2**63:
        raise ValueError("Choose an owner note by its receipt number")
    with ledger.connect() as db:
        row = db.execute(_VIEW + " WHERE i.sequence=? AND n.actor='owner'", (sequence,)).fetchone()
    if not row:
        raise ValueError("No owner note at that Manifest receipt")
    return dict(row)


def owner_notes(ledger: Ledger, thread: str, after: int, limit: int = 20) -> list[dict]:
    """Read only owner notes addressed to the specified thread after a receipt."""
    if not _target(thread) or type(after) is not int or not 0 <= after < 2**63:
        raise ValueError("Choose an existing Manifest thread and an event number")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Choose from 1 to 100 Manifest entries")
    with ledger.connect() as db:
        return [dict(row) for row in db.execute(
            _VIEW + " WHERE i.thread=? AND i.sequence>? AND n.actor='owner' ORDER BY i.sequence LIMIT ?",
            (thread, after, limit))]


def _post(ledger: Ledger, actor: str, text: str, kind: str, thread: str, request_key: str | None) -> dict:
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        return _append(db, actor, text, kind, thread, request_key)


def post_role(db: sqlite3.Connection, role: str, text: str, kind: str, request_key: str) -> dict:
    """Append within the caller's transaction authorizing this manager or worker."""
    if not db.in_transaction or not isinstance(role, str) or role not in authors():
        raise ValueError("A project role and an authorized transaction are required")
    if kind not in ("handoff", "blocker", "lesson") or not request_key:
        raise ValueError("Use a unique request key for a handoff, blocker or lesson")
    return _append(db, role, text, kind, role, request_key)


def _append(db: sqlite3.Connection, actor: str, text: str, kind: str,
            thread: str, request_key: str | None) -> dict:
    from .ledger import Ledger
    if not isinstance(text, str) or not text.strip() or len(text) > 1200 or "\x00" in text:
        raise ValueError("Write a Manifest note of 1–1200 characters")
    if kind not in _NOTES or not _target(thread):
        raise ValueError("Choose an existing thread and a valid Manifest note type")
    if request_key is not None and (not isinstance(request_key, str) or not request_key.strip()
                                    or "\x00" in request_key or len(request_key) > 128):
        raise ValueError("Choose a request key of 1–128 characters")
    text = text.strip()
    if request_key is not None:
        row = db.execute(_VIEW + " WHERE n.actor=? AND n.request_key=?", (actor, request_key)).fetchone()
        if row:
            if (row["thread"], row["kind"], row["summary"]) != (thread, kind, text):
                raise ValueError("This Manifest request key already belongs to another note")
            return dict(row)
    # Keep prose in the private thread. Even a decision is an annotation, never a grant.
    sequence = Ledger._event(db, "manifest." + kind, thread, {"actor": actor})
    db.execute("INSERT INTO manifest_notes VALUES (?,?,?,?,?)", (sequence, actor, request_key, kind, text))
    db.execute("INSERT INTO manifest_index VALUES (?,?,?,?,NULL)",
               (sequence, thread, actor, "Local " + actor + " " + kind + " saved for review."))
    return dict(db.execute(_VIEW + " WHERE i.sequence=?", (sequence,)).fetchone())


def post(ledger: Ledger, text: str, *, kind: str = "handoff", thread: str = "project",
         request_key: str | None = None) -> dict:
    """Leave a local owner note without sending a prompt or changing authority."""
    return _post(ledger, "owner", text, kind, thread, request_key)


def post_from_watch(ledger: Ledger, text: str, *, kind: str = "handoff", thread: str = "project",
                    request_key: str | None = None) -> dict:
    """Record the active installer observer's annotation after server authorization."""
    return _post(ledger, "installer", text, kind, thread, request_key)
