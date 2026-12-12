"""Freeze a model-fillable multi-file change before a separate worker can publish it."""

import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from .ledger import Ledger


def validate_path(name: str) -> None:
    """Check the same public feature-file boundary at assessment and publication."""
    if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,240}", name)
                or name.startswith("/") or any(not part or part in {".", "..", ".git"}
                                              for part in name.split("/"))
                or any(part.startswith((".env", ".gitlab", ".github", ".ssh", ".codex")) for part in name.split("/"))
                or PurePosixPath(name).suffix.lower() in {".pem", ".key", ".p12"}):
        raise ValueError("File path outside the feature contract or duplicated")


def read_base(project: Path, sha: str, paths: list[str], deadline: float,
              check: Callable[[], None]) -> list[dict]:
    """Read only named ordinary blobs at the approved commit, without checkout or fetch."""
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Invalid base commit")
    def git(*args: str) -> bytes:
        check()
        timeout = max(.01, min(4, deadline - time.monotonic()))
        env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}
        proc = subprocess.run(["git", "--no-replace-objects", "--literal-pathspecs", *args],
                              cwd=project, timeout=timeout, env=env, capture_output=True)
        if proc.returncode:
            raise ValueError("Cannot read the approved Git base in this project")
        return proc.stdout
    if Path(os.fsdecode(git("rev-parse", "--show-toplevel")).strip()).resolve() != project.resolve():
        raise ValueError("Open the repository root as a project")
    if git("cat-file", "-t", sha).strip() != b"commit":
        raise ValueError("Expected a commit")
    result = []
    total = 0
    for name in paths:
        validate_path(name)
        entry = git("ls-tree", "-z", sha, "--", name)
        if not entry:
            result.append({"path": name, "action": "create", "content": ""})
            continue
        header, actual = entry.rstrip(b"\0").split(b"\t", 1)
        mode, kind, blob = header.decode().split()
        if actual.decode() != name or kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError("Only ordinary tracked text files may enter the worker context")
        size = int(git("cat-file", "-s", blob))
        total += size
        if total > 96000 or size > 32000:
            raise ValueError("Split large file contexts into smaller tasks")
        content = git("cat-file", "blob", blob).decode()
        if "\0" in content:
            raise ValueError("Binary file in feature scope")
        result.append({"path": name, "action": "update", "content": content})
    return result


def feature_artifact(bundle: dict, original: list[dict], proposal: dict) -> dict[str, str]:
    """Combine reviewed model changes with controller-owned paths, checks and base."""
    if not isinstance(bundle, dict) or set(bundle) != {"contents"} or not isinstance(bundle["contents"], dict):
        raise ValueError("Feature output must contain one contents mapping")
    changes = bundle["contents"]
    if set(changes) != {file["path"] for file in original}:
        raise ValueError("Feature output does not match the frozen paths")
    files = []
    for file in original:
        content = changes[file["path"]]
        if not isinstance(content, str) or "\0" in content or len(content.encode()) > 128 * 1024:
            raise ValueError("Invalid candidate text")
        if file["action"] == "create" or content != file["content"]:
            files.append({**file, "content": content})
    if not files:
        raise ValueError("Candidate made no change")
    order = {"base_sha": proposal["base_sha"], "title": proposal["objective"][:160],
             "acceptance": proposal["acceptance"], "files": files}
    body = json.dumps(order, ensure_ascii=False, indent=2)
    if len(body.encode()) > 256 * 1024:
        raise ValueError("Split this feature across smaller work orders")
    return {"change.json": body}


