"""Project-local leased role mail and finite, advisory native manager workflows."""

import copy
import hashlib
import json
import math
import re
import secrets
import threading
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .contracts import fleet_manifest
from .sprint import SPRINT_ROLES, SprintIntake

MANAGERS = {team["id"]: "manager." + team["id"] for team in fleet_manifest()["teams"]}
MODEL = "gpt-6-luna"
EFFORT = "low"
MAX_PARTICIPANTS = 3
MAX_TURNS = 9
MAX_SECONDS = 120
TURN_SECONDS = 30
BATCH_SIZE = 3
TERMINAL = {"completed", "failed", "timed_out", "uncertain", "stopped"}
PHASES = {"meeting": ["discussion", "ballot", "peer_review"], "discussion": ["discussion"],
          "vote": ["ballot"], "peer_review": ["discussion", "peer_review"]}


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _text(value: Any, limit: int = 4000) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        raise ValueError("Supply bounded, nonempty text")
    return value.strip()


@dataclass(frozen=True)
class SessionLease:
    """An internal capability; JSON request bodies cannot construct this object."""
    id: str
    token: str = field(repr=False)
    role_id: str
    session_id: str
    expires_at: float


class _Controller:
    def __init__(self, owner: "Coordination", authority: object):
        self.owner, self.authority = owner, authority

    def register_manager(self, alias: str, session_id: str, observed: dict,
                         ttl_seconds: int = 300) -> SessionLease:
        if alias not in MANAGERS:
            raise ValueError("Unknown manager alias")
        return self.owner._register(self.authority, MANAGERS[alias], session_id,
                                    alias, alias, observed, ttl_seconds)

    def register_worker(self, role_id: str, session_id: str, manager_alias: str,
                        observed: dict, ttl_seconds: int = 300) -> SessionLease:
        if role_id in MANAGERS.values() or role_id.startswith("manager."):
            raise ValueError("Use the dedicated manager registration")
        return self.owner._register(self.authority, role_id, session_id, None,
                                    manager_alias, observed, ttl_seconds)

    def renew(self, lease: SessionLease, ttl_seconds: int = 300) -> SessionLease:
        return self.owner._renew(self.authority, lease, ttl_seconds)

    def revoke(self, lease: SessionLease) -> None:
        self.owner._revoke(self.authority, lease)


