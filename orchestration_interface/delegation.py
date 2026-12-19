"""Short-lived, project-local sharing of registered MCP tools.

Shares authorize listed reads and optionally appending notes for one role.
The local controller and the operator's other applications retain their own access.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from .ledger import Ledger
from .organization import team_index
from .roster import profile_data
from .workspace_mcp import HANDOFF, TOOLS, normalize_url, validate_handoff

_KEY = "mcp.shares.v1"
_FIELDS = {
    "grant": {"manager", "tools", "minutes", "reason"},
    "delegate": {"id", "specialist", "tools", "minutes", "reason"},
    "promote": {"id", "tools", "reason"},
    "revoke": {"id"},
}


def _teams(ledger: Ledger) -> list[dict]:
    profiles = profile_data(ledger)
    return [{
        "id": t["id"], "name": t["name"], "manager": t["manager"],
        "roles": [{"id": r["id"], "name": profiles.get(r["id"], {}).get("name") or r["name"]}
                  for r in t["roles"] if r["id"] != t["manager"] and r["execution"] == "model"],
    } for t in team_index()["teams"]]


def _read(db: sqlite3.Connection) -> dict:
    row = db.execute("SELECT value FROM metadata WHERE key=?", (_KEY,)).fetchone()
    return json.loads(row[0]) if row else {"revision": 0, "grants": {}}


def _save(db: sqlite3.Connection, state: dict) -> None:
    db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)", (_KEY, json.dumps(state)))


def _file(ledger: Ledger, grant_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", grant_id):
        raise ValueError("Invalid share ID")
    return ledger.directory / f"mcp-{grant_id}.share"


def _active(grants: dict, grant_id: str, now: float) -> dict:
    row = grants.get(grant_id)
    if not row or not row["created"] <= now < row["expires_at"] or not set(row["tools"]) <= TOOLS.keys():
        raise ValueError("Share is unavailable or expired")
    if row["parent_id"]:
        parent = grants.get(row["parent_id"])
        if (not parent or parent["parent_id"] or parent["manager"] != row["manager"]
                or not parent["created"] <= now < parent["expires_at"]
                or not set(parent["tools"]) <= TOOLS.keys()
                or not set(row["tools"]) <= set(parent["tools"])
                or row["expires_at"] > parent["expires_at"] or parent["url"] != row["url"]):
            raise ValueError("No matching manager ceiling")
    return row


def snapshot(ledger: Ledger) -> dict:
    """List shares and receipts without disclosing credentials or credential digests."""
    with ledger.connect() as db:
        db.execute("BEGIN")
        state = _read(db)
        history = [{"id": row["subject"], "sequence": row["sequence"],
                    "action": row["kind"].removeprefix("delegation."),
                    "created": row["created"], **json.loads(row["payload"])}
                   for row in db.execute(
                       "SELECT * FROM events WHERE kind GLOB 'delegation.*' ORDER BY sequence DESC LIMIT 32")]
    grants = []
    now = time.time()
    for grant_id in state["grants"]:
        try:
            row = _active(state["grants"], grant_id, now)
        except ValueError:
            continue
        public = {k: v for k, v in row.items() if k != "digest"}
        grants.append({**public, "share_file": str(_file(ledger, grant_id))})
    return {"revision": state["revision"], "grants": grants, "history": history, "teams": _teams(ledger),
            "tools": [{"id": key, "name": key.removeprefix("workspace_").replace("_", " ").title(),
                       "description": tool[0], "read_only": key != HANDOFF} for key, tool in TOOLS.items()]}


def _tools(values: list, allowed: list) -> list[str]:
    if (not isinstance(values, list) or not values or len(values) > len(allowed)
            or any(not isinstance(x, str) or x not in allowed for x in values)
            or len(set(values)) != len(values)):
        raise ValueError("Choose distinct registered tools within the manager's ceiling")
    return sorted(values)


def _event(db: sqlite3.Connection, row: dict, action: str, **extra: object) -> int:
    payload = {k: row[k] for k in ("manager", "specialist", "parent_id", "tools", "expires_at")}
    payload["actor"] = "adapter" if action == "used" else "owner"
    return Ledger._event(db, "delegation." + action, row["id"], {**payload, **extra})


def _remove(paths: list[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            # The ledger is authoritative even if an expired share file remains.
            pass


def apply(ledger: Ledger, body: dict, url: str) -> dict:
    """Apply one operator decision, atomically checking the reviewed policy revision."""
    url = normalize_url(url)
    if not isinstance(body, dict):
        raise ValueError("Provide a delegation decision")
    action = body.get("action")
    if not isinstance(action, str) or action not in _FIELDS:
        raise ValueError("Choose a delegation action")
    fields = set(body) - {"action", "revision"}
    optional = {"specialist", "specialist_tools"} if action == "grant" else set()
    if action == "promote":
        optional = {"evidence_sequence"}
    if fields - optional != _FIELDS[action] or type(body.get("revision")) is not int:
        raise ValueError("Review the current delegation and its exact fields")
    if "id" in body and not isinstance(body["id"], str):
        raise ValueError("Choose a share")
    reason = body.get("reason", "")
    if action != "revoke" and (
            not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 240 or not reason.isprintable()
            or re.search(r"[0-9a-f]{32}\.[0-9a-f]{64}", reason)):
        raise ValueError("Give a brief, non-secret reason of up to 240 characters")
    minutes = body.get("minutes", 1)
    if type(minutes) is not int or not 1 <= minutes <= 240:
        raise ValueError("Choose a duration of 1–240 minutes")
    roles = {t["manager"]: {r["id"] for r in t["roles"]} for t in _teams(ledger)}
    created: list[Path] = []
    retired: list[Path] = []
    try:
        with ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = _read(db)
            if state["revision"] != body["revision"]:
                raise ValueError("Delegation changed. Refresh and review the current tools.")
            now = time.time()
            grants = state["grants"]
            for key, row in list(grants.items()):
                if row["expires_at"] <= now:
                    retired.append(_file(ledger, key))
                    del grants[key]

            def issue(manager: str, specialist: str, parent_id: str, tools: list[str], end: float,
                      event: str, **extra: object) -> dict:
                if any((item["specialist"] or item["manager"]) == (specialist or manager)
                       for item in grants.values()):
                    raise ValueError("That role already has an active share. Review it first.")
                grant_id = secrets.token_hex(16)
                token = grant_id + "." + secrets.token_hex(32)
                path = _file(ledger, grant_id)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                created.append(path)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump({"url": url, "token": token}, stream)
                grant = {"id": grant_id, "manager": manager, "specialist": specialist, "parent_id": parent_id,
                         "tools": tools, "reason": reason.strip(), "url": url, "created": now,
                         "expires_at": end, "uses": 0, "digest": hashlib.sha256(token.encode()).hexdigest()}
                grants[grant_id] = grant
                _event(db, grant, event, reason=grant["reason"], **extra)
                return grant

            if action == "revoke":
                key = body["id"]
                if key not in grants:
                    raise ValueError("Share is unavailable or expired")
                for grant_id, row in list(grants.items()):
                    if grant_id == key or row["parent_id"] == key:
                        retired.append(_file(ledger, grant_id))
                        _event(db, row, "revoked", cascade=grant_id != key)
                        del grants[grant_id]
            else:
                previous = None
                specialist = body.get("specialist", "")
                end = now + minutes * 60
                if action == "grant":
                    manager = body["manager"]
                    if not isinstance(manager, str) or manager not in roles:
                        raise ValueError("Choose a catalog manager")
                    if "specialist_tools" in body and not specialist:
                        raise ValueError("Choose the specialist receiving the tools")
                    parent = issue(manager, "", "", _tools(body["tools"], list(TOOLS)), end, "granted")
                else:
                    parent = _active(grants, body["id"], now)
                    if action == "promote":
                        previous = parent
                        if not previous["parent_id"] or not previous["uses"]:
                            raise ValueError("Review a successful specialist read before promoting")
                        # A later read can arrive while the operator reviews this receipt.
                        evidence = body.get("evidence_sequence", previous["last_read"])
                        if (type(evidence) is not int or not 0 < evidence < 2**63
                                or not db.execute("""
                                    SELECT 1 FROM events WHERE sequence=? AND subject=?
                                    AND kind='delegation.used' AND json_extract(payload,'$.status')=200
                                """, (evidence, previous["id"])).fetchone()):
                            raise ValueError("Choose a successful read from this specialist's current share")
                        specialist = previous["specialist"]
                        end = previous["expires_at"]
                        parent = _active(grants, previous["parent_id"], now)
                    if parent["parent_id"] or parent["url"] != url:
                        raise ValueError("Only a manager at this project address can delegate")
                if action != "grant" or specialist != "":
                    manager = parent["manager"]
                    if not isinstance(specialist, str) or specialist not in roles.get(manager, set()):
                        raise ValueError("Choose a specialist from this manager's team")
                    tools = _tools(body.get("specialist_tools", body["tools"]), parent["tools"])
                    expiry = min(end, parent["expires_at"])
                    if previous:
                        if not set(previous["tools"]) < set(tools):
                            raise ValueError("Keep the existing tools and add a tool within the ceiling")
                        del grants[previous["id"]]
                        retired.append(_file(ledger, previous["id"]))
                        issue(manager, specialist, parent["id"], tools, expiry, "promoted",
                              previous_id=previous["id"], evidence_sequence=evidence)
                    else:
                        issue(manager, specialist, parent["id"], tools, expiry, "delegated")
            state["revision"] += 1
            _save(db, state)
    except Exception:
        _remove(created)
        raise
    _remove(retired)
    return snapshot(ledger)


def _verify(grants: dict, token: str, url: str) -> dict:
    if not re.fullmatch(r"[a-f0-9]{32}\.[a-f0-9]{64}", token):
        raise ValueError("Invalid share")
    row = _active(grants, token[:32], time.time())
    if (not secrets.compare_digest(row["digest"], hashlib.sha256(token.encode()).hexdigest())
            or row["url"] != normalize_url(url)):
        raise ValueError("Share unavailable")
    return row


def handoff(ledger: Ledger, token: str, url: str, payload: dict) -> dict:
    """Authorize and append under the same write lock as revocation or promotion."""
    from . import manifest
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        grants = _read(db)["grants"]
        try:
            row = _verify(grants, token, url)
        except ValueError as exc:
            raise PermissionError("Share unavailable") from exc
        if HANDOFF not in row["tools"]:
            raise PermissionError("Handoff unavailable")
        validate_handoff(payload)
        role = row["specialist"] or row["manager"]
        note = manifest.post_role(db, role, payload["text"], payload["kind"], payload["request_key"])
        if time.time() >= row["expires_at"]:
            raise PermissionError("Share expired")
        return {"sequence": note["sequence"]}


def authorize(ledger: Ledger, token: str, url: str, path: str, query: str) -> dict:
    """Check the bearer against a fixed read route and its exact argument schema."""
    with ledger.connect() as db:
        row = _verify(_read(db)["grants"], token, url)
    tool = None
    if path != "/api/delegation/tools" or query:
        tool = next((name for name in row["tools"] if TOOLS[name][1] == path), None)
        if not tool or tool == HANDOFF:
            raise ValueError("Read outside the shared tools")
        if query:
            _, _, key, pattern = TOOLS[tool]
            pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=1)
            if not key or len(pairs) != 1 or pairs[0][0] != key or not re.fullmatch(pattern, pairs[0][1]):
                raise ValueError("Invalid shared arguments")
    return {"ledger": ledger, "id": row["id"], "tool": tool, "tools": row["tools"]}


def project_response(access: dict, status: int, payload: Any) -> tuple[int, Any]:
    """Reduce composite dashboard responses to the approved tool before logging or delivery."""
    tool = access["tool"]
    if status != 200:
        return status, {"error": "Shared read unavailable"}

    def select(row: dict, keys: tuple[str, ...]) -> dict:
        return {key: row[key] for key in keys if key in row}

    if tool == "workspace_calendar":
        # The operator's calendar also bundles findings, sprint, baseline and report records.
        fields = ("id", "title", "date", "role_id", "status", "proposed", "origin", "evidence", "priority")
        return 200, {"month": payload["month"], "items": [select(item, fields) for item in payload["items"]],
                     "counts": select(payload["counts"], ("total", "proposed", "verified"))}
    if tool == "workspace_environments":
        board = select(payload, ("configured", "candidate_sha", "qualification_sha", "authority_valid"))
        board["lanes"] = [select(lane, ("name", "status", "sha", "healthy")) for lane in payload["lanes"]]
        return 200, board
    if tool == "workspace_report":
        if payload.get("status") not in ("available", "deployed"):
            return 404, {"error": "No readiness report available"}
        return 200, select(payload, ("status", "commit", "sha256", "text", "run_id", "plan_id"))
    return status, payload


def complete(access: dict, status: int, body: bytes) -> bool:
    """Recheck before releasing the result. Retain response digests, never tool bodies."""
    if len(body) > 2_000_000 or re.search(rb"[0-9a-f]{32}\.[0-9a-f]{64}", body):
        return False
    ledger = access["ledger"]
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        state = _read(db)
        row = _active(state["grants"], access["id"], time.time())
        if row["tools"] != access["tools"]:
            return False
        if access["tool"]:
            sequence = _event(db, row, "used", tool=access["tool"], status=status,
                              role_id=row["specialist"] or row["manager"], sha256=hashlib.sha256(body).hexdigest())
            if status == 200:
                row["uses"] += 1
                row["last_read"] = sequence
                _save(db, state)
        return True
