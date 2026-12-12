"""Opt-in project intake: six bounded native opinions and an atomic proposed calendar."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .contracts import fleet_manifest
from .seed import catalog


SPRINT_ROLES = {
    "decomposer": {"role_id": "decomposition.dependency_mapper", "manager": "decomposition",
        "title": "Decomposer", "responsibilities": "Investigate the supplied project evidence and owner intent. "
        "Decompose a small, source-linked sprint into concrete units with dependencies; identify missing evidence. "
        "The implementation manager hosts the logical proposal-coordinator subscription; this seat does not delegate."},
    "planner": {"role_id": "execution.dependency_coordinator", "manager": "execution",
        "title": "Sprint planner", "responsibilities": "Analyze dependencies and assign each decomposed unit to "
        "a configured role with concrete, reproducible acceptance criteria naming observable visible behavior, "
        "state transitions and error cases where relevant, plus risks, assumptions and an uncertainty-aware duration forecast. "
        "Distinguish owner decisions from assistant suggestions and label unresolved assumptions; never invent approval. "
        "Plan from supplied evidence; do not claim proposed work has executed."},
    "validator": {"role_id": "recomposition.interface_reviewer", "manager": "recomposition",
        "title": "Validator", "responsibilities": "Independently investigate and validate every proposed unit, "
        "dependency, acceptance check and source. Accept or request revision; never manufacture execution evidence."},
    "truthsayer": {"role_id": "verification.adversarial_reviewer", "manager": "verification",
        "title": "Truthsayer", "responsibilities": "Independently compare claims with supplied evidence about "
        "agent performance, output, execution and communication. Return advisory evidence assessments only. "
        "Give NO build instructions, implementation prescriptions, work orders or permissions. Mark unsupported "
        "claims unverified; uncertainty about execution alone need not block planning."},
    "teacher": {"role_id": "standards.standards_reviewer", "manager": "standards",
        "title": "Teacher", "responsibilities": "Use validated planning and Truthsayer evidence to give concrete "
        "source-linked feedback to workers, managers and the director, including the observation, a bounded "
        "improvement and how to verify it. Feedback is advisory, not automatically adopted policy."},
    "scheduler": {"role_id": "decomposition.calendar_specialist", "manager": "decomposition",
        "title": "Scheduler", "responsibilities": "Manage the proposed project calendar using the frozen validated "
        "proposal, Teacher feedback and Truthsayer evidence. Order all units with dependency-respecting dates, "
        "uncertainty-aware forecasts and exact owners. Preserve existing dated milestones, explicitly reference "
        "matches, and propose no duplicate rows. No execution, deployment or external calendar authorization."},
}
PHASES = tuple(SPRINT_ROLES)
INTERVAL = 3600
MAX_SECONDS = 240
TURN_SECONDS = 30
TERMINAL = {"completed", "failed", "stopped", "timed_out", "uncertain", "escalated"}


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _object(fields: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "properties": fields, "required": list(fields)}


def _array(item: dict, low: int = 0, high: int = 8) -> dict:
    return {"type": "array", "items": item, "minItems": low, "maxItems": high}


def _string(limit: int = 1200) -> dict:
    return {"type": "string", "minLength": 1, "maxLength": limit}


def _enum(values: list[str]) -> dict:
    return {"type": "string", "enum": values}


def _validate(schema: dict, value: Any) -> None:
    """Validate the deliberately small JSON-schema subset used by these contracts."""
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                _validate(option, value)
                return
            except ValueError:
                pass
        raise ValueError("Value does not match a permitted schema")
    kind = schema["type"]
    if kind == "null":
        valid = value is None
    elif kind == "object":
        valid = isinstance(value, dict) and set(value) == set(schema["properties"])
        if valid:
            for key, child in schema["properties"].items():
                _validate(child, value[key])
    elif kind == "array":
        valid = isinstance(value, list) and schema["minItems"] <= len(value) <= schema["maxItems"]
        if valid:
            for child in value:
                _validate(schema["items"], child)
    elif kind == "string":
        valid = isinstance(value, str) and ("enum" not in schema or value in schema["enum"])
        valid = valid and schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 24000)
        valid = valid and bool(value.strip())
    elif kind == "integer":
        valid = type(value) is int and schema["minimum"] <= value <= schema["maximum"]
    elif kind == "boolean":
        valid = type(value) is bool
    else:
        valid = False
    if not valid:
        raise ValueError("Native sprint output violates its frozen schema")


class SprintIntake:
    """Reuse the coordination watcher, authenticated leases and shared capacity gate."""

    def __init__(self, owner: Any):
        self.owner, self.ledger, self.clock = owner, owner.ledger, owner.clock
        with self.ledger.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS intake_proposals(
                    id TEXT PRIMARY KEY,created REAL,digest TEXT,data TEXT);
                CREATE TABLE IF NOT EXISTS intake_runs(
                    id TEXT PRIMARY KEY,proposal_id TEXT UNIQUE,status TEXT,created REAL,data TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS intake_one_active ON intake_runs((1))
                    WHERE status IN ('queued','running');
                CREATE TABLE IF NOT EXISTS intake_validated(
                    id TEXT PRIMARY KEY,run_id TEXT UNIQUE,data TEXT);
                CREATE TABLE IF NOT EXISTS intake_calendars(
                    id TEXT PRIMARY KEY,run_id TEXT UNIQUE,created REAL,data TEXT);
                CREATE TABLE IF NOT EXISTS intake_triggers(
                    id TEXT PRIMARY KEY,event_sequence INTEGER,created REAL);
            """)
            for table in ("intake_proposals", "intake_validated", "intake_calendars", "intake_triggers"):
                for action in ("UPDATE", "DELETE"):
                    db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table} "
                               "BEGIN SELECT RAISE(ABORT,'intake evidence is immutable'); END")
            db.execute("BEGIN IMMEDIATE")
            recovered = False
            for row in db.execute("SELECT data FROM intake_runs WHERE status IN ('queued','running')").fetchall():
                run = json.loads(row[0])
                run.update(status="uncertain", error="Controller restarted; no native turn was replayed.", finished_at=self.clock())
                self._save(db, run)
                self._event(db, "recovered", run["id"], {"status": "uncertain", "replayed": False})
                recovered = True
            defaults = {"enabled": False, "context": "", "messages": 0, "events": 0,
                        "context_seen": "", "last_started": None, "last_status": "disabled"}
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('intake.config',?)", (_json(defaults),))
            if recovered:
                config = self._config(db)
                config["last_status"] = "uncertain"
                self._set_config(db, config)

    @staticmethod
    def _config(db: Any) -> dict:
        return json.loads(db.execute("SELECT value FROM metadata WHERE key='intake.config'").fetchone()[0])

    @staticmethod
    def _set_config(db: Any, value: dict) -> None:
        db.execute("UPDATE metadata SET value=? WHERE key='intake.config'", (_json(value),))

    def _event(self, db: Any, kind: str, subject: str, payload: dict) -> None:
        self.ledger._event(db, "intake." + kind, subject, {"actor": "controller", **payload})

    def configure(self, enabled: bool, context: str | None = None) -> dict:
        """Explicitly fund future six-turn reviews; repeated configuration is idempotent."""
        if type(enabled) is not bool or self.owner.closing:
            raise ValueError("Choose an explicit intake subscription state")
        if context is not None and (not isinstance(context, str) or len(context) > 24000):
            raise ValueError("Owner context must be at most 24000 characters")
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            config = self._config(db)
            changed = config["enabled"] != enabled or (context is not None and config["context"] != context)
            config["enabled"] = enabled
            if context is not None:
                config["context"] = context
            if changed:
                config["last_status"] = "watching" if enabled else "paused"
                self._set_config(db, config)
                self._event(db, "configured", "project", {"enabled": enabled, "context_digest": _digest(config["context"]),
                    "max_turns": 6, "interval_seconds": INTERVAL, "coordinator": "manager.implementation"})
        if enabled:
            self.owner.watch(True)
        return self.status()

    @staticmethod
    def _trigger_event(row: Any) -> bool:
        kind = row["kind"]
        if kind.startswith(("intake.", "coordination.native.", "manager.usage.")):
            return False
        payload = json.loads(row["payload"])
        if kind == "run.progress":
            return payload.get("status") in TERMINAL
        return kind in {"order.queued", "run.approved", "assembly.choice.saved", "assembly.quick.configured"} or (
            kind.startswith(("run.", "session.", "roll_call.", "assembly.build.", "environment.", "delivery."))
            and kind.endswith((".finished", ".completed", ".failed", ".verified", ".recovered_uncertain")))

    @staticmethod
    def _activity_key(row: Any) -> str:
        payload = json.loads(row["payload"])
        if row["kind"] in {"run.progress", "run.finished", "run.recovered_uncertain"}:
            return "run:" + row["subject"] + ":" + str(payload.get("status", "uncertain"))
        return "receipt:" + str(row["sequence"])

    def reconcile(self, db: Any) -> None:
        config = self._config(db)
        if not config["enabled"]:
            return
        active = db.execute("SELECT data FROM intake_runs WHERE status IN ('queued','running')").fetchone()
        if active:
            run = json.loads(active[0])
            if self.clock() >= run["deadline_at"]:
                self._finish(db, run, "timed_out", "Frozen intake deadline expired; no automatic replay.")
            return
        # SQL polling consumes no model turn. Only owner work or scoped terminal evidence can trigger.
        message = db.execute("SELECT max(sequence) FROM messages WHERE role='user'").fetchone()[0] or 0
        event_rows = db.execute("SELECT sequence,kind,subject,payload FROM events WHERE sequence>? ORDER BY sequence DESC LIMIT 2000", (config["events"],)).fetchall()[::-1]
        terminal_rows = []
        keys = set()
        for row in event_rows:
            if not self._trigger_event(row):
                continue
            key = self._activity_key(row)
            if key not in keys and not db.execute("SELECT 1 FROM intake_triggers WHERE id=?", (key,)).fetchone():
                terminal_rows.append(row)
                keys.add(key)
        terminal = [row["sequence"] for row in terminal_rows]
        context_digest = _digest(config["context"])
        changed_context = bool(config["context"]) and context_digest != config["context_seen"]
        changed = message > config["messages"] or bool(terminal) or changed_context
        if not changed:
            if event_rows:
                config["events"] = event_rows[-1]["sequence"]
            if config["last_status"] in {"watching", "idle"}:
                config["last_status"] = "idle"
            self._set_config(db, config)
            return
        if config["last_started"] is not None and self.clock() < config["last_started"] + INTERVAL:
            config["last_status"] = "rate_limited"
            self._set_config(db, config)
            return
        sources, bounds = self._sources(db, config)
        bounds["trigger_scan"] = {"limit": 2000, "selected_receipts": len(event_rows),
                                  "selection": "Newest local receipts since the last consumed cursor; older overflow is not replayed."}
        now = self.clock()
        today = datetime.fromtimestamp(now, timezone.utc).date()
        roles = self._targets()
        proposal = {"id": str(uuid.uuid4()), "project": str(self.owner.project), "created_at": now,
            "today_utc": today.isoformat(), "horizon_end": (today + timedelta(days=60)).isoformat(),
            "trigger": {"owner_message_sequence": message, "terminal_receipt_sequences": terminal,
                        "owner_context_digest": context_digest},
            "sources": sources, "bounds": bounds, "roles": copy.deepcopy(SPRINT_ROLES),
            "allowed_targets": roles, "max_turns": 6, "max_seconds": MAX_SECONDS,
            "automatic_interval_seconds": INTERVAL, "grants_execution": False,
            "coordinator": "manager.implementation"}
        run = {"id": str(uuid.uuid4()), "proposal_id": proposal["id"], "created_at": now,
            "deadline_at": now + MAX_SECONDS, "status": "queued", "phase": PHASES[0],
            "turns_used": 0, "record_ids": [], "error": "", "calendar_id": None, "validation_status": "pending"}
        db.execute("INSERT INTO intake_proposals VALUES (?,?,?,?)", (proposal["id"], now, _digest(proposal), _json(proposal)))
        db.execute("INSERT INTO intake_runs VALUES (?,?,?,?,?)", (run["id"], proposal["id"], "queued", now, _json(run)))
        for row in terminal_rows:
            db.execute("INSERT INTO intake_triggers VALUES (?,?,?)", (self._activity_key(row), row["sequence"], now))
        config.update(messages=message, events=event_rows[-1]["sequence"] if event_rows else config["events"],
                      context_seen=context_digest, last_started=now, last_status="queued")
        self._set_config(db, config)
        self._event(db, "frozen", run["id"], {"proposal_id": proposal["id"], "proposal_digest": _digest(proposal),
            "sources": len(sources), "max_turns": 6, "max_seconds": MAX_SECONDS})

    @staticmethod
    def _targets() -> list[str]:
        seats = {role["id"] for role in catalog()["roles"]} - {"owner", "assessor"}
        return sorted(seats | {"manager." + team["id"] for team in fleet_manifest()["teams"]})

    def retry(self, identifier: str) -> dict:
        """A single owner-requested retry of a rejected planning turn reuses its accepted evidence."""
        now = self.clock()
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT data FROM intake_runs WHERE id=?", (identifier,)).fetchone()
            if not previous or not self._config(db)["enabled"] or self.owner.closing:
                raise ValueError("Select an enabled project's failed intake")
            run = json.loads(previous[0])
            key = "intake.retry." + identifier
            prior = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
            if prior:
                return {"id": prior[0], "retry_of": identifier}
            phase = run["phase"]
            if (run["status"] != "failed" or phase not in {"planner", "decomposer"} or run.get("retry_of")
                    or now - run["created_at"] > 86400 or len(run["record_ids"]) != PHASES.index(phase)
                    or db.execute("SELECT id FROM intake_runs ORDER BY created DESC,rowid DESC LIMIT 1").fetchone()[0] != identifier):
                raise ValueError("Only the latest failed planning attempt can be retried once within 24 hours")
            old = db.execute("SELECT data FROM intake_proposals WHERE id=?", (run["proposal_id"],)).fetchone()
            proposal = json.loads(old[0])
            proposal.update(id=str(uuid.uuid4()), retry_of=identifier, previous_finding=run["error"],
                            allowed_targets=self._targets(), roles=copy.deepcopy(SPRINT_ROLES))
            new = {"id": str(uuid.uuid4()), "retry_of": identifier, "proposal_id": proposal["id"],
                   "created_at": now, "deadline_at": now + MAX_SECONDS, "status": "queued", "phase": phase,
                   "turns_used": 0, "record_ids": run["record_ids"], "inherited_records": run["record_ids"],
                   "error": "", "calendar_id": None, "validation_status": "pending"}
            db.execute("INSERT INTO intake_proposals VALUES (?,?,?,?)", (proposal["id"], now, _digest(proposal), _json(proposal)))
            db.execute("INSERT INTO intake_runs VALUES (?,?,?,?,?)", (new["id"], proposal["id"], "queued", now, _json(new)))
            db.execute("INSERT INTO metadata VALUES (?,?)", (key, new["id"]))
            self._event(db, "retry_approved", new["id"], {"retry_of": identifier, "phase": phase,
                        "retained_records": run["record_ids"], "remaining_turns": len(PHASES) - PHASES.index(phase)})
        return {"id": new["id"], "retry_of": identifier}

    def _sources(self, db: Any, config: dict) -> tuple[list[dict], dict]:
        sources: list[dict] = []
        bounds: dict[str, Any] = {"scope": "Selected project's local ledger only; no external conversations or host scans.",
            "artifact_scope": "Saved artifact manifests and saved run results; files were not reopened or independently executed.",
            "captured_at": self.clock(), "selection": {}}
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

        def append(identifier: str, kind: str, value: Any, limit: int = 2400) -> None:
            raw = _json(value)
            sources.append({"id": identifier, "kind": kind, "sha256": hashlib.sha256(raw.encode()).hexdigest(),
                "truncated": len(raw) > limit, "data": value if len(raw) <= limit else {"json_excerpt": raw[:limit]}})

        selections = [
            ("messages", 40, "SELECT * FROM messages WHERE role IN ('user','assistant') ORDER BY sequence DESC LIMIT 40", "message", "sequence"),
            ("runs", 12, "SELECT * FROM runs ORDER BY created DESC LIMIT 12", "run", "id"),
            ("events", 60, "SELECT * FROM events WHERE kind NOT LIKE 'intake.%' AND kind NOT LIKE 'manager.usage.%' ORDER BY sequence DESC LIMIT 60", "receipt", "sequence"),
            ("coord_sessions", 30, "SELECT id,role_id,manager_alias,status,expires,observed FROM coord_sessions ORDER BY rowid DESC LIMIT 30", "worker", "id"),
            ("coord_mail", 20, "SELECT * FROM coord_mail ORDER BY created DESC LIMIT 20", "handoff", "id"),
            ("planning_milestones", 60, "SELECT * FROM planning_milestones ORDER BY due_date DESC,id LIMIT 60", "milestone", "id"),
        ]
        for table, limit, query, kind, key in selections:
            if table not in tables:
                bounds["selection"][table] = {"available": False, "selected": 0, "limit": limit}
                continue
            rows = db.execute(query).fetchall()
            total = db.execute("SELECT count(*) FROM " + table).fetchone()[0]
            bounds["selection"][table] = {"available": True, "selected": len(rows), "total_rows": total, "limit": limit,
                "complete_table": total == len(rows)}
            for row in reversed(rows):
                value = dict(row)
                for field in ("data", "payload", "observed", "evidence"):
                    if field in value and isinstance(value[field], str):
                        value[field] = json.loads(value[field])
                # Manager envelopes remain claims; their immutable native record is included as a reference.
                append(kind + ":" + str(row[key]), kind, value, 4000 if kind == "run" else 2400)
        if config["context"]:
            append("owner-context:" + _digest(config["context"])[:24], "owner_context", config["context"], 25000)
        return sources, bounds

    @staticmethod
    def _records(db: Any, run: dict) -> list[dict]:
        return [json.loads(db.execute("SELECT data FROM coord_records WHERE id=?", (identifier,)).fetchone()[0])
                for identifier in run["record_ids"]]

    def _active(self, db: Any) -> dict | None:
        if not self._config(db)["enabled"]:
            return None
        row = db.execute("SELECT data FROM intake_runs WHERE status IN ('queued','running')").fetchone()
        return json.loads(row[0]) if row else None

    def pending(self, db: Any) -> bool:
        run = self._active(db)
        if not run or self.owner.dispatch is None:
            return False
        alias = SPRINT_ROLES[run["phase"]]["manager"]
        ready = db.execute("SELECT 1 FROM coord_sessions WHERE alias=? AND status='registered' AND expires>?", (alias, self.clock())).fetchone()
        if not ready:
            self.owner._note(db, "intake-unregistered:" + run["id"] + ":" + alias,
                             "Sprint intake awaits registered @" + alias + " for " + run["phase"])
        return bool(ready)

    def claim(self, db: Any) -> dict | None:
        run = self._active(db)
        if not run or run["turns_used"] >= len(PHASES) or self.clock() >= run["deadline_at"]:
            return None
        phase = run["phase"]
        role = SPRINT_ROLES[phase]
        lease = db.execute("SELECT * FROM coord_sessions WHERE alias=? AND status='registered' AND expires>?", (role["manager"], self.clock())).fetchone()
        if not lease:
            return None
        proposal = json.loads(db.execute("SELECT data FROM intake_proposals WHERE id=?", (run["proposal_id"],)).fetchone()[0])
        records = self._records(db, run)
        if len(records) != PHASES.index(phase):
            self._finish(db, run, "uncertain", "An upstream native turn is unresolved; no replay.")
            return None
        validated = db.execute("SELECT data FROM intake_validated WHERE run_id=?", (run["id"],)).fetchone()
        if phase == "scheduler" and not validated:
            self._finish(db, run, "escalated", "Scheduler withheld: the proposal has no accepted native validation.")
            return None
        nonce = uuid.uuid4().hex
        packet = {"id": str(uuid.uuid4()), "project_id": hashlib.sha256(str(self.owner.project).encode()).hexdigest()[:24],
            "workflow_id": run["id"], "phase": phase, "alias": role["manager"], "role_id": role["role_id"],
            "session_id": lease["session_id"], "lease_id": lease["id"], "nonce": nonce,
            "model": "gpt-6-luna", "effort": "low", "max_seconds": TURN_SECONDS,
            "deadline_at": min(self.clock() + TURN_SECONDS, run["deadline_at"]),
            "input": {"source": "approved_project_intake", "responsibilities": role["responsibilities"],
                "proposal": proposal, "records": records,
                "validated_proposal": json.loads(validated[0]) if validated else None,
                "planning_status": run.get("validation_status", "pending"),
                "oversight_scope": "Advisory gap and failure review only; the proposal remains unvalidated and scheduling is withheld."
                    if run.get("validation_status") == "revision_requested" else "Advisory planning and evidence review only.",
                "advisory": True, "execution_authorized": False, "handoff_allowed": False}}
        packet["output_schema"] = self._schema(packet)
        db.execute("INSERT INTO coord_requests VALUES (?,?,?)", (packet["id"], self.clock(), _json(packet)))
        run.update(status="running", turns_used=run["turns_used"] + 1)
        self._save(db, run)
        config = self._config(db)
        config["last_status"] = "running"
        self._set_config(db, config)
        self._event(db, "requested", run["id"], {"role_id": role["role_id"], "phase": phase,
            "request_id": packet["id"], "packet_digest": _digest(packet), "turns_used": run["turns_used"]})
        return {"intake": True, "run": run, "packet": packet, "lease": dict(lease)}

    def _schema(self, packet: dict) -> dict:
        proposal, records = packet["input"]["proposal"], packet["input"]["records"]
        refs = [source["id"] for source in proposal["sources"]] + [row["id"] for row in records]
        evidence = _array(_enum(refs), 1, 12)
        targets = _enum(proposal["allowed_targets"])
        workers = _enum([seat for seat in proposal["allowed_targets"] if seat != "director" and not seat.startswith("manager.")])
        fields = {"alias": _enum([packet["alias"]]), "nonce": _enum([packet["nonce"]]),
                  "role_id": _enum([packet["role_id"]]), "summary": _string(1600), "evidence_ids": evidence}
        phase = packet["phase"]
        units = records[0]["output"]["units"] if records else []
        unit_ids = [unit["id"] for unit in units]
        if phase == "decomposer":
            fields["units"] = _array(_object({"id": _string(40), "title": _string(160),
                "intent": _string(), "depends_on": _array(_string(40)), "evidence_ids": evidence}), 1)
        elif phase == "planner":
            fields["work"] = _array(_object({"unit_id": _enum(unit_ids), "title": _string(160),
                "owner_role_id": workers, "acceptance": _array(_string(500), 1),
                "depends_on": _array(_enum(unit_ids)), "forecast_days": {"type": "integer", "minimum": 1, "maximum": 60},
                "evidence_ids": evidence}), 1)
            fields.update(assumptions=_array(_string(600)), risks=_array(_string(600)))
        elif phase == "validator":
            fields.update(decision=_enum(["accepted", "revise"]), checks=_array(_object({
                "unit_id": _enum(unit_ids), "accepted": {"type": "boolean"}, "rationale": _string(),
                "evidence_ids": evidence}), 1))
        elif phase == "truthsayer":
            fields.update(assessment=_enum(["supported", "mixed", "unverified"]), assessments=_array(_object({
                "target": targets, "dimension": _enum(["performance", "output", "execution", "communication"]),
                "claim": _string(), "assessment": _enum(["supported", "contradicted", "unverified"]),
                "evidence_ids": evidence}), 4, 12))
        elif phase == "teacher":
            audiences = {"worker": workers, "manager": _enum([seat for seat in proposal["allowed_targets"]
                         if seat.startswith("manager.")]), "director": _enum(["director"])}
            fields["feedback_by_audience"] = _object({audience: _object({"target": seats,
                "observation": _string(), "change": _string(), "verification": _string(), "evidence_ids": evidence})
                for audience, seats in audiences.items()})
        else:
            milestones = [s["id"] for s in proposal["sources"] if s["kind"] == "milestone"]
            existing = {"anyOf": [{"type": "null"}, _enum(milestones)]} if milestones else {"type": "null"}
            fields["entries"] = _array(_object({"unit_id": _enum(unit_ids), "title": _string(160),
                "date": _string(10), "owner_role_id": workers, "detail": _string(), "next_action": _string(),
                "priority": {"type": "integer", "minimum": 1, "maximum": 3}, "group": _string(100),
                "evidence_ids": evidence, "existing_milestone_id": existing}), 1)
        return _object(fields)

    def _output(self, packet: dict, output: Any) -> dict:
        _validate(packet["output_schema"], output)
        if len(_json(output)) > 28000:
            raise ValueError("Native sprint output exceeded its bound")
        phase, records = packet["phase"], packet["input"]["records"]
        if phase == "decomposer":
            units = output["units"]
            ids = [unit["id"] for unit in units]
            if len(ids) != len(set(ids)) or any(not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", key) for key in ids):
                raise ValueError("Use distinct bounded work-unit identifiers")
            self._dependencies({unit["id"]: unit["depends_on"] for unit in units})
        elif phase in {"planner", "validator", "scheduler"}:
            units = records[0]["output"]["units"]
            ids = {unit["id"] for unit in units}
            items = output[{"planner": "work", "validator": "checks", "scheduler": "entries"}[phase]]
            if len(items) != len(ids) or {item["unit_id"] for item in items} != ids:
                raise ValueError("Cover every frozen work unit exactly once")
            if phase == "planner":
                self._dependencies({item["unit_id"]: item["depends_on"] for item in items})
                original = {unit["id"]: set(unit["depends_on"]) for unit in units}
                if any(not original[item["unit_id"]] <= set(item["depends_on"]) for item in items):
                    raise ValueError("Planner omitted a frozen decomposition dependency")
                if any(item["owner_role_id"] == "director" or item["owner_role_id"].startswith("manager.") for item in items):
                    raise ValueError("Assign sprint work to configured worker roles")
            elif phase == "validator" and output["decision"] == "accepted" and any(not item["accepted"] for item in items):
                raise ValueError("Validator acceptance contradicts its rejected unit checks")
            elif phase == "scheduler":
                self._calendar_rows(packet, output)
        elif phase == "truthsayer":
            if {item["dimension"] for item in output["assessments"]} != {"performance", "output", "execution", "communication"}:
                raise ValueError("Truthsayer must assess performance, output, execution and communication")
        elif phase == "teacher":
            # Retain the ordered feedback list consumed by existing project readers.
            output = {**output, "feedback": [output["feedback_by_audience"][audience]
                                            for audience in ("worker", "manager", "director")]}
        return copy.deepcopy(output)

    @staticmethod
    def _dependencies(graph: dict[str, list[str]]) -> None:
        seen, visiting = set(), set()

        def visit(key: str) -> None:
            if key not in graph or key in visiting:
                raise ValueError("Dependencies must reference real units without cycles")
            if key in seen:
                return
            visiting.add(key)
            if len(graph[key]) != len(set(graph[key])):
                raise ValueError("Duplicate dependency")
            for parent in graph[key]:
                visit(parent)
            visiting.remove(key)
            seen.add(key)

        for key in graph:
            visit(key)

    def _calendar_rows(self, packet: dict, output: dict) -> list[dict]:
        proposal = packet["input"]["proposal"]
        work = {item["unit_id"]: item for item in packet["input"]["records"][1]["output"]["work"]}
        entries = {item["unit_id"]: item for item in output["entries"]}
        existing = {source["id"]: source["data"].get("data", {}) for source in proposal["sources"] if source["kind"] == "milestone"}
        rows, keys = [], set()
        for item in output["entries"]:
            day = date.fromisoformat(item["date"])
            if day.isoformat() != item["date"] or not proposal["today_utc"] <= item["date"] <= proposal["horizon_end"]:
                raise ValueError("Calendar dates must be exact and inside the frozen 60-day horizon")
            planned = work[item["unit_id"]]
            if item["owner_role_id"] != planned["owner_role_id"]:
                raise ValueError("Scheduler changed a validated work owner")
            if any(entries[parent]["date"] > item["date"] for parent in planned["depends_on"]):
                raise ValueError("Calendar violates a validated dependency")
            key = (item["title"].strip().casefold(), item["owner_role_id"], item["date"])
            if key in keys:
                raise ValueError("Calendar contains duplicate proposed rows")
            keys.add(key)
            matches = {identifier for identifier, old in existing.items() if (
                str(old.get("title", "")).strip().casefold(), old.get("role_id"), old.get("date")) == key}
            retained = item["existing_milestone_id"]
            if retained is not None:
                if retained not in matches:
                    raise ValueError("Existing milestone reference differs from the frozen row")
                continue
            if matches:
                raise ValueError("Scheduler duplicated an existing milestone instead of referencing it")
            identifier = "intake-row:" + _digest(key)[:32]
            rows.append({"id": identifier, "unit_id": item["unit_id"], "title": item["title"], "date": item["date"],
                "role_id": item["owner_role_id"], "role": item["owner_role_id"].replace("_", " "),
                "status": "proposed", "proposed": True, "origin": "project_intake", "evidence": item["evidence_ids"],
                "detail": item["detail"], "next_action": item["next_action"], "priority": item["priority"],
                "group": item["group"], "run_id": packet["workflow_id"], "run_status": "completed"})
        return rows

    def accept(self, job: dict, response: Any) -> None:
        packet = job["packet"]
        if self.owner._stop.is_set() or self.clock() >= packet["deadline_at"]:
            raise ValueError("Native sprint result arrived after cancellation or deadline")
        if not isinstance(response, dict) or set(response) != {"output", "receipt"}:
            raise ValueError("A native sprint output and receipt are required")
        output = self._output(packet, response["output"])
        receipt = response["receipt"]
        if (not isinstance(receipt, dict) or receipt.get("authenticated") is not True or receipt.get("model_available") is not True
                or any(receipt.get(key) != packet[key] for key in ("session_id", "role_id", "model", "effort"))
                or any(not isinstance(receipt.get(key), str) or not 1 <= len(receipt[key]) <= 160 for key in ("thread_id", "turn_id"))):
            raise ValueError("Native sprint receipt differs from its leased role")
        proof = {key: receipt[key] for key in ("authenticated", "model_available", "session_id", "role_id", "thread_id", "turn_id", "model", "effort")}
        usage = receipt.get("token_usage", {})
        if isinstance(usage, dict) and isinstance(usage.get("total"), dict):
            proof["token_usage"] = {"total": {key: value for key, value in usage["total"].items()
                if key in {"inputTokens", "cachedInputTokens", "outputTokens", "reasoningOutputTokens", "totalTokens"}
                and type(value) is int and 0 <= value <= 1000000000}}
        record = {"id": str(uuid.uuid4()), "alias": packet["alias"], "role_id": packet["role_id"], "phase": packet["phase"],
            "output": output, "receipt": proof, "evidence_type": "native_model_opinion", "measured": False,
            "workflow_id": packet["workflow_id"], "sources": output["evidence_ids"], "request_id": packet["id"]}
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = self._active(db)
            if not run or run["id"] != packet["workflow_id"] or run["phase"] != packet["phase"]:
                raise ValueError("Sprint paused or changed before result publication")
            lease = db.execute("SELECT status,expires FROM coord_sessions WHERE id=?", (packet["lease_id"],)).fetchone()
            if not lease or lease["status"] != "registered" or lease["expires"] <= self.clock():
                raise ValueError("Sprint manager lease expired or was revoked")
            if db.execute("SELECT 1 FROM coord_records WHERE meeting_id=? AND thread_id=?", (run["id"], proof["thread_id"])).fetchone():
                raise ValueError("Each sprint seat requires a distinct native thread")
            db.execute("INSERT INTO coord_records VALUES (?,?,?,?,?,?,?,?,?,?)", (record["id"], packet["id"], run["id"], None,
                packet["alias"], packet["phase"], proof["thread_id"], proof["turn_id"], self.clock(), _json(record)))
            run["record_ids"].append(record["id"])
            if packet["phase"] == "validator" and output["decision"] == "revise":
                run.update(validation_status="revision_requested", error="Validator requested revision: " + output["summary"])
            if packet["phase"] == "validator" and output["decision"] == "accepted":
                run["validation_status"] = "accepted"
                validated = {"id": "validated:" + run["id"], "proposal_id": run["proposal_id"],
                    "work": packet["input"]["records"][1]["output"]["work"], "validation_record": record["id"],
                    "evidence_type": "validated_planning_opinion", "execution_verified": False}
                db.execute("INSERT INTO intake_validated VALUES (?,?,?)", (validated["id"], run["id"], _json(validated)))
            if packet["phase"] == "scheduler":
                rows = self._calendar_rows(packet, output)
                table = db.execute("SELECT 1 FROM sqlite_master WHERE name='planning_milestones'").fetchone()
                current = [json.loads(row[0]) for row in db.execute("SELECT data FROM planning_milestones")] if table else []
                signatures = {(str(old.get("title", "")).strip().casefold(), old.get("role_id"), old.get("date")) for old in current}
                if any((item["title"].strip().casefold(), item["role_id"], item["date"]) in signatures for item in rows):
                    raise ValueError("Calendar changed after intake freeze; duplicate milestone publication refused")
                calendar = {"id": "intake-calendar:" + run["id"], "run_id": run["id"], "proposal_id": run["proposal_id"],
                    "scheduler_record": record["id"], "items": rows, "evidence": run["record_ids"],
                    "retained_milestone_ids": [item["existing_milestone_id"] for item in output["entries"] if item["existing_milestone_id"]],
                    "advisory": True, "grants_execution": False}
                db.execute("INSERT INTO intake_calendars VALUES (?,?,?,?)", (calendar["id"], run["id"], self.clock(), _json(calendar)))
                db.execute("INSERT OR REPLACE INTO metadata VALUES ('intake.active_calendar',?)", (calendar["id"],))
                run["calendar_id"] = calendar["id"]
                self._finish(db, run, "completed", "")
                self._event(db, "calendar.published", run["id"], {"calendar_id": calendar["id"], "rows": len(rows),
                    "scheduler_record": record["id"], "role_id": packet["role_id"], "proposed": True})
            elif packet["phase"] == "teacher" and run.get("validation_status") == "revision_requested":
                self._finish(db, run, "escalated", run["error"])
            else:
                run.update(phase=PHASES[PHASES.index(packet["phase"]) + 1])
                self._save(db, run)
            self._event(db, "observed", run["id"], {"record_id": record["id"], "role_id": packet["role_id"],
                "phase": packet["phase"], "thread_id": proof["thread_id"], "turn_id": proof["turn_id"], "measured": False})

    def failed(self, job: dict, reason: str) -> None:
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM intake_runs WHERE id=?", (job["packet"]["workflow_id"],)).fetchone()
            if row:
                run = json.loads(row[0])
                if run["status"] in {"queued", "running"}:
                    self._finish(db, run, "uncertain" if self.owner._stop.is_set() else "failed", reason)

    @staticmethod
    def _save(db: Any, run: dict) -> None:
        db.execute("UPDATE intake_runs SET status=?,data=? WHERE id=?", (run["status"], _json(run), run["id"]))

    def _finish(self, db: Any, run: dict, status: str, error: str) -> None:
        run.update(status=status, error=error, finished_at=self.clock())
        self._save(db, run)
        config = self._config(db)
        config["last_status"] = status
        self._set_config(db, config)
        self._event(db, "finished", run["id"], {"status": status, "error": error, "turns_used": run["turns_used"], "replayed": False})

    def status(self) -> dict:
        """Report configured, waiting, observed and published states without inferring execution."""
        with self.ledger.connect() as db:
            config = self._config(db)
            row = db.execute("SELECT data FROM intake_runs ORDER BY created DESC,rowid DESC LIMIT 1").fetchone()
            latest = json.loads(row[0]) if row else None
            if latest:
                records = self._records(db, latest)
                latest["roles"] = [{"role": role["title"], "role_id": role["role_id"], "manager": role["manager"],
                    "phase": phase, "status": "completed" if any(record["phase"] == phase for record in records) else
                        "withheld" if phase == "scheduler" and latest["status"] == "escalated" else
                        latest["status"] if latest["phase"] == phase else "pending",
                    "summary": next((record["output"]["summary"] for record in records if record["phase"] == phase), ""),
                    "evidence": [record["id"] for record in records if record["phase"] == phase]}
                    for phase, role in SPRINT_ROLES.items()]
                latest["records"] = records
                proposal = db.execute("SELECT data,digest FROM intake_proposals WHERE id=?", (latest["proposal_id"],)).fetchone()
                frozen = json.loads(proposal[0])
                latest["bounds"] = frozen["bounds"]
                latest["proposal_digest"] = proposal[1]
                latest["source_ids"] = [source["id"] for source in frozen["sources"]]
        return {"enabled": config["enabled"], "last_status": config["last_status"] if config["enabled"] else "paused" if latest else "disabled",
            "latest": latest, "interval_seconds": INTERVAL, "max_turns": 6, "idle_model_calls": 0,
            "next_review_at": config["last_started"] + INTERVAL if config["last_started"] is not None else None,
            "coordinator": "manager.implementation", "advisory": True, "execution_authorized": False,
            "bounds": {"max_turns": 6, "max_seconds": MAX_SECONDS, "interval_seconds": INTERVAL,
                "concurrent_turns": 1, "tool_access": False, "scope": "Selected project ledger and supplied owner context"}}

    def read(self, identifier: str) -> dict | None:
        """Inspect frozen sources, upstream validation and native provenance by durable ID."""
        with self.ledger.connect() as db:
            row = db.execute("SELECT data FROM intake_runs WHERE id=? OR proposal_id=?", (identifier, identifier)).fetchone()
            if not row:
                return None
            run = json.loads(row[0])
            proposal = db.execute("SELECT data,digest FROM intake_proposals WHERE id=?", (run["proposal_id"],)).fetchone()
            validated = db.execute("SELECT data FROM intake_validated WHERE run_id=?", (run["id"],)).fetchone()
            calendar = db.execute("SELECT data FROM intake_calendars WHERE run_id=?", (run["id"],)).fetchone()
            return {**run, "kind": "project_intake", "proposal": json.loads(proposal[0]), "proposal_digest": proposal[1],
                "records": self._records(db, run), "validated_proposal": json.loads(validated[0]) if validated else None,
                "calendar": json.loads(calendar[0]) if calendar else None}

    def calendar(self, month: str | None = None) -> dict:
        """Return the latest successful intake revision; all older revisions remain audit records."""
        selected = month or datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m")
        if not isinstance(selected, str) or not re.fullmatch(r"\d{4}-\d{2}", selected):
            raise ValueError("Use a calendar month in YYYY-MM form")
        date.fromisoformat(selected + "-01")
        with self.ledger.connect() as db:
            row = db.execute("SELECT c.data FROM intake_calendars c JOIN metadata m ON m.value=c.id WHERE m.key='intake.active_calendar'").fetchone()
            calendar = json.loads(row[0]) if row else None
        items = [copy.deepcopy(item) for item in calendar["items"] if item["date"].startswith(selected)] if calendar else []
        items.sort(key=lambda item: (item["date"], item["priority"], item["id"]))
        return {"month": selected, "items": items, "calendar_id": calendar["id"] if calendar else None,
                "run_id": calendar["run_id"] if calendar else None, "proposed": True}

    def close(self) -> None:
        with self.ledger.connect() as db:
            for row in db.execute("SELECT data FROM intake_runs WHERE status IN ('queued','running')").fetchall():
                self._finish(db, json.loads(row[0]), "uncertain", "Controller closed; no native turn will be replayed.")
