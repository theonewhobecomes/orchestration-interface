"""Versioned, controller-owned operational reads; registry text grants no tools."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .memory import recall
from .organization import actors, validate_contract


def canonical(value: Any) -> str:
    """Encode finite JSON deterministically for resource and receipt bindings."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def fingerprint(value: Any) -> str:
    """Fingerprint data without treating a hash as evidence that an action ran."""
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _spec(key: str, role: str, reads: list[str], *, checker: str | None = None,
          implemented: bool = True, writes: list[str] | None = None) -> dict:
    return {"id": key, "version": 1, "owner_role_id": role,
            "owner_team_id": role.split(".", 1)[0],
            "manager_role_id": "manager." + role.split(".", 1)[0],
            "independent_check_role_id": checker or "workflows.workflow_validator",
            "executor": "controller", "implemented": implemented,
            "read_only": not bool(writes), "reads": reads, "writes": writes or [],
            "capabilities": ["read." + name for name in reads] +
                            ["write." + name for name in writes or []],
            "parameters": {"type": "object", "additionalProperties": False,
                           "properties": ({"query": {"type": "string", "maxLength": 500}}
                                          if key == "memory.recall" else {})},
            "proof": "Dated local controller result, exact source IDs and resource fingerprints; no inference or deployment claim."}


SPECS = [
    _spec("runbook.validate", "workflows.workflow_validator", ["runbook_definition"]),
    _spec("workspace.inspect", "workflows.playbook_operator", ["workspace", "accepted_plan"]),
    _spec("environments.inspect", "reliability.health_observer", ["environment_board"]),
    _spec("archives.verify", "knowledge.evidence_examiner", ["retained_archives"],
          checker="reliability.recovery_verifier"),
    _spec("memory.recall", "knowledge.retrieval_steward", ["primary_records", "memory_index"]),
    _spec("experience.review", "knowledge.experience_curator", ["resolved_experiences"]),
    _spec("baseline.compare", "reliability.release_guard", ["accepted_plan", "environment_board", "retained_archives"]),
    _spec("next_work.propose", "workflows.runbook_author", ["operational_findings"]),
    _spec("report.compose", "workflows.playbook_operator", ["step_receipts"]),
    _spec("remote.deploy", "reliability.release_guard", ["remote_release_binding"],
          implemented=False, writes=["remote_release"]),
]
ALIASES = {"validate": "runbook.validate", "workspace": "workspace.inspect",
           "environments": "environments.inspect", "archives": "archives.verify",
           "retrieval": "memory.recall", "experience": "experience.review",
           "baseline": "baseline.compare", "next_work": "next_work.propose", "report": "report.compose"}
REQUIRES = {"runbook.validate": [], "workspace.inspect": ["runbook.validate"],
            "environments.inspect": ["workspace.inspect"], "archives.verify": ["workspace.inspect"],
            "memory.recall": ["archives.verify"], "experience.review": ["memory.recall"],
            "baseline.compare": ["workspace.inspect", "environments.inspect", "archives.verify"],
            "next_work.propose": ["baseline.compare", "experience.review"],
            "report.compose": ["baseline.compare", "next_work.propose", "experience.review"]}


def operation_registry(ws: Any | None = None) -> dict:
    """Separate available code, configured bindings and scoped execution proof."""
    code_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    configured = {}
    if ws is not None:
        configured = json.loads(ws.ledger.get("operation_configuration") or "{}")
        if not isinstance(configured, dict):
            configured = {}
    rows = []
    for original in SPECS:
        row = json.loads(canonical(original))
        row["implementation_sha256"] = code_sha
        row["requires_operations"] = REQUIRES.get(row["id"], [])
        row["definition_sha256"] = fingerprint(row)
        proof = None
        if ws is not None:
            try:
                with ws.ledger.connect() as db:
                    saved = db.execute("SELECT data FROM operation_step_events WHERE operation_id=? "
                                       "AND status='completed' ORDER BY sequence DESC LIMIT 1", (row["id"],)).fetchone()
                proof = json.loads(saved[0])["receipt"] if saved else None
            except Exception as exc:
                # An uninitialized registry has no qualifications. Other errors
                # are not interpreted as positive evidence either.
                if type(exc).__name__ != "OperationalError":
                    raise
        local_binding = ws is not None and row["implemented"] and all(
            hasattr(ws, field) for field in ("ledger", "director", "missions", "environment_board"))
        declared = configured.get(row["id"], {})
        row["configured"] = bool(local_binding or isinstance(declared, dict) and declared.get("enabled") is True)
        row["qualified"] = bool(row["implemented"] and proof and
                                proof.get("operation_definition_sha256") == row["definition_sha256"])
        row["qualification"] = ({"scope": "One recorded local execution at the cited bindings; not universal or remote qualification.",
                                 "receipt_id": proof["id"], "run_id": proof["run_id"],
                                 "resource_bindings": proof.get("resource_bindings", [])}
                                if row["qualified"] else None)
        rows.append(row)
    return {"schema_version": 1, "registry_version": 1, "operations": rows,
            "model_calls": 0, "remote_deployment_implemented": False}


