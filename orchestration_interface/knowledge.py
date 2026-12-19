"""Source-bound experiences and explicitly adopted guidance, never model policy.

The controller owns receipt creation and the owner-authenticated adoption route.
This module checks retained evidence; it cannot establish that freeform advice is
true, grant capabilities, change acceptance criteria or resist database-owner tampering.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .ledger import Ledger
from .provenance import check_archive, validate_observations

STATES = frozenset({"candidate", "evidence_verified", "adopted", "superseded", "invalidated"})
TERMINAL = frozenset({"completed", "needs_attention", "stopped", "uncertain"})
SCOPE_FIELDS = frozenset({"workspace", "workflow", "provider_revision", "recipe_sha256", "controller_version"})
MAX_BYTES = 4 * 1024 * 1024
HASH = re.compile(r"[0-9a-f]{64}")
MISSION_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def initialize(ledger: Ledger) -> None:
    """Create additive immutable knowledge tables without changing legacy lessons."""
    with ledger.connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS knowledge_experiences (
                id TEXT PRIMARY KEY, mission_id TEXT NOT NULL UNIQUE,
                sha256 TEXT NOT NULL, data TEXT NOT NULL, created REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge_lessons (
                id TEXT PRIMARY KEY, experience_id TEXT NOT NULL,
                sha256 TEXT NOT NULL UNIQUE, data TEXT NOT NULL, created REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge_transitions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, lesson_id TEXT NOT NULL,
                previous TEXT, state TEXT NOT NULL, request_key TEXT NOT NULL,
                data TEXT NOT NULL, created REAL NOT NULL,
                UNIQUE(lesson_id, request_key)
            );
            CREATE INDEX IF NOT EXISTS knowledge_lesson_history
                ON knowledge_transitions(lesson_id,id);
        """)
        for table in ("knowledge_experiences", "knowledge_lessons", "knowledge_transitions"):
            for operation in ("UPDATE", "DELETE"):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()} "
                           f"BEFORE {operation} ON {table} BEGIN "
                           "SELECT RAISE(ABORT,'knowledge history is append only'); END")
        version = db.execute("SELECT value FROM metadata WHERE key='knowledge_schema_version'").fetchone()
        if version and version[0] != "1":
            raise ValueError("Unsupported knowledge schema")
        db.execute("INSERT OR IGNORE INTO metadata VALUES ('knowledge_schema_version','1')")


def _row(db: sqlite3.Connection, table: str, identity: str) -> dict:
    row = db.execute(f"SELECT data FROM {table} WHERE id=?", (identity,)).fetchone()
    if not row:
        raise ValueError("Knowledge source is missing: " + identity)
    return json.loads(row[0])


def _mission(db: sqlite3.Connection, identity: str) -> dict:
    if not isinstance(identity, str) or not MISSION_ID.fullmatch(identity):
        raise ValueError("A retained mission identity is required")
    try:
        mission = _row(db, "missions", identity)
    except sqlite3.OperationalError:
        raise ValueError("No retained mission source exists") from None
    if mission.get("id") != identity:
        raise ValueError("The retained mission identity changed")
    return mission


def _recipe(workflow: str) -> str:
    from .missions import RECIPES, recipes

    # Fingerprint the same admitted catalog the controller actually executes.
    recipes()
    catalog = json.loads(RECIPES.read_text())
    recipe = next((row for row in catalog["workflows"] if row["id"] == workflow), None)
    if recipe is None:
        raise ValueError("The experience references an unavailable workflow recipe")
    return _hash({"schema_version": catalog["schema_version"], "recipe": recipe})


def lesson_scope(ledger: Ledger, mission: dict) -> dict:
    """Describe current exact applicability; callers supply the current route revision."""
    revision = mission.get("provider_revision")
    if not isinstance(revision, str) or not HASH.fullmatch(revision):
        raise ValueError("An exact current provider revision is required")
    workflow = mission.get("workflow")
    return {"workspace": ledger.get("project_directory") or str(ledger.directory),
            "workflow": workflow, "provider_revision": revision,
            "recipe_sha256": _recipe(workflow), "controller_version": __version__}