class Coordination:
    """One cheap scheduler thread; native transport is a trusted injected adapter."""

    def __init__(self, ledger: Any, project: Path, dispatch: Callable | None = None,
                 tick_seconds: float = 1, capacity: Callable | None = None,
                 clock: Callable[[], float] = time.time):
        if isinstance(tick_seconds, bool) or not isinstance(tick_seconds, (int, float)) or not .1 <= tick_seconds <= 60:
            raise ValueError("Watcher interval must be .1–60 seconds")
        self.ledger, self.project = ledger, Path(project).resolve()
        self.dispatch, self.capacity, self.clock = dispatch, capacity or (lambda: nullcontext(True)), clock
        self.tick_seconds = tick_seconds
        self._authority = object()
        self.controller = _Controller(self, self._authority)
        self._stop = threading.Event()
        self._tick_lock = threading.Lock()
        self._thread_lock = threading.Lock()
        self.worker: threading.Thread | None = None
        self.closing, self.busy = False, False
        self.last_tick: float | None = None
        with ledger.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS coord_project(id INTEGER PRIMARY KEY CHECK(id=1),path TEXT);
                CREATE TABLE IF NOT EXISTS coord_sessions(
                    id TEXT PRIMARY KEY,alias TEXT,role_id TEXT,manager_alias TEXT,session_id TEXT,
                    token_hash TEXT,status TEXT,expires REAL,observed TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS coord_manager_current ON coord_sessions(alias)
                    WHERE alias IS NOT NULL AND status='registered';
                CREATE TABLE IF NOT EXISTS coord_mail(
                    id TEXT PRIMARY KEY,request_key TEXT UNIQUE,alias TEXT,source TEXT,text TEXT,
                    evidence TEXT,status TEXT,created REAL,reply TEXT,error TEXT,
                    hop INTEGER DEFAULT 0,allow_handoff INTEGER DEFAULT 0,parent_id TEXT,
                    owner_message_id INTEGER,reply_message_id INTEGER);
                CREATE TABLE IF NOT EXISTS coord_plans(id TEXT PRIMARY KEY,created REAL,data TEXT);
                CREATE TABLE IF NOT EXISTS coord_meetings(
                    id TEXT PRIMARY KEY,plan_id TEXT UNIQUE,created REAL,status TEXT,data TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS coord_one_meeting ON coord_meetings((1))
                    WHERE status IN ('queued','running');
                CREATE TABLE IF NOT EXISTS coord_steps(
                    id TEXT PRIMARY KEY,meeting_id TEXT,phase TEXT,alias TEXT,ordinal INTEGER,
                    status TEXT,request_id TEXT,UNIQUE(meeting_id,phase,alias));
                CREATE TABLE IF NOT EXISTS coord_requests(id TEXT PRIMARY KEY,created REAL,data TEXT);
                CREATE TABLE IF NOT EXISTS coord_records(
                    id TEXT PRIMARY KEY,request_id TEXT UNIQUE,meeting_id TEXT,mail_id TEXT,
                    alias TEXT,phase TEXT,thread_id TEXT,turn_id TEXT,created REAL,data TEXT,
                    UNIQUE(thread_id,turn_id));
                CREATE TABLE IF NOT EXISTS coord_notes(id INTEGER PRIMARY KEY,key TEXT UNIQUE,text TEXT,created REAL);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(coord_mail)")}
            for name, declaration in (("hop", "INTEGER DEFAULT 0"), ("allow_handoff", "INTEGER DEFAULT 0"),
                                      ("parent_id", "TEXT"), ("owner_message_id", "INTEGER"), ("reply_message_id", "INTEGER")):
                if name not in columns:
                    db.execute("ALTER TABLE coord_mail ADD COLUMN " + name + " " + declaration)
            for table in ("coord_plans", "coord_requests", "coord_records", "coord_notes"):
                for action in ("UPDATE", "DELETE"):
                    db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table} "
                               "BEGIN SELECT RAISE(ABORT,'coordination evidence is immutable'); END")
            db.execute("BEGIN IMMEDIATE")
            bound = db.execute("SELECT path FROM coord_project WHERE id=1").fetchone()
            if bound and bound[0] != str(self.project):
                raise ValueError("Coordination state belongs to another project")
            db.execute("INSERT OR IGNORE INTO coord_project VALUES (1,?)", (str(self.project),))
            db.execute("UPDATE coord_sessions SET status='expired' WHERE status='registered'")
            for row in db.execute("SELECT id,data FROM coord_meetings WHERE status IN ('queued','running')").fetchall():
                value = json.loads(row["data"])
                value.update(status="uncertain", error="Controller restarted; no native turn was replayed.")
                db.execute("UPDATE coord_meetings SET status='uncertain',data=? WHERE id=?", (_json(value), row["id"]))
            interrupted = db.execute("SELECT id,alias FROM coord_mail WHERE status='dispatching'").fetchall()
            db.execute("UPDATE coord_mail SET status='uncertain',error='Controller restarted; delivery was not replayed' WHERE status='dispatching'")
            for mail in interrupted:
                reply = db.execute("INSERT INTO messages(created,role,text) VALUES (?,'system',?)", (
                    self.clock(), "@" + mail["alias"] + " delivery uncertain: Controller restarted; no replay was attempted"))
                db.execute("UPDATE coord_mail SET reply_message_id=? WHERE id=?", (reply.lastrowid, mail["id"]))
            db.execute("UPDATE coord_steps SET status='uncertain' WHERE status='dispatching'")
            db.execute("INSERT OR IGNORE INTO metadata(key,value) VALUES ('coordination.watch','0')")
        self.intake = SprintIntake(self)

    def configure_intake(self, enabled: bool, context: str | None = None) -> dict:
        """Fund or pause the project-local six-seat sprint subscription explicitly."""
        return self.intake.configure(enabled, context)

    def intake_status(self) -> dict:
        """Return the durable intake state and actual native evidence."""
        return self.intake.status()

    def intake_calendar(self, month: str | None = None) -> dict:
        """Return active proposed rows from the latest complete native sprint review."""
        return self.intake.calendar(month)

    def _register(self, authority: object, role_id: str, session_id: str, alias: str | None,
                  manager_alias: str, observed: dict, ttl: int) -> SessionLease:
        if authority is not self._authority or self.closing:
            raise ValueError("Controller registration authority is required")
        if (not isinstance(role_id, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,100}", role_id)
                or not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", session_id)
                or manager_alias not in MANAGERS or type(ttl) is not int or not 30 <= ttl <= 600):
            raise ValueError("Invalid bounded role registration")
        models = {MODEL} if alias else {MODEL, "gpt-6.1-sol"}
        if (not isinstance(observed, dict) or observed.get("authenticated") is not True
                or observed.get("model_available") is not True or observed.get("model") not in models):
            raise ValueError("Actual authenticated account and model availability are required")
        lease = SessionLease(str(uuid.uuid4()), secrets.token_urlsafe(32), role_id, session_id, self.clock() + ttl)
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if alias:
                db.execute("UPDATE coord_sessions SET status='revoked' WHERE alias=? AND status='registered'", (alias,))
            db.execute("INSERT INTO coord_sessions VALUES (?,?,?,?,?,?,?,?,?)", (
                lease.id, alias, role_id, manager_alias, session_id, hashlib.sha256(lease.token.encode()).hexdigest(),
                "registered", lease.expires_at, _json({"authenticated": True, "model_available": True, "model": observed["model"]})))
            self.ledger._event(db, "coordination.session.registered", lease.id, {
                "actor": "controller", "alias": alias, "role_id": role_id,
                "session_id": session_id, "expires_at": lease.expires_at})
        return lease

    def _lease(self, db: Any, lease: SessionLease) -> Any:
        if not isinstance(lease, SessionLease):
            raise ValueError("A controller-issued session lease is required")
        row = db.execute("SELECT * FROM coord_sessions WHERE id=?", (lease.id,)).fetchone()
        if (not row or row["status"] != "registered" or row["expires"] <= self.clock()
                or row["session_id"] != lease.session_id or not secrets.compare_digest(
                    row["token_hash"], hashlib.sha256(lease.token.encode()).hexdigest())):
            raise ValueError("Session lease expired, changed or revoked")
        return row

    def _renew(self, authority: object, lease: SessionLease, ttl: int) -> SessionLease:
        if authority is not self._authority or type(ttl) is not int or not 30 <= ttl <= 600:
            raise ValueError("Controller renewal authority and bounded TTL are required")
        with self.ledger.connect() as db:
            self._lease(db, lease)
            expires = self.clock() + ttl
            db.execute("UPDATE coord_sessions SET expires=? WHERE id=?", (expires, lease.id))
        return SessionLease(lease.id, lease.token, lease.role_id, lease.session_id, expires)

    def _revoke(self, authority: object, lease: SessionLease) -> None:
        if authority is not self._authority:
            raise ValueError("Controller authority is required")
        with self.ledger.connect() as db:
            if not isinstance(lease, SessionLease):
                raise ValueError("Use a controller-issued lease")
            row = db.execute("SELECT token_hash,session_id FROM coord_sessions WHERE id=?", (lease.id,)).fetchone()
            if (not row or row["session_id"] != lease.session_id or not secrets.compare_digest(
                    row["token_hash"], hashlib.sha256(lease.token.encode()).hexdigest())):
                raise ValueError("Unknown lease")
            db.execute("UPDATE coord_sessions SET status='revoked' WHERE id=?", (lease.id,))

    def send(self, alias: str, text: str, request_id: str | None = None,
             allow_handoff: bool = True) -> dict:
        """Queue an owner message only to a configured, named manager."""
        return self._mail(alias.removeprefix("@") if isinstance(alias, str) else alias,
                          _text(text), "owner", [], request_id, allow_handoff=allow_handoff)

    def escalate(self, lease: SessionLease, text: str, evidence_ids: list[str] | None = None) -> dict:
        """Workers can address only the responsible manager from their real lease."""
        with self.ledger.connect() as db:
            row = self._lease(db, lease)
            if row["alias"] is not None:
                raise ValueError("This operation is for leased workers")
            manager, role = row["manager_alias"], row["role_id"]
        refs = evidence_ids or []
        if not isinstance(refs, list) or len(refs) > 8 or any(not isinstance(ref, str) or not 1 <= len(ref) <= 160 for ref in refs):
            raise ValueError("Use bounded evidence references")
        return self._mail(manager, _text(text), "worker:" + role, refs, None)

    def _mail(self, alias: str, text: str, source: str, evidence: list, request_id: str | None,
              *, allow_handoff: bool = False) -> dict:
        if alias not in MANAGERS or self.closing or type(allow_handoff) is not bool:
            raise ValueError("Address a configured manager alias")
        key = request_id or str(uuid.uuid4())
        if not isinstance(key, str) or not 1 <= len(key) <= 160:
            raise ValueError("Invalid message request ID")
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM coord_mail WHERE request_key=?", (key,)).fetchone()
            if old:
                if (old["alias"], old["text"], old["source"]) != (alias, text, source):
                    raise ValueError("Message request ID belongs to different content")
                return dict(old)
            if db.execute("SELECT count(*) FROM coord_mail WHERE status='queued'").fetchone()[0] >= 64:
                raise ValueError("Project mailbox capacity reached")
            identifier = str(uuid.uuid4())
            db.execute("INSERT INTO coord_mail(id,request_key,alias,source,text,evidence,status,created,reply,error,hop,allow_handoff,parent_id) "
                       "VALUES (?,?,?,?,?,?,?,?,'','',0,?,NULL)", (
                identifier, key, alias, source, text, _json(evidence), "queued", self.clock(), int(allow_handoff)))
            if source == "owner":
                owner = db.execute("INSERT INTO messages(created,role,text) VALUES (?,'user',?)", (self.clock(), "@" + alias + " " + text))
                db.execute("UPDATE coord_mail SET owner_message_id=? WHERE id=?", (owner.lastrowid, identifier))
            self.ledger._event(db, "coordination.mail.queued", identifier, {"actor": source, "alias": alias})
            return dict(db.execute("SELECT * FROM coord_mail WHERE id=?", (identifier,)).fetchone())

    def review(self, payload: dict) -> dict:
        """Freeze advisory phases, participants, voting rules and spend ceilings."""
        if not isinstance(payload, dict) or set(payload) - {"kind", "topic", "participants", "quorum", "deadline_seconds", "max_turns"}:
            raise ValueError("Use the bounded meeting review fields")
        kind, topic, people = payload.get("kind", "meeting"), _text(payload.get("topic"), 2000), payload.get("participants")
        if kind not in PHASES or not isinstance(people, list) or not 1 <= len(people) <= MAX_PARTICIPANTS:
            raise ValueError("Choose a workflow and one to three managers")
        if any(not isinstance(person, str) or person not in MANAGERS for person in people) or len(set(people)) != len(people):
            raise ValueError("Choose distinct configured manager aliases")
        quorum = payload.get("quorum", len(people))
        seconds, turns = payload.get("deadline_seconds", MAX_SECONDS), payload.get("max_turns", min(MAX_TURNS, len(people)*len(PHASES[kind])))
        for value, low, high in ((quorum, 1, len(people)), (seconds, 10, MAX_SECONDS), (turns, 1, MAX_TURNS)):
            if type(value) is not int or not low <= value <= high:
                raise ValueError("Meeting quorum, deadline or turn ceiling is outside its bound")
        plan = {"id": str(uuid.uuid4()), "kind": kind, "topic": topic, "participants": people,
                "quorum": quorum, "deadline_seconds": seconds, "max_turns": turns,
                "phases": PHASES[kind], "model": MODEL, "effort": EFFORT,
                "rule": "Ballot quorum counts actual ballots including abstentions; strict majority of all selected participants. Other phases count actual responders. Advisory only.",
                "grants": False, "release_decision": False}
        with self.ledger.connect() as db:
            db.execute("INSERT INTO coord_plans VALUES (?,?,?)", (plan["id"], self.clock(), _json(plan)))
            self.ledger._event(db, "coordination.reviewed", plan["id"], {"actor": "controller", "plan_digest": _digest(plan)})
        return plan

    def start(self, plan_id: str) -> dict:
        """One explicit approval creates one finite workflow, without replay."""
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT data FROM coord_meetings WHERE plan_id=?", (plan_id,)).fetchone()
            if old:
                return json.loads(old[0])
            row = db.execute("SELECT data FROM coord_plans WHERE id=?", (plan_id,)).fetchone()
            if not row or self.closing:
                raise ValueError("Use a saved meeting review")
            plan = json.loads(row[0])
            meeting = {**plan, "id": str(uuid.uuid4()), "plan_id": plan_id, "status": "queued", "phase": plan["phases"][0],
                       "started_at": self.clock(), "deadline_at": self.clock()+plan["deadline_seconds"],
                       "turns_used": 0, "records": [], "result": None, "error": ""}
            try:
                db.execute("INSERT INTO coord_meetings VALUES (?,?,?,?,?)", (
                    meeting["id"], plan_id, self.clock(), "queued", _json(meeting)))
            except Exception as exc:
                raise ValueError("Another meeting is active") from exc
            ordinal = 0
            for phase in plan["phases"]:
                for alias in plan["participants"]:
                    db.execute("INSERT INTO coord_steps VALUES (?,?,?,?,?,'pending',NULL)",
                               (str(uuid.uuid4()), meeting["id"], phase, alias, ordinal))
                    ordinal += 1
            self.ledger._event(db, "coordination.approved", meeting["id"], {"actor": "owner", "plan_id": plan_id, "max_turns": plan["max_turns"]})
        self.watch(True)
        return meeting

    def watching(self) -> bool:
        return self.ledger.get("coordination.watch") == "1"

    def watch(self, enabled: bool) -> dict:
        """Enable one deterministic timer; this never discovers or registers sessions."""
        if type(enabled) is not bool or self.closing:
            raise ValueError("Choose an explicit watcher state")
        self.ledger.set("coordination.watch", "1" if enabled else "0")
        with self._thread_lock:
            if enabled:
                if not self.worker or not self.worker.is_alive():
                    self._stop.clear()
                    self.worker = threading.Thread(target=self._loop, daemon=True)
                    self.worker.start()
            else:
                self._stop.set()
        return {"watching": enabled}

    def _loop(self) -> None:
        while not self._stop.wait(self.tick_seconds):
            try:
                self.tick()
            except Exception as exc:
                with self.ledger.connect() as db:
                    self._note(db, "watcher:" + type(exc).__name__, "Watcher stopped a failed reconciliation: " + type(exc).__name__)

    def _note(self, db: Any, key: str, text: str) -> None:
        db.execute("INSERT OR IGNORE INTO coord_notes(key,text,created) VALUES (?,?,?)", (key, text, self.clock()))

    def _schema(self, alias: str, nonce: str, phase: str, peers: list[str], handoff: bool = False) -> dict:
        fields = {"alias": {"type": "string", "enum": [alias]}, "nonce": {"type": "string", "enum": [nonce]}}
        short = {"type": "string", "minLength": 1, "maxLength": 800}
        if phase in {"message", "discussion"}:
            fields["text"] = {"type": "string", "minLength": 1, "maxLength": 4000}
        elif phase == "ballot":
            fields.update(vote={"type": "string", "enum": ["support", "oppose", "abstain"]},
                          confidence={"type": "number", "minimum": 0, "maximum": 1}, rationale=short)
        else:
            fields.update(confidence={"type": "number", "minimum": 0, "maximum": 1},
                          improvement={"type": "string", "minLength": 1, "maxLength": 1000},
                          peer_ratings={"type": "array", "minItems": len(peers), "maxItems": len(peers), "items": {
                              "type": "object", "additionalProperties": False,
                              "required": ["alias", "score", "recommendation", "rationale"], "properties": {
                                  "alias": {"type": "string", "enum": peers or [alias]},
                                  "score": {"type": "integer", "minimum": 1, "maximum": 5},
                                  "recommendation": {"type": "string", "enum": ["accept", "revise", "abstain"]}, "rationale": short}}})
        if phase == "message" and handoff:
            fields["handoff"] = {"anyOf": [{"type": "null"}, {"type": "object", "additionalProperties": False,
                "required": ["alias", "text"], "properties": {
                    "alias": {"type": "string", "enum": [target for target in MANAGERS if target != alias]},
                    "text": {"type": "string", "minLength": 1, "maxLength": 2000}}}]}
        return {"type": "object", "additionalProperties": False, "required": list(fields), "properties": fields}

    def _output(self, packet: dict, value: Any) -> dict:
        expected = set(packet["output_schema"]["required"])
        allowed = set(packet["output_schema"]["properties"])
        if (not isinstance(value, dict) or not expected <= set(value) <= allowed or value["alias"] != packet["alias"]
                or value["nonce"] != packet["nonce"] or len(_json(value)) > 12000):
            raise ValueError("Native reply did not match its frozen role, nonce and schema")
        phase = packet["phase"]
        if phase in {"message", "discussion"}:
            _text(value["text"])
            if value.get("handoff") is not None:
                handoff = value["handoff"]
                if (not isinstance(handoff, dict) or set(handoff) != {"alias", "text"}
                        or handoff["alias"] not in MANAGERS or handoff["alias"] == packet["alias"]
                        or not packet["input"].get("handoff_allowed")):
                    raise ValueError("Only one owner-authorized manager handoff is permitted")
                _text(handoff["text"], 2000)
        else:
            confidence = value["confidence"]
            if type(confidence) not in {int, float} or not math.isfinite(confidence) or not 0 <= confidence <= 1:
                raise ValueError("Peer confidence must be a bounded model opinion")
            if phase == "ballot":
                if value["vote"] not in {"support", "oppose", "abstain"}:
                    raise ValueError("Unknown advisory ballot")
                _text(value["rationale"], 800)
            else:
                _text(value["improvement"], 1000)
                peers = packet["input"]["peers"]
                ratings = value["peer_ratings"]
                if not isinstance(ratings, list) or len(ratings) != len(peers):
                    raise ValueError("Review each actual peer exactly once")
                seen = set()
                for rating in ratings:
                    if (not isinstance(rating, dict) or set(rating) != {"alias", "score", "recommendation", "rationale"}
                            or rating["alias"] not in peers or rating["alias"] in seen
                            or type(rating["score"]) is not int or not 1 <= rating["score"] <= 5
                            or rating["recommendation"] not in {"accept", "revise", "abstain"}):
                        raise ValueError("Invalid independent peer rating")
                    seen.add(rating["alias"])
                    _text(rating["rationale"], 800)
        return copy.deepcopy(value)

    def tick(self) -> dict:
        """Reconcile at most three paid jobs; idle polling is database-only."""
        if self.closing or not self._tick_lock.acquire(blocking=False):
            return {"processed": 0}
        processed = 0
        try:
            self.last_tick = self.clock()
            with self.ledger.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE coord_sessions SET status='expired' WHERE status='registered' AND expires<=?", (self.clock(),))
                self._finish_ready(db)
                self.intake.reconcile(db)
            for _ in range(BATCH_SIZE):
                if self.closing or self._stop.is_set():
                    break
                if not self._pending():
                    break
                with self.capacity() as available:
                    if not available:
                        break
                    job = self._claim()
                    if job is None:
                        break
                    self.busy = True
                    try:
                        response = self.dispatch(copy.deepcopy(job["packet"]), self._stop)
                        self._accept(job, response)
                    except Exception as exc:
                        self._failed(job, str(exc)[:400] or type(exc).__name__)
                    finally:
                        self.busy = False
                    processed += 1
            return {"processed": processed}
        finally:
            self._tick_lock.release()

    def _pending(self) -> bool:
        """Keep idle/unregistered polling out of the application's capacity gate."""
        with self.ledger.connect() as db:
            jobs = [(row["id"], row["alias"]) for row in db.execute(
                "SELECT id,alias FROM coord_mail WHERE status='queued' ORDER BY created,id LIMIT 64")]
            meeting = db.execute("SELECT id FROM coord_meetings WHERE status IN ('queued','running') ORDER BY created LIMIT 1").fetchone()
            if meeting:
                steps = db.execute("SELECT id,alias,phase FROM coord_steps WHERE meeting_id=? AND status='pending' ORDER BY ordinal", (meeting[0],)).fetchall()
                if steps:
                    jobs.extend((step["id"], step["alias"]) for step in steps if step["phase"] == steps[0]["phase"])
            ready = False
            for identifier, alias in jobs:
                available = db.execute("SELECT 1 FROM coord_sessions WHERE alias=? AND status='registered' AND expires>?", (alias, self.clock())).fetchone()
                if available:
                    ready = True
                else:
                    self._note(db, "unregistered:" + identifier, "Awaiting a controller-registered manager for @" + alias)
            return ready or self.intake.pending(db)

    def _claim(self) -> dict | None:
        if self.dispatch is None:
            return None
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._finish_ready(db)
            candidates = []
            for row in db.execute("SELECT * FROM coord_mail WHERE status='queued' ORDER BY created,id LIMIT 64"):
                candidates.append({"mail": dict(row), "alias": row["alias"], "phase": "message"})
            meeting_row = db.execute("SELECT data FROM coord_meetings WHERE status IN ('queued','running') ORDER BY created LIMIT 1").fetchone()
            if meeting_row:
                meeting = json.loads(meeting_row[0])
                pending = db.execute("SELECT * FROM coord_steps WHERE meeting_id=? AND status='pending' ORDER BY ordinal", (meeting["id"],)).fetchall()
                if pending:
                    phase = pending[0]["phase"]
                    candidates.extend({"step": dict(row), "meeting": meeting, "alias": row["alias"], "phase": phase}
                                      for row in pending if row["phase"] == phase)
            for job in candidates:
                lease = db.execute("SELECT * FROM coord_sessions WHERE alias=? AND status='registered' AND expires>?",
                                   (job["alias"], self.clock())).fetchone()
                if not lease:
                    key = job.get("mail", job.get("step"))["id"]
                    self._note(db, "unregistered:" + key, "Awaiting a controller-registered manager for @" + job["alias"])
                    continue
                meeting = job.get("meeting")
                if meeting and meeting["turns_used"] >= meeting["max_turns"]:
                    continue
                records = []
                if meeting:
                    records = [json.loads(row[0]) for row in db.execute("SELECT data FROM coord_records WHERE meeting_id=? ORDER BY created,id", (meeting["id"],))]
                    records = [r for r in records if r["phase"] == "discussion" or (
                        job["phase"] == "peer_review" and r["phase"] == "ballot")]
                peers = sorted({r["alias"] for r in records if r["alias"] != job["alias"]}) if job["phase"] == "peer_review" else []
                nonce, identifier = uuid.uuid4().hex, str(uuid.uuid4())
                handoff = bool(not meeting and job["mail"]["source"] == "owner" and job["mail"]["allow_handoff"] and not job["mail"]["hop"])
                packet = {"id": identifier, "project_id": hashlib.sha256(str(self.project).encode()).hexdigest()[:24],
                          "workflow_id": meeting["id"] if meeting else None, "phase": job["phase"],
                          "alias": job["alias"], "role_id": MANAGERS[job["alias"]], "session_id": lease["session_id"],
                          "lease_id": lease["id"], "nonce": nonce, "max_seconds": TURN_SECONDS,
                          "deadline_at": min(self.clock()+TURN_SECONDS, meeting["deadline_at"]) if meeting else self.clock()+TURN_SECONDS,
                          "model": MODEL, "effort": EFFORT,
                          "input": {"topic": meeting["topic"] if meeting else job["mail"]["text"],
                                    "message": job["mail"]["text"] if not meeting else "",
                                    "records": records if job["phase"] != "discussion" else [], "peers": peers,
                                    "source": job["mail"]["source"] if not meeting else "approved_meeting",
                                    "evidence_ids": json.loads(job["mail"]["evidence"]) if not meeting else [],
                                    "handoff_allowed": handoff},
                          "output_schema": self._schema(job["alias"], nonce, job["phase"], peers, handoff)}
                db.execute("INSERT INTO coord_requests VALUES (?,?,?)", (identifier, self.clock(), _json(packet)))
                if meeting:
                    meeting.update(status="running", phase=job["phase"], turns_used=meeting["turns_used"]+1)
                    db.execute("UPDATE coord_steps SET status='dispatching',request_id=? WHERE id=?", (identifier, job["step"]["id"]))
                    self._save_meeting(db, meeting)
                else:
                    db.execute("UPDATE coord_mail SET status='dispatching' WHERE id=?", (job["mail"]["id"],))
                self.ledger._event(db, "coordination.native.requested", identifier, {
                    "actor": "controller", "alias": job["alias"], "phase": job["phase"],
                    "workflow_id": packet["workflow_id"], "packet_digest": _digest(packet)})
                return {**job, "packet": packet, "lease": dict(lease)}
            return self.intake.claim(db)

    def _accept(self, job: dict, response: Any) -> None:
        if job.get("intake"):
            self.intake.accept(job, response)
            return
        packet = job["packet"]
        if self._stop.is_set() or self.clock() >= packet["deadline_at"]:
            raise ValueError("Native result arrived after cancellation or its deadline")
        if not isinstance(response, dict) or set(response) != {"output", "receipt"}:
            raise ValueError("A native output and transport receipt are required")
        output, receipt = self._output(packet, response["output"]), response["receipt"]
        if (not isinstance(receipt, dict) or receipt.get("authenticated") is not True
                or receipt.get("model_available") is not True or receipt.get("session_id") != packet["session_id"]
                or receipt.get("model") != MODEL or receipt.get("effort") != EFFORT
                or any(not isinstance(receipt.get(key), str) or not 1 <= len(receipt[key]) <= 160
                       for key in ("thread_id", "turn_id"))):
            raise ValueError("Native transport identity differs from the controller-issued lease")
        proof = {key: receipt[key] for key in ("authenticated", "model_available", "session_id", "thread_id", "turn_id", "model", "effort")}
        usage = receipt.get("token_usage", {})
        if isinstance(usage, dict) and isinstance(usage.get("total"), dict):
            proof["token_usage"] = {"total": {key: value for key, value in usage["total"].items()
                if key in {"inputTokens", "cachedInputTokens", "outputTokens", "reasoningOutputTokens", "totalTokens"}
                and type(value) is int and 0 <= value <= 1000000000}}
        record = {"id": str(uuid.uuid4()), "alias": packet["alias"], "phase": packet["phase"],
                  "output": output, "receipt": proof, "evidence_type": "native_model_opinion", "measured": False,
                  "mail_id": job["mail"]["id"] if "mail" in job else None, "workflow_id": packet["workflow_id"],
                  "sources": [r["id"] for r in packet["input"]["records"]]}
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            lease = db.execute("SELECT status,expires FROM coord_sessions WHERE id=?", (packet["lease_id"],)).fetchone()
            if not lease or lease["status"] != "registered" or lease["expires"] <= self.clock():
                raise ValueError("Native role lease is no longer valid")
            db.execute("INSERT INTO coord_records VALUES (?,?,?,?,?,?,?,?,?,?)", (
                record["id"], packet["id"], packet["workflow_id"], job["mail"]["id"] if "mail" in job else None,
                packet["alias"], packet["phase"], proof["thread_id"], proof["turn_id"], self.clock(), _json(record)))
            if "mail" in job:
                db.execute("UPDATE coord_mail SET status='delivered',reply=? WHERE id=?", (output["text"], job["mail"]["id"]))
                reply = db.execute("INSERT INTO messages(created,role,text) VALUES (?,'assistant',?)",
                                   (self.clock(), "@" + packet["alias"] + ": " + output["text"]))
                db.execute("UPDATE coord_mail SET reply_message_id=? WHERE id=?", (reply.lastrowid, job["mail"]["id"]))
                if output.get("handoff"):
                    forwarded = output["handoff"]
                    child = str(uuid.uuid4())
                    db.execute("INSERT INTO coord_mail(id,request_key,alias,source,text,evidence,status,created,reply,error,hop,allow_handoff,parent_id) "
                        "VALUES (?,?,?,?,?,?,'queued',?,'','',1,0,?)", (child, "handoff:" + job["mail"]["id"],
                        forwarded["alias"], "manager:" + packet["alias"], forwarded["text"], _json([record["id"]]),
                        self.clock(), job["mail"]["id"]))
                    db.execute("UPDATE coord_mail SET owner_message_id=? WHERE id=?", (job["mail"]["owner_message_id"], child))
                    self.ledger._event(db, "coordination.manager.handoff", child, {
                        "actor": "controller", "from": packet["alias"], "to": forwarded["alias"],
                        "source_record": record["id"], "parent_mail": job["mail"]["id"], "remaining_hops": 0})
            else:
                db.execute("UPDATE coord_steps SET status='done' WHERE id=?", (job["step"]["id"],))
            self.ledger._event(db, "coordination.native.observed", record["id"], {
                "actor": "controller", "alias": packet["alias"], "phase": packet["phase"],
                "request_id": packet["id"], "evidence_type": "model_opinion", "measured": False})
            self._finish_ready(db)

    def _failed(self, job: dict, reason: str) -> None:
        if job.get("intake"):
            self.intake.failed(job, reason)
            return
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            status = "uncertain" if self._stop.is_set() else "failed"
            db.execute("UPDATE coord_sessions SET status='revoked' WHERE id=?", (job["packet"]["lease_id"],))
            if "mail" in job:
                changed = db.execute("UPDATE coord_mail SET status=?,error=? WHERE id=? AND status='dispatching'", (status, reason, job["mail"]["id"]))
                if changed.rowcount:
                    reply = db.execute("INSERT INTO messages(created,role,text) VALUES (?,'system',?)", (
                        self.clock(), "@" + job["alias"] + " delivery " + status + ": " + reason))
                    db.execute("UPDATE coord_mail SET reply_message_id=? WHERE id=?", (reply.lastrowid, job["mail"]["id"]))
            else:
                db.execute("UPDATE coord_steps SET status=? WHERE id=?", (status, job["step"]["id"]))
            self.ledger._event(db, "coordination.native.failed", job["packet"]["id"], {
                "actor": "controller", "alias": job["alias"], "status": status, "reason": reason, "replayed": False})
            self._finish_ready(db)

    def _save_meeting(self, db: Any, meeting: dict) -> None:
        db.execute("UPDATE coord_meetings SET status=?,data=? WHERE id=?", (meeting["status"], _json(meeting), meeting["id"]))

    def _finish_ready(self, db: Any) -> None:
        for row in db.execute("SELECT data FROM coord_meetings WHERE status IN ('queued','running')").fetchall():
            meeting = json.loads(row[0])
            pending = db.execute("SELECT count(*) FROM coord_steps WHERE meeting_id=? AND status IN ('pending','dispatching')", (meeting["id"],)).fetchone()[0]
            if pending and self.clock() < meeting["deadline_at"] and meeting["turns_used"] < meeting["max_turns"]:
                continue
            if db.execute("SELECT 1 FROM coord_steps WHERE meeting_id=? AND status='dispatching'", (meeting["id"],)).fetchone():
                continue
            records = [json.loads(record[0]) for record in db.execute("SELECT data FROM coord_records WHERE meeting_id=? ORDER BY created,id", (meeting["id"],))]
            ballots = [r for r in records if r["phase"] == "ballot"]
            counts = {choice: sum(r["output"]["vote"] == choice for r in ballots) for choice in ("support", "oppose", "abstain")}
            quorum = (len(ballots) if "ballot" in meeting["phases"] else len({r["alias"] for r in records})) >= meeting["quorum"]
            decision = "not_applicable" if "ballot" not in meeting["phases"] else "no_quorum" if not quorum else (
                "support" if counts["support"] > len(meeting["participants"])/2 else
                "oppose" if counts["oppose"] > len(meeting["participants"])/2 else "no_majority")
            reviews = [r for r in records if r["phase"] == "peer_review"]
            failed = db.execute("SELECT count(*) FROM coord_steps WHERE meeting_id=? AND status IN ('failed','uncertain')", (meeting["id"],)).fetchone()[0]
            meeting.update(status="timed_out" if pending and self.clock() >= meeting["deadline_at"] else "failed" if pending or failed else "completed",
                phase="finished", finished_at=self.clock(), records=records,
                result={"advisory": True, "decision": decision, "quorum_met": quorum, "ballots": len(ballots), **counts,
                    "confidence": sum(r["output"]["confidence"] for r in ballots)/len(ballots) if ballots else None,
                    "peer_ratings": [{"reviewer": r["alias"], **rating} for r in reviews for rating in r["output"]["peer_ratings"]],
                    "improvements": [{"alias": r["alias"], "text": r["output"]["improvement"], "source": r["id"],
                                      "confidence": r["output"]["confidence"], "evidence_type": "model_opinion"} for r in reviews],
                    "grants": False, "release_decision": False, "measured": False, "failed_turns": failed})
            self._save_meeting(db, meeting)
            self.ledger._event(db, "coordination.finished", meeting["id"], {
                "actor": "controller", "status": meeting["status"], "decision": decision,
                "advisory": True, "grants": False, "release_decision": False})

    def read(self, identifier: str) -> dict:
        with self.ledger.connect() as db:
            row = db.execute("SELECT data FROM coord_meetings WHERE id=? OR plan_id=?", (identifier, identifier)).fetchone()
            if row:
                value = json.loads(row[0])
                value["records"] = [json.loads(r[0]) for r in db.execute("SELECT data FROM coord_records WHERE meeting_id=? ORDER BY created,id", (value["id"],))]
                return value
            mail = db.execute("SELECT * FROM coord_mail WHERE id=?", (identifier,)).fetchone()
            if mail:
                return dict(mail)
        intake = self.intake.read(identifier)
        if intake:
            return intake
        raise ValueError("Unknown coordination record")

    def snapshot(self) -> dict:
        with self.ledger.connect() as db:
            sessions = []
            for row in db.execute("SELECT id,alias,role_id,manager_alias,session_id,status,expires,observed FROM coord_sessions ORDER BY rowid DESC LIMIT 100"):
                value = dict(row)
                value["model"] = json.loads(value.pop("observed"))["model"]
                if value["status"] == "registered" and value["expires"] <= self.clock():
                    value["status"] = "expired"
                sessions.append(value)
            managers = [dict(row) for row in db.execute("SELECT id,alias,role_id,session_id,status,expires FROM coord_sessions "
                        "WHERE alias IS NOT NULL AND status='registered' AND expires>?", (self.clock(),))]
            mail = [dict(row) for row in db.execute("SELECT * FROM coord_mail ORDER BY created DESC LIMIT 64")]
            meetings = [json.loads(row[0]) for row in db.execute("SELECT data FROM coord_meetings ORDER BY created DESC LIMIT 20")]
            for meeting in meetings:
                meeting["records"] = [json.loads(row[0]) for row in db.execute(
                    "SELECT data FROM coord_records WHERE meeting_id=? ORDER BY created,id", (meeting["id"],))]
            notes = [dict(row) for row in db.execute("SELECT text,created FROM coord_notes ORDER BY id DESC LIMIT 20")]
        aliases = []
        names = {team["id"]: team["name"] + " manager" for team in fleet_manifest()["teams"]}
        for alias, role_id in MANAGERS.items():
            session = next((s for s in managers if s["alias"] == alias and s["status"] == "registered" and s["expires"] > self.clock()), None)
            aliases.append({"alias": alias, "role_id": role_id, "name": names[alias], "kind": "manager", "addressable": True,
                "registered": session is not None, "status": "registered" if session else "configured",
                "session_id": session["session_id"] if session else None, "expires_at": session["expires"] if session else None,
                "queued": sum(m["alias"] == alias and m["status"] == "queued" for m in mail)})
        enabled = self.watching()
        active = next((meeting for meeting in meetings if meeting["status"] in {"queued", "running"}), None)
        return {"aliases": aliases, "sessions": sessions, "mail": mail, "meetings": meetings,
                "active": active, "busy": self.busy, "watching": enabled,
                "watcher": {"enabled": enabled, "running": bool(self.worker and self.worker.is_alive()),
                    "tick_seconds": self.tick_seconds, "last_tick": self.last_tick,
                    "next_tick": self.last_tick+self.tick_seconds if enabled and self.last_tick is not None else None,
                    "notes": notes, "idle_model_calls": 0},
                "summary": {"registered": sum(row["registered"] for row in aliases), "configured": len(aliases),
                    "queued": sum(m["status"] == "queued" for m in mail), "active_meetings": int(active is not None)}}

    def close(self) -> None:
        """Cancel this project's owned dispatch and stop its sole scheduler thread."""
        self.closing = True
        self._stop.set()
        if self.worker and self.worker is not threading.current_thread():
            self.worker.join(timeout=5)
        self.intake.close()
        with self.ledger.connect() as db:
            db.execute("UPDATE coord_sessions SET status='revoked' WHERE status='registered'")
            for row in db.execute("SELECT data FROM coord_meetings WHERE status IN ('queued','running')").fetchall():
                meeting = json.loads(row[0])
                meeting.update(status="uncertain", error="Controller closed; no native turn will be replayed")
                self._save_meeting(db, meeting)
            interrupted = db.execute("SELECT id,alias FROM coord_mail WHERE status='dispatching'").fetchall()
            db.execute("UPDATE coord_mail SET status='uncertain',error='Controller closed; delivery was not replayed' WHERE status='dispatching'")
            for row in interrupted:
                reply = db.execute("INSERT INTO messages(created,role,text) VALUES (?,'system',?)", (
                    self.clock(), "@" + row["alias"] + " delivery uncertain: Controller closed; no replay was attempted"))
                db.execute("UPDATE coord_mail SET reply_message_id=? WHERE id=?", (reply.lastrowid, row["id"]))
                self.ledger._event(db, "coordination.interrupted", row["id"], {
                    "actor": "controller", "status": "uncertain", "replayed": False})