@dataclass
class OperationContext:
    """Only known workspace adapters and dependency results reach an operation."""

    ws: Any
    item: dict
    definition: dict
    results: dict[str, dict]

    def result(self, step: str) -> dict:
        key = next(key for key, value in self.results.items()
                   if value["operation"] == ALIASES[step])
        return self.results[key]["output"]["data"]

    def sources(self, *steps: str) -> list[str]:
        selected = {ALIASES[step] for step in steps}
        return list(dict.fromkeys(ref for record in self.results.values() if record["operation"] in selected
                                 for ref in record["output"]["source_ids"]))


def _metadata(ctx: OperationContext, key: str) -> dict:
    text = ctx.ws.ledger.get(key)
    if text is None:
        return {}
    if len(text.encode()) > 2 * 1024 * 1024:
        raise ValueError("Operational metadata exceeds its read bound")
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("Operational metadata is not an object")
    return value


def _workspace(ctx: OperationContext, _params: dict) -> dict:
    project = Path(ctx.ws.director.project)
    available = project.is_dir()
    identity = project.stat() if available else None
    plan = _metadata(ctx, "accepted_team_plan")
    effective = _metadata(ctx, "effective_agent_contracts")
    return {"available": available,
            "workspace_binding": fingerprint({"path": str(project.absolute()),
                "identity": [identity.st_dev, identity.st_ino] if identity else None}),
            "accepted_plan_present": bool(plan), "accepted_mission_id": plan.get("mission_id"),
            "accepted_plan_sha256": fingerprint(plan), "effective_contracts_sha256": fingerprint(effective),
            "accepted_contract_count": len(plan.get("contracts", {})),
            "effective_contract_count": len(effective)}


def _environments(ctx: OperationContext, _params: dict) -> dict:
    board = ctx.ws.environment_board(ctx.ws.origin)
    lanes = board.get("lanes")
    if not isinstance(lanes, list) or len(lanes) > 16:
        raise ValueError("Environment observations exceed the bounded lane contract")
    names = [row.get("name") for row in lanes]
    if len(set(names)) != len(names) or any(name not in {"rapid-dev", "rapid-test", "stage", "live"} for name in names):
        raise ValueError("Environment lane identities are missing or ambiguous")
    return {"source_configured": bool(board.get("source")),
            "qualification_sha": board.get("qualification_sha"),
            "lanes": [{key: row.get(key) for key in ("name", "sha", "status", "healthy", "deployment_id")}
                      for row in lanes]}


def _archives(ctx: OperationContext, _params: dict) -> dict:
    result = ctx.ws.missions.source_health()
    if not isinstance(result, dict) or type(result.get("valid")) is not bool:
        raise ValueError("The original-source verifier returned no attributable decision")
    bindings = []
    for checked in result.get("archives", []):
        identifier = checked.get("mission_id")
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9-]{36}", identifier):
            raise ValueError("An archive verifier result lost its original identity")
        expected = _metadata(ctx, "mission_archive:" + identifier)
        bindings.append({"mission_id": identifier,
                         "expected_manifest_sha256": expected.get("manifest_sha256"),
                         "originals_verified": checked.get("valid") is True})
    return {**result, "archive_bindings": bindings}