def prepare(ledger: Ledger, lane: str, order: dict) -> dict:
    """Save exact file contents, acceptance and bound repository under a content digest."""
    binding = ledger.get("delivery:" + lane)
    if not binding or lane not in {"system", "target"}:
        raise ValueError("Bind the repository before preparing a change")
    if not isinstance(order, dict) or set(order) != {"title", "base_sha", "acceptance", "files"}:
        raise ValueError("Use title, base_sha, acceptance and files")
    if not isinstance(order["title"], str) or not 1 <= len(order["title"].strip()) <= 160:
        raise ValueError("Provide a short change title")
    if not isinstance(order["base_sha"], str) or not re.fullmatch("[a-f0-9]{40}", order["base_sha"]):
        raise ValueError("Use the exact GitLab base commit")
    checks = order["acceptance"]
    if not isinstance(checks, list) or not 1 <= len(checks) <= 20 or any(
            not isinstance(x, str) or not 1 <= len(x.strip()) <= 500 for x in checks):
        raise ValueError("Provide 1–20 observable acceptance checks")
    if not isinstance(order["files"], list) or not 1 <= len(order["files"]) <= 32:
        raise ValueError("A change supports 1–32 explicit text files")
    names = set()
    manifest = []
    for file in order["files"]:
        if not isinstance(file, dict) or set(file) != {"action", "path", "content"}:
            raise ValueError("Each file needs action, path and UTF-8 content")
        name = file["path"]
        validate_path(name)
        if name in names:
            raise ValueError("Duplicated feature path")
        if file["action"] not in ("create", "update") or not isinstance(file["content"], str):
            raise ValueError("Only explicit text file creation and updates are supported")
        body = file["content"].encode()
        if len(body) > 128 * 1024 or b"\0" in body:
            raise ValueError("File exceeds the text contract")
        names.add(name)
        manifest.append({"path": name, "action": file["action"], "sha256": hashlib.sha256(body).hexdigest()})
    frozen = json.dumps({"binding": json.loads(binding), "lane": lane, "order": order}, sort_keys=True)
    if len(frozen.encode()) > 768 * 1024:
        raise ValueError("Split the change into smaller reviewed increments")
    digest = hashlib.sha256(frozen.encode()).hexdigest()
    with ledger.connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS feature_orders
            (id TEXT PRIMARY KEY, frozen TEXT NOT NULL, status TEXT NOT NULL, result TEXT)""")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("INSERT OR IGNORE INTO feature_orders VALUES (?,?,'prepared',NULL)", (digest, frozen)).rowcount:
            ledger._event(db, "feature.prepared", digest, {"lane": lane, "files": manifest, "acceptance": checks})
    return {"id": digest, "lane": lane, "base_sha": order["base_sha"], "files": manifest, "acceptance": checks}


def local_branch(ledger: Ledger, repo: Path, run: dict, body: bytes) -> dict:
    """Turn an independently reviewed feature artifact into one immutable local branch."""
    import tempfile
    from .readiness import _git

    if (run["status"] != "completed" or run.get("result", {}).get("review", {}).get("passed") is not True
            or not re.fullmatch("[0-9a-f-]{36}", run["id"])):
        raise ValueError("Local qualification requires a completed independent review")
    proposal = ledger.get_proposal(run["proposal_id"])
    source = proposal.get("source") or {"path": ledger.get("project_directory")}
    if proposal.get("workflow") != "feature" or source["path"] != str(repo) or repo.resolve(strict=True) != repo:
        raise ValueError("This feature order belongs to a different repository")
    if "identity" in source:
        st = repo.stat()
        if [st.st_dev, st.st_ino] != source["identity"]:
            raise ValueError("The reviewed feature repository changed identity")
    artifact = next((a for a in run["artifacts"] if a["name"] == "change.json"), None)
    digest = hashlib.sha256(body).hexdigest()
    if not artifact or artifact["sha256"] != digest or len(body) > 256 * 1024:
        raise ValueError("Feature artifact no longer matches the review")
    order = json.loads(body)
    base, paths = proposal["base_sha"], proposal["paths"]
    if order["base_sha"] != base or order["acceptance"] != proposal["acceptance"]:
        raise ValueError("The reviewed feature base or criteria changed")
    original = {i["path"]: i for i in read_base(repo, base, paths, time.monotonic() + 8, lambda: None)}
    names = set()
    branch = "work/" + run["id"]
    ref = "refs/heads/" + branch
    with tempfile.TemporaryDirectory(dir=ledger.directory) as scratch:
        index = str(Path(scratch) / "index")
        _git(repo, "read-tree", base, index=index)
        for item in order["files"]:
            name = item["path"]
            validate_path(name)
            if name not in original or name in names or original[name]["action"] != item["action"]:
                raise ValueError("Change escaped its reviewed file scope")
            names.add(name)
            old = _git(repo, "ls-tree", base, "--", name)
            mode = old.split()[0].decode() if old else "100644"
            if mode not in {"100644", "100755"}:
                raise ValueError("Only reviewed ordinary files may change")
            blob = _git(repo, "hash-object", "-w", "--stdin", data=item["content"].encode()).decode().strip()
            _git(repo, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{name}", index=index)
        tree = _git(repo, "write-tree", index=index).decode().strip()
    changed = _git(repo, "diff-tree", "-r", "--no-renames", "--name-only", "-z", base, tree)
    if not names or set(changed.decode().rstrip("\0").split("\0")) != names:
        raise ValueError("Feature tree differs from its approved paths")
    existing = _git(repo, "for-each-ref", "--format=%(objectname)", ref).decode().strip()
    if existing:
        if (_git(repo, "rev-parse", existing + "^{tree}").decode().strip() != tree or
                _git(repo, "rev-parse", existing + "^").decode().strip() != base):
            raise ValueError("The existing work branch differs from this feature order")
        sha = existing
    else:
        sha = _git(repo, "commit-tree", tree, "-p", base, "-m", "Apply reviewed feature " + run["id"]).decode().strip()
        _git(repo, "update-ref", ref, sha, "0" * len(base))
    result = {"branch": branch, "sha": sha, "base": base, "paths": sorted(names), "artifact_sha256": digest}
    ledger.record("environment.feature.prepared", run["id"], result)
    return result
