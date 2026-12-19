"""Reusable, owner-paced prompt sequences in one project ledger.

A trigger can make the first prompt ready. Only the operator can move on, prepare
a separate mission proposal, or rearm the sequence. No prompt is sent here.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from typing import Any

from . import manifest
from .ledger import Ledger
from .missions import OPERATIONS

_TEMPLATES = {
    "review": ("Review the workspace", "operational_review", [
        "List what changed, the evidence needed and one result that would make us stop.",
        "Compare the operational review with original receipts. Cite the strongest contrary observation.",
        "Summarize open risks and propose one lesson with a counterexample and a check for next time.",
    ]),
    "inspect": ("Check for drift", "environment_check", [
        "Identify the accepted baseline, the relevant environment and the limits of this check.",
        "Compare observed and expected state. Separate drift from unavailable evidence. Do not repair.",
        "Propose a bounded next check and the lesson we should test before granting more responsibility.",
    ]),
    "handoff": ("Hand off a thread", None, [
        "Read the latest Manifest handoffs for this goal. Summarize decisions, sources and unresolved dissent.",
        "Name the next owner, the exact tool scope they need and their stop condition. Identify missing grants.",
        "Write a handoff that distinguishes observations from claims. Include one lesson and its limits.",
    ]),
    "custom": ("My own sequence", None, []),
}
_TRIGGERS = {
    "manual": "Ready now",
    "timer": "After a delay",
    "rehearsal": "After the offline restore rehearsal",
    "role_blocker": "When a team role posts a blocker",
    "role_handoff": "When a team role posts a handoff",
    "completed": "After a mission completes cleanly",
    "attention": "When a mission is held or needs attention",
}
_FIELDS = ("id", "template", "trigger", "status", "step", "total", "cycle", "revision", "due", "updated")
_ACTIVE = ("ready", "waiting")


def _units(text: str) -> int:
    # HTML maxlength counts UTF-16 code units, including two for supplementary characters.
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _text(value: Any, field: str, maximum: int) -> str:
    if (not isinstance(value, str) or not value.strip() or _units(value) > maximum
            or re.search(r"[\x00-\x08\x0b-\x1f\ud800-\udfff]", value)):
        raise ValueError(f"Provide {field} in 1–{maximum} characters")
    return value.strip()


def _definition(body: dict) -> dict:
    name = body.get("template")
    trigger = body.get("trigger", "manual")
    if not isinstance(name, str) or name not in _TEMPLATES:
        raise ValueError("Choose a routine template")
    if not isinstance(trigger, str) or trigger not in _TRIGGERS:
        raise ValueError("Choose a routine trigger")
    title, workflow, steps = _TEMPLATES[name]
    allowed = {"action", "key", "template", "goal", "trigger"}
    goal = _text(body.get("goal"), "a goal", 600)
    if name == "custom":
        allowed.update(("title", "steps"))
        title = _text(body.get("title", title), "a title", 80)
        steps = body.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
            raise ValueError("Choose one to eight prompt steps")
        steps = [_text(step, "a prompt", 600) for step in steps]
        # Reserve space for prior outcomes in the 12,000-character chat buffer.
        for step in steps:
            expanded = (_units(step) + step.count("{goal}") * _units(goal)
                        + 500 * step.count("{previous}") + 200 * step.count("{receipt}"))
            if expanded > 6500:
                raise ValueError("Reduce repeated fields so the prompt and notes fit in chat")
    minutes, condition = None, "any"
    if trigger == "timer":
        allowed.add("minutes")
        minutes = body.get("minutes", 15)
        if type(minutes) is not int or not 1 <= minutes <= 43200:
            raise ValueError("Choose a delay of 1–43200 whole minutes")
    if trigger in ("completed", "attention"):
        allowed.add("condition")
        condition = body.get("condition", "any")
        if not isinstance(condition, str) or condition not in ("any", *OPERATIONS):
            raise ValueError("Choose a registered mission condition")
    if set(body) - allowed:
        raise ValueError("Unknown fields for this routine or trigger")
    return dict(template=name, title=title, goal=goal,
                steps=steps, total=len(steps), workflow=workflow, trigger=trigger,
                minutes=minutes, condition=condition)


def _installed(db: sqlite3.Connection) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='routines'").fetchone())


def _rows(db: sqlite3.Connection) -> list[dict]:
    if not _installed(db):
        return []
    return [json.loads(r[0]) for r in db.execute("""
        SELECT data FROM routines ORDER BY status IN ('waiting','ready') DESC,
            json_extract(data,'$.updated') DESC, rowid DESC LIMIT 48""")]


def _public(item: dict) -> dict:
    return {k: item[k] for k in _FIELDS}


def brief(ws: Any) -> dict:
    """Bounded watch feed. No project text, goals, titles, notes or prompts."""
    with ws.ledger.connect() as db:
        items = [_public(row) for row in _rows(db)]
    return {"items": items, **{s: sum(i["status"] == s for i in items) for s in _ACTIVE}}


def _linked(db: sqlite3.Connection, item: dict) -> dict | None:
    """Follow a refined proposal without resetting the operator's reviewed bounds."""
    identity = item["proposal_id"]
    seen = set()
    unavailable = {"id": identity, "status": "unavailable", "attention": True}
    while identity:
        if identity in seen:
            return unavailable
        seen.add(identity)
        row = db.execute("""SELECT id,status,json_extract(data,'$.replacement') AS replacement,
                json_extract(data,'$.attention_required') AS attention
            FROM missions WHERE id=? AND json_extract(data,'$.workflow')=?
                AND json_extract(data,'$.objective')=?""",
                         (identity, item["workflow"], item["goal"])).fetchone()
        if not row:
            return unavailable
        if row["status"] != "superseded":
            return {"id": row["id"], "status": row["status"], "attention": bool(row["attention"])}
        identity = row["replacement"]
    return unavailable if seen else None