def _facts(mission: dict) -> dict:
    return {key: mission.get(key) for key in
            ("id", "status", "workflow", "handler", "objective", "contract_sha256", "bounds",
             "provider_revision", "provider_routes", "source_message", "candidate", "release", "error", "adopted_guidance", "operation_report", "capacity_report", "probe")}


def _event(db: sqlite3.Connection, identity: int) -> dict:
    if type(identity) is not int or identity < 1:
        raise ValueError("A retained integer receipt ID is required")
    row = db.execute("SELECT * FROM events WHERE sequence=?", (identity,)).fetchone()
    if row is None:
        raise ValueError("A retained receipt is missing")
    return {**dict(row), "payload": json.loads(row["payload"])}


def _read(ledger: Ledger, relative: str) -> bytes:
    path = ledger.directory / relative
    if path.resolve(strict=True) != path or not path.is_relative_to(ledger.directory):
        raise ValueError("An evidence artifact changed location")
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(handle, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 <= before.st_size <= MAX_BYTES:
            raise ValueError("An evidence artifact is not a bounded regular file")
        body = stream.read(MAX_BYTES + 1)
        after = os.fstat(stream.fileno())
        identity = lambda item: (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
        if (len(body) > MAX_BYTES or identity(before) != identity(after)
                or path.resolve(strict=True) != path or identity(path.stat()) != identity(after)):
            raise ValueError("An evidence artifact changed during readback")
    return body


def record_experience(ledger: Ledger, mission: dict) -> dict:
    """Record one immutable terminal outcome from actual retained controller state."""
    initialize(ledger)
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        stored = _mission(db, mission.get("id"))
        if (stored.get("status") not in TERMINAL or stored.get("approved") is not True
                or mission.get("status") != stored["status"]
                or not HASH.fullmatch(stored.get("contract_sha256", ""))):
            raise ValueError("An experience needs an approved completed or held mission outcome")
        old = db.execute("SELECT data FROM knowledge_experiences WHERE mission_id=?", (stored["id"],)).fetchone()
        if old:
            experience = json.loads(old[0])
            if experience["mission_sha256"] != _hash(_facts(stored)):
                raise ValueError("A recorded experience outcome cannot be replaced")
            return experience
        receipts = [_event(db, row[0]) for row in db.execute(
            "SELECT sequence FROM events WHERE subject=? ORDER BY sequence", (stored["id"],))]
        if not receipts:
            raise ValueError("The mission has no retained execution receipts")
        archive_ids = {stored["id"]}
        for observation in stored.get("observations", []):
            if observation.get("kind") == "evidence_integrity":
                archive_ids.update(row["mission_id"] for row in observation.get("data", {}).get("archives", [])
                                   if isinstance(row, dict) and MISSION_ID.fullmatch(row.get("mission_id", "")))
        seals = {}
        for identity in sorted(archive_ids):
            raw = db.execute("SELECT value FROM metadata WHERE key=?", ("mission_archive:" + identity,)).fetchone()
            seals[identity] = json.loads(raw[0]) if raw else None
        records = []
        for row in db.execute("SELECT * FROM mission_records WHERE mission_id=? ORDER BY id", (stored["id"],)):
            records.append({"id": row["id"], "sha256": _hash(dict(row))})
        value = {"schema_version": 1, "mission_id": stored["id"], "outcome": stored["status"],
                 "objective": stored["objective"], "scope": lesson_scope(ledger, stored),
                 "bounds": stored["bounds"], "provider_routes": stored["provider_routes"],
                 "contract_sha256": stored["contract_sha256"], "mission_sha256": _hash(_facts(stored)),
                 "candidate": stored.get("candidate"), "release": stored.get("release"),
                 "error": stored.get("error", ""), "archive_seals": seals,
                 "applied_guidance": stored.get("adopted_guidance", []),
                 "operational_outcome": (stored.get("operation_report") or stored.get("capacity_report") or {}).get("status"),
                 "findings": (stored.get("operation_report") or {}).get("findings", []),
                 "observations_sha256": _hash(stored.get("observations", [])),
                 "receipts": [{"id": row["sequence"], "kind": row["kind"], "sha256": _hash(row)} for row in receipts],
                 "records": records}
        fingerprint = _hash(value)
        experience = {**value, "id": "experience:" + stored["id"], "sha256": fingerprint, "created_at": time.time()}
        db.execute("INSERT INTO knowledge_experiences VALUES (?,?,?,?,?)",
                   (experience["id"], stored["id"], fingerprint, _canonical(experience), experience["created_at"]))
        ledger._event(db, "knowledge.experience.recorded", experience["id"],
                      {"mission_id": stored["id"], "outcome": stored["status"], "sha256": fingerprint})
        return experience


def _health(ledger: Ledger, db: sqlite3.Connection, experience: dict, verification: dict | None = None) -> dict:
    problems = []
    try:
        mission = _mission(db, experience["mission_id"])
        if _hash(_facts(mission)) != experience["mission_sha256"]:
            problems.append("mission outcome or scope changed")
        validate_observations(mission.get("observations", []))
        if _hash(mission["observations"]) != experience["observations_sha256"]:
            problems.append("original observation content changed")
        for identity, seal in experience["archive_seals"].items():
            raw = db.execute("SELECT value FROM metadata WHERE key=?", ("mission_archive:" + identity,)).fetchone()
            if seal is None or raw is None or json.loads(raw[0]) != seal:
                problems.append("retained archive seal missing or changed: " + identity)
            elif not check_archive(ledger.directory / "missions" / identity / "archive", seal)["valid"]:
                problems.append("original archive source unavailable or changed: " + identity)
        for reference in experience["receipts"]:
            if _hash(_event(db, reference["id"])) != reference["sha256"]:
                problems.append("retained receipt changed")
        for reference in experience["records"]:
            row = db.execute("SELECT * FROM mission_records WHERE id=?", (reference["id"],)).fetchone()
            if row is None or _hash(dict(row)) != reference["sha256"]:
                problems.append("original role record missing or changed")
        if verification:
            if _hash(_event(db, verification["receipt_id"])) != verification["receipt_sha256"]:
                problems.append("independent check receipt changed")
            for artifact in verification.get("artifacts", []):
                if hashlib.sha256(_read(ledger, artifact["path"])).hexdigest() != artifact["sha256"]:
                    problems.append("independent check artifact changed")
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
        problems.append("an original knowledge source no longer resolves")
    return {"valid": not problems, "problems": sorted(set(problems)), "checked_at": time.time()}


def _state(db: sqlite3.Connection, identity: str) -> str | None:
    row = db.execute("SELECT state FROM knowledge_transitions WHERE lesson_id=? ORDER BY id DESC LIMIT 1", (identity,)).fetchone()
    return row[0] if row else None


def _transition(ledger: Ledger, db: sqlite3.Connection, identity: str, state: str,
                request: str, details: dict) -> None:
    if state not in STATES:
        raise ValueError("Unknown lesson state")
    old = db.execute("SELECT 1 FROM knowledge_transitions WHERE lesson_id=? AND request_key=?", (identity, request)).fetchone()
    if old:
        return
    previous = _state(db, identity)
    db.execute("INSERT INTO knowledge_transitions(lesson_id,previous,state,request_key,data,created) VALUES (?,?,?,?,?,?)",
               (identity, previous, state, request, _canonical(details), time.time()))
    ledger._event(db, "knowledge.lesson." + state, identity, {"previous": previous, **details})


def _texts(values: Iterable[str], name: str, *, required: bool = False) -> list[str]:
    if isinstance(values, str):
        raise ValueError(name + " must be a bounded list")
    rows = list(values)
    if (not (1 if required else 0) <= len(rows) <= 12
            or any(not isinstance(row, str) or not 1 <= len(row.strip()) <= 1600 for row in rows)):
        raise ValueError(name + " must contain bounded nonempty text")
    return list(dict.fromkeys(row.strip() for row in rows))


def propose_lesson(ledger: Ledger, experience_id: str, statement: str, *, limits: Iterable[str],
                   counterexamples: Iterable[str] = (), contradicts: Iterable[str] = (),
                   supersedes: str | None = None, applies_to: dict | None = None,
                   fact: dict | None = None) -> dict:
    """File candidate guidance, retaining its limits and contrary evidence explicitly."""
    initialize(ledger)
    if not isinstance(statement, str) or not 1 <= len(statement.strip()) <= 4000:
        raise ValueError("A bounded lesson statement is required")
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        experience = _row(db, "knowledge_experiences", experience_id)
        scope = dict(experience["scope"])
        if applies_to is not None and applies_to != scope:
            raise ValueError("A candidate cannot expand or change its source scope; propose from matching evidence")
        others = _texts(contradicts, "Contradicting lessons")
        for identity in others + ([supersedes] if supersedes else []):
            linked = _row(db, "knowledge_lessons", identity)
            if linked["scope"] != scope:
                raise ValueError("Related lessons must share the recorded applicability scope")
        support = "not_independently_assessed"
        if fact is not None:
            sha = (experience.get("release") or {}).get("sha")
            if fact != {"kind": "release_passed", "sha": sha} or not sha or experience["outcome"] != "completed":
                raise ValueError("The typed release fact does not match the actual completed source")
            statement = "Recorded workflow " + scope["workflow"] + " completed with local Live revision " + sha + "."
            support = "unverified_typed_fact"
        value = {"schema_version": 1, "experience_id": experience_id, "experience_sha256": experience["sha256"],
                 "statement": statement.strip(), "scope": scope, "limits": _texts(limits, "Limits", required=True),
                 "counterexamples": _texts(counterexamples, "Counterexamples"), "contradicts": others,
                 "supersedes": supersedes, "fact": fact, "claim_support": support,
                 "authority": "Bounded guidance only; cannot grant tools, permissions or override frozen acceptance."}
        fingerprint = _hash(value)
        identity = "lesson:" + fingerprint[:32]
        old = db.execute("SELECT data FROM knowledge_lessons WHERE sha256=?", (fingerprint,)).fetchone()
        if old:
            return json.loads(old[0])
        lesson = {**value, "id": identity, "sha256": fingerprint, "created_at": time.time()}
        db.execute("INSERT INTO knowledge_lessons VALUES (?,?,?,?,?)",
                   (identity, experience_id, fingerprint, _canonical(lesson), lesson["created_at"]))
        _transition(ledger, db, identity, "candidate", "candidate", {"claim_support": support})
        return lesson


def _verification(ledger: Ledger, db: sqlite3.Connection, lesson: dict, receipt_id: int) -> dict:
    experience = _row(db, "knowledge_experiences", lesson["experience_id"])
    health = _health(ledger, db, experience)
    if not health["valid"]:
        raise ValueError("The original lesson sources are unavailable or changed")
    receipt = _event(db, receipt_id)
    references = {row["id"]: row["sha256"] for row in experience["receipts"]}
    if (receipt_id not in references or _hash(receipt) != references[receipt_id]
            or receipt["subject"] != experience["mission_id"] or receipt["kind"] != "mission.step.verified"):
        raise ValueError("Verification requires a retained independent controller check, not model or owner opinion")
    payload = receipt["payload"]
    step, evidence = payload.get("step"), payload.get("evidence")
    report = json.loads(_read(ledger, "missions/" + experience["mission_id"] + "/archive/report.private.json"))
    original_mission = report.get("mission", {})
    if (original_mission.get("id") != experience["mission_id"]
            or original_mission.get("contract_sha256") != experience["contract_sha256"]):
        raise ValueError("The original independent check belongs to another mission or scope")
    recorded = next((row for row in report.get("mission", {}).get("steps", []) if row.get("name") == step), None)
    if (not isinstance(evidence, dict) or not recorded or recorded.get("status") != "verified"
            or recorded.get("evidence") != evidence):
        raise ValueError("The independent check is not bound to the sealed original report")
    artifacts = []
    if step in {"stage", "live"}:
        browser = evidence.get("browser")
        folder = "stage-browser" if step == "stage" else "live-browser"
        relative = "missions/" + experience["mission_id"] + "/" + folder + "/browser-check.json"
        body = _read(ledger, relative)
        if (not isinstance(browser, dict) or browser.get("passed") is not True
                or not browser.get("checks") or any(row.get("passed") is not True for row in browser["checks"])
                or json.loads(body) != browser
                or evidence.get("sha") != (experience.get("candidate") or {}).get("sha")):
            raise ValueError("Original exact-revision browser checks did not pass")
        artifacts.append({"path": relative, "sha256": hashlib.sha256(body).hexdigest()})
    elif step == "rapid-test":
        if (evidence.get("passed") is not True or not evidence.get("checks")
                or any(row.get("passed") is not True for row in evidence["checks"])
                or evidence.get("sha") != (experience.get("candidate") or {}).get("sha")):
            raise ValueError("The exact-revision independent qualification did not pass")
    elif not (step == "independent_review" and experience["scope"]["workflow"] == "environment_check"
              and evidence.get("comparison") == "content fingerprints" and isinstance(evidence.get("drift"), list)):
        raise ValueError("This receipt is not an admitted independent tool check")
    if lesson.get("fact") and (step != "live" or lesson["fact"]["sha"] != evidence.get("sha")):
        raise ValueError("A typed Live fact requires the original passed browser gate for that exact revision")
    return {"receipt_id": receipt_id, "receipt_sha256": _hash(receipt), "step": step,
            "artifacts": artifacts, "claim_support": "source_verified_fact" if lesson.get("fact") else "not_independently_assessed",
            "certifies": "Original evidence, recorded outcome and independent check only; not general advice truth."}


def verify_lesson(ledger: Ledger, lesson_id: str, independent_receipt: int) -> dict:
    """Check actual evidence; freeform guidance remains semantically unassessed."""
    initialize(ledger)
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        lesson = _row(db, "knowledge_lessons", lesson_id)
        state = _state(db, lesson_id)
        if state not in {"candidate", "evidence_verified"}:
            raise ValueError("Only candidate guidance can have its evidence checked")
        proof = _verification(ledger, db, lesson, independent_receipt)
        _transition(ledger, db, lesson_id, "evidence_verified", "verification:" + str(independent_receipt), proof)
    return lesson_review(ledger, lesson_id)


def adopt_lesson(ledger: Ledger, lesson_id: str, owner_decision: int) -> dict:
    """Adopt verified-source guidance only from an exact recorded owner decision."""
    initialize(ledger)
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        lesson = _row(db, "knowledge_lessons", lesson_id)
        receipt = _event(db, owner_decision)
        expected = {"actor": "owner", "decision": "adopt", "lesson_id": lesson_id, "lesson_sha256": lesson["sha256"]}
        if (receipt["kind"] != "knowledge.owner_decision" or receipt["subject"] != lesson_id
                or receipt["payload"] != expected):
            raise ValueError("Adoption requires the owner's recorded decision for this exact lesson hash")
        state = _state(db, lesson_id)
        if state == "adopted":
            existing = db.execute("SELECT 1 FROM knowledge_transitions WHERE lesson_id=? AND request_key=?",
                                  (lesson_id, "adoption:" + str(owner_decision))).fetchone()
            if not existing:
                raise ValueError("This lesson already has a different owner decision")
        elif state != "evidence_verified":
            raise ValueError("Owner approval cannot replace independent source verification")
        verification = _last_verification(db, lesson_id)
        experience = _row(db, "knowledge_experiences", lesson["experience_id"])
        if not _health(ledger, db, experience, verification)["valid"]:
            raise ValueError("The checked original sources no longer resolve")
        _transition(ledger, db, lesson_id, "adopted", "adoption:" + str(owner_decision),
                    {"owner_decision": owner_decision, "owner_receipt_sha256": _hash(receipt),
                     "claim_support": verification["claim_support"]})
        previous = lesson.get("supersedes")
        if previous and _state(db, previous) == "adopted":
            _transition(ledger, db, previous, "superseded", "superseded:" + lesson_id, {"replacement": lesson_id})
    return lesson_review(ledger, lesson_id)


def _last_verification(db: sqlite3.Connection, identity: str) -> dict | None:
    row = db.execute("SELECT data FROM knowledge_transitions WHERE lesson_id=? AND state='evidence_verified' ORDER BY id DESC LIMIT 1",
                     (identity,)).fetchone()
    return json.loads(row[0]) if row else None


def lesson_review(ledger: Ledger, lesson_id: str) -> dict:
    """Resolve original sources again and retain any invalidation as a new receipt."""
    initialize(ledger)
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        lesson = _row(db, "knowledge_lessons", lesson_id)
        experience = _row(db, "knowledge_experiences", lesson["experience_id"])
        verification = _last_verification(db, lesson_id)
        health = _health(ledger, db, experience, verification)
        adoption = db.execute("SELECT data FROM knowledge_transitions WHERE lesson_id=? AND state='adopted' ORDER BY id DESC LIMIT 1",
                              (lesson_id,)).fetchone()
        if adoption:
            decision = json.loads(adoption[0])
            try:
                if _hash(_event(db, decision["owner_decision"])) != decision["owner_receipt_sha256"]:
                    health["problems"].append("original owner decision changed")
            except (ValueError, KeyError, TypeError):
                health["problems"].append("original owner decision missing")
            health["valid"] = not health["problems"]
        if not health["valid"] and _state(db, lesson_id) not in {"invalidated", "superseded"}:
            _transition(ledger, db, lesson_id, "invalidated", "source-invalid:" + _hash(health["problems"]),
                        {"reason": "Original evidence no longer resolves", "problems": health["problems"]})
        history = [{"id": row["id"], "previous": row["previous"], "state": row["state"],
                    "created_at": row["created"], "details": json.loads(row["data"])} for row in db.execute(
                        "SELECT * FROM knowledge_transitions WHERE lesson_id=? ORDER BY id", (lesson_id,))]
        return {**lesson, "state": _state(db, lesson_id), "source_health": health, "history": history,
                "claim_support": (verification or {}).get("claim_support", lesson["claim_support"]),
                "citations": {"experience": experience["id"], "mission": experience["mission_id"],
                              "archive_seals": {key: (value or {}).get("manifest_sha256") for key, value in experience["archive_seals"].items()},
                              "receipt_ids": [row["id"] for row in experience["receipts"]],
                              "independent_check_receipt": (verification or {}).get("receipt_id")}}


def list_lessons(ledger: Ledger, states: Iterable[str] | None = None) -> list[dict]:
    """List bounded current views, retaining superseded and invalidated history."""
    initialize(ledger)
    selected = set(states) if states is not None else set(STATES)
    if selected - STATES:
        raise ValueError("Unknown lesson state filter")
    with ledger.connect() as db:
        identities = [row[0] for row in db.execute("SELECT id FROM knowledge_lessons ORDER BY created DESC,id LIMIT 256")]
    return [row for row in (lesson_review(ledger, identity) for identity in identities) if row["state"] in selected]


def experience_review(ledger: Ledger, experience_id: str) -> dict:
    """Resolve a retained experience's originals rather than trust its cached summary."""
    initialize(ledger)
    with ledger.connect() as db:
        experience = _row(db, "knowledge_experiences", experience_id)
        return {**experience, "source_health": _health(ledger, db, experience)}


def applicable_lessons(ledger: Ledger, query: str, scope: dict) -> list[dict]:
    """Retrieve only healthy adopted guidance for the exact current scope/version."""
    if (not isinstance(query, str) or len(query) > 12000 or not isinstance(scope, dict)
            or set(scope) != SCOPE_FIELDS):
        raise ValueError("A bounded query and complete current applicability scope are required")
    from .provider_workers import ProviderWorkers

    try:
        current = lesson_scope(ledger, {"workflow": scope["workflow"],
                                       "provider_revision": ProviderWorkers(ledger).configuration()["revision"]})
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if scope != current:
        return []
    terms = set(re.findall(r"\w{2,}", query.casefold()))
    results = []
    initialize(ledger)
    with ledger.connect() as db:
        candidates = [json.loads(row[0]) for row in db.execute("""
            SELECT l.data FROM knowledge_lessons AS l
            WHERE (SELECT state FROM knowledge_transitions WHERE lesson_id=l.id ORDER BY id DESC LIMIT 1)='adopted'
              AND json_extract(l.data,'$.scope')=? ORDER BY l.created DESC LIMIT 256
        """, (_canonical(scope),))]
    for candidate in candidates:
        body = " ".join([candidate["statement"], *candidate["limits"], *candidate["counterexamples"]]).casefold()
        score = sum(word in body for word in terms)
        if score or not terms:
            lesson = lesson_review(ledger, candidate["id"])
            if lesson["state"] != "adopted" or not lesson["source_health"]["valid"]:
                continue
            results.append({key: lesson[key] for key in
                            ("id", "sha256", "statement", "scope", "limits", "counterexamples", "contradicts",
                             "claim_support", "authority", "citations", "state")} | {"match_score": score})
    return sorted(results, key=lambda row: (-row["match_score"], row["id"]))[:8]


def snapshot(ledger: Ledger) -> dict:
    """Expose observed knowledge state without promoting or applying candidates."""
    lessons = list_lessons(ledger)
    with ledger.connect() as db:
        experiences = [json.loads(row[0]) for row in db.execute(
            "SELECT data FROM knowledge_experiences ORDER BY created DESC LIMIT 100")]
    return {"experiences": experiences, "lessons": lessons,
            "counts": {state: sum(row["state"] == state for row in lessons) for state in sorted(STATES)},
            "limits": "Evidence-checked sources and owner-selected guidance; not autonomous truth or new tool authority."}


def actor_summary(ledger: Ledger) -> dict[str, dict]:
    """Count only retained experience/lesson relationships for each actual actor."""
    initialize(ledger)
    groups: dict[str, dict[str, set]] = {}
    with ledger.connect() as db:
        rows = db.execute("""SELECT DISTINCT mr.role_id,e.id AS experience_id,l.id AS lesson_id,
            (SELECT state FROM knowledge_transitions WHERE lesson_id=l.id ORDER BY id DESC LIMIT 1) AS state
            FROM knowledge_experiences e JOIN mission_records mr ON mr.mission_id=e.mission_id
            LEFT JOIN knowledge_lessons l ON l.experience_id=e.id""")
        for row in rows:
            group = groups.setdefault(row["role_id"], {"experiences": set(), **{state: set() for state in STATES}})
            group["experiences"].add(row["experience_id"])
            if row["lesson_id"] and row["state"] in STATES:
                group[row["state"]].add(row["lesson_id"])
    return {actor: {"experience_count": len(group["experiences"]),
                    **{state + "_count": len(group[state]) for state in STATES},
                    "retained_ids": sorted(group["experiences"]),
                    "scope": "Recorded actor participation; open memory to re-resolve current sources."}
            for actor, group in groups.items()}
