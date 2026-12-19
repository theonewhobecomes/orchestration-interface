"""Approved project observations and an immutable, source-linked milestone calendar."""

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .ledger import Ledger

KINDS = ("host", "toolchain", "project_git", "role_catalog", "services", "delivery")
ANALYSIS_SCOPE = {
    "version": "project-baseline-v1", "read_only": True, "kinds": list(KINDS),
    "project": "Selected project and exact verified generated seed/candidate only",
    "host": "OS architecture/release, logical CPUs, available/total memory and project disk free",
    "tools": "Current Python metadata and fixed, read-only Git version/project metadata commands",
    "excludes": ["credentials", "arbitrary files or commands", "process/network inventories",
                 "host-wide scans", "service changes", "external requests"],
    "max_seconds": 20,
}
_LIMITS = {"max_agents": 4, "max_seconds": 600, "max_escalations": 1,
           "model_ceiling": "gpt-6.1-sol"}
_TERMINAL = {"completed", "failed", "stopped", "timed_out", "uncertain"}


def _encoded(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _identity(value: Any) -> str:
    return hashlib.sha256(_encoded(value).encode()).hexdigest()


def _utc(stamp: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if stamp is None else stamp, timezone.utc).isoformat()


def _month(value: str | None) -> str:
    selected = value if value is not None else datetime.now(timezone.utc).strftime("%Y-%m")
    if not isinstance(selected, str) or not re.fullmatch(r"\d{4}-\d{2}", selected):
        raise ValueError("Use a calendar month in YYYY-MM form")
    try:
        date.fromisoformat(selected + "-01")
    except ValueError as exc:
        raise ValueError("Invalid calendar month") from exc
    return selected


class Planning:
    """Keep one project's approved baseline and controller-written planning records."""

    def __init__(self, ledger: Ledger, project: Path):
        self.ledger = ledger
        self.project = Path(project).resolve(strict=True)
        if not self.project.is_dir():
            raise ValueError("Choose an existing project directory")
        with ledger.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS planning_binding (
                    id INTEGER PRIMARY KEY CHECK(id=1), project TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS planning_reviews (
                    id TEXT PRIMARY KEY, created REAL NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS planning_baselines (
                    id TEXT PRIMARY KEY, review_id TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL, created REAL NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS planning_evidence (
                    id TEXT PRIMARY KEY, baseline_id TEXT NOT NULL,
                    kind TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS planning_findings (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, role_id TEXT NOT NULL,
                    data TEXT NOT NULL, UNIQUE(run_id,role_id)
                );
                CREATE TABLE IF NOT EXISTS planning_milestones (
                    id TEXT PRIMARY KEY, finding_id TEXT NOT NULL, run_id TEXT NOT NULL,
                    role_id TEXT NOT NULL, due_date TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS planning_groups (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS planning_links (
                    src TEXT NOT NULL, rel TEXT NOT NULL, dst TEXT NOT NULL,
                    PRIMARY KEY(src,rel,dst)
                );
                CREATE INDEX IF NOT EXISTS planning_month ON planning_milestones(due_date);
            """)
            for table in ("planning_reviews", "planning_evidence", "planning_findings",
                          "planning_milestones", "planning_groups", "planning_links"):
                for action in ("UPDATE", "DELETE"):
                    db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} "
                               f"BEFORE {action} ON {table} BEGIN "
                               "SELECT RAISE(ABORT, 'planning records are immutable'); END")
            db.execute("BEGIN IMMEDIATE")
            bound = db.execute("SELECT project FROM planning_binding WHERE id=1").fetchone()
            if bound and bound[0] != str(self.project):
                raise ValueError("Planning state belongs to another project")
            db.execute("INSERT OR IGNORE INTO planning_binding VALUES (1,?)", (str(self.project),))
            for row in db.execute("SELECT data FROM planning_baselines WHERE status='inspecting'").fetchall():
                value = json.loads(row[0])
                value.update(status="uncertain", summary="Inspection interrupted; no automatic retry.",
                             finished_at=_utc())
                db.execute("UPDATE planning_baselines SET status='uncertain',data=? WHERE id=?",
                           (_encoded(value), value["id"]))
                ledger._event(db, "planning.interrupted", value["id"], {
                    "actor": "controller", "replayed": False})

    def review(self) -> dict[str, Any]:
        """Freeze the small observation boundary without inspecting machine facts."""
        stat = self.project.stat()
        value = {"id": str(uuid.uuid4()), "status": "reviewed", "project": str(self.project),
                 "project_identity": [stat.st_dev, stat.st_ino], "analysis_scope": copy.deepcopy(ANALYSIS_SCOPE),
                 "scope": [ANALYSIS_SCOPE["host"], ANALYSIS_SCOPE["tools"],
                           "Read local role/capability and delivery binding records; propose a milestone calendar"],
                 "limits": copy.deepcopy(_LIMITS), "created_at": _utc(), "targets": {}}
        with self.ledger.connect() as db:
            db.execute("INSERT INTO planning_reviews VALUES (?,?,?)", (value["id"], time.time(), _encoded(value)))
            self.ledger._event(db, "planning.reviewed", value["id"], {
                "actor": "controller", "scope": value["analysis_scope"], "project": str(self.project)})
        return value

    def approve_for_setup(self, plan_id: str) -> dict[str, Any]:
        """Use only a verified Full send plan that explicitly froze this analysis scope."""
        if not isinstance(plan_id, str) or not 1 <= len(plan_id) <= 160:
            raise ValueError("A verified setup plan is required")
        with self.ledger.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='assembly_plans'").fetchone():
                raise ValueError("Unknown setup plan")
            row = db.execute("SELECT p.data,b.status,b.result FROM assembly_plans p "
                             "JOIN assembly_builds b ON p.id=b.id WHERE p.id=?", (plan_id,)).fetchone()
            if not row:
                raise ValueError("Unknown setup plan")
            plan, result = json.loads(row["data"]), json.loads(row["result"])
            if (row["status"] != "verified" or plan.get("choices", {}).get("access") != "Full send"
                    or plan.get("analysis_scope") != ANALYSIS_SCOPE
                    or plan.get("full_send", {}).get("operational_analysis") is not True):
                raise ValueError("This setup did not approve the current operational analysis scope")
            stat = self.project.stat()
            if (plan.get("bound_project") != str(self.project)
                    or plan.get("bound_identity") != [stat.st_dev, stat.st_ino]):
                raise ValueError("The selected project changed identity")
            target = Path(plan.get("project", ""))
            folder = plan.get("choices", {}).get("folder")
            if not isinstance(folder, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", folder):
                raise ValueError("Invalid setup output folder")
            output_root = target.parent
            generated = (self.project.name in {"seed", "candidate"}
                         and (self.project / "orchestration_interface/preferences.json").is_file())
            if (not target.is_absolute() or target.name != folder
                    or output_root != (self.project.parent if generated else self.project)):
                raise ValueError("Setup belongs to another project")
            output_stat = output_root.stat()
            if (output_root.resolve(strict=True) != output_root
                    or plan.get("identity") != [output_stat.st_dev, output_stat.st_ino]):
                raise ValueError("The approved output directory changed identity")
            review_id = "setup:" + plan_id
            previous = db.execute("SELECT data FROM planning_reviews WHERE id=?", (review_id,)).fetchone()
            if previous:
                value = json.loads(previous[0])
            else:
                targets = {}
                for label in ("seed", "candidate"):
                    path = Path(result.get(label, ""))
                    if (path != target / label or path.resolve(strict=True) != path
                            or not path.is_dir()):
                        raise ValueError("Verified setup target is missing or moved")
                    item = path.stat()
                    targets[label] = {"path": str(path), "identity": [item.st_dev, item.st_ino]}
                value = {"id": review_id, "status": "reviewed", "project": str(self.project),
                         "project_identity": plan["bound_identity"], "analysis_scope": copy.deepcopy(ANALYSIS_SCOPE),
                         "scope": ["Exact analysis scope approved in Full send"], "limits": copy.deepcopy(_LIMITS),
                         "created_at": _utc(), "targets": targets, "setup_plan_id": plan_id,
                         "output_parent": {"path": str(output_root), "identity": plan["identity"]}}
                db.execute("INSERT INTO planning_reviews VALUES (?,?,?)", (review_id, time.time(), _encoded(value)))
                self.ledger._event(db, "planning.setup.scope", review_id, {
                    "actor": "controller", "setup_plan_id": plan_id, "scope": ANALYSIS_SCOPE})
        return self.approve(value["id"])

    def approve(self, review_id: str) -> dict[str, Any]:
        """Record approval before bounded reads; repeated calls return saved observations."""
        if not isinstance(review_id, str):
            raise ValueError("Use a saved analysis review")
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM planning_reviews WHERE id=?", (review_id,)).fetchone()
            if not row:
                raise ValueError("Unknown analysis review")
            review = json.loads(row[0])
            previous = db.execute("SELECT data FROM planning_baselines WHERE review_id=?", (review_id,)).fetchone()
            if previous:
                return self._baseline(db, json.loads(previous[0]))
            if review["analysis_scope"] != ANALYSIS_SCOPE:
                raise ValueError("Analysis scope changed; review again")
            value = {"id": str(uuid.uuid4()), "review_id": review_id, "project": str(self.project),
                     "status": "inspecting", "summary": "Read-only inspection in progress.",
                     "started_at": _utc(), "finished_at": None, "counts": {},
                     "calendar_month": _month(None), "warnings": []}
            db.execute("INSERT INTO planning_baselines VALUES (?,?,?,?,?)", (
                value["id"], review_id, "inspecting", time.time(), _encoded(value)))
            self.ledger._event(db, "planning.approved", value["id"], {
                "actor": "owner", "review_id": review_id, "scope": ANALYSIS_SCOPE})
            self._link(db, review_id, "approved_baseline", value["id"])
        deadline = time.monotonic() + ANALYSIS_SCOPE["max_seconds"]
        try:
            self._check_identity(review)
            for kind, facts, status in self._capture(review, deadline):
                if time.monotonic() >= deadline:
                    raise ValueError("Inspection time limit reached")
                if len(_encoded(facts).encode()) > (32768 if kind == "role_catalog" else 8192):
                    raise ValueError("A bounded evidence category exceeded its size limit")
                evidence_id = "evidence:" + _identity({"baseline": value["id"], "kind": kind, "facts": facts})
                evidence = {"id": evidence_id, "kind": kind, "facts": facts,
                            "status": status, "observed_at": _utc(), "baseline_id": value["id"]}
                with self.ledger.connect() as db:
                    db.execute("INSERT INTO planning_evidence VALUES (?,?,?,?)", (
                        evidence_id, value["id"], kind, _encoded(evidence)))
                    self._link(db, value["id"], "has_evidence", evidence_id)
                    if kind == "role_catalog":
                        for role in facts["roles"]:
                            self._link(db, evidence_id, "indexes_role", "role:" + role["id"])
                            for capability in role["capabilities"]:
                                self._link(db, "role:" + role["id"], "declares_capability", "capability:" + capability)
                    self.ledger._event(db, "planning.observed", evidence_id, {
                        "actor": "controller", "baseline_id": value["id"], "kind": kind,
                        "status": status, "facts_sha256": _identity(facts)})
                if status != "verified":
                    value["warnings"].append(kind)
            value.update(status="warning" if value["warnings"] else "verified",
                         summary="Read-only baseline captured; proposed work remains unexecuted.")
        except Exception as exc:
            value.update(status="failed", summary="Inspection stopped: " + str(exc)[:300])
        value["finished_at"] = _utc()
        with self.ledger.connect() as db:
            db.execute("UPDATE planning_baselines SET status=?,data=? WHERE id=?", (
                value["status"], _encoded(value), value["id"]))
            self.ledger._event(db, "planning.finished", value["id"], {
                "actor": "controller", "status": value["status"], "summary": value["summary"]})
            return self._baseline(db, value)

    def _check_identity(self, review: dict) -> None:
        stat = self.project.stat()
        if (str(self.project) != review["project"] or self.project.resolve() != self.project
                or [stat.st_dev, stat.st_ino] != review["project_identity"]):
            raise ValueError("Project directory changed after review")
        for item in review["targets"].values():
            path = Path(item["path"])
            stat = path.stat()
            if path.resolve() != path or [stat.st_dev, stat.st_ino] != item["identity"]:
                raise ValueError("Generated target changed after review")
        if review.get("output_parent"):
            item = review["output_parent"]
            path = Path(item["path"])
            stat = path.stat()
            if path.resolve() != path or [stat.st_dev, stat.st_ino] != item["identity"]:
                raise ValueError("Approved output parent changed identity")

    @staticmethod
    def _host() -> dict:
        system = os.uname()
        memory = {}
        source = "unavailable"
        try:
            with open("/proc/meminfo", "rb") as stream:
                data = stream.read(65537)
            if len(data) > 65536:
                raise ValueError("Memory counters exceeded their read limit")
            for label in ("MemTotal", "MemAvailable"):
                match = re.search(rb"(?m)^" + label.encode() + rb":\s+(\d+) kB$", data)
                if match:
                    memory[label] = int(match[1]) * 1024
            source = "proc_meminfo"
        except (OSError, ValueError):
            try:
                memory = {"MemTotal": os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"),
                          "MemAvailable": os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")}
                source = "sysconf"
            except (OSError, ValueError):
                pass
        return {"os_family": system.sysname[:128], "kernel_release": system.release[:128],
                "cpu_architecture": system.machine[:128], "logical_cpus": os.cpu_count(),
                "memory_available_bytes": memory.get("MemAvailable"),
                "memory_total_bytes": memory.get("MemTotal"), "memory_source": source}

    @staticmethod
    def _git(binary: str, project: Path, args: tuple[str, ...], deadline: float) -> str:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Inspection time limit reached")
        env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": "0", "GIT_TERMINAL_PROMPT": "0",
               "GIT_OPTIONAL_LOCKS": "0", "GIT_CEILING_DIRECTORIES": str(project.parent)}
        result = subprocess.run([binary, "-c", "core.hooksPath=" + os.devnull,
            "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", *args],
            cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, timeout=min(2, remaining), shell=False)
        if result.returncode or len(result.stdout.encode()) > 65536:
            raise ValueError("Allowlisted Git metadata was unavailable")
        return result.stdout.strip()

    def _git_metadata(self, path: Path, binary: str | None, deadline: float) -> dict:
        value = {"repository": False, "root_matches": None, "head": None, "branch": None,
                 "detached": None, "tracked_dirty": None, "tracked_changed_count": None,
                 "worktree_registered": None, "common_metadata_id": None, "status": "not_repository"}
        if not binary:
            value["status"] = "warning"
            return value
        try:
            root = self._git(binary, path, ("rev-parse", "--show-toplevel"), deadline)
        except (OSError, ValueError, subprocess.SubprocessError):
            if (path / ".git").exists():
                value["status"] = "warning"
            return value
        value.update(repository=True, root_matches=Path(root).resolve() == path)
        if not value["root_matches"]:
            value["status"] = "warning"
            return value
        try:
            head = self._git(binary, path, ("rev-parse", "--verify", "HEAD"), deadline)
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
                raise ValueError("Invalid Git identity")
            branch = self._git(binary, path, ("rev-parse", "--abbrev-ref", "HEAD"), deadline)
            common = Path(self._git(binary, path, ("rev-parse", "--git-common-dir"), deadline))
            common = (path / common).resolve() if not common.is_absolute() else common.resolve()
            changed = self._git(binary, path, ("status", "--porcelain=v1", "--untracked-files=no",
                                               "--ignore-submodules=all"), deadline)
            listing = self._git(binary, path, ("worktree", "list", "--porcelain"), deadline)
            registered = any(block.splitlines()[0] == "worktree " + str(path)
                             and "HEAD " + head in block.splitlines()
                             for block in listing.split("\n\n") if block)
            value.update(head=head, branch=None if branch == "HEAD" else branch[:512],
                         detached=branch == "HEAD", tracked_dirty=bool(changed),
                         tracked_changed_count=len(changed.splitlines()) if changed else 0,
                         worktree_registered=registered, common_metadata_id=_identity(str(common)),
                         status="verified" if registered else "warning")
        except (OSError, ValueError, subprocess.SubprocessError):
            value["status"] = "warning"
        return value

    def _capture(self, review: dict, deadline: float):
        from .seed import catalog

        host = self._host()
        disk = os.statvfs(self.project)
        host["project_disk_free_bytes"] = disk.f_bavail * disk.f_frsize
        yield "host", host, "verified" if host["memory_available_bytes"] is not None else "warning"
        binary = shutil.which("git", path=os.defpath)
        version = None
        if binary:
            try:
                version = self._git(binary, self.project, ("--version",), deadline)[:128]
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        yield "toolchain", {"python": {"present": True, "version": ".".join(map(str, sys.version_info[:3])),
            "implementation": sys.implementation.name}, "git": {"present": bool(binary), "version": version}}, (
                "verified" if not binary or version is not None else "warning")
        metadata = {"project": self._git_metadata(self.project, binary, deadline)}
        for label, item in review["targets"].items():
            self._check_identity(review)
            metadata[label] = self._git_metadata(Path(item["path"]), binary, deadline)
        metadata["candidate_links_seed"] = (
            metadata["seed"]["common_metadata_id"] == metadata["candidate"]["common_metadata_id"]
            and metadata["seed"]["common_metadata_id"] is not None
        ) if "seed" in metadata and "candidate" in metadata else None
        yield "project_git", metadata, "warning" if any(
            item.get("status") == "warning" for item in metadata.values() if isinstance(item, dict)) else "verified"
        manifest = catalog()
        indexed = [{"id": r["id"], "team_id": r.get("team_id"), "state": r["state"],
                    "capabilities": r.get("allowed_capabilities", [])} for r in manifest["roles"]]
        yield "role_catalog", {"roles_count": len(indexed),
            "teams_count": len({r["team_id"] for r in indexed if r["team_id"]}),
            "roles": indexed, "catalog_digest": _identity(indexed)}, "verified"
        with self.ledger.connect() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            workflow = "not_initialized"
            if "runs" in tables:
                active = db.execute("SELECT 1 FROM runs WHERE status NOT IN ('completed','failed','stopped',"
                                    "'timed_out','uncertain','escalated') LIMIT 1").fetchone()
                workflow = "active_record" if active else "idle_record"
            call = db.execute("SELECT status FROM roll_call_runs ORDER BY created DESC LIMIT 1").fetchone() if "roll_call_runs" in tables else None
            connected = db.execute("SELECT created FROM events WHERE kind='codex.connected' ORDER BY sequence DESC LIMIT 1").fetchone()
            bindings = {row["key"]: json.loads(row["value"]) for row in db.execute(
                "SELECT key,value FROM metadata WHERE key IN ('delivery:system','delivery:target')")}
        yield "services", {"observation_basis": "local_controller_records", "controller": "configured",
            "director": "previous_connection_record" if connected else "not_observed", "workflow": workflow,
            "rollcall": str(call[0]) if call else "not_initialized", "calendar": "controller_single_writer"}, "verified"
        delivery = {}
        for lane in ("system", "target"):
            bound = bindings.get("delivery:" + lane)
            delivery[lane] = {"bound": bound is not None, "project_id": bound.get("project_id") if bound else None,
                "branch": bound.get("branch") if bound else None, "qualification": "not_checked"}
        yield "delivery", delivery, "verified"

    @staticmethod
    def _link(db: Any, source: str, relation: str, destination: str) -> None:
        db.execute("INSERT OR IGNORE INTO planning_links VALUES (?,?,?)", (source, relation, destination))

    @staticmethod
    def _baseline(db: Any, value: dict) -> dict:
        value = copy.deepcopy(value)
        value["evidence"] = [json.loads(row[0]) for row in db.execute(
            "SELECT data FROM planning_evidence WHERE baseline_id=? ORDER BY kind", (value["id"],))]
        roster = next((e["facts"] for e in value["evidence"] if e["kind"] == "role_catalog"), {})
        value["counts"] = {"evidence": len(value["evidence"]), "roles": roster.get("roles_count", 0),
                           "capabilities": len({c for r in roster.get("roles", []) for c in r["capabilities"]})}
        return value

    def snapshot(self) -> dict[str, Any]:
        """Read saved progress and evidence without starting inspection or model work."""
        with self.ledger.connect() as db:
            rows = db.execute("SELECT data FROM planning_baselines ORDER BY created DESC LIMIT 20").fetchall()
            baselines = [self._baseline(db, json.loads(row[0])) for row in rows]
            review = db.execute("SELECT data FROM planning_reviews ORDER BY created DESC LIMIT 1").fetchone()
        return {"baseline": baselines[0] if baselines else None,
                "active": next((b for b in baselines if b["status"] == "inspecting"), None),
                "review": json.loads(review[0]) if review else None}

    def context(self, baseline_id: str | None = None, month: str | None = None) -> dict:
        """Build a small, typed model context from approved immutable observations."""
        with self.ledger.connect() as db:
            row = (db.execute("SELECT data FROM planning_baselines WHERE id=?", (baseline_id,)).fetchone()
                   if baseline_id else db.execute("SELECT data FROM planning_baselines ORDER BY created DESC LIMIT 1").fetchone())
            if not row:
                raise ValueError("Approve an operational baseline before scheduling")
            baseline = self._baseline(db, json.loads(row[0]))
        if baseline["status"] not in {"verified", "warning"}:
            raise ValueError("The baseline is incomplete")
        value = {"baseline_id": baseline["id"], "month": _month(month or baseline["calendar_month"]),
                 "evidence": [{key: item[key] for key in ("id", "kind", "facts")} for item in baseline["evidence"]]}
        if len(_encoded(value).encode()) > 40000:
            raise ValueError("Planning context exceeded its fixed size")
        return value

    @staticmethod
    def _finding(value: Any, ids: set[str], month: str) -> dict:
        if not isinstance(value, dict) or set(value) != {"summary", "evidence_ids", "milestones"}:
            raise ValueError("Use the exact native finding contract")

        def links(items: Any) -> list[str]:
            if (not isinstance(items, list) or not 1 <= len(items) <= 32
                    or any(not isinstance(item, str) or item not in ids for item in items)
                    or len(set(items)) != len(items)):
                raise ValueError("Finding references must cite approved evidence")
            return items

        if not isinstance(value["summary"], str) or not 1 <= len(value["summary"]) <= 1000:
            raise ValueError("A finding needs a concise summary")
        links(value["evidence_ids"])
        if not isinstance(value["milestones"], list) or not 1 <= len(value["milestones"]) <= 2:
            raise ValueError("Each native role may propose one or two milestones")
        for item in value["milestones"]:
            if not isinstance(item, dict) or set(item) != {"title", "due_date", "kind", "evidence_ids", "next_action"}:
                raise ValueError("Invalid native milestone")
            if (not isinstance(item["title"], str) or not 1 <= len(item["title"]) <= 120
                    or not isinstance(item["next_action"], str) or not 1 <= len(item["next_action"]) <= 500
                    or item["kind"] not in {"proposed", "verified"}):
                raise ValueError("Milestones require bounded, actionable text")
            try:
                stamp = date.fromisoformat(item["due_date"])
            except (ValueError, TypeError) as exc:
                raise ValueError("Use exact milestone dates") from exc
            if stamp.isoformat() != item["due_date"] or not item["due_date"].startswith(month + "-"):
                raise ValueError("A milestone must lie in the frozen calendar month")
            links(item["evidence_ids"])
        normalized = copy.deepcopy(value)
        normalized["evidence_ids"] = list(dict.fromkeys(
            normalized["evidence_ids"] + [reference for item in normalized["milestones"]
                                          for reference in item["evidence_ids"]]))
        return normalized

    def record_findings(self, run_id: str, role_results: list[dict]) -> dict:
        """Single controller writer: index saved native findings, never promote model claims."""
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            table = db.execute("SELECT 1 FROM sqlite_master WHERE name='roll_call_runs'").fetchone()
            saved = db.execute("SELECT data FROM roll_call_runs WHERE id=?", (run_id,)).fetchone() if table else None
            if not saved:
                raise ValueError("Unknown native roster run")
            run = json.loads(saved[0])
            context = run.get("planning_context") or {}
            if run.get("id") != run_id or run.get("status") not in _TERMINAL or not context.get("baseline_id"):
                raise ValueError("Index only a saved terminal analysis run")
            baseline = db.execute("SELECT data FROM planning_baselines WHERE id=?", (context["baseline_id"],)).fetchone()
            if not baseline or json.loads(baseline[0])["status"] not in {"verified", "warning"}:
                raise ValueError("The native run lacks an approved project baseline")
            sealed = {row["id"]: json.loads(row["data"]) for row in db.execute(
                "SELECT id,data FROM planning_evidence WHERE baseline_id=?", (context["baseline_id"],))}
            known = set(sealed)
            if not isinstance(context.get("evidence"), list) or not context["evidence"]:
                raise ValueError("Native planning context has no sealed evidence")
            used = set()
            for record in context["evidence"]:
                key = record.get("id") if isinstance(record, dict) else None
                if (not isinstance(key, str) or key not in sealed or key in used
                        or record != {field: sealed[key][field] for field in ("id", "kind", "facts")}):
                    raise ValueError("Native planning context differs from sealed project evidence")
                used.add(key)
            self._link(db, "run:" + run_id, "uses_baseline", context["baseline_id"])
            month = _month(context.get("month"))
            actual = {role["id"]: role for role in run["roles"]}
            if not isinstance(role_results, list) or len(role_results) > 128:
                raise ValueError("Use bounded native role results")
            seen = set()
            for role in role_results:
                identifier = role.get("id") if isinstance(role, dict) else None
                if identifier not in actual or identifier in seen:
                    raise ValueError("Use distinct roles from the saved native run")
                seen.add(identifier)
                original = actual[identifier]
                if role.get("finding") != original.get("finding") or role.get("calendar") != original.get("calendar"):
                    raise ValueError("Native findings differ from their saved response")
                if not role.get("finding"):
                    continue
                if original.get("check") != "native_reply" or original.get("status") not in {"verified", "warning"}:
                    raise ValueError("Unverified native output cannot become a planning finding")
                finding = self._finding(original["finding"], used, month)
                identifier_hash = "finding:" + _identity({"run_id": run_id, "role": identifier, "finding": finding})
                row = {"id": identifier_hash, "run_id": run_id, "role_id": identifier,
                       "role": original.get("name", identifier), "baseline_id": context["baseline_id"],
                       "run_status": run["status"], "status": "proposed", "origin": "agent",
                       "finding": finding, "evidence": finding["evidence_ids"], "created_at": _utc(run.get("finished_at") or time.time())}
                old = db.execute("SELECT id FROM planning_findings WHERE run_id=? AND role_id=?", (run_id, identifier)).fetchone()
                if old:
                    if old[0] != identifier_hash:
                        raise ValueError("A saved planning finding is immutable")
                    continue
                db.execute("INSERT INTO planning_findings VALUES (?,?,?,?)", (identifier_hash, run_id, identifier, _encoded(row)))
                self._link(db, "run:" + run_id, "produced_finding", identifier_hash)
                self._link(db, "role:" + identifier, "authored_finding", identifier_hash)
                for reference in finding["evidence_ids"]:
                    self._link(db, identifier_hash, "cites", reference)
                self.ledger._event(db, "planning.finding.indexed", identifier_hash, {
                    "actor": "controller", "role_id": identifier, "run_id": run_id,
                    "baseline_id": context["baseline_id"], "verification": "agent_proposal"})
                for index, milestone in enumerate(finding["milestones"]):
                    key = "milestone:" + _identity({"finding_id": identifier_hash, "index": index})
                    item = {"id": key, "finding_id": identifier_hash, "run_id": run_id,
                            "role_id": identifier, "role": row["role"], "milestone_index": index,
                            "baseline_id": context["baseline_id"], "title": milestone["title"],
                            "date": milestone["due_date"], "status": "proposed", "proposed": True,
                            "origin": "agent", "requested_kind": milestone["kind"],
                            "evidence": milestone["evidence_ids"], "detail": finding["summary"],
                            "next_action": milestone["next_action"], "run_status": run["status"],
                            "incomplete_run": run["status"] != "completed", "priority": None, "group": None}
                    db.execute("INSERT INTO planning_milestones VALUES (?,?,?,?,?,?)", (
                        key, identifier_hash, run_id, identifier, milestone["due_date"], _encoded(item)))
                    self._link(db, identifier_hash, "proposes_milestone", key)
                    for reference in item["evidence"]:
                        self._link(db, key, "cites", reference)
            self._record_groups(db, run)
        return {"run_id": run_id, "status": "indexed", "findings": self.findings(run_id)}

    def _record_groups(self, db: Any, run: dict) -> None:
        specialist = next((r for r in run["roles"] if r["id"] == "decomposition.calendar_specialist" and r.get("calendar")), None)
        if not specialist:
            return
        if specialist.get("check") != "native_reply" or specialist.get("status") not in {"verified", "warning"}:
            raise ValueError("Calendar grouping lacks a verified native response")
        calendar = specialist["calendar"]
        if not isinstance(calendar, dict) or set(calendar) != {"groups"} or not isinstance(calendar["groups"], list) or not 1 <= len(calendar["groups"]) <= 8:
            raise ValueError("Invalid calendar grouping")
        available = {(row["role_id"], json.loads(row["data"])["milestone_index"]) for row in db.execute(
            "SELECT role_id,data FROM planning_milestones WHERE run_id=? AND role_id!=?", (run["id"], specialist["id"]))}
        observed = set()
        for group in calendar["groups"]:
            if (not isinstance(group, dict) or set(group) != {"title", "priority", "milestone_refs"}
                    or not isinstance(group["title"], str) or not 1 <= len(group["title"]) <= 120
                    or type(group["priority"]) is not int or group["priority"] not in {1, 2, 3}
                    or not isinstance(group["milestone_refs"], list) or not 1 <= len(group["milestone_refs"]) <= 128):
                raise ValueError("Invalid calendar group")
            for ref in group["milestone_refs"]:
                if not isinstance(ref, dict) or set(ref) != {"role_id", "milestone_index"} or type(ref["milestone_index"]) is not int:
                    raise ValueError("Invalid calendar milestone reference")
                key = (ref["role_id"], ref["milestone_index"])
                if key not in available or key in observed:
                    raise ValueError("Calendar references must cover real role milestones once")
                observed.add(key)
        if observed != available:
            raise ValueError("Calendar grouping omitted a saved role milestone")
        identifier = "calendar:" + _identity({"run": run["id"], "calendar": calendar})
        old = db.execute("SELECT id FROM planning_groups WHERE run_id=?", (run["id"],)).fetchone()
        if old and old[0] != identifier:
            raise ValueError("Calendar grouping is immutable")
        if not old:
            value = {"id": identifier, "run_id": run["id"], "role_id": specialist["id"],
                     "status": "proposed", "calendar": calendar}
            db.execute("INSERT INTO planning_groups VALUES (?,?,?)", (identifier, run["id"], _encoded(value)))
            self._link(db, "role:" + specialist["id"], "proposed_grouping", identifier)
            for row in db.execute("SELECT id,role_id FROM planning_milestones WHERE run_id=? AND role_id!=?", (run["id"], specialist["id"])):
                self._link(db, identifier, "groups_milestone", row["id"])
            self.ledger._event(db, "planning.calendar.indexed", identifier, {"actor": "controller", "run_id": run["id"]})

    def findings(self, run_id: str | None = None) -> list[dict]:
        """Expose immutable native findings for project-local reports and read-only clients."""
        with self.ledger.connect() as db:
            query, args = ("SELECT data FROM planning_findings", ())
            if run_id is not None:
                query += " WHERE run_id=?"
                args = (run_id,)
            query += " ORDER BY rowid DESC LIMIT 500"
            result = [json.loads(row[0]) for row in db.execute(query, args)]
            for finding in result:
                finding["links"] = [dict(row) for row in db.execute(
                    "SELECT src,rel,dst FROM planning_links WHERE src=? OR dst=? ORDER BY src,rel,dst",
                    (finding["id"], finding["id"]))]
            return result

    def calendar(self, month: str | None = None) -> dict[str, Any]:
        """Filter actual stored dates; native schedules remain explicitly proposed."""
        selected = _month(month)
        with self.ledger.connect() as db:
            items = [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM planning_milestones WHERE substr(due_date,1,7)=? ORDER BY due_date,role_id,id LIMIT 1000", (selected,))]
            groups = [json.loads(row[0]) for row in db.execute("SELECT data FROM planning_groups ORDER BY rowid DESC LIMIT 100")]
            baselines = [self._baseline(db, json.loads(row[0])) for row in db.execute(
                "SELECT data FROM planning_baselines ORDER BY created DESC LIMIT 20")]
        group_lookup = {}
        for grouping in groups:
            for group in grouping["calendar"]["groups"]:
                for ref in group["milestone_refs"]:
                    group_lookup[(grouping["run_id"], ref["role_id"], ref["milestone_index"])] = group
        for item in items:
            group = group_lookup.get((item["run_id"], item["role_id"], item["milestone_index"]))
            if group:
                item.update(group=group["title"], priority=group["priority"])
        for baseline in baselines:
            if baseline["status"] not in {"verified", "warning"} or not (baseline.get("finished_at") or "").startswith(selected):
                continue
            items.append({"id": "baseline:" + baseline["id"], "title": "Baseline inspection recorded",
                "date": baseline["finished_at"][:10], "status": "verified", "proposed": False,
                "origin": "controller", "role": "Controller", "role_id": "controller", "run_id": None,
                "run_status": baseline["status"], "detail": "Read-only measurements recorded; external service liveness was not checked.",
                "next_action": "Review evidence and proposed milestones", "priority": None, "group": None,
                "evidence": [e["id"] for e in baseline["evidence"]], "baseline_id": baseline["id"]})
        items.sort(key=lambda item: (item["date"], item["priority"] or 4, item["role_id"], item["id"]))
        return {"month": selected, "items": items, "groups": groups, "findings": self.findings(),
                "baseline": baselines[0] if baselines else None, "counts": {
                    "total": len(items), "proposed": sum(item["proposed"] for item in items),
                    "verified": sum(not item["proposed"] for item in items),
                    "incomplete": sum(item.get("incomplete_run", False) for item in items)}}