def _primary_source(ctx: OperationContext, source_id: str) -> dict | None:
    if re.fullmatch(r"lesson:[a-f0-9]{32}|experience:[a-f0-9-]{36}", source_id):
        from .knowledge import experience_review, lesson_review
        try:
            value = lesson_review(ctx.ws.ledger, source_id) if source_id.startswith("lesson:") else experience_review(ctx.ws.ledger, source_id)
            return ({"id": source_id, "sha256": value["sha256"], "kind": source_id.split(":", 1)[0],
                     "state": value.get("state", "retained_outcome"), "scope": value["scope"],
                     "resolution": "original sources and immutable primary knowledge record checked"}
                    if value["source_health"]["valid"] else None)
        except ValueError:
            return None
    match = re.fullmatch(r"(message|lesson|event|mission_record):(\d{1,18})", source_id)
    tables = {"message": ("messages", "sequence"), "lesson": ("lessons", "id"),
              "event": ("events", "sequence"), "mission_record": ("mission_records", "id")}
    if match:
        table, key = tables[match[1]]
        with ctx.ws.ledger.connect() as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            row = db.execute(f"SELECT * FROM {table} WHERE {key}=?", (int(match[2]),)).fetchone() if exists else None
            if row:
                values = dict(row)
                return {"id": source_id, "sha256": fingerprint(values),
                        "resolution": "current primary ledger record", "kind": match[1]}
        return None
    match = re.fullmatch(r"mission:([a-f0-9-]{36})", source_id)
    if match:
        with ctx.ws.ledger.connect() as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='missions'").fetchone()
            row = db.execute("SELECT data FROM missions WHERE id=?", (match[1],)).fetchone() if exists else None
        return ({"id": source_id, "sha256": fingerprint(json.loads(row[0])),
                 "resolution": "current primary workflow record", "kind": "mission"} if row else None)
    return None


def _retrieval(ctx: OperationContext, params: dict) -> dict:
    if not ctx.result("archives")["valid"]:
        return {"state": "blocked_missing_original", "matches": [], "unresolved": [],
                "reason": "Cached interpretations cannot replace unavailable retained originals."}
    query = params.get("query") or ctx.item.get("objective") or "environment operational baseline"
    response = recall(ctx.ws.ledger, query[:500])
    matches, unresolved = [], []
    for row in response.get("matches", [])[:6]:
        source_id = row.get("source")
        if not isinstance(source_id, str):
            raise ValueError("A retrieval result has no source identity")
        primary = _primary_source(ctx, source_id)
        if primary:
            matches.append({"source": source_id, "kind": row.get("kind"),
                            "excerpt": str(row.get("excerpt", ""))[:600], "primary": primary,
                            "links": row.get("links", [])[:16]})
        else:
            unresolved.append(source_id)
    return {"state": "resolved" if matches else "no_resolved_matches", "query_sha256": fingerprint(query),
            "matches": matches, "unresolved": unresolved,
            "interpretation": "Retrieved experiences are candidate context, never approval or policy."}


def _experience(ctx: OperationContext, _params: dict) -> dict:
    retrieved = ctx.result("retrieval")
    return {"state": "blocked" if retrieved["state"] == "blocked_missing_original" else "candidate_context",
            "candidates": [{"source_id": row["source"], "source_sha256": row["primary"]["sha256"],
                            "kind": row["kind"], "excerpt": row["excerpt"],
                            "source_state": row["primary"].get("state", "retained_primary_record"),
                            "applicability_scope": row["primary"].get("scope"),
                            "adopted_as_policy": False} for row in retrieved["matches"]],
            "policy_changes": [], "automatic_promotion": False}


