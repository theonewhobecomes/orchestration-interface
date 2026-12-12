"""Publish a fixed, portable readiness report into the approved candidate only."""

import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .ledger import Ledger

REPORT = "docs/workspace-readiness.md"


def _git(root: Path, *args: str, data: bytes | None = None, index: str | None = None) -> bytes:
    env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "GIT_AUTHOR_NAME": "Workspace controller", "GIT_AUTHOR_EMAIL": "workspace@localhost",
           "GIT_COMMITTER_NAME": "Workspace controller", "GIT_COMMITTER_EMAIL": "workspace@localhost"}
    if index:
        env["GIT_INDEX_FILE"] = index
    proc = subprocess.run([shutil.which("git", path=os.defpath) or "git",
                           "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", *args],
                          cwd=root, env=env, input=data, capture_output=True, timeout=10)
    if proc.returncode:
        raise ValueError(f"Git verification failed during {args[0]}")
    return proc.stdout


def current_report(project: Path) -> dict:
    """Expose only the fixed committed document in this project's own Git root."""
    if not (project / ".git").exists():
        return {"status": "unavailable"}
    try:
        commit = _git(project, "rev-parse", "HEAD").decode().strip()
        size = int(_git(project, "cat-file", "-s", f"{commit}:{REPORT}"))
        if size > 12000:
            return {"status": "unavailable"}
        body = _git(project, "cat-file", "blob", f"{commit}:{REPORT}")
        if not body.startswith(b"# Workspace readiness\n"):
            return {"status": "unavailable"}
        return {"status": "available", "commit": commit, "sha256": hashlib.sha256(body).hexdigest(),
                "text": body.decode()}
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return {"status": "unavailable"}


def publish(ledger: Ledger, plan: dict, run: dict, replica: dict) -> dict:
    """Stage one fixed document, verify its Git tree, fast-forward and read it over HTTP."""
    project = Path(plan["result"]["candidate"])
    base = plan["result"]["seed_commit"]
    run_id = run["id"]
    if (plan["status"] != "verified" or plan["choices"]["access"] != "Full send"
            or not plan.get("local_improvement") or run["status"] != "completed"
            or run["plan_id"] != plan["id"] or replica.get("plan_id") != plan["id"]
            or replica.get("status") != "ready" or not re.fullmatch("[a-f0-9-]{36}", run_id)
            or project != Path(plan["project"]) / "candidate" or project.resolve() != project
            or (project / "docs").is_symlink() or (project / REPORT).is_symlink()):
        raise ValueError("Publishing requires the verified candidate and its completed approved run")
    checked = sum(bool(r.get("check") in {"native_reply","local_check","rpc_health"}) for r in run["roles"])
    if checked != len(run["roles"]):
        raise ValueError("Each role needs terminal evidence")
    findings = sum(bool(r.get("finding")) for r in run["roles"])
    if not findings:
        raise ValueError("Indexed role findings are required")
    text = (f"# Workspace readiness\n\nAssembly and role checks passed.\n\n"
            f"- Verified roles: {checked}\n- Evidence-linked role findings: {findings}\n"
            "\nThe project calendar contains the proposed work and its evidence.\n")
    data = text.encode()
    digest = hashlib.sha256(data).hexdigest()
    branch = "refs/heads/oi/readiness-" + run_id
    if _git(project, "symbolic-ref", "HEAD").strip() != b"refs/heads/candidate":
        raise ValueError("Candidate branch changed")
    if _git(project, "status", "--porcelain", "--untracked-files=all").strip():
        raise ValueError("Candidate has local changes")
    head = _git(project, "rev-parse", "HEAD").decode().strip()
    if head == base:
        if (project / REPORT).exists():
            raise ValueError("Report path is already in use")
        with tempfile.TemporaryDirectory(dir=ledger.directory) as folder:
            index = str(Path(folder) / "index")
            _git(project, "read-tree", base, index=index)
            blob = _git(project, "hash-object", "-w", "--stdin", data=data).decode().strip()
            _git(project, "update-index", "--add", "--cacheinfo", f"100644,{blob},{REPORT}", index=index)
            tree = _git(project, "write-tree", index=index).decode().strip()
            ref = _git(project, "for-each-ref", "--format=%(objectname)", branch).decode().strip()
            if not ref:
                ref = _git(project, "commit-tree", tree, "-p", base, "-m", "Publish workspace readiness").decode().strip()
                _git(project, "update-ref", branch, ref, "0" * len(base))
        if (_git(project, "diff", "--no-ext-diff", "--name-only", base, ref).decode().splitlines() != [REPORT]
                or _git(project, "rev-parse", ref + "^").decode().strip() != base
                or _git(project, "cat-file", "blob", ref + ":" + REPORT) != data):
            raise ValueError("Candidate report did not pass its independent content and path checks")
        ledger.record("workspace.report.verified", run_id, {"base":base,"commit":ref,"path":REPORT,"sha256":digest})
        if _git(project, "status", "--porcelain", "--untracked-files=all").strip() or _git(project, "rev-parse", "HEAD").decode().strip() != base:
            raise ValueError("Candidate changed during verification")
        _git(project, "merge", "--ff-only", "--no-edit", ref)
        head = ref
        ledger.record("workspace.report.merged", run_id, {"commit":ref,"branch":"candidate"})
    elif _git(project, "for-each-ref", "--format=%(objectname)", branch).decode().strip() != head:
        raise ValueError("Candidate has advanced beyond the approved commit")
    target = urlsplit(replica["url"])
    if target.scheme != "http" or target.hostname != "127.0.0.1" or not target.port:
        raise ValueError("Replica has no verified loopback endpoint")
    conn = http.client.HTTPConnection("127.0.0.1", target.port, timeout=5)
    try:
        conn.request("GET", "/api/workspace/report")
        res = conn.getresponse()
        served = json.loads(res.read(20000))
        if res.status != 200 or served.get("commit") != head or served.get("text") != text or served.get("sha256") != digest:
            raise ValueError("Running replica did not serve the verified commit")
    finally:
        conn.close()
    result = {"status":"deployed","commit":head,"sha256":digest,"run_id":run_id,"plan_id":plan["id"],
              "url":replica["url"] + "/workspace/report","path":REPORT}
    ledger.set("workspace_report", json.dumps(result))
    ledger.record("workspace.report.deployed", run_id, result)
    return result
