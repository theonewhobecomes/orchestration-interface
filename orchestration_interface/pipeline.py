"""Read-only pipeline projection from exact revision and controller receipts."""

from __future__ import annotations

import copy
from typing import Any

LANES = ("rapid-dev", "rapid-test", "stage", "live")
MOVING = {"starting", "testing", "promoting", "restoring", "deleting", "stopping"}
HELD = {"needs_attention", "failed", "uncertain", "interrupted", "cancelled", "stopped"}


def _sha(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _reference(source: str, value: dict) -> dict:
    return {"source": source, **{key: value[key] for key in
            ("sha", "passed", "at", "published_at", "manifest_sha256") if key in value}}


def _health(row: dict) -> str:
    status = row.get("status")
    if status in {"stopped", "offline", "deleted"}:
        return "stopped"
    if status == "failed":
        return "failed"
    if status == "unhealthy" or (status in {"running", "ready"} and row.get("healthy") is False):
        return "unhealthy"
    if status in {"running", "ready"} and row.get("healthy") is True:
        return "healthy"
    return "unknown"


def project_pipeline(board: dict, mission: dict | None = None,
                     release: dict | None = None) -> dict:
    """Project all four lanes without treating matching SHAs as gate evidence.

    Lane health describes the currently accepted runtime. Edges describe the
    desired revision, so a failed candidate never turns an older healthy live
    runtime into a failed deployment. This helper reads and copies only.
    """
    board = board if isinstance(board, dict) else {}
    mission = mission if isinstance(mission, dict) else {}
    release = release if isinstance(release, dict) else {}
    rows = {row["name"]: row for row in board.get("lanes", [])
            if isinstance(row, dict) and row.get("name") in LANES}
    steps = {step["name"]: step for step in mission.get("steps", [])
             if isinstance(step, dict) and step.get("name") in LANES}
    configured = board.get("configured") is True or bool(board.get("source")) or any(
        row.get("sha") for row in rows.values())
    read_only = mission.get("writes") == [] and mission.get("handler", mission.get("workflow")) in {
        "environment_check", "operational_review"}
    changing = bool(mission.get("writes"))
    intent = ("proposed" if changing and mission.get("approved") is not True else
              "held" if changing and mission.get("status") in HELD else
              "running" if changing and mission.get("status") == "running" else
              "completed" if changing and mission.get("status") == "completed" else "none")
    candidate = mission.get("candidate") or {}
    desired = _sha(candidate.get("sha"))
    if desired is None and changing:
        for name in reversed(LANES):
            evidence = steps.get(name, {}).get("evidence") or {}
            desired = _sha(evidence.get("sha"))
            if desired:
                break
        if desired is None and mission.get("phase") in LANES:
            desired = _sha(board.get("candidate_sha"))
    if desired is None and not changing:
        desired = _sha(board.get("candidate_sha"))
    desired_pending = changing and desired is None
    source_error = configured and board.get("authority_valid") is False
    source_status = ("unconfigured" if not configured else "error" if source_error else
                     "ready" if board.get("authority_valid") is True else "unknown")
    lanes = []
    for name in LANES:
        row = rows.get(name, {})
        health = _health(row)
        attempt = row.get("last_attempt")
        attempt = ({key: attempt.get(key) for key in ("sha", "passed", "at", "error")}
                   if isinstance(attempt, dict) else None)
        if attempt is not None:
            attempt["current_revision"] = bool(attempt.get("sha") and attempt["sha"] == row.get("sha"))
        lanes.append({"name": name, "current_sha": _sha(row.get("sha")), "desired_sha": desired,
                      "status": row.get("status") or "unknown", "health": health,
                      "previewable": health == "healthy" and bool(row.get("url")),
                      "last_attempt": attempt,
                      "evidence": ([_reference("board.lanes." + name + ".last_attempt", attempt)]
                                   if attempt else [])})
    edges = []
    for origin, destination, label in zip(LANES, LANES[1:],
                                           ("Qualification", "Stage health", "Live activation")):
        row = rows.get(destination, {})
        step = steps.get(destination, {})
        evidence = step.get("evidence") or {}
        attempt = row.get("last_attempt") or {}
        refs: list[dict] = []
        state, reason = "unknown", "No exact-revision gate receipt is available."
        if destination == "rapid-test":
            test = board.get("last_test_attempt") or board.get("last_test") or {}
            if desired and test.get("sha") == desired:
                refs.append(_reference("board.last_test_attempt" if board.get("last_test_attempt") else "board.last_test", test))
                if test.get("passed") is False:
                    state, reason = "failed", "Qualification failed for the desired revision."
                elif (test.get("passed") is True and test.get("checks")
                      and board.get("qualification_sha") == desired):
                    state, reason = "passed", "Independent qualification accepted this exact revision."
        elif desired and attempt.get("sha") == desired:
            refs.append(_reference("board.lanes." + destination + ".last_attempt", attempt))
            if attempt.get("passed") is False:
                state, reason = "failed", "The recorded deployment attempt failed for this revision."
            elif (attempt.get("passed") is True and row.get("sha") == desired
                  and _health(row) == "healthy" and row.get("served") is True):
                if destination == "stage":
                    state, reason = "passed", "The exact revision has an accepted, healthy stage runtime."
                elif release.get("sha") == desired and release.get("ready") is True and release.get("manifest_sha256"):
                    refs.append(_reference("release", release))
                    state, reason = "passed", "The exact healthy live revision is activated in the main interface."
        # A workflow's browser gate is stronger than its runtime-start receipt.
        # A post-start browser failure must remain visible even when health is green.
        if desired and evidence.get("sha") == desired and step.get("status") == "verified":
            browser = evidence.get("browser")
            if destination == "rapid-test" and evidence.get("passed") is True and evidence.get("checks"):
                refs.append(_reference("mission.steps.rapid-test", evidence))
            elif destination in {"stage", "live"} and isinstance(browser, dict):
                refs.append({"source": "mission.steps." + destination + ".browser", "sha": desired,
                             "passed": browser.get("passed")})
                if browser.get("passed") is not True:
                    state, reason = "failed", "The independent browser gate did not pass."
                elif state == "passed":
                    reason += " Independent browser checks also passed."
        if mission.get("phase") == destination and mission.get("status") in HELD and changing:
            state, reason = "failed", "The approved workflow held at this gate; inspect its retained evidence."
            refs.append({"source": "mission", "id": mission.get("id"), "phase": destination,
                         "status": mission.get("status"), "sha": desired})
        if state == "unknown":
            if row.get("status") in MOVING or (changing and mission.get("phase") == destination
                                              and mission.get("status") == "running"):
                state, reason = "checking", "The controller is checking this gate; no pass is recorded yet."
            elif configured and (desired or desired_pending):
                state, reason = "pending", "This revision has not passed the gate yet."
        if source_error and state != "failed":
            state, reason = "blocked", "Source or qualification authority could not be verified."
        elif edges and edges[-1]["state"] in {"failed", "blocked"} and state not in {"passed", "failed"}:
            state, reason = "blocked", "The preceding gate has not cleared this revision."
        if read_only:
            state, reason = "skipped", "The current workflow is read-only; no deployment is requested."
        elif intent == "proposed" and not source_error:
            state, reason = "pending", "This proposal awaits approval; its deployment gates have not started."
        edges.append({"id": origin + ":" + destination, "from": origin, "to": destination,
                      "label": label, "sha": desired, "state": state, "reason": reason, "evidence": refs})
    runtime_sha = _sha(rows.get("live", {}).get("sha"))
    accepted_sha = _sha(release.get("sha"))
    return copy.deepcopy({"configured": configured, "desired_sha": desired,
        "desired_pending": desired_pending, "intent": intent, "qualification_sha": _sha(board.get("qualification_sha")),
        "source_status": source_status, "error": board.get("last_error") or "",
        "mission_id": mission.get("id"), "lanes": lanes, "edges": edges,
        "live": {"runtime_sha": runtime_sha, "accepted_sha": accepted_sha,
                 "consistent": runtime_sha == accepted_sha if runtime_sha and accepted_sha else None,
                 "manifest_sha256": release.get("manifest_sha256")}})