def _baseline(ctx: OperationContext, _params: dict) -> dict:
    workspace, environments, archives = (ctx.result(key) for key in ("workspace", "environments", "archives"))
    baseline = ctx.item.get("base_sha")
    if baseline is not None and not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", str(baseline)):
        raise ValueError("The approved baseline identity is invalid")
    findings = []
    def add(key: str, severity: str, summary: str, steps: tuple[str, ...]) -> None:
        findings.append({"id": key, "severity": severity, "summary": summary,
                         "source_ids": ctx.sources(*steps)})
    if not workspace["available"]:
        add("workspace_unavailable", "blocked", "The selected workspace directory is unavailable.", ("workspace",))
    if not archives["valid"]:
        add("original_source_unavailable", "blocked", "Retained originals no longer resolve or match their seals; cached context cannot qualify next work.", ("archives",))
    if not baseline or not workspace["accepted_plan_present"]:
        add("baseline_unestablished", "needs_evidence", "The accepted revision and full operating plan are not both established.", ("workspace", "environments"))
    expected = {role["id"]: role for role in actors()}
    plan = _metadata(ctx, "accepted_team_plan")
    contracts = plan.get("contracts", {})
    effective = _metadata(ctx, "effective_agent_contracts")
    if (fingerprint(plan) != workspace["accepted_plan_sha256"]
            or fingerprint(effective) != workspace["effective_contracts_sha256"]):
        add("baseline_changed_during_review", "blocked", "The accepted or effective plan changed during this review; collect a new bound snapshot.", ("workspace",))
    if plan:
        valid = isinstance(contracts, dict) and set(contracts) == set(expected) and contracts == effective
        if valid:
            evidence_ids = {ref for contract in contracts.values() for ref in contract.get("evidence", [])}
            try:
                for key, role in expected.items():
                    validate_contract(contracts[key], role, evidence_ids)
            except (TypeError, ValueError):
                valid = False
        if not valid:
            add("contract_baseline_drift", "drift", "Accepted and effective contracts no longer match the complete current catalog and its checker constraints.", ("workspace",))
    seen = {row["name"] for row in environments["lanes"]}
    for lane in ("rapid-dev", "rapid-test", "stage", "live"):
        row = next((row for row in environments["lanes"] if row["name"] == lane), None)
        if row is None or row.get("status") != "running" or row.get("healthy") is not True:
            add("lane_evidence:" + lane, "needs_evidence", lane + " has no current healthy-running observation.", ("environments",))
        elif baseline and row.get("sha") != baseline:
            add("revision_drift:" + lane, "drift", lane + " differs from the frozen accepted revision.", ("environments",))
    return {"accepted_sha": baseline, "state": "blocked" if any(f["severity"] == "blocked" for f in findings)
            else "needs_attention" if findings else "aligned", "findings": findings,
            "expected_lanes": 4, "observed_lanes": len(seen)}


def _next_work(ctx: OperationContext, _params: dict) -> dict:
    compared = ctx.result("baseline")
    keys = {row["id"] for row in compared["findings"]}
    proposals = []
    if compared["state"] == "blocked":
        proposals.append({"kind": "owner_diagnostic_request", "workflow": None,
                          "objective": "Resolve the cited unavailable original or workspace before proposing a change.",
                          "source_ids": ctx.sources("baseline", "archives"), "approval_required": True,
                          "execution_available": False, "reason": "No recovery or service action is granted by this review."})
    elif "baseline_unestablished" in keys:
        proposals.append({"kind": "workflow_draft", "workflow": "assemble_environment",
                          "objective": "Assess this observed workspace and establish its operating baseline.",
                          "source_ids": ctx.sources("baseline"), "approval_required": True,
                          "execution_started": False})
    elif compared["findings"]:
        proposals.append({"kind": "workflow_draft", "workflow": "environment_check",
                          "objective": "Investigate the recorded lane or contract drift without deploying a repair.",
                          "source_ids": ctx.sources("baseline"), "approval_required": True,
                          "execution_started": False})
    return {"state": "blocked" if compared["state"] == "blocked" else "proposed" if proposals else "no_change_needed",
            "proposals": proposals, "automatic_execution": False}


def invoke_operation(operation_id: str, ctx: OperationContext, params: dict) -> dict:
    """Invoke only an implemented allowlisted read, never a registry-supplied command."""
    handlers = {"runbook.validate": lambda c, p: {"valid": True, "runbook_id": c.definition["id"],
                 "runbook_version": c.definition["version"], "definition_sha256": fingerprint(c.definition)},
                "workspace.inspect": _workspace, "environments.inspect": _environments,
                "archives.verify": _archives, "memory.recall": _retrieval,
                "experience.review": _experience, "baseline.compare": _baseline,
                "next_work.propose": _next_work,
                "report.compose": lambda c, p: {"state": c.result("baseline")["state"],
                    "findings": c.result("baseline")["findings"],
                    "proposals": c.result("next_work")["proposals"],
                    "experience_candidates": c.result("experience")["candidates"],
                    "model_calls": 0, "deployments": 0, "policy_changes": []}}
    if operation_id not in handlers:
        raise ValueError("The operation is not implemented; configuration cannot create an executor")
    data = handlers[operation_id](ctx, params)
    if len(canonical(data).encode()) > 128 * 1024:
        raise ValueError("Operational result exceeds its bounded receipt size")
    sha = fingerprint(data)
    source = {"id": "operation-observation:" + operation_id + ":" + sha[:24],
              "kind": "controller_operation_observation", "sha256": sha,
              "observed_at": time.time(), "data": data}
    original = [row["primary"] for row in data.get("matches", []) if row.get("primary")]
    return {"data": data, "sources": [source, *original],
            "source_ids": [source["id"], *[row["id"] for row in original]]}
