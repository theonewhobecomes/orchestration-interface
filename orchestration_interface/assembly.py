"""Local onboarding, immutable plans and idempotent assembly receipts."""

import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from collections.abc import Callable
from typing import Any

from . import seed
from .ledger import Ledger


class Assembly:
    """Keep decisions and evidence in the controller's private ledger."""

    def __init__(self, ledger: Ledger, project: Path):
        self.ledger = ledger
        self.project = project.resolve()
        self.catalog = seed.catalog()
        generated = (seed.PACKAGE / "preferences.json").is_file()
        self.output_root = self.project.parent if generated and self.project == seed.PACKAGE.parent else self.project
        self.session = str(uuid.uuid4())
        with ledger.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS assembly_choices (
                    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS assembly_plans (
                    id TEXT PRIMARY KEY, revision INTEGER UNIQUE NOT NULL, data TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS assembly_no_update BEFORE UPDATE ON assembly_plans
                BEGIN SELECT RAISE(ABORT, 'assembly plans are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS assembly_no_delete BEFORE DELETE ON assembly_plans
                BEGIN SELECT RAISE(ABORT, 'assembly plans are immutable'); END;
                CREATE TABLE IF NOT EXISTS assembly_builds (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, result TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_subject_seq ON events(subject,sequence);
            """)
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO assembly_choices VALUES (1,0,?)",
                       (json.dumps(seed.defaults()),))
            for row in db.execute("SELECT id FROM assembly_builds WHERE status='building'").fetchall():
                self._finish(db, row["id"], "uncertain", {
                    "summary": "Controller interrupted. Inspect the project and receipts before reviewing another build."})
            self._event(db, "controller.started", "setup", {"director": "disconnected",
                        "luna_active": False, "agents_started": 0, "project": str(self.project)})

    def _event(self, db: sqlite3.Connection, kind: str, subject: str, payload: dict) -> None:
        self.ledger._event(db, "assembly." + kind, subject, {"actor": "controller", **payload})

    @staticmethod
    def _choices(db: sqlite3.Connection) -> dict[str, Any]:
        row = db.execute("SELECT * FROM assembly_choices WHERE id=1").fetchone()
        return {"choices": json.loads(row["data"]), "revision": row["revision"]}

    @staticmethod
    def _plan(db: sqlite3.Connection, plan_id: str) -> dict[str, Any]:
        row = db.execute("""SELECT p.data,b.status,b.result FROM assembly_plans p
                            LEFT JOIN assembly_builds b ON b.id=p.id WHERE p.id=?""", (plan_id,)).fetchone()
        if not row:
            raise ValueError("Unknown assembly plan")
        return {**json.loads(row["data"]), "status": row["status"] or "reviewed",
                "result": json.loads(row["result"]) if row["result"] else None}

    def snapshot(self) -> dict[str, Any]:
        """Return editable choices, latest decision and recent receipt links."""
        with self.ledger.connect() as db:
            db.execute("BEGIN")
            current = self._choices(db)
            row = db.execute("SELECT id FROM assembly_plans WHERE revision=?", (current["revision"],)).fetchone()
            events = db.execute("""SELECT sequence,kind,subject,payload FROM events
                                   WHERE kind LIKE 'assembly.%' ORDER BY sequence DESC LIMIT 60""")
            lanes = {row["key"].split(":")[1]: json.loads(row["value"]) for row in db.execute(
                "SELECT key,value FROM metadata WHERE key IN ('delivery:system','delivery:target')")}
            return {**current, "delivery": lanes, "brief": self.ledger.get("project_brief") or "", "project": str(self.output_root), "bound_project": str(self.project), "catalog": self.catalog,
                    "latest": self._plan(db, row["id"]) if row else None,
                    "events": [{**dict(e), "payload": json.loads(e["payload"])} for e in events]}

    def open(self) -> dict[str, bool]:
        """Record setup entry without creating a plan or starting a model."""
        self.ledger.record("assembly.setup.opened", "setup", {"actor": "owner"})
        return {"opened": True}

    def host_request(self) -> dict[str, Any]:
        """Freeze one narrowly scoped host-read request for owner review."""
        request_id = str(uuid.uuid4())
        request = {"id": request_id, "status": "requested", "session": self.session,
                   "facts": ["OS family", "CPU architecture", "Logical CPUs"],
                   "expires_at": time.time() + 300}
        self.ledger.record("assembly.host.requested", request_id, {"actor": "owner", **request})
        return request

    def host_read(self, request_id: str) -> dict[str, Any]:
        """Consume one explicit owner approval before reading three OS facts."""
        if not isinstance(request_id, str):
            raise ValueError("A saved host-facts request is required")
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT kind,payload FROM events WHERE subject=? ORDER BY sequence",
                              (request_id,)).fetchall()
            if not rows or rows[0]["kind"] != "assembly.host.requested":
                raise ValueError("Unknown host-facts request")
            request = json.loads(rows[0]["payload"])
            if rows[-1]["kind"] == "assembly.host.observed":
                stored = json.loads(rows[-1]["payload"])
                return {key: stored[key] for key in ("id", "status", "observations")}
            if len(rows) != 1 or request["session"] != self.session or time.time() >= request["expires_at"]:
                raise ValueError("This one-time request is closed. Request host facts again.")
            self._event(db, "host.approved", request_id, {
                "actor": "owner", "facts": request["facts"], "remaining_uses": 0})
        try:
            system = os.uname()
            facts = {"os_family": system.sysname, "cpu_architecture": system.machine,
                     "logical_cpus": os.cpu_count()}
        except OSError as exc:
            self.ledger.record("assembly.host.failed", request_id, {"actor": "controller", "reason": str(exc)})
            raise
        result = {"id": request_id, "status": "observed", "observations": facts}
        self.ledger.record("assembly.host.observed", request_id, {"actor": "controller", **result})
        return result

    def choice(self, key: str, value: str, revision: int) -> dict[str, Any]:
        """Persist one validated preference and its receipt in the same transaction."""
        options = {"theme": ("Sage", "Violet", "Amber"), "access": ("Plan only", "Build locally", "Full send"),
                   "intent": ("Develop", "Operate", "Create media")}
        if not isinstance(value, str) or not isinstance(key, str):
            raise ValueError("Invalid setup choice")
        if key == "folder":
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", value):
                raise ValueError("Use a folder name of 1–48 lowercase letters, digits or hyphens, starting with a letter")
        elif key not in options or value not in options[key]:
            raise ValueError("Unknown setup choice")
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._choices(db)
            if type(revision) is not int or revision != current["revision"]:
                raise ValueError("Setup changed. Reload the current choices.")
            choices = current["choices"]
            if choices[key] != value:
                choices[key] = value
                revision += 1
                db.execute("UPDATE assembly_choices SET data=?,revision=? WHERE id=1",
                           (json.dumps(choices), revision))
            self._event(db, "choice.saved", "setup", {
                "actor": "owner", "revision": revision, "key": key, "value": value})
            return {"choices": choices, "revision": revision}

    def fleet_estimate(self) -> dict:
        """Estimate Standard credits for exactly the native turns in this roster."""
        from .usage import STANDARD_RATES
        count = sum(r["id"] not in {"owner", "director", "assessor"} for r in self.catalog["roles"])

        def estimate(model: str, tokens_in: int, tokens_out: int) -> float:
            input_rate, _, output_rate = STANDARD_RATES[model]
            return (tokens_in * input_rate + tokens_out * output_rate) / 1_000_000

        low, high = 8000, 16000
        return {"unit": "credits", "model_turns": count,
                "low": round(count * estimate("gpt-6-luna", low, 100), 3),
                "high": round(count * estimate("gpt-6-luna", high, 1000), 3),
                "optional_escalation": round(estimate("gpt-6.1-sol", high, 1000), 3),
                "input_per_turn": [low, high], "output_per_turn": [100, 1000],
                "basis": "Estimated Standard credits assuming uncached input; actual usage may differ."}

    @property
    def environment_root(self) -> Path:
        """Use an independent working directory when joining the running controller itself."""
        if self.output_root == seed.PACKAGE.parent:
            return self.ledger.directory.parent / "workspace"
        return self.output_root

    def environment_source(self, create: bool = False) -> Path | None:
        """Bind the project's own checkout, its verified candidate, or a new local seed."""
        binding = self.ledger.get("environment_source")
        if binding:
            saved = json.loads(binding)
            source = Path(saved["path"])
            st = source.stat()
            if source.resolve() != source or [st.st_dev, st.st_ino] != saved["identity"]:
                raise ValueError("The environment source changed identity")
            return source
        root = self.project
        verified_build = None
        source = None
        if root != seed.PACKAGE.parent and (root / ".git").exists():
            source = root
        else:
            with self.ledger.connect() as db:
                row = db.execute("SELECT id FROM assembly_builds WHERE status='verified' ORDER BY rowid DESC LIMIT 1").fetchone()
                if row:
                    plan = self._plan(db, row[0])
                    candidate = Path(plan["result"]["candidate"])
                    if candidate != self.output_root / plan["choices"]["folder"] / "candidate" or candidate.resolve() != candidate:
                        raise ValueError("The assembled candidate has moved")
                    source = candidate
        if source is None and create:
            if self.ledger.get("environment_seed_started"):
                raise ValueError("The earlier environment build requires inspection before retry")
            folder = "environment-source"
            parent = self.environment_root
            if parent.resolve() != parent or parent.is_relative_to(seed.PACKAGE.parent):
                raise ValueError("Choose a workspace outside the running controller checkout")
            parent.mkdir(mode=0o700, exist_ok=True)
            target = parent / folder
            if target.exists() or target.is_symlink() or target.is_relative_to(self.ledger.directory) or self.ledger.directory.is_relative_to(target):
                raise ValueError("The environment source needs an unused directory outside the ledger")
            choices = {**seed.defaults(), "access": "Build locally", "folder": folder}
            digest = seed.digest(seed.sources())
            st = parent.stat()
            build_id = str(uuid.uuid4())
            self.ledger.set("environment_seed_started", build_id)
            def record(kind: str, details: dict) -> None:
                self.ledger.record("environment.seed." + kind, build_id, details)
            record("approved", {"actor": "owner", "path": str(target), "digest": digest})
            try:
                result = seed.assemble(parent, choices, [st.st_dev, st.st_ino], digest, record, self.ledger.directory)
            except Exception as exc:
                record("failed", {"reason": str(exc)[:250]})
                raise
            verified_build = (build_id, result)
            source = Path(result["candidate"])
        if source is not None and create:
            if source.resolve(strict=True) != source or not (source / ".git").exists():
                raise ValueError("Environment source must be the root of an existing local Git checkout")
            stat = source.stat()
            value = {"path": str(source), "identity": [stat.st_dev, stat.st_ino]}
            with self.ledger.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if verified_build:
                    self.ledger._event(db, "environment.seed.verified", verified_build[0], verified_build[1])
                db.execute("INSERT INTO metadata(key,value) VALUES ('environment_source',?)", (json.dumps(value),))
                self.ledger._event(db, "environment.source.bound", "environments", value)
        return source

    def quick_review(self, name: str) -> dict:
        """Choose the first-run defaults and freeze the exact local launch boundary."""
        if not isinstance(name, str) or len(name.strip()) > 60 or any(ord(c) < 32 for c in name):
            raise ValueError("Use a short project name of up to 60 characters")
        name = name.strip()
        folder = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48].rstrip("-") or "rapid-dev"
        if not folder[0].isalpha():
            folder = ("project-" + folder)[:48]
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._choices(db)
            choices = {**current["choices"], "access": "Full send", "folder": folder}
            revision = current["revision"]
            if choices != current["choices"]:
                revision += 1
                db.execute("UPDATE assembly_choices SET data=?, revision=? WHERE id=1", (json.dumps(choices), revision))
                self._event(db, "quick.configured", "setup", {"actor":"owner","folder":folder,"revision":revision})
        return self.review(revision)

    def review(self, revision: int) -> dict[str, Any]:
        """Seal the exact choices, template and location identity before approval."""
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._choices(db)
            if type(revision) is not int or revision != current["revision"]:
                raise ValueError("Setup changed. Review the current choices.")
            row = db.execute("SELECT id FROM assembly_plans WHERE revision=?", (revision,)).fetchone()
            if row:
                return self._plan(db, row["id"])
            project_stat = self.output_root.stat()
            bound_stat = self.project.stat()
            target = self.output_root / current["choices"]["folder"]
            if current["choices"]["access"] in {"Build locally", "Full send"}:
                if target.is_relative_to(self.ledger.directory) or self.ledger.directory.is_relative_to(target):
                    raise ValueError("Choose a project outside the private controller state")
                if target.is_relative_to(seed.PACKAGE.parent):
                    raise ValueError("Choose a project outside the running checkout using --project")
            plan = {**current, "id": str(uuid.uuid4()), "project": str(target),
                    "identity": [project_stat.st_dev, project_stat.st_ino],
                    "bound_project": str(self.project), "bound_identity": [bound_stat.st_dev, bound_stat.st_ino],
                    "template_digest": seed.digest(seed.sources())}
            if current["choices"]["access"] == "Full send":
                from .planning import ANALYSIS_SCOPE
                plan["analysis_scope"] = ANALYSIS_SCOPE
                plan["local_improvement"] = "Verify, merge and serve docs/workspace-readiness.md in the generated candidate"
                plan["full_send"] = self.catalog["full_send"]
                plan["estimate"] = self.fleet_estimate()
            db.execute("INSERT INTO assembly_plans VALUES (?,?,?)", (plan["id"], revision, json.dumps(plan)))
            self._event(db, "plan.reviewed", plan["id"], {"actor": "owner", "revision": revision,
                        "template_digest": plan["template_digest"], "target": str(target),
                        "choices": plan["choices"]})
            return self._plan(db, plan["id"])

    def _finish(self, db: sqlite3.Connection, plan_id: str, status: str, result: dict) -> None:
        db.execute("UPDATE assembly_builds SET status=?, result=? WHERE id=?",
                   (status, json.dumps(result), plan_id))
        self._event(db, "build." + status, plan_id, result)

    def build(self, plan_id: str, assess: Callable[[], dict] | None = None) -> dict[str, Any]:
        """Execute only the exact reviewed deterministic build, once."""
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plan = self._plan(db, plan_id)
            if plan["status"] != "reviewed":
                return plan
            if plan["choices"]["access"] == "Full send" and assess is None:
                raise ValueError("Full send requires the fleet controller")
            if plan["choices"]["access"] not in {"Build locally", "Full send"}:
                raise ValueError("This plan grants planning access only")
            if self._choices(db)["revision"] != plan["revision"]:
                raise ValueError("This plan was superseded. Review current choices.")
            db.execute("INSERT INTO assembly_builds VALUES (?, 'building', '{}')", (plan_id,))
            self._event(db, "build.approved", plan_id, {"actor": "owner", "revision": plan["revision"],
                        "template_digest": plan["template_digest"]})
        try:
            assessment = assess() if plan["choices"]["access"] == "Full send" else None
            result = seed.assemble(self.output_root, plan["choices"], plan["identity"], plan["template_digest"],
                                   lambda kind, data: self.ledger.record(
                                       "assembly." + kind, plan_id, {"actor": "controller", **data}),
                                   self.ledger.directory)
            if assessment is not None:
                result["assessment"] = assessment
            status = "verified"
        except Exception as exc:
            status, result = "failed", {"summary": str(exc)[:600] or type(exc).__name__}
        with self.ledger.connect() as db:
            self._finish(db, plan_id, status, result)
            return self._plan(db, plan_id)
