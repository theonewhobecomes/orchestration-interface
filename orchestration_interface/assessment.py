"""Substantive, evidence-linked assignments for every configured team seat."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import threading
import time
from collections.abc import Callable
from typing import Any

from .capacity import MAX_CAPACITY
from .organization import COMMON_OPERATING_POLICY, CONTRACT_FIELDS, validate_contract
from .provider_workers import ProviderWorkers

TEXT_LIST = {"type": "array", "minItems": 1, "maxItems": 8,
             "items": {"type": "string", "minLength": 1, "maxLength": 900}}
OUTPUT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["role_id", "contract", "finding"],
    "properties": {
        "role_id": {"type": "string"},
        "contract": {"type": "object", "additionalProperties": False,
                     "required": list(CONTRACT_FIELDS),
                     "properties": {name: TEXT_LIST for name in CONTRACT_FIELDS}},
        "finding": {"type": "object", "additionalProperties": False,
                    "required": ["summary", "evidence", "proposed_check"],
                    "properties": {"summary": {"type": "string", "minLength": 20, "maxLength": 1200},
                                   "evidence": TEXT_LIST,
                                   "proposed_check": {"type": "string", "minLength": 20, "maxLength": 1200}}}
    }
}
GUIDANCE = (
    "Identify one specific observation, gap or constraint relevant to your responsibility, cite its evidence ID, "
    "and give a concrete independently executable check. Flesh out your role's inputs, outputs and ordered procedure. "
    "Do not return a generic acknowledgement. Proposed procedures are not proof they ran. "
    "Independent-review roles examine the supplied complete peer contracts, not a guessed catalog-wide execution. "
    "Only the controller executes host checks, writes source or deploys; a future host runner needs an applicable controller-issued grant. "
    "Your operating contract and a separate proposed installer action do not themselves create that grant. "
    "Write enduring procedures: resolve the current approved candidate, source and route from recorded context at execution time. "
    "Observed SHAs and paths are dated baseline facts, not permanent comparison targets or future authorization. "
    "Distinguish configuration from actual connection-health evidence. Native Codex reuses a local account and does not need an HTTP endpoint or API key; missing HTTP fields are expected for that adapter. "
    "Use supplied authentication-kind and health evidence; absent health is unestablished, not disconnected. "
    "Peer findings are labeled summary excerpts. Missing ancillary context is not evidence that a role or its complete contract does not exist. "
    "Keep the complete eight-field contract near 1500 UTF-8 bytes, usually one concise entry per field. "
    "Retain every required field, exact checker and evidence references; do not truncate or sacrifice useful domain-specific procedures. "
    "State shared policy by reference rather than repeating it, and use only supplied evidence IDs."
)


def _schema(role: dict, evidence_ids: list[str], contract_ids: list[str] | None = None) -> dict:
    schema = json.loads(json.dumps(OUTPUT_SCHEMA))
    schema["properties"]["role_id"]["enum"] = [role["id"]]
    schema["properties"]["contract"]["properties"]["independent_check"] = {
        "type": "array", "minItems": 1, "maxItems": 1,
        "items": {"type": "string", "enum": [role["independent_check_role_id"]]}}
    for field, allowed in [(schema["properties"]["contract"]["properties"], contract_ids or evidence_ids),
                           (schema["properties"]["finding"]["properties"], evidence_ids)]:
        field["evidence"] = {"type": "array", "minItems": 1, "maxItems": 8,
                             "items": {"type": "string", "enum": allowed}}
    return schema


def _validated_output(output: Any, role: dict, evidence_ids: set[str],
                      contract_ids: set[str] | None = None) -> tuple[dict, dict]:
    if not isinstance(output, dict) or output.get("role_id") != role["id"]:
        raise ValueError("Worker role identity differs from its assignment")
    contract = validate_contract(output.get("contract"), role, contract_ids if contract_ids is not None else evidence_ids)
    finding = output.get("finding")
    if (not isinstance(finding, dict) or not isinstance(finding.get("evidence"), list)
            or not finding["evidence"] or not set(finding["evidence"]) <= evidence_ids
            or not isinstance(finding.get("summary"), str) or len(finding["summary"].strip()) < 20
            or not isinstance(finding.get("proposed_check"), str) or len(finding["proposed_check"].strip()) < 20):
        raise ValueError("Role findings need a substantive observation and independently executable check")
    return contract, finding


def _peer(key: str, contract: dict, finding: dict | None = None) -> dict:
    summary = (finding or {}).get("summary", "")
    return {"role_id": key, "contract": {field: contract[field] for field in CONTRACT_FIELDS},
            "finding_summary": summary[:240], "finding_summary_complete": len(summary) <= 240}


def _local_contract(role: dict, evidence_ids: list[str], bounds: dict) -> dict:
    is_owner = role["execution"] == "human"
    policy = [key for key in evidence_ids if any("observation:" + kind + ":" in key
              for kind in ("operating_policy", "scope", "capabilities"))]
    return {
        "responsibility": ["Set objectives and record human scope/release approval or its revocation; the controller issues and enforces capability grants." if is_owner else role["purpose"]],
        "inputs": ["The frozen mission proposal, supplied observations and its exact capability bounds."],
        "outputs": ["A recorded human scope/release approval or revocation decision with its attributable receipt." if is_owner else
                    "Deterministic role coverage, route revision, grant and deadline validation."],
        "procedure": ["Review the exact frozen proposal and record the human decision. The controller records and enforces that decision, capability grants and required independent release gates. The assigned model checker only audits the recorded scope/approval receipt evidence against policy; its audit does not validate the human decision." if is_owner else
                      "Validate every actor ID and evidence reference; reject missing contracts or an expanded grant."],
        "bounds": ["The assigned model checker cannot validate, authorize, reject, revoke or replace human approval. Human approval remains the owner's decision; failed controller checks may still hold release under the required independent gates." if is_owner else
                   "Runs ordinary controller checks without inference or permission changes."],
        "independent_check": [role["independent_check_role_id"]],
        "escalation": ["The human owner decides unresolved scope and permission questions."],
        "evidence": (policy or evidence_ids)[:1],
    }


def assemble_contracts(actors: list[dict], evidence: list[dict], bounds: dict,
                       workers: ProviderWorkers, cancel: threading.Event, deadline: float,
                       on_result: Callable[[dict], None], *,
                       execution_context: dict | None = None) -> dict[str, dict]:
    """Run managers, specialists and independent reviewers in finite bounded waves.

    The caller persists each callback before another stage starts. No interrupted,
    failed or malformed model turn is replayed. Contracts are proposals; the caller
    still owns deterministic acceptance, candidate tests and promotion.
    """
    if (not isinstance(actors, list) or not actors or len(actors) > 128
            or len({r.get("id") for r in actors}) != len(actors)):
        raise ValueError("Assessment needs a unique bounded actor catalog")
    if not isinstance(evidence, list) or not evidence or len(evidence) > 128:
        raise ValueError("Assessment needs dated controller observations")
    evidence_ids = [row.get("id") for row in evidence]
    if any(not isinstance(key, str) or not key for key in evidence_ids) or len(set(evidence_ids)) != len(evidence_ids):
        raise ValueError("Assessment evidence IDs must be unique")
    if len(json.dumps(evidence).encode()) > 128 * 1024:
        raise ValueError("Assessment evidence exceeds its context budget")
    capacity = bounds.get("concurrency", bounds.get("max_agents", 3))
    if type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY:
        raise ValueError(f"Assessment concurrency must be 1–{MAX_CAPACITY}")
    known = {r["id"] for r in actors}
    if any(r.get("execution") not in {"human", "controller", "model"} for r in actors):
        raise ValueError("Unknown actor execution contract")
    if any(r.get("independent_check_role_id") not in known for r in actors):
        raise ValueError("Assessment catalog references an unknown independent checker")
    contracts: dict[str, dict] = {}
    records: dict[str, dict] = {}
    lock = threading.RLock()

    def check() -> None:
        if cancel.is_set() or time.monotonic() >= deadline:
            raise RuntimeError("Assessment stopped or reached its fixed deadline")

    def save(record: dict) -> None:
        on_result(record)
        if record["status"] == "completed":
            with lock:
                contracts[record["role_id"]] = record["contract"]
                records[record["role_id"]] = record

    for role in actors:
        if role["execution"] == "model":
            continue
        check()
        contract = _local_contract(role, evidence_ids, bounds)
        validate_contract(contract, role, set(evidence_ids))
        save({"role_id": role["id"], "phase": "scope", "status": "completed",
              "contract": contract, "finding": None,
              "receipt": {"role_id": role["id"], "provider": role["execution"],
                          "model_turn": False, "inference_verified": False,
                          "evidence": contract["evidence"]}})

    reviewers = {role["independent_check_role_id"] for role in actors}
    managers = [r for r in actors if r["execution"] == "model" and r["kind"] == "manager"]
    specialists = [r for r in actors if r["execution"] == "model" and r["kind"] != "manager" and r["id"] not in reviewers]
    checks = [r for r in actors if r["execution"] == "model" and r["kind"] != "manager" and r["id"] in reviewers]

    def assignment(role: dict, phase: str) -> dict:
        with lock:
            peers = [_peer(key, value["contract"], value.get("finding"))
                     for key, value in records.items() if key != role["id"] and
                     (role["id"] == value["contract"]["independent_check"][0] or
                      next(r for r in actors if r["id"] == key).get("team_id") == role.get("team_id"))]
        return {"phase": phase, "objective": "Assess the actual supplied installation and assemble a concrete operating contract for your assigned role.",
                "execution_context": {**(execution_context or {}), "task_id":
                    str((execution_context or {}).get("run_id", "assessment")) + ":" + role["id"] + ":" + phase},
                "instructions": GUIDANCE,
                "common_operating_policy": COMMON_OPERATING_POLICY,
                "operating_boundaries": bounds, "evidence": evidence,
                "peer_contracts": peers, "required_independent_checker": role["independent_check_role_id"],
                "output_schema": _schema(role, evidence_ids)}

    def consult(role: dict, phase: str) -> dict:
        check()
        result = None
        try:
            save({"role_id": role["id"], "phase": phase, "status": "assigned",
                  "receipt": {"role_id": role["id"], "model_turn": False,
                              "provider_request_attempted": False, "inference_verified": False}})
            task = assignment(role, phase)
            result = workers.run(role, task, cancel, deadline)
            output = result["output"]
            contract, finding = _validated_output(output, role, set(evidence_ids))
            record = {"role_id": role["id"], "phase": phase, "status": "completed",
                      "contract": contract, "finding": finding, "output": output,
                      "receipt": result["receipt"],
                      "reviewed_role_ids": [peer["role_id"] for peer in task["peer_contracts"]
                                            if peer["contract"]["independent_check"] == [role["id"]]]}
            save(record)
            return record
        except Exception as exc:
            record = {"role_id": role["id"], "phase": phase, "status": "failed",
                      "error": "The role assignment did not complete; no replay was made",
                      "receipt": getattr(exc, "receipt", (result or {}).get("receipt", {
                          "inference_verified": False, "model_turn": False}))}
            save(record)
            raise RuntimeError("Assessment role failed: " + role["id"]) from None

    for phase, roles in [("managers", managers), ("specialists", specialists), ("independent_review", checks)]:
        check()
        # Refill completed slots without waiting for the slowest peer. Never
        # queue an entire phase, retry a failure or overlap dependent phases.
        remaining = iter(roles)
        with concurrent.futures.ThreadPoolExecutor(max_workers=capacity) as pool:
            running = set()
            while True:
                check()
                while len(running) < capacity:
                    role = next(remaining, None)
                    if role is None:
                        break
                    running.add(pool.submit(consult, role, phase))
                if not running:
                    break
                done, running = concurrent.futures.wait(running, return_when=concurrent.futures.FIRST_COMPLETED)
                for future in done:
                    future.result()
    if set(contracts) != known:
        raise ValueError("Assessment ended without every catalog seat")
    return contracts


def repair_contracts(role_ids: list[str], actors: list[dict], contracts: dict,
                     issues: list[str | dict], evidence: list[dict], bounds: dict,
                     workers: ProviderWorkers, cancel: threading.Event, deadline: float,
                     on_result: Callable[[dict], None], *, candidate: dict | None = None,
                     execution_context: dict | None = None,
                     contract_evidence_ids: set[str] | None = None) -> dict[str, dict]:
    """Make at most eight new semantic assignments under the original deadline.

    Return the complete contract map with selected replacements. Original maps,
    failed review records and provider outcomes are never mutated or replayed.
    A repair is a new evidence-scoped assignment, not a transport retry.
    """
    if (not isinstance(role_ids, list) or not 1 <= len(role_ids) <= 8
            or any(not isinstance(key, str) for key in role_ids)
            or len(set(role_ids)) != len(role_ids)):
        raise ValueError("A semantic repair needs one to eight distinct exact role IDs")
    catalog = {role["id"]: role for role in actors}
    if (len(catalog) != len(actors) or not set(role_ids) <= set(catalog)
            or set(contracts) != set(catalog)
            or any(catalog[key].get("execution") != "model" for key in role_ids)):
        raise ValueError("Repair targets must be actual model roles in the existing complete contract map")
    if not isinstance(issues, list) or not 1 <= len(issues) <= 24:
        raise ValueError("A semantic repair needs bounded recorded review issues")
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 128 or len(json.dumps(evidence).encode()) > 128 * 1024:
        raise ValueError("Repair observations exceed the admitted evidence bound")
    evidence_ids = [row.get("id") for row in evidence]
    if (not evidence_ids or len(set(evidence_ids)) != len(evidence_ids)
            or any(not isinstance(key, str) or not key for key in evidence_ids)):
        raise ValueError("Repair evidence IDs must be complete and unique")
    allowed_contract_ids = set(evidence_ids) if contract_evidence_ids is None else set(contract_evidence_ids)
    if not allowed_contract_ids or not allowed_contract_ids <= set(evidence_ids):
        raise ValueError("Operating-contract evidence must remain within its supplied original observation set")
    for issue in issues:
        if isinstance(issue, str):
            if not 1 <= len(issue) <= 4000:
                raise ValueError("Recorded legacy repair text exceeds its bound")
            continue
        if (not isinstance(issue, dict) or set(issue) != {"role_ids", "field", "message", "evidence"}
                or not isinstance(issue["role_ids"], list) or not 1 <= len(issue["role_ids"]) <= 8
                or len(set(issue["role_ids"])) != len(issue["role_ids"])
                or any(key not in catalog or key not in role_ids for key in issue["role_ids"])
                or issue["field"] not in CONTRACT_FIELDS
                or not isinstance(issue["message"], str) or not 1 <= len(issue["message"]) <= 1500
                or not isinstance(issue["evidence"], list) or not issue["evidence"]
                or any(key not in evidence_ids for key in issue["evidence"])):
            raise ValueError("Typed repair issues must name only admitted targets, fields and supplied evidence")
    for key, contract in contracts.items():
        validate_contract(contract, catalog[key], allowed_contract_ids)
    capacity = bounds.get("concurrency", bounds.get("max_agents", 3))
    if type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY:
        raise ValueError("Invalid repair capacity")
    capacity = min(capacity, 3)
    corrected = dict(contracts)
    lock = threading.RLock()

    def check() -> None:
        if cancel.is_set() or time.monotonic() >= deadline:
            raise RuntimeError("Semantic repair stopped or reached its original deadline")

    def consult(key: str) -> None:
        check()
        role = catalog[key]
        prior = contracts[key]
        prior_sha = hashlib.sha256(json.dumps(prior, sort_keys=True).encode()).hexdigest()
        peers = [_peer(peer, contract) for peer, contract in contracts.items() if peer != key and
                 (contract["independent_check"] == [key] or catalog[peer].get("team_id") == role.get("team_id"))]
        record = {"role_id": key, "phase": "repair", "prior_contract_sha256": prior_sha}
        result = None
        try:
            on_result({**record, "status": "assigned", "receipt": {
                "role_id": key, "model_turn": False, "provider_request_attempted": False,
                "inference_verified": False}})
            candidate_context = {name: value for name, value in (candidate or {}).items() if name in {
                "sha", "base", "files", "changed_files", "contract_material_sha256",
                "file_readback_verified", "complete_changed_scope_verified"}}
            task = {"phase": "repair", "objective": "Correct only the recorded evidence-grounded semantic defects in this role's operating contract.",
                    "execution_context": {**(execution_context or {}), "task_id":
                        str((execution_context or {}).get("run_id", "repair")) + ":" + role["id"] + ":repair"},
                    "instructions": GUIDANCE + " This is a new semantic repair assignment, not a replay of an interrupted provider call. "
                        "Preserve valid material and correct only applicable recorded defects. Do not invent verification, alter acceptance criteria, expand capabilities or change the assigned checker. "
                        "If an issue is unsupported by evidence, identify that uncertainty instead of fabricating a correction. The failed review remains part of the history.",
                    "prior_operating_contract": prior, "prior_contract_sha256": prior_sha,
                    "recorded_review_issues": issues, "common_operating_policy": COMMON_OPERATING_POLICY,
                    "current_candidate_context": candidate_context or {"resolution": "Resolve the then-current approved candidate from recorded execution context; no candidate identity was supplied in this assignment."},
                    "operating_boundaries": bounds, "evidence": evidence, "peer_contracts": peers,
                    "required_independent_checker": role["independent_check_role_id"],
                    "output_schema": _schema(role, evidence_ids, sorted(allowed_contract_ids))}
            result = workers.run(role, task, cancel, deadline)
            contract, finding = _validated_output(result["output"], role, set(evidence_ids), allowed_contract_ids)
            changed = contract != prior
            on_result({**record, "status": "completed", "contract": contract, "finding": finding,
                       "output": result["output"], "receipt": result["receipt"], "changed": changed})
            with lock:
                corrected[key] = contract
        except Exception as exc:
            on_result({**record, "status": "failed", "error": "Semantic repair did not complete; no provider request was replayed",
                       "receipt": getattr(exc, "receipt", (result or {}).get("receipt", {
                           "inference_verified": False, "provider_request_attempted": False}))})
            raise RuntimeError("Semantic repair failed: " + key) from None

    for offset in range(0, len(role_ids), capacity):
        check()
        with concurrent.futures.ThreadPoolExecutor(max_workers=capacity) as pool:
            futures = [pool.submit(consult, key) for key in role_ids[offset:offset + capacity]]
            for future in concurrent.futures.as_completed(futures):
                future.result()
    return corrected
