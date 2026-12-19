"""One legible team index for the interface and its effective filesystem contracts."""

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any

from .contracts import fleet_manifest
from .roster import manager_roles
from .seed import catalog

CORE_TEAMS = ("implementation", "verification", "release")
COMMON_OPERATING_POLICY = {
    "anti_mirror": "Describe the observation in your own words and cite its source. Repetition does not corroborate it.",
    "anti_sycophancy": "Test the favored answer against counterevidence. Record disagreements and uncertainty even when the owner expects success.",
    "anti_drift": "Carry forward the approved objective, exclusions and unresolved questions. Stop at the boundary and propose new responsibility separately.",
    "approval": "Only the human owner records scope and release approval.",
    "enforcement": "The controller grants capabilities and enforces the frozen bounds and release gates.",
    "verification": "Roles supply evidence and judgments within assigned scope. Required negative checks can hold promotion through controller policy; role text cannot independently grant or revoke permissions.",
    "procedure_context": "Resolve the then-current approved candidate revision, provider route and scope for each execution. Observed values are dated evidence, not permanent comparison targets or future authorization.",
    "observations": "Configuration is distinct from observed connection health and generation. Unknown capability or health is unestablished, not a measured failure.",
}
CONTRACT_FIELDS = ("responsibility", "inputs", "outputs", "procedure", "bounds",
                   "independent_check", "escalation", "evidence")


def _write(path: Path, body: str) -> None:
    if path.parent.resolve() != path.parent:
        raise ValueError("The contract directory changed location")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "w") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("A contract must be an ordinary file")
        stream.write(body)


def contract_text(role: dict, contract: dict, mission_id: str) -> str:
    """Render the same accepted role procedure shown in the interface."""
    lines = ["# " + role["name"], "", "Role: " + role["id"], "Mission: " + mission_id, "",
             "These procedures operate inside the controller's current grant. They cannot expand it."]
    for field in CONTRACT_FIELDS:
        lines.extend(["", "## " + field.replace("_", " ").title(), ""] +
                     ["- " + entry for entry in contract[field]])
    return "\n".join(lines) + "\n"


def actors() -> list[dict[str, Any]]:
    """Return each real catalog seat once, including human and controller seats."""
    roles = catalog()["roles"]
    return [{**r, "kind": "manager" if r["id"].startswith("manager.") else "role",
             "execution": "human" if r["id"] == "owner" else
                          "controller" if r["id"] == "assessor" else "model"}
            for r in [*manager_roles(), *roles]]


def team_index(plan: dict | None = None) -> dict:
    """Keep the small default view and the full catalog tied to the same IDs."""
    all_actors = actors()
    contracts = (plan or {}).get("contracts", {})
    teams = []
    for team in fleet_manifest()["teams"]:
        members = [r for r in all_actors if r["team_id"] == team["id"]]
        teams.append({"id": team["id"], "name": team["name"], "responsibility": team["domain"],
                      "default_visible": team["id"] in CORE_TEAMS,
                      "manager": "manager." + team["id"],
                      "roles": [{"id": r["id"], "name": r["name"],
                                 "responsibility": "; ".join(contracts[r["id"]]["responsibility"]) if r["id"] in contracts else r["purpose"],
                                 "execution": r["execution"]} for r in members]})
    return {"schema_version": 1, "common_policy": COMMON_OPERATING_POLICY,
            "default_teams": list(CORE_TEAMS), "teams": teams,
            "shared": [{"id": r["id"], "name": r["name"], "execution": r["execution"]}
                       for r in all_actors if r["team_id"] is None],
            "totals": {"teams": len(teams), "managers": sum(r["kind"] == "manager" for r in all_actors),
                       "roles": sum(r["kind"] == "role" for r in all_actors)},
            "assembled": bool(contracts), "mission_id": (plan or {}).get("mission_id")}


def validate_contract(value: Any, role: dict, evidence_ids: set[str]) -> dict:
    """Validate evidence-linked planning data; it cannot create capability grants."""
    if not isinstance(value, dict) or set(value) != set(CONTRACT_FIELDS):
        raise ValueError("A role contract must supply every required operating field")
    for name in CONTRACT_FIELDS:
        item = value[name]
        if not isinstance(item, list) or not 1 <= len(item) <= 8:
            raise ValueError("Contract fields need one to eight concise entries")
        if any(not isinstance(text, str) or not 1 <= len(text.strip()) <= 900 for text in item):
            raise ValueError("Role contract text is missing or exceeds its bound")
    if not set(value["evidence"]) <= evidence_ids:
        raise ValueError("Role contract cites evidence the controller did not supply")
    if value["independent_check"] != [role["independent_check_role_id"]]:
        raise ValueError("The assigned independent checker cannot be changed by a worker")
    return value


def materialize(root: Path, plan: dict | None = None) -> dict:
    """Render a browsable index and accepted contracts, without moving legacy folders."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.resolve() != root:
        raise ValueError("The team directory must be an owned real directory")
    index = team_index(plan)
    _write(root / "index.json", json.dumps(index, indent=2) + "\n")
    _write(root / "SHARED_POLICY.md", "# Shared operating policy\n\n" +
           "\n\n".join(key.replace("_", " ").title() + ": " + value
                         for key, value in COMMON_OPERATING_POLICY.items()) + "\n")
    lines = ["# Your workspace team", "", "Start with Build, Check and Release in the interface.",
             "The full domain catalog stays available when a workflow needs it.", "",
             "Folders describe responsibilities. Only dated workflow receipts establish execution.", "",
             "## Domains", ""]
    for team in index["teams"]:
        lines.append(f"- [{team['name']}]({team['id']}/AGENTS.md): {team['responsibility']}")
        folder = root / team["id"]
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.is_symlink():
            raise ValueError("A team directory changed identity")
        text = ["# " + team["name"], "", team["responsibility"], "",
                "Manager: " + team["manager"], "", "## Roles", ""]
        for member in team["roles"]:
            text.append(f"- `{member['id']}`: {member['responsibility']}")
        _write(folder / "AGENTS.md", "\n".join(text) + "\n")
    _write(root / "README.md", "\n".join(lines) + "\n")
    files = {}
    if plan:
        for role in actors():
            contract = plan.get("contracts", {}).get(role["id"])
            if not contract:
                continue
            folder = root / (role["team_id"] or "shared") / role["id"]
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if folder.is_symlink() or folder.resolve() != folder:
                raise ValueError("A role directory changed identity")
            body = contract_text(role, contract, plan["mission_id"])
            _write(folder / "AGENTS.md", body)
            files[role["id"]] = {"path": str((folder / "AGENTS.md").relative_to(root)),
                                 "sha256": hashlib.sha256(body.encode()).hexdigest()}
    return {"root": str(root), "files": files,
            "index_sha256": hashlib.sha256((root / "index.json").read_bytes()).hexdigest()}