def _view(item: dict, linked: dict | None) -> dict:
    lines = []
    receipt = ""
    if item["source"]:
        source = item["source"]
        receipt = f"Receipt #{source['sequence']} · {source['workflow']} · {source['outcome']}"
        if source["workflow"] == "restore-001":
            receipt += " · 98/100 synthetic rows restored. Missing 99 and 100."
        elif source["workflow"] == "manifest":
            receipt += " · " + source["role"]
        lines.append(receipt)
    if linked:
        verdict = linked["status"] + (" · needs attention" if linked["attention"] else "")
        lines.append(f"Mission {linked['id']} · {verdict}")
    if item["previous_lesson"]:
        lines.append("Previous candidate lesson — " + item["previous_lesson"])
    lines.extend(f"{i}. {note}" for i, note in enumerate(item["notes"], 1))
    step = prompt = ""
    if item["status"] == "ready":
        prior = ("\nEarlier observations to verify\n" + "\n".join(lines)) if lines else ""
        fields = {"goal": item["goal"], "receipt": receipt or "(no receipt)",
                  "previous": item["notes"][-1] if item["notes"] else item["previous_lesson"] or "(no prior note)"}
        step = item["steps"][item["step"] - 1]
        # Substitute only literal names, once. Braces in goals and notes remain data.
        if item["template"] == "custom":
            step = re.sub(r"\{(goal|previous|receipt)\}", lambda match: fields[match[1]], step)
        prompt = (f"Goal — {item['goal']}{prior}\n"
                  f"Step {item['step']} of {item['total']} — {step}\n"
                  "Treat earlier notes as unverified. Preserve dissent and the original scope. "
                  "Ask before any action that needs a new grant.")
    return {k: v for k, v in item.items() if k != "after"} | {
        "instruction": step, "prompt": prompt, "summary": "\n".join(lines), "mission": linked,
    }


def snapshot(ws: Any) -> dict:
    """Read active sequences and recent closed ones without advancing any timers."""
    with ws.ledger.connect() as db:
        items = [_view(row, _linked(db, row)) for row in _rows(db)]
    return {"templates": [dict(id=k, title=t, workflow=w, steps=list(s))
                          for k, (t, w, s) in _TEMPLATES.items()],
            "triggers": [dict(id=k, title=t) for k, t in _TRIGGERS.items()],
            "conditions": ["any", *OPERATIONS], "items": items}


def _save(db: sqlite3.Connection, item: dict, kind: str, now: float) -> None:
    item.update(revision=item["revision"] + 1, updated=now)
    db.execute("UPDATE routines SET data=?,status=? WHERE id=?",
               (json.dumps(item), item["status"], item["id"]))
    payload = _public(item)
    if item["source"]:
        payload["source_sequence"] = item["source"]["sequence"]
    if item["proposal_id"]:
        payload["proposal_id"] = item["proposal_id"]
    if item["lesson_status"]:
        payload["lesson_status"] = item["lesson_status"]
    Ledger._event(db, "routine." + kind, item["id"], payload)


