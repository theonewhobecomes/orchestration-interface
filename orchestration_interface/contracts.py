"""Small, versioned work contracts shared by every transport."""

import json
from pathlib import Path
from typing import Any


def fleet_manifest() -> dict[str, Any]:
    """Read the portable fleet definition; this does not start any agents."""
    data = json.loads(Path(__file__).with_name("fleet.json").read_text())
    for team in data["teams"]:
        team["model"] = "gpt-6.1-sol"
        team["status"] = "configured"
    return data


def validate_contract(value: Any) -> dict[str, Any]:
    """Validate and normalize a complete work order without touching files."""
    required = {"schema_version", "objective", "team", "scope", "acceptance", "budget"}
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError("Contract requires exactly: " + ", ".join(sorted(required)))
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("Unsupported contract schema version")
    teams = {team["id"] for team in fleet_manifest()["teams"]}
    if not isinstance(value["team"], str) or value["team"] not in teams:
        raise ValueError("Unknown team")
    objective = value["objective"]
    if not isinstance(objective, str) or not 1 <= len(objective.strip()) <= 12000:
        raise ValueError("Objective must contain 1–12000 characters")
    for key in ("scope", "acceptance"):
        entries = value[key]
        if not isinstance(entries, list) or not 1 <= len(entries) <= 32:
            raise ValueError(f"{key} must contain 1–32 entries")
        if any(not isinstance(v, str) or not v.strip() or len(v) > 2000 for v in entries):
            raise ValueError(f"Invalid {key} entry")
    budget = value["budget"]
    limits = {"max_seconds": (10, 3600), "max_turns": (1, 20), "max_tool_calls": (0, 200)}
    if not isinstance(budget, dict) or set(budget) != set(limits):
        raise ValueError("Budget requires max_seconds, max_turns, max_tool_calls")
    for key, (low, high) in limits.items():
        if type(budget[key]) is not int or not low <= budget[key] <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
    return {**value, "objective": objective.strip()}
