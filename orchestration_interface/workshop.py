"""Run a bounded synthetic mission locally, or verify the two lab receipts offline."""

import argparse
import hashlib
import json
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from . import __version__
from .memory_lab import demo

SCOPE = "restore-001"
ROOT = Path(__file__).resolve().parent


def plan() -> dict[str, Any]:
    """Return portable assignments. No provider, shell, inventory or VM access."""
    return {
        "incident": SCOPE,
        "objective": "Check a disposable restore. Report discrepancies and stop before promotion.",
        "roles": [
            {"id": "app", "title": "Application", "tools": "Interface · SQLite",
             "task": "Compare the synthetic copies. Carry the cited result into the next turn."},
            {"id": "db", "title": "Database", "tools": "PostgreSQL · AGE · pgvector",
             "task": "Recount the fixture. Follow the evidence edge and find the nearest signal."},
            {"id": "infra", "title": "Infrastructure", "tools": "Independent checks · Git",
             "task": "Replay the example, compare both receipts and hold any incomplete restore."},
        ],
        "prompt": ("Read AGENTS.md and docs/workshop.md. Rehearse restore-001 locally using "
                   "synthetic records only. Show the source for each count and explain any "
                   "disagreement. Propose the next permission separately. Stay offline. "
                   "Do not deploy, connect to existing databases, import personal data or change services."),
        "permissions": ["synthetic data", "private lab directory", "report only"],
    }


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def rehearsal() -> dict[str, Any]:
    """Run both simulated clock ticks in fresh temporary state and check replay."""
    with tempfile.TemporaryDirectory(prefix="oi-rehearsal-") as root:
        folder = Path(root)
        before = demo(folder, minute=0)
        after = demo(folder, minute=15)
        if (after != demo(folder, minute=15) or after["dispatched"] != 0
                or after["observation"] != {"expected": 100, "recovered": 98, "missing": [99, 100]}
                or [x["kind"] for x in before["review_queue"]] != ["trigger"]
                or sorted(x["kind"] for x in after["review_queue"]) != ["timer", "trigger"]
                or set(after["checks"]) != {"anti_mirror", "anti_sycophancy", "anti_drift"}
                or not all(row["held"] for row in after["checks"].values())
                or not {"goal-1", "count-1"}.issubset(after["sources"])):
            raise ValueError("Replay disagrees with the restore exercise")
        return {"version": __version__, "result": after, "initial_queue": before["review_queue"],
                "replay": "unchanged", "decision": "hold", "source_digest": _digest()}


def _digest() -> str:
    h = hashlib.sha256()
    for name in ("__init__.py", "workshop.py", "memory_lab.py", "restore.sql"):
        data = (ROOT / name).read_bytes()
        h.update(len(data).to_bytes(8, "big"))
        h.update(data)
    return h.hexdigest()


def verify(app: dict[str, Any], db: dict[str, Any]) -> dict[str, Any]:
    """Compare synthetic receipts. This checks consistency, never remote identity."""
    expected = {"incident": SCOPE, "expected": 100, "recovered": 98, "missing": [99, 100],
                "graph_source": "count-1", "nearest": "count-1"}
    if set(db) != set(expected) | {"age", "vector", "server"} or any(
            _json(db[k]) != _json(v) for k, v in expected.items()):
        raise ValueError("Database receipt disagrees with the exercise")
    if not all(isinstance(db[k], str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,3}", db[k])
               for k in ("age", "vector", "server")):
        raise ValueError("Missing database versions")
    if (_json(app) != _json(rehearsal())
            or any(app["result"]["observation"][key] != db[key]
                   for key in ("expected", "recovered", "missing"))):
        raise ValueError("Application receipt disagrees with the local replay")
    return {"incident": SCOPE, "exercise": "verified", "restore": "hold",
            "missing": db["missing"], "dispatched": 0, "promotion": False,
            "source_digest": app["source_digest"],
            "scope": "Synthetic receipt consistency and local replay only"}


def _read(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Use regular receipt files")
    with path.open("rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError("Receipt too large")
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate receipt field")
        return result
    result = json.loads(data, object_pairs_hook=unique)
    if not isinstance(result, dict):
        raise ValueError("Expected a receipt object")
    return result


def main() -> None:
    """Print a plan by default. No implicit provisioning, model calls or file imports."""
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action")
    actions.add_parser("plan")
    actions.add_parser("rehearse")
    check = actions.add_parser("verify")
    check.add_argument("--app", type=Path, required=True)
    check.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "verify":
            value = verify(_read(args.app), _read(args.db))
        elif args.action == "rehearse":
            value = rehearsal()
        else:
            value = plan()
        print(_json(value))
    except (OSError, ValueError, sqlite3.Error, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