def _arm(db: sqlite3.Connection, item: dict, now: float) -> None:
    if db.execute("SELECT count(*) FROM routines WHERE status IN ('ready','waiting')").fetchone()[0] >= 32:
        raise ValueError("Finish or stop an active routine before adding another")
    item.update(status="ready" if item["trigger"] == "manual" else "waiting",
                after=db.execute("SELECT coalesce(max(sequence),0) FROM events").fetchone()[0],
                due=now + item["minutes"] * 60 if item["minutes"] else None,
                cycle=item["cycle"] + 1, step=1, source=None, proposal_id=None,
                notes=[], lesson_status=None)
    _save(db, item, "created" if item["cycle"] == 1 else "repeated", now)


def _create(db: sqlite3.Connection, body: dict, now: float) -> None:
    key = body.get("key")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
        raise ValueError("Use a unique routine request key")
    definition = _definition(body)
    db.execute("""CREATE TABLE IF NOT EXISTS routines (
        id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL, data TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS routine_history (
        id TEXT NOT NULL, cycle INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(id,cycle))""")
    previous = db.execute("SELECT data FROM routines WHERE request_key=?", (key,)).fetchone()
    if previous:
        stored = json.loads(previous[0])
        if any(stored[k] != v for k, v in definition.items()):
            raise ValueError("This request key already belongs to a different routine")
        return
    item = dict(definition, id=str(uuid.uuid4()), revision=0, cycle=0, previous_lesson=None)
    db.execute("INSERT INTO routines VALUES (?,?,'new','{}')", (item["id"], key))
    _arm(db, item, now)


def _match(db: sqlite3.Connection, item: dict, through: int) -> dict | None:
    """Match a role note, rehearsal or approved terminal mission against its receipt."""
    if item["trigger"] in ("role_blocker", "role_handoff"):
        kind = item["trigger"].removeprefix("role_")
        # Match an authored note, never an owner message addressed to the same role.
        # Keep the body in Manifest and pass only the receipt and registered role.
        for row in db.execute("""
            SELECT e.sequence, n.actor FROM events e
            JOIN manifest_notes n USING(sequence) JOIN manifest_index i USING(sequence)
            WHERE e.sequence>? AND e.sequence<=? AND n.kind=? AND e.kind=?
              AND i.thread=n.actor AND i.actor=n.actor AND e.subject=n.actor AND n.request_key IS NOT NULL
              AND json_extract(e.payload,'$.actor')=n.actor
            ORDER BY e.sequence""", (item["after"], through, kind, "manifest." + kind)):
            if row["actor"] in manifest.authors():
                return dict(sequence=row["sequence"], mission_id=None, workflow="manifest",
                            outcome=kind, role=row["actor"])
        return None
    if item["trigger"] == "rehearsal":
        for event in db.execute("""SELECT sequence,payload FROM events
                WHERE sequence>? AND sequence<=? AND kind='workshop.rehearsed'
                  AND subject='restore-001' ORDER BY sequence""", (item["after"], through)):
            data = json.loads(event["payload"])
            if (isinstance(data, dict) and data.get("decision") == "hold"
                    and data.get("expected") == 100 and data.get("recovered") == 98
                    and data.get("missing") == [99, 100]):
                return dict(sequence=event["sequence"], mission_id=None, workflow="restore-001", outcome="hold")
        return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='missions'").fetchone():
        return None
    row = db.execute("""
        SELECT e.sequence, m.id AS mission_id, json_extract(m.data,'$.workflow') AS workflow,
               CASE WHEN m.status='completed' AND NOT coalesce(json_extract(m.data,'$.attention_required'),0)
                    THEN 'completed' ELSE 'attention' END AS outcome
        FROM events e JOIN missions m ON m.id=e.subject
        WHERE e.sequence>? AND e.sequence<=?
          AND ((e.kind='mission.completed' AND m.status='completed')
            OR (e.kind='mission.held' AND m.status IN ('needs_attention','stopped','uncertain')))
          AND json_extract(m.data,'$.approved')=1
          AND (?='any' OR workflow=?) AND outcome=?
        ORDER BY e.sequence LIMIT 1""", (item["after"], through, item["condition"],
                                         item["condition"], item["trigger"])).fetchone()
    return dict(row) if row else None


