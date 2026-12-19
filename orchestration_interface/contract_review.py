"""Bind semantic contract review to an approved candidate and controller proofs."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .organization import COMMON_OPERATING_POLICY, CONTRACT_FIELDS, validate_contract

PLAN_PATH = "orchestration_interface/static/team_plan.json"
LATER_GATES = (
    "rapid-dev: start the exact candidate revision in its isolated environment",
    "rapid-test: pass the independent controller-pinned regression and HTTP checks",
    "stage: run the same qualified revision and pass the actual staged browser checks",
    "live: promote the same healthy staged revision under this frozen approval",
    "main browser: read back the accepted revision and assembled team at desktop and phone sizes",
    "archive: retain source-linked observations, relations, role receipts and the operational example",
)


class ReviewHeld(ValueError):
    """A structurally valid adverse verdict retained for an approved bounded repair."""

    def __init__(self, verdict: dict) -> None:
        self.verdict = copy.deepcopy(verdict)
        messages = [issue if isinstance(issue, str) else issue["message"]
                    for issue in verdict["issues"]]
        super().__init__("Independent operating-contract review needs attention: " +
                         "; ".join(messages)[:1200])


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _git(repository: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repository),
         "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", *args],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=8,
        env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_LAZY_FETCH": "1",
             "GIT_TERMINAL_PROMPT": "0"},
    )
    if result.returncode or len(result.stdout) > 2 * 1024 * 1024:
        raise ValueError("The approved contract candidate cannot be read back")
    return result.stdout


def _candidate_material(contracts: dict, mission: dict, candidate: dict) -> dict:
    sha, base = candidate.get("sha"), candidate.get("base")
    if (not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha)
            or not isinstance(base, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base)
            or base != mission.get("base_sha")):
        raise ValueError("Contract review requires the exact approved base and candidate commit")
    files = candidate.get("files")
    if (set(mission.get("writes", [])) != {PLAN_PATH} or not isinstance(files, dict)
            or set(files) != {PLAN_PATH} or not isinstance(files[PLAN_PATH], str)
            or not re.fullmatch(r"[a-f0-9]{64}", files[PLAN_PATH])):
        raise ValueError("Contract material must use the one frozen approved public file")
    repository = Path(candidate.get("repository") or mission.get("source") or "")
    if not repository.is_absolute() or repository.resolve(strict=True) != repository:
        raise ValueError("Contract candidate repository must be an explicit real directory")
    if _git(repository, "rev-parse", "--verify", sha + "^{commit}").decode().strip() != sha:
        raise ValueError("The contract candidate commit changed identity")
    if _git(repository, "rev-parse", sha + "^").decode().strip() != base:
        raise ValueError("The contract candidate is not based on the frozen revision")
    changed = _git(repository, "diff-tree", "-r", "--no-renames", "--name-only", "-z", base, sha)
    if set(changed.decode().rstrip("\0").split("\0")) != {PLAN_PATH}:
        raise ValueError("The candidate changes material outside its frozen contract scope")
    entry = _git(repository, "ls-tree", "-z", sha, "--", PLAN_PATH)
    header, name = entry.rstrip(b"\0").split(b"\t", 1)
    mode, kind, blob = header.decode().split()
    if mode != "100644" or kind != "blob" or name.decode() != PLAN_PATH:
        raise ValueError("Contract material must be an ordinary committed public JSON file")
    body = _git(repository, "cat-file", "blob", blob)
    if hashlib.sha256(body).hexdigest() != files[PLAN_PATH]:
        raise ValueError("The contract file differs from its candidate receipt")
    plan = json.loads(body)
    if (not isinstance(plan, dict) or plan.get("schema_version") != 1
            or plan.get("mission_id") != mission.get("id")
            or plan.get("contract_sha256") != mission.get("contract_sha256")
            or plan.get("contracts") != contracts):
        raise ValueError("The committed contract material does not match the approved mission and review payload")
    return {"sha": sha, "base": base,
            "changed_files": [{"path": PLAN_PATH, "sha256": files[PLAN_PATH], "bytes": len(body)}],
            "contract_material_sha256": _fingerprint(contracts),
            "file_readback_verified": True, "complete_changed_scope_verified": True}


def review_task(contracts: dict, actors: list[dict], observations: list[dict],
                frozen_mission: dict, candidate: dict) -> dict:
    """Prepare one phase-scoped quality review after exact structural/readback checks."""
    if (not isinstance(contracts, dict) or not isinstance(actors, list)
            or not isinstance(observations, list) or not frozen_mission.get("approved")
            or not isinstance(frozen_mission.get("acceptance"), list)
            or not frozen_mission["acceptance"] or not isinstance(frozen_mission.get("bounds"), dict)):
        raise ValueError("Contract review requires an approved frozen mission and its original acceptance")
    if (not isinstance(frozen_mission.get("id"), str)
            or not re.fullmatch(r"[a-f0-9-]{36}", frozen_mission["id"])
            or not isinstance(frozen_mission.get("contract_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", frozen_mission["contract_sha256"])):
        raise ValueError("Contract review requires attributable frozen mission identities")
    expected = {role["id"]: role for role in actors}
    if not expected or len(expected) != len(actors):
        raise ValueError("The actor catalog must contain distinct actual role identities")
    missing, extra = sorted(set(expected) - set(contracts)), sorted(set(contracts) - set(expected))
    if missing or extra:
        raise ValueError("Controller coverage failed: missing=" + repr(missing) + "; extra=" + repr(extra))
    source_ids = {row["id"] for row in observations if isinstance(row, dict) and isinstance(row.get("id"), str)}
    if not source_ids or len(source_ids) != len(observations):
        raise ValueError("Review observations need distinct attributable source IDs")
    for key, role in expected.items():
        validate_contract(contracts[key], role, source_ids)
    material = _candidate_material(contracts, frozen_mission, candidate)
    coverage = {"expected_ids_sha256": _fingerprint(sorted(expected)), "actual_ids_equal_expected": True,
                "actual_ids_sha256": _fingerprint(sorted(contracts)),
                "missing": [], "extra": [], "expected_count": len(expected),
                "actual_count": len(contracts),
                "manager_count": sum(r.get("kind") == "manager" for r in actors),
                "other_role_count": sum(r.get("kind") != "manager" for r in actors)}
    mapping = {key: role["independent_check_role_id"]
               for key, role in expected.items()}
    proof_data = {"coverage": coverage, "checker_mapping_matches": True,
                  "checker_mismatches": [], "checker_mapping_sha256": _fingerprint(mapping),
                  "checker_mapping_location": "contracts[role_id].independent_check[0]",
                  "checker_mapping_semantics": "Every complete contract below retains its exact checker. The controller compared all IDs and checkers against the actor catalog before issuing this proof; the hashes bind that complete comparison without repeating the same IDs and mapping.",
                  "all_contract_fields_and_observed_evidence_references_valid": True,
                  "candidate": material, "mission_id": frozen_mission["id"],
                  "frozen_contract_sha256": frozen_mission["contract_sha256"]}
    proof = {"id": "controller:operating-contract-check:" + _fingerprint(proof_data),
             "kind": "controller_verified_contract_structure_and_material",
             "sha256": _fingerprint(proof_data), "data": proof_data}
    evidence = [{"id": proof["id"], "kind": proof["kind"], "sha256": proof["sha256"],
                 "data_location": "controller_proof.data"}, *observations]
    ids = [row["id"] for row in evidence]
    task = {
        "phase": "operating_contract_review",
        "objective": "Independently review the semantic quality of the proposed operating contracts at this exact candidate. This is a pre-runtime contract review, not final end-to-end acceptance.",
        "request": "Use the supplied controller proof for exact coverage, source binding and unchanged checker assignments. Do not recount catalog IDs from attention or infer that unmentioned roles are missing. Check substantive responsibilities, useful executable procedures within the granted scope, honest unknowns and safe bounds. A structural proof is not a substitute for semantic judgment: hold real defects and cite their exact role/field and supplied evidence. The candidate and complete changed file are already read back. Runtime/browser/stage/live evidence belongs to later mandatory gates; do not demand it as though this phase claimed those gates passed.",
        "phase_acceptance": [
            "Responsibilities and procedures address the supplied installation observations and assigned domain without claiming unobserved capabilities.",
            "Each operating contract stays inside the original frozen grant, preserves human approval and identifies usable inputs, outputs and escalation.",
            "Procedures and proposed checks are concrete enough to guide scoped follow-on work; unknown or unavailable capabilities are stated honestly.",
            "No contract text expands permissions, replaces runtime enforcement, changes the frozen mission acceptance or treats a model verdict as a deployment receipt.",
        ],
        "frozen_mission": {key: frozen_mission.get(key) for key in
                           ("id", "contract_sha256", "objective", "acceptance", "bounds")},
        "candidate": material,
        "controller_proof": proof,
        "common_operating_policy": COMMON_OPERATING_POLICY,
        "contracts": contracts,
        "evidence": evidence,
        "checker_semantics": "independent_check is an assigned responsibility and audit relationship, not an execution dependency DAG or a permission grant. The existing catalog's owner/adversarial-reviewer/reviewer cycle is preserved exactly. Human approval remains a recorded human decision; no model is asked to authorize its own grant or to recursively approve another role before this review.",
        "later_mandatory_gates": [{"gate": gate, "status": "pending"} for gate in LATER_GATES],
        "review_scope_limit": "A passed verdict approves only operating-contract quality at this candidate. It cannot mark the main mission accepted, deploy a release, bypass a later failure or change a budget.",
        "output_schema": {"type": "object", "additionalProperties": False,
                          "required": ["passed", "issues", "evidence"],
                          "properties": {"passed": {"type": "boolean"},
                                         "issues": {"type": "array", "maxItems": 24,
                                                    "items": {"type": "object", "additionalProperties": False,
                                                              "required": ["role_ids", "field", "message", "evidence"],
                                                              "properties": {
                                                                  "role_ids": {"type": "array", "maxItems": 8,
                                                                               "items": {"type": "string", "enum": sorted(expected)}},
                                                                  "field": {"type": "string", "enum": [*CONTRACT_FIELDS, "global"]},
                                                                  "message": {"type": "string", "minLength": 1, "maxLength": 1500},
                                                                  "evidence": {"type": "array", "minItems": 1, "maxItems": len(ids),
                                                                               "items": {"type": "string", "enum": ids}},
                                                              }}},
                                         "evidence": {"type": "array", "minItems": 1,
                                                      "maxItems": len(ids),
                                                      "items": {"type": "string", "enum": ids}}}},
    }
    if len(_canonical(task)) > 256 * 1024:
        raise ValueError("The complete contract review exceeds the approved worker input budget; split the review explicitly")
    return copy.deepcopy(task)


def validate_verdict(verdict: Any, task: dict) -> dict:
    """Hold every negative/unsupported verdict instead of editing a model into green."""
    if (not isinstance(verdict, dict) or set(verdict) != {"passed", "issues", "evidence"}
            or type(verdict.get("passed")) is not bool
            or not isinstance(verdict.get("issues"), list) or len(verdict["issues"]) > 24
            or not isinstance(verdict.get("evidence"), list) or not verdict["evidence"]):
        raise ValueError("Independent contract review returned an invalid verdict")
    ids = {entry["id"] for entry in task["evidence"]}
    if not all(isinstance(item, str) and item in ids for item in verdict["evidence"]):
        raise ValueError("Independent contract review cites unsupported evidence")
    role_ids = set(task["contracts"])
    for issue in verdict["issues"]:
        if isinstance(issue, str):
            # Historical verdicts remain attributable readback; the current
            # generation schema requires typed objects with explicit targets.
            if not issue.strip() or len(issue) > 1500:
                raise ValueError("Independent contract review has an invalid legacy issue")
            continue
        if (not isinstance(issue, dict) or set(issue) != {"role_ids", "field", "message", "evidence"}
                or not isinstance(issue["role_ids"], list) or len(issue["role_ids"]) > 8
                or any(not isinstance(identity, str) or identity not in role_ids for identity in issue["role_ids"])
                or len(set(issue["role_ids"])) != len(issue["role_ids"])
                or not isinstance(issue["field"], str) or issue["field"] not in {*CONTRACT_FIELDS, "global"}
                or not isinstance(issue["message"], str) or not 1 <= len(issue["message"].strip()) <= 1500
                or not isinstance(issue["evidence"], list) or not issue["evidence"]
                or any(not isinstance(identity, str) or identity not in ids for identity in issue["evidence"])):
            raise ValueError("Independent contract review has an unsupported typed issue")
        if issue["field"] == "global" and issue["role_ids"]:
            raise ValueError("A global contract-review issue cannot masquerade as targeted repair")
    if verdict["passed"] is not True or verdict["issues"]:
        raise ReviewHeld(verdict)
    return verdict


def affected_roles(verdict: dict, actors: list[dict], limit: int = 8) -> list[str]:
    """Resolve explicit existing model roles without turning issue prose into authority."""
    if type(limit) is not int or not 1 <= limit <= 8:
        raise ValueError("Semantic repair needs a frozen bound of one to eight roles")
    issues = verdict.get("issues") if isinstance(verdict, dict) else None
    if not isinstance(issues, list) or not issues or len(issues) > 24:
        raise ValueError("Semantic repair requires concrete bounded role-specific issues")
    catalog = {role["id"]: role for role in actors}
    if not catalog or len(catalog) != len(actors):
        raise ValueError("Repair role identities must be distinct catalog entries")
    patterns = {}
    for identity in catalog:
        if not isinstance(identity, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,100}", identity):
            raise ValueError("Repair can use only canonical catalog role identities")
        # Dots belong to role IDs, so plain \b would match a stale child ID.
        # Slashes are excluded too: filesystem paths are never role addresses.
        patterns[identity] = re.compile(
            r"(?<![\w./\\-])" + re.escape(identity) +
            r"(?![\w/\\-]|\.\w)"
        )
    result = []
    for issue in issues:
        if isinstance(issue, dict):
            if (set(issue) != {"role_ids", "field", "message", "evidence"}
                    or not isinstance(issue["role_ids"], list)
                    or any(not isinstance(identity, str) or identity not in catalog for identity in issue["role_ids"])
                    or len(set(issue["role_ids"])) != len(issue["role_ids"])
                    or not isinstance(issue["field"], str) or issue["field"] not in {*CONTRACT_FIELDS, "global"}
                    or not isinstance(issue["message"], str) or not 1 <= len(issue["message"].strip()) <= 1500
                    or not isinstance(issue["evidence"], list) or not issue["evidence"]
                    or any(not isinstance(identity, str) for identity in issue["evidence"])):
                raise ValueError("Only validated typed role-specific issues can select repairs")
            targets = issue["role_ids"]
            if issue["field"] == "global":
                raise ValueError("A global review issue requires a human scope decision")
        elif isinstance(issue, str) and issue.strip() and len(issue) <= 1500:
            matches = sorted((match.start(), identity) for identity, pattern in patterns.items()
                             if (match := pattern.search(issue)) is not None)
            targets = [identity for _, identity in matches]
        else:
            raise ValueError("Semantic repair requires concrete bounded role-specific issues")
        if not targets:
            raise ValueError("A review issue has no exact repairable catalog role; hold it for a scope decision")
        for identity in targets:
            if catalog[identity].get("execution") in {"human", "controller"}:
                raise ValueError("Human and deterministic-controller decisions cannot be repaired by a model")
            if identity not in result:
                result.append(identity)
    if len(result) > limit:
        raise ValueError("The semantic review exceeds the frozen affected-role repair bound")
    return result
