"""SQLite owns work, conversation history and an append-only application ledger."""

import hashlib
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import manifest
from .contracts import validate_contract

TERMINAL_RUNS = frozenset({
    "completed", "escalated", "stopped", "timed_out", "failed", "uncertain"
})
RUN_STATES = TERMINAL_RUNS | {"running", "evaluating", "reviewing", "archiving"}


class Ledger:
    """Use one private state directory on a local filesystem."""

    def __init__(self, directory: Path):
        self.directory = directory.expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.directory.stat().st_mode & 0o077:
            raise ValueError("State directory must be owner-private (mode 0700)")
        self.path = self.directory / "ledger.sqlite3"
        # Create privately before sqlite opens it; do not chmod unrelated files.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
                    digest TEXT NOT NULL, contract TEXT NOT NULL,
                    status TEXT NOT NULL, revision INTEGER NOT NULL, created REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    created REAL NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL,
                    role TEXT NOT NULL, text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS proposals (
                    id TEXT PRIMARY KEY, created REAL NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL, created REAL NOT NULL, data TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_run ON runs((1))
                WHERE status NOT IN
                    ('completed','escalated','stopped','timed_out','failed','uncertain');
                CREATE TABLE IF NOT EXISTS lessons (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    created REAL NOT NULL, text TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS proposals_no_update BEFORE UPDATE ON proposals
                BEGIN SELECT RAISE(ABORT, 'proposals are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS proposals_no_delete BEFORE DELETE ON proposals
                BEGIN SELECT RAISE(ABORT, 'proposals are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
                BEGIN SELECT RAISE(ABORT, 'events are append only'); END;
                CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
                BEGIN SELECT RAISE(ABORT, 'events are append only'); END;
            """)
            current = db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
            if current and current[0] != "1":
                raise ValueError("Unsupported ledger schema; migration required")
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('schema_version','1')")
            manifest.initialize(db)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Create a short transaction; independent HTTP threads use independent handles."""
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _event(db: sqlite3.Connection, kind: str, subject: str, payload: Any) -> int:
        cursor = db.execute("INSERT INTO events(created,kind,subject,payload) VALUES (?,?,?,?)",
                            (time.time(), kind, subject, json.dumps(payload, sort_keys=True)))
        manifest.index_event(db, cursor.lastrowid, kind, subject, payload)
        return cursor.lastrowid

    def record(self, kind: str, subject: str, payload: Any) -> None:
        """Append an observation; an observation is not acceptance evidence."""
        with self.connect() as db:
            self._event(db, kind, subject, payload)

    def receipts(self, after: int = 0, subject: str | None = None) -> list[dict[str, Any]]:
        """Return the next page of chronological evidence, optionally for one decision."""
        if after < 0:
            raise ValueError("Receipt cursor must be zero or greater")
        with self.connect() as db:
            sql = "SELECT * FROM events WHERE sequence>?"
            args: list[Any] = [after]
            if subject is not None:
                sql += " AND subject=?"
                args.append(subject)
            rows = db.execute(sql + " ORDER BY sequence LIMIT 200", args)
            return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]

    def submit(self, contract: Any, request_key: str) -> dict[str, Any]:
        """Atomically enqueue once; reject reuse of a key for different content."""
        contract = validate_contract(contract)
        if not isinstance(request_key, str) or not 1 <= len(request_key) <= 128:
            raise ValueError("A request key of 1–128 characters is required")
        encoded = json.dumps(contract, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT * FROM orders WHERE request_key=?", (request_key,)).fetchone()
            if previous:
                if previous["digest"] != digest:
                    raise ValueError("Request key already belongs to another contract")
                return self._order(previous)
            order_id = str(uuid.uuid4())
            db.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?)",
                       (order_id, request_key, digest, encoded, "queued", 1, time.time()))
            self._event(db, "order.queued", order_id, {"contract_sha256": digest})
            return self._order(db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())

    @staticmethod
    def _order(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        value["contract"] = json.loads(value["contract"])
        return value

    def cancel(self, order_id: str, revision: int) -> None:
        """Cancel a queued order with optimistic concurrency protection."""
        if type(revision) is not int:
            raise ValueError("Revision must be an integer")
        with self.connect() as db:
            cursor = db.execute("UPDATE orders SET status='cancelled', revision=revision+1 "
                                "WHERE id=? AND revision=? AND status='queued'", (order_id, revision))
            if cursor.rowcount != 1:
                raise ValueError("Order changed, is missing, or is no longer queued")
            self._event(db, "order.cancelled", order_id, {"previous_revision": revision})

    def add_message(self, role: str, text: str) -> int:
        """Persist one completed conversation message."""
        if role not in {"user", "assistant", "system"}:
            raise ValueError("Invalid message role")
        with self.connect() as db:
            return db.execute("INSERT INTO messages(created,role,text) VALUES (?,?,?)", (time.time(), role, text)).lastrowid

    def get(self, key: str) -> str | None:
        """Read private runtime metadata."""
        with self.connect() as db:
            row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

    def set(self, key: str, value: str) -> None:
        """Update private runtime metadata."""
        with self.connect() as db:
            db.execute("INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, value))

    def snapshot(self) -> dict[str, Any]:
        """Return bounded views; older records remain in SQLite."""
        with self.connect() as db:
            orders = [self._order(r) for r in db.execute("SELECT * FROM orders ORDER BY created DESC LIMIT 100")]
            messages = [dict(r) for r in db.execute("SELECT * FROM messages ORDER BY sequence DESC LIMIT 100")][::-1]
            events = [dict(r) for r in db.execute("SELECT * FROM events ORDER BY sequence DESC LIMIT 40")]
        return {"orders": orders, "messages": messages, "events": events}

    def save_proposal(self, proposal: dict[str, Any]) -> dict[str, Any]:
        """Freeze a reviewed plan before any run can be approved."""
        value = json.loads(json.dumps(proposal))
        value.update(id=str(uuid.uuid4()), created=time.time())
        with self.connect() as db:
            db.execute("INSERT INTO proposals VALUES (?,?,?)",
                       (value["id"], value["created"], json.dumps(value)))
            self._event(db, "proposal.prepared", value["id"], {
                "workflow": value.get("workflow"), "risk": value.get("risk")})
        return value

    def get_proposal(self, proposal_id: str) -> dict[str, Any]:
        """Read the immutable proposal, including its acceptance criteria."""
        with self.connect() as db:
            row = db.execute("SELECT data FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        if row is None:
            raise ValueError("Proposal not found")
        return json.loads(row[0])

    def create_run(self, proposal: dict[str, Any]) -> dict[str, Any]:
        """Approve the stored proposal once, with at most one active run."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            stored = db.execute("SELECT data FROM proposals WHERE id=?",
                                (proposal.get("id"),)).fetchone()
            if stored is None:
                raise ValueError("Proposal not found")
            frozen = json.loads(stored[0])
            previous = db.execute("SELECT data FROM runs WHERE proposal_id=?",
                                  (frozen["id"],)).fetchone()
            if previous:
                return json.loads(previous[0])
            active = db.execute(
                "SELECT id FROM runs WHERE status NOT IN (?,?,?,?,?,?)",
                tuple(sorted(TERMINAL_RUNS))).fetchone()
            if active:
                raise ValueError("A workflow is already active")
            now = time.time()
            value = {**frozen, "id": str(uuid.uuid4()), "proposal_id": frozen["id"],
                     "proposal": frozen, "status": "running", "phase": "starting",
                     "created": now, "started": now, "finished": None,
                     "agents": [], "usage": {}, "summary": "", "artifacts": [],
                     "error": ""}
            db.execute("INSERT INTO runs VALUES (?,?,?,?,?)", (
                value["id"], frozen["id"], value["status"], now, json.dumps(value)))
            self._event(db, "run.approved", value["id"], {
                "proposal_id": frozen["id"], "acceptance": frozen.get("acceptance", [])})
        return value

    def get_run(self, run_id: str) -> dict[str, Any]:
        """Read the last durable state of one run."""
        with self.connect() as db:
            row = db.execute("SELECT data FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("Run not found")
        return json.loads(row[0])

    def update_run(self, run_id: str, **fields: Any) -> dict[str, Any]:
        """Persist observations without changing approval or reviving a terminal run."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("Run not found")
            value = json.loads(row[0])
            frozen = set(value["proposal"]) | {"proposal", "proposal_id", "id", "created"}
            if frozen & fields.keys():
                raise ValueError("Approved proposal fields cannot be changed")
            status = fields.get("status", value["status"])
            if status not in RUN_STATES:
                raise ValueError("Unknown run status")
            if value["status"] in TERMINAL_RUNS and status != value["status"]:
                raise ValueError("A terminal run cannot change outcome")
            value.update(fields)
            db.execute("UPDATE runs SET status=?,data=? WHERE id=?",
                       (status, json.dumps(value), run_id))
            if "status" in fields or "phase" in fields:
                self._event(db, "run.progress", run_id,
                            {"status": status, "phase": value["phase"]})
        return value

    def add_run_event(self, run_id: str, kind: str, payload: Any) -> None:
        """Link durable workflow observations to a run."""
        self.get_run(run_id)
        self.record(kind, run_id, payload)

    def save_lesson(self, run_id: str, text: str) -> None:
        """File a source-linked candidate lesson; it is not verified policy."""
        self.get_run(run_id)
        if not isinstance(text, str) or not text.strip() or len(text) > 12000:
            raise ValueError("Lesson must contain 1–12000 characters")
        with self.connect() as db:
            db.execute("INSERT INTO lessons(run_id,created,text) VALUES (?,?,?)",
                       (run_id, time.time(), text.strip()))
            self._event(db, "lesson.filed", run_id, {"status": "candidate"})

    def save_mission_lesson(self, mission_id: str, text: str) -> None:
        """Archive a lesson against an approved mission, independently of legacy runs."""
        if not isinstance(text, str) or not text.strip() or len(text) > 12000:
            raise ValueError("Lesson must contain 1–12000 characters")
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='missions'").fetchone():
                raise ValueError("Mission not found")
            row = db.execute("SELECT data FROM missions WHERE id=?", (mission_id,)).fetchone()
            if not row or not json.loads(row[0]).get("approved"):
                raise ValueError("Only an approved mission can file a source-linked lesson")
            db.execute("INSERT INTO lessons(run_id,created,text) VALUES (?,?,?)",
                       (mission_id, time.time(), text.strip()))
            self._event(db, "lesson.filed", mission_id, {"status": "candidate", "source_kind": "mission"})

    def recover_runs(self) -> None:
        """Mark interrupted work uncertain on exclusive controller startup; never replay."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for row in db.execute("SELECT id,data FROM runs WHERE status NOT IN (?,?,?,?,?,?)",
                                  tuple(sorted(TERMINAL_RUNS))).fetchall():
                value = json.loads(row["data"])
                value.update(status="uncertain", phase="interrupted", finished=time.time(),
                             error="Controller stopped during this run. Work was not replayed.")
                for agent in value.get("agents", []):
                    if agent.get("status") in {"running", "starting", "queued"}:
                        agent["status"] = "uncertain"
                db.execute("UPDATE runs SET status='uncertain',data=? WHERE id=?",
                           (json.dumps(value), row["id"]))
                self._event(db, "run.recovered_uncertain", row["id"], {})

    def run_snapshot(self) -> dict[str, Any]:
        """Expose small durable views for the conversation and its activity lights."""
        with self.connect() as db:
            runs = [json.loads(r[0]) for r in db.execute(
                "SELECT data FROM runs ORDER BY created DESC LIMIT 30")]
            proposals = [json.loads(r[0]) for r in db.execute(
                "SELECT data FROM proposals ORDER BY created DESC LIMIT 10")]
            lessons = [{**dict(r), "status": "candidate"} for r in db.execute(
                "SELECT * FROM lessons ORDER BY id DESC LIMIT 30")]
        return {"active": next((r for r in runs if r["status"] not in TERMINAL_RUNS), None),
                "runs": runs, "proposals": proposals, "lessons": lessons}