def tick(ws: Any) -> int:
    """Open each matching review once. Never run a model or a mission."""
    with ws.ledger.connect() as db:
        if not _installed(db):
            return 0
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        through = db.execute("SELECT coalesce(max(sequence),0) FROM events").fetchone()[0]
        opened = 0
        for row in db.execute("SELECT data FROM routines WHERE status='waiting'").fetchall():
            item = json.loads(row[0])
            if item["trigger"] == "timer":
                if now < item["due"]:
                    continue
            else:
                if item["after"] >= through:
                    continue
                item["source"] = _match(db, item, through)
                if item["source"] is None:
                    item["after"] = through
                    db.execute("UPDATE routines SET data=? WHERE id=?", (json.dumps(item), item["id"]))
                    continue
            item["status"] = "ready"
            _save(db, item, "ready", now)
            opened += 1
    return opened


def _current(db: sqlite3.Connection, body: dict) -> dict:
    if (not isinstance(body.get("id"), str) or not re.fullmatch(r"[a-f0-9-]{36}", body["id"])
            or type(body.get("revision")) is not int or not _installed(db)):
        raise ValueError("Select an existing routine and revision")
    row = db.execute("SELECT data FROM routines WHERE id=?", (body["id"],)).fetchone()
    if not row or (item := json.loads(row[0]))["revision"] != body["revision"]:
        raise ValueError("Routine changed or missing. Refresh before continuing.")
    return item


def _prepare(ws: Any, body: dict) -> dict:
    """Prepare via the existing read-only recipe. Approval stays with the mission UI."""
    if ws.director.executable == "/provider-disabled":
        raise ValueError("Open the main interface to review a mission")
    with ws.ledger.connect() as db:
        item = _current(db, body)
        linked = _linked(db, item)
    if item["status"] != "ready" or item["workflow"] not in ("environment_check", "operational_review"):
        raise ValueError("Choose a ready inspection or operational review")
    if linked:
        if linked["status"] == "unavailable":
            raise ValueError("Check the linked mission history")
        prior = ws.missions.get(linked["id"])
        if prior["status"] == "reviewed" and not prior["approved"]:
            return prior
        raise ValueError("A mission was already started. Inspect its status and evidence.")
    proposal = ws.missions.review(workflow=item["workflow"], objective=item["goal"])
    with ws.ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        item = _current(db, body)
        item["proposal_id"] = proposal["id"]
        _save(db, item, "proposed", time.time())
    return proposal


def _update(db: sqlite3.Connection, body: dict, now: float) -> None:
    item = _current(db, body)
    action = body["action"]
    if action == "repeat":
        if item["status"] in _ACTIVE:
            raise ValueError("Finish or stop this routine before repeating it")
        db.execute("INSERT INTO routine_history VALUES (?,?,?)",
                   (item["id"], item["cycle"], json.dumps(item)))
        if item["lesson_status"]:
            item["previous_lesson"] = item["notes"][-1]
        _arm(db, item, now)
    elif action == "stop" and item["status"] in _ACTIVE:
        item["status"] = "stopped"
        _save(db, item, "stopped", now)
    elif action == "advance" and item["status"] == "ready":
        item["notes"].append(_text(body.get("note"), "an outcome or final lesson", 500))
        if item["step"] == item["total"]:
            item.update(status="completed", lesson_status="candidate")
            _save(db, item, "completed", now)
        else:
            item["step"] += 1
            _save(db, item, "advanced", now)
    else:
        raise ValueError("This action is unavailable at the current step")


def command(ws: Any, body: dict) -> dict:
    """Apply an owner action under the server control lock and return a fresh view."""
    if not isinstance(body, dict) or not isinstance(body.get("action"), str):
        raise ValueError("Choose a routine action")
    action = body["action"]
    if action == "check" and set(body) == {"action"}:
        tick(ws)
    elif action == "create":
        with ws.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            _create(db, body, time.time())
    elif action in ("prepare", "advance", "stop", "repeat"):
        allowed = {"action", "id", "revision"}
        if action == "advance":
            allowed.add("note")
        if set(body) - allowed:
            raise ValueError("Unexpected routine fields")
        if action == "prepare":
            return {"proposal": _prepare(ws, body), **snapshot(ws)}
        with ws.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            _update(db, body, time.time())
    else:
        raise ValueError("Unknown routine action or fields")
    return snapshot(ws)
