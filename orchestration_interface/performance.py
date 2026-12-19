"""Safe operations snapshots; observation never starts inference or changes policy."""

from __future__ import annotations

import json
import time
from typing import Any

from .capacity import MAX_CAPACITY


def _capacity(pool: Any) -> dict:
    if pool is None:
        return {"active": None, "queued": None, "hard_limit": None, "effective_limit": None}
    value = pool.snapshot()
    return {**value, "hard_limit": value.get("hard_limit", value.get("limit")),
            "effective_limit": value.get("effective_limit", value.get("target", value.get("limit")))}


def performance_snapshot(workspace: Any, projects: Any = None) -> dict:
    """Read bounded current admission state separately from unapproved intentions."""
    provider = workspace.missions.providers.operations_snapshot()
    with workspace.ledger.connect() as db:
        intents = [json.loads(row[0]) for row in db.execute(
            "SELECT data FROM mission_intents WHERE status='queued' ORDER BY rowid LIMIT 100")]
        active = db.execute("SELECT data FROM missions WHERE status='running' LIMIT 1").fetchone()
    mission = json.loads(active[0]) if active else None
    global_capacity = _capacity(workspace.shared_model_slots or workspace.model_slots)
    requests = {row["id"]: row for row in
                global_capacity.get("queue", []) + global_capacity.get("admissions", [])}
    requests.update({row["id"]: row for row in provider.get("requests", [])})
    holds = {row["receipt_id"]: row for row in provider.get("holds", provider.get("quarantines", []))}
    for row in global_capacity.get("admissions", []):
        if row.get("status") == "quarantined" and row.get("receipt_id"):
            context = row.get("request") or {}
            holds.setdefault(row["receipt_id"], {"receipt_id": row["receipt_id"], "state": "quarantined",
                "provider": context.get("provider"), "model": context.get("model"),
                "project_id": context.get("project_id"), "reason": row.get("reason")})
    return {
        "schema_version": 1, "observed_at": time.time(),
        "global": global_capacity,
        "workspace": _capacity(workspace.model_slots),
        "routes": provider.get("routes", []), "resources": provider.get("resources", []),
        "requests": list(requests.values()), "holds": list(holds.values()),
        "queued_intents": [{key: row.get(key) for key in ("id", "workflow", "status", "approved", "created_at")}
                           | {"approved": False, "status": "queued"} for row in intents],
        "workflow": {"id": mission["id"], "workflow": mission["workflow"], "bounds": mission["bounds"]}
                    if mission else None,
        "management": {"max_concurrency": MAX_CAPACITY,
                       "route_capacity_allowed": not bool(global_capacity.get("active") or global_capacity.get("queued")
                            or projects is not None and projects.running())},
        "legacy_exclusive": {"artifact_workflow": bool(workspace.workflow.snapshot().get("active")),
                             "rollcall": bool(workspace.rollcall.snapshot().get("active"))},
        "policy": {"priority_selection": "Each workflow chooses high, normal or background before approval.",
                   "fairness": "Priority with FIFO and aging; active turns are not interrupted.",
                   "admission": "Atomic installation, workspace and canonical provider-resource limits.",
                   "routing": "Explicit role selector, then team selector, then the configured default; no implicit provider fallback.",
                   "adaptive": "Effective concurrency stays inside every configured provider and approved workflow cap.",
                   "unknown_execution": "Unconfirmed submissions retain capacity until terminal evidence or explicit owner reconciliation.",
                   "external_provisioning": False, "automatic_provider_retry": False,
                   "scope": "Provider-routed chat and workflows in this controller installation. Legacy artifact, rollcall and desktop operations retain their exclusive gates. Independent controller processes need an external shared provider scheduler."}}
