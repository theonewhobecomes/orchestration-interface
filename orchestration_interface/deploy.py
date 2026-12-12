"""Protected shell-runner entry point. Site-owned hooks activate and verify releases."""

import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

from .ledger import Ledger


def deploy(config: Path, environment: dict[str, str]) -> dict:
    """Run the target's preinstalled release contract and record its observed outcome."""
    project = environment.get("CI_PROJECT_ID", "")
    sha = environment.get("CI_COMMIT_SHA", "")
    if (not project.isdecimal() or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha)
            or environment.get("CI_COMMIT_REF_PROTECTED") != "true"
            or environment.get("CI_PIPELINE_SOURCE") != "push"):
        raise ValueError("Expected a protected branch push pipeline")
    policy = json.loads(config.read_text())["projects"].get(project)
    if not policy or policy["branch"] != environment.get("CI_COMMIT_BRANCH"):
        raise ValueError("No runner binding for this project and branch")
    checkout = Path(environment["CI_PROJECT_DIR"]).resolve(strict=True)
    state = Path(policy["state"]).resolve()
    if state.is_relative_to(checkout):
        raise ValueError("Runner state must live outside the checkout")
    hooks = {}
    for name in ("activate", "health", "rollback"):
        path = Path(policy[name])
        if (not path.is_absolute() or path.resolve().is_relative_to(checkout)
                or not path.is_file() or not os.access(path, os.X_OK)):
            raise ValueError("Missing trusted runner hook: " + name)
        hooks[name] = path
    env = {"PATH": os.defpath, "LANG": "C", "OI_SHA": sha, "OI_PROJECT_ID": project,
           "OI_CHECKOUT": str(checkout), "OI_STATE_DIR": str(state)}
    head = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"],
                                   env=env, text=True, timeout=10).strip()
    if head != sha:
        raise ValueError("Runner checkout does not match the protected commit")
    ledger = Ledger(state)
    with (state / "deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = ledger.get("deployed_sha") or ""
        env["OI_PREVIOUS_SHA"] = previous
        if ledger.get("deploy_inflight"):
            raise ValueError("Previous activation is uncertain; reconcile its runner receipts before resuming")

        def hook(name: str) -> None:
            ledger.record("deploy." + name + ".requested", sha, {"project_id": project, "previous": previous})
            subprocess.run([str(hooks[name])], cwd=state, env=env, timeout=180, check=True)
            ledger.record("deploy." + name + ".passed", sha, {"project_id": project})

        if previous == sha:
            hook("health")
            return {"state": "verified", "sha": sha}
        ledger.set("deploy_inflight", sha)
        try:
            hook("activate")
            hook("health")
        except (subprocess.SubprocessError, OSError) as exc:
            ledger.record("deploy.failed", sha, {"reason": type(exc).__name__})
            hook("rollback")
            ledger.set("deploy_inflight", "")
            raise
        with ledger.connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('deployed_sha',?)", (sha,))
            db.execute("UPDATE metadata SET value='' WHERE key='deploy_inflight'")
            ledger._event(db, "deploy.verified", sha, {"project_id": project, "previous": previous})
        return {"state": "verified", "sha": sha}


def main() -> int:
    """Read the operator's runner binding independently of repository-supplied configuration."""
    os.umask(0o077)
    try:
        print(json.dumps(deploy(Path("/etc/orchestration-interface/deploy.json"), dict(os.environ))))
        return 0
    except (ValueError, OSError, KeyError, subprocess.SubprocessError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
