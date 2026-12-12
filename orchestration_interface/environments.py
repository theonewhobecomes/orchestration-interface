"""Local promotion lanes backed by a private protected Git qualification ref."""

import copy
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .ledger import Ledger

LANES = ("rapid-dev", "rapid-test", "stage", "live")
DEFAULT_RUNTIME_SPEC = {"schema_version": 1, "recipe": "orchestration-interface"}
QUALIFIED_REF = "refs/heads/qualification"
DENY_PUSH = b"#!/bin/sh\nprintf '%s\\n' 'Controller qualification is required; direct pushes and deletions are denied.' >&2\nexit 1\n"


def _sha(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        raise ValueError("An exact commit SHA is required")
    return value


def _branch(value: Any) -> str:
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", value)
            or any(part in value for part in ("..", "//", "@{"))
            or value.endswith(("/", ".", ".lock"))):
        raise ValueError("Choose a valid local branch name")
    return value


class Environments:
    """Own four local lane decisions; the runtime owns only its scoped processes."""

    def __init__(self, ledger: Ledger, candidate: Path | None, runtime: Any,
                 qualify: Callable[[str, Path], dict] | None = None,
                 *, runtime_spec: dict | None = None) -> None:
        self.ledger, self.runtime = ledger, runtime
        self.candidate = Path(candidate) if candidate is not None else None
        self.qualify = qualify or runtime.qualify
        self.runtime_spec = copy.deepcopy(runtime_spec or DEFAULT_RUNTIME_SPEC)
        if self.runtime_spec != DEFAULT_RUNTIME_SPEC:
            raise ValueError("Only the fixed local application runtime recipe is admitted")
        self.lock = threading.RLock()
        self.git = shutil.which("git", path=os.defpath)
        if not self.git:
            raise ValueError("Git is required for local environments")
        self.authority = ledger.directory / "environment-authority.git"
        self._closed = False
        with ledger.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS environment_state (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO environment_state VALUES (1,?)", (json.dumps({
                "configured": False, "source": None, "branch": "candidate", "qualification_sha": None,
                "runtime_spec": self.runtime_spec, "last_test": None, "last_test_attempt": None,
                "transition": None, "last_error": "",
                "lanes": {name: {"name": name, "status": "empty", "sha": None, "branch": None,
                                  "url": None, "port": None, "error": "", "last_attempt": None}
                          for name in LANES}}),))
            db.executescript("""
                CREATE TABLE IF NOT EXISTS environment_checkpoints (
                    id TEXT PRIMARY KEY, lane TEXT NOT NULL, sha TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS environment_checkpoint_no_update
                BEFORE UPDATE ON environment_checkpoints BEGIN SELECT RAISE(ABORT,'checkpoints are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS environment_checkpoint_no_delete
                BEFORE DELETE ON environment_checkpoints BEGIN SELECT RAISE(ABORT,'checkpoints are immutable'); END;
                CREATE TABLE IF NOT EXISTS environment_actions (
                    id TEXT PRIMARY KEY, lane TEXT NOT NULL, kind TEXT NOT NULL,
                    expected_version INTEGER NOT NULL, data TEXT NOT NULL,
                    UNIQUE(lane,kind,expected_version)
                );
            """)

    def _state(self) -> dict:
        with self.ledger.connect() as db:
            return json.loads(db.execute("SELECT data FROM environment_state WHERE id=1").fetchone()[0])

    def _save(self, state: dict, kind: str, payload: dict) -> None:
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE environment_state SET data=? WHERE id=1", (json.dumps(state),))
            self.ledger._event(db, "environment." + kind, "environments", {"actor": "controller", **payload})

    @contextmanager
    def _operation(self) -> Iterator[None]:
        with self.lock:
            if self._closed:
                raise RuntimeError("Environment controller is closed")
            fd = os.open(self.ledger.directory / "environments.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def _git(self, repository: Path, *args: str, check: bool = True) -> str:
        env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
        result = subprocess.run([self.git, "-C", str(repository), *args], env=env,
                                capture_output=True, text=True, timeout=20)
        if check and result.returncode:
            raise ValueError("Local Git operation failed: " + args[0])
        return result.stdout.strip() if result.returncode == 0 else ""

    def _source(self, state: dict, branch: str | None = None) -> tuple[Path, str]:
        source = self.candidate or (Path(state["source"]["path"]) if state.get("source") else None)
        if source is None or not source.is_absolute() or source.resolve(strict=True) != source:
            raise ValueError("An independently assembled candidate repository is required")
        if source == Path(__file__).resolve().parent.parent:
            raise ValueError("The running controller checkout cannot be its own environment candidate")
        stat = source.stat()
        identity = [stat.st_dev, stat.st_ino]
        if state.get("source") and (str(source) != state["source"]["path"] or identity != state["source"]["identity"]):
            raise ValueError("Candidate directory identity changed")
        top = self._git(source, "rev-parse", "--show-toplevel")
        if Path(top).resolve() != source:
            raise ValueError("Select the candidate repository root")
        selected = _branch(branch or state["branch"])
        sha = _sha(self._git(source, "rev-parse", "--verify", "refs/heads/" + selected + "^{commit}"))
        return source, sha

    def _default_branch(self, source: Path) -> str:
        if self._git(source, "rev-parse", "--verify", "refs/heads/candidate^{commit}", check=False):
            return "candidate"
        return _branch(self._git(source, "symbolic-ref", "--quiet", "--short", "HEAD"))

    def _authority_sha(self) -> str | None:
        if not self.authority.is_dir() or self.authority.is_symlink():
            return None
        value = self._git(self.authority, "rev-parse", "--verify", QUALIFIED_REF, check=False)
        return _sha(value) if value else None

    def _protection(self, state: dict) -> None:
        if self.authority.resolve(strict=True) != self.authority:
            raise ValueError("Qualification authority moved")
        stat = self.authority.stat()
        if state.get("authority_identity") != [stat.st_dev, stat.st_ino]:
            raise ValueError("Qualification authority identity changed")
        hook = self.authority / "hooks/pre-receive"
        if hook.is_symlink() or hook.read_bytes() != DENY_PUSH or not os.access(hook, os.X_OK):
            raise ValueError("Qualification push protection changed")
        for key in ("receive.denyNonFastForwards", "receive.denyDeletes"):
            if self._git(self.authority, "config", "--local", "--get", key) != "true":
                raise ValueError("Qualification branch protection changed")
        if self._git(self.authority, "config", "--local", "--get", "core.hooksPath") != str(hook.parent):
            raise ValueError("Qualification hook location changed")
        if self._authority_sha() != state["qualification_sha"]:
            raise ValueError("Protected qualification ref changed outside its recorded compare-and-swap")
        if state.get("transition"):
            raise ValueError("Qualification finalization is pending; retry the exact test SHA")
        if state["runtime_spec"] != self.runtime_spec:
            raise ValueError("The accepted runtime recipe changed")

    def _initialize_authority(self, source: Path, state: dict) -> None:
        if self.authority.exists() or self.authority.is_symlink():
            raise ValueError("An unbound qualification authority already exists; inspect its receipts")
        kind = self._git(source, "rev-parse", "--show-object-format")
        if kind not in {"sha1", "sha256"}:
            raise ValueError("Unsupported Git object format")
        self.ledger.record("environment.authority.requested", "environments", {"actor": "controller", "format": kind})
        self._git(self.ledger.directory, "init", "--bare", "--template=", "--object-format=" + kind, str(self.authority))
        for key in ("receive.denyNonFastForwards", "receive.denyDeletes"):
            self._git(self.authority, "config", "--local", key, "true")
        self._git(self.authority, "config", "--local", "core.hooksPath", str(self.authority / "hooks"))
        hooks = self.authority / "hooks"
        hooks.mkdir(mode=0o700, exist_ok=True)
        hook = hooks / "pre-receive"
        with hook.open("xb") as out:
            out.write(DENY_PUSH)
        hook.chmod(0o700)
        stat = self.authority.stat()
        state["authority_identity"] = [stat.st_dev, stat.st_ino]

    def _import(self, source: Path, sha: str, state: dict) -> None:
        self._protection(state)
        self.ledger.record("environment.objects.requested", "environments", {"actor": "controller", "sha": sha})
        self._git(self.authority, "fetch", "--no-tags", "--no-write-fetch-head", str(source), sha)
        old = state["qualification_sha"]
        if old:
            merge = self._git(self.authority, "merge-base", old, sha)
            if merge != old:
                raise ValueError("Candidate does not descend from the protected qualified revision")

    def _runtime(self, lane: str, repository: Path, sha: str) -> dict:
        observed = self.runtime.start(lane, repository, sha, copy.deepcopy(self.runtime_spec))
        if (not isinstance(observed, dict) or observed.get("status") != "running"
                or observed.get("sha") != sha or observed.get("runtime_spec") != self.runtime_spec
                or observed.get("healthy") is not True):
            raise ValueError("Runtime did not confirm the exact revision and recipe")
        parsed = urlsplit(observed.get("url") or "")
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.username or parsed.password:
            raise ValueError("Runtime did not provide a scoped loopback listener")
        if observed.get("port", parsed.port) != parsed.port:
            raise ValueError("Runtime port differs from its listener")
        return {**copy.deepcopy(observed), "port": parsed.port}

    def _accepted(self, state: dict, lane: str, sha: str, observed: dict) -> None:
        row = state["lanes"][lane]
        previous = copy.deepcopy(row)
        self._remember_previous(state, lane, previous, observed)
        row.update(name=lane, status="running", sha=sha, branch=state["branch"] if lane in {"rapid-dev", "rapid-test"} else "qualification",
                   url=observed["url"], port=observed["port"], error="", runtime_spec=self.runtime_spec,
                   healthy=True,
                   action_version=int(previous.get("action_version", 0)) + 1,
                   deployment_id=observed.get("deployment_id"), deleted=False,
                   served=True, qualified=self._was_qualified(sha) or state["qualification_sha"] == sha,
                   last_attempt={"sha": sha, "passed": True, "at": time.time()})
        state["last_error"] = ""

    def _was_qualified(self, sha: str) -> bool:
        with self.ledger.connect() as db:
            for row in db.execute("SELECT kind,payload FROM events WHERE kind IN ('environment.qualified','environment.qualification.reconciled')"):
                value = json.loads(row["payload"])
                if value.get("sha") == sha and (row["kind"] == "environment.qualified" or value.get("cas_applied") is True):
                    return True
        return False

    def _checkpoint(self, lane: str, previous: dict, descriptor: dict | None, reason: str) -> dict:
        if descriptor is None:
            identifier = hashlib.sha256(json.dumps([lane, previous["sha"], previous.get("deployment_id"),
                                                   previous.get("action_version", 0)], sort_keys=True).encode()).hexdigest()[:32]
            descriptor = {"id": identifier, "lane": lane, "sha": previous["sha"],
                          "deployment_id": previous.get("deployment_id"), "created_at": time.time(),
                          "mode": "revision_only"}
        if (not isinstance(descriptor, dict) or not isinstance(descriptor.get("id"), str)
                or not re.fullmatch(r"[0-9a-f]{32}", descriptor["id"])
                or descriptor.get("lane") != lane or descriptor.get("sha") != previous["sha"]
                or descriptor.get("mode") not in {"state_and_revision", "revision_only"}):
            raise ValueError("Runtime checkpoint differs from the recorded deployment")
        record = {**copy.deepcopy(descriptor), "reason": reason,
                  "served": bool(previous.get("served", previous.get("sha") is not None)),
                  "qualified": bool(previous.get("qualified")) or self._was_qualified(previous["sha"]),
                  "source_action_version": int(previous.get("action_version", 0)),
                  "runtime_spec": copy.deepcopy(self.runtime_spec)}
        reference = "refs/oi/checkpoints/" + record["id"]
        pinned = self._git(self.authority, "rev-parse", "--verify", reference, check=False)
        if pinned and pinned != previous["sha"]:
            raise ValueError("Checkpoint revision pin changed")
        if not pinned:
            self._git(self.authority, "update-ref", reference, previous["sha"], "0" * len(previous["sha"]))
        with self.ledger.connect() as db:
            old = db.execute("SELECT data FROM environment_checkpoints WHERE id=?", (record["id"],)).fetchone()
            if old:
                existing = json.loads(old["data"])
                if existing["lane"] != lane or existing["sha"] != previous["sha"]:
                    raise ValueError("Checkpoint identity was reused")
                return existing
            db.execute("INSERT INTO environment_checkpoints VALUES (?,?,?,?)",
                       (record["id"], lane, previous["sha"], json.dumps(record)))
            self.ledger._event(db, "environment.checkpoint.recorded", "environments", {"actor": "controller", **record})
        return record

    def _remember_previous(self, state: dict, lane: str, previous: dict, observed: dict) -> None:
        if not previous.get("sha") or previous.get("deleted"):
            return
        descriptor = observed.get("previous_checkpoint")
        if descriptor is None and hasattr(self.runtime, "previous_checkpoint") and previous.get("deployment_id"):
            descriptor = self.runtime.previous_checkpoint(lane, previous["deployment_id"])
        self._checkpoint(lane, previous, descriptor, "replacement")

    def _checkpoints(self, lane: str) -> list[dict]:
        with self.ledger.connect() as db:
            records = [json.loads(row["data"]) for row in db.execute(
                "SELECT data FROM environment_checkpoints WHERE lane=?", (lane,))]
        return sorted([record for record in records if record.get("served") and (
            lane == "rapid-dev" or record.get("qualified"))], key=lambda item: item["created_at"], reverse=True)

    def _pending(self, lane: str) -> dict | None:
        with self.ledger.connect() as db:
            for row in db.execute("SELECT data FROM environment_actions WHERE lane=?", (lane,)):
                value = json.loads(row["data"])
                if value["status"] == "pending":
                    return value
        return None

    def _no_pending(self, lane: str) -> None:
        if self._pending(lane):
            raise ValueError("Finish or retry this lane's exact pending lifecycle action first")

    def _lifecycle_action(self, state: dict, lane: str, kind: str, expected_sha: str,
                          action_version: int | None, checkpoint_id: str | None = None) -> tuple[dict, bool]:
        if lane not in LANES:
            raise ValueError("Unknown environment lane")
        _sha(expected_sha)
        if type(action_version) is not int or action_version < 0:
            raise ValueError("Supply the observed lane action_version")
        current = state["lanes"][lane]
        with self.ledger.connect() as db:
            row = db.execute("SELECT data FROM environment_actions WHERE lane=? AND kind=? AND expected_version=?",
                             (lane, kind, action_version)).fetchone()
        if row:
            action = json.loads(row["data"])
            if action["expected_sha"] != expected_sha or (checkpoint_id is not None and action.get("checkpoint_id") != checkpoint_id):
                raise ValueError("Lifecycle request differs from its saved decision")
            if (action["status"] == "complete" and current.get("last_action_id") == action["id"]
                    and current.get("action_version", 0) == action["result_version"]):
                return action, True
        else:
            action = None
        if current.get("sha") != expected_sha or current.get("action_version", 0) != action_version:
            raise ValueError("Environment changed; review its current revision and action version")
        pending = self._pending(lane)
        if pending and (action is None or pending["id"] != action["id"]):
            raise ValueError("A different lifecycle action is pending for this lane")
        if action is None:
            action = {"id": uuid.uuid4().hex, "kind": kind, "lane": lane, "status": "pending",
                      "expected_sha": expected_sha, "expected_version": action_version,
                      "checkpoint_id": checkpoint_id, "created_at": time.time()}
            with self.ledger.connect() as db:
                db.execute("INSERT INTO environment_actions VALUES (?,?,?,?,?)",
                           (action["id"], lane, kind, action_version, json.dumps(action)))
                self.ledger._event(db, "environment." + kind + ".requested", "environments", {"actor": "owner", **action})
        return action, False

    def _finish_lifecycle(self, state: dict, action: dict, payload: dict) -> None:
        action = {**action, "status": "complete", "result_version": state["lanes"][action["lane"]]["action_version"],
                  "finished_at": time.time()}
        state["lanes"][action["lane"]]["last_action_id"] = action["id"]
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE environment_state SET data=? WHERE id=1", (json.dumps(state),))
            db.execute("UPDATE environment_actions SET data=? WHERE id=?", (json.dumps(action), action["id"]))
            self.ledger._event(db, "environment." + action["kind"] + ".completed", "environments",
                               {"actor": "controller", "action_id": action["id"], "lane": action["lane"], **payload})

    def delete(self, lane: str, expected_sha: str, confirmation: str,
               *, action_version: int | None = None) -> dict:
        """Quarantine exactly one observed owned deployment, retaining its recovery checkpoint."""
        if lane not in LANES or confirmation != lane:
            raise ValueError("Type the exact selected lane name to confirm its deployment and runtime-data removal")
        with self._operation():
            state = self._state()
            self._protection(state)
            current = state["lanes"][lane]
            if current.get("action_version", 0) == action_version:
                if current.get("deleted"):
                    raise ValueError("This deployment is already deleted")
                if not current.get("deployment_id"):
                    raise ValueError("Start this accepted revision once to establish owned deployment state before deleting it")
            if not hasattr(self.runtime, "delete_deployment"):
                raise ValueError("Runtime data ownership/removal is unavailable; no deployment was deleted")
            action, replay = self._lifecycle_action(state, lane, "delete", expected_sha, action_version)
            if replay:
                return self.snapshot()
            current = state["lanes"][lane]
            try:
                observed = self.runtime.snapshot().get(lane, {})
                if observed.get("sha") not in {None, expected_sha} or (
                        current.get("deployment_id") and observed.get("deployment_id") != current["deployment_id"]):
                    raise ValueError("Runtime deployment changed after the deletion review")
                removed = self.runtime.delete_deployment(lane, expected_sha, action["id"])
                if (not isinstance(removed, dict) or removed.get("status") != "deleted"
                        or removed.get("sha") != expected_sha or removed.get("data_quarantined") is not True):
                    raise ValueError("Runtime did not confirm recoverable removal of the selected deployment")
                checkpoint = self._checkpoint(lane, current, removed.get("checkpoint"), "delete")
                current.update(status="deleted", deleted=True, healthy=False, url=None, port=None,
                               action_version=action["expected_version"] + 1, deleted_checkpoint_id=checkpoint["id"],
                               error="", last_attempt={"sha": expected_sha, "passed": True, "action": "delete", "at": time.time()})
                state["last_error"] = ""
                self._finish_lifecycle(state, action, {"sha": expected_sha, "checkpoint_id": checkpoint["id"],
                    "mode": checkpoint["mode"], "protected_ref_unchanged": state["qualification_sha"]})
            except Exception as exc:
                self._failed(self._state(), lane, expected_sha, exc)
                raise
        return self.snapshot()

    def _restore_choice(self, state: dict, lane: str, checkpoint_id: str | None = None) -> dict:
        choices = self._checkpoints(lane)
        current = state["lanes"][lane]
        choices = [item for item in choices if current.get("deleted") or item.get("mode") != "revision_only"
                   or item["sha"] != current.get("sha")]
        if checkpoint_id is None:
            choices = [item for item in choices if current.get("deleted") or not current.get("deployment_id")
                       or item.get("deployment_id") != current.get("deployment_id")]
        else:
            choices = [item for item in choices if item["id"] == checkpoint_id]
        if not choices:
            raise ValueError("No eligible recorded healthy deployment checkpoint is available")
        return choices[0]

    def restore(self, lane: str, expected_sha: str, checkpoint_id: str | None = None,
                confirmation: str | None = None, *, action_version: int | None = None) -> dict:
        """Restore only this lane's served history; never publish new code or rewind qualification."""
        if lane not in LANES or (lane == "live" and confirmation != "live") or (
                confirmation is not None and confirmation != lane):
            raise ValueError("Live rollback requires the typed live confirmation; other confirmations must match their lane")
        with self._operation():
            state = self._state()
            self._protection(state)
            pending = self._pending(lane)
            if checkpoint_id is None and pending and pending["kind"] == "restore":
                checkpoint_id = pending["checkpoint_id"]
            if checkpoint_id is None and type(action_version) is int:
                with self.ledger.connect() as db:
                    previous = db.execute("SELECT data FROM environment_actions WHERE lane=? AND kind='restore' AND expected_version=?",
                                          (lane, action_version)).fetchone()
                if previous:
                    checkpoint_id = json.loads(previous["data"])["checkpoint_id"]
            target = self._restore_choice(state, lane, checkpoint_id)
            action, replay = self._lifecycle_action(state, lane, "restore", expected_sha, action_version, target["id"])
            if replay:
                return self.snapshot()
            try:
                if self._git(self.authority, "cat-file", "-t", target["sha"]) != "commit":
                    raise ValueError("Checkpoint commit is unavailable")
                if lane != "rapid-dev" and not target.get("qualified"):
                    raise ValueError("This checkpoint was never independently qualified")
                if lane != "rapid-dev" and self._git(self.authority, "merge-base", target["sha"], state["qualification_sha"]) != target["sha"]:
                    raise ValueError("Checkpoint is outside the protected qualification history")
                if target["mode"] == "state_and_revision":
                    if not hasattr(self.runtime, "restore_checkpoint"):
                        raise ValueError("Saved-state restoration is unavailable on this runtime")
                    observed = self.runtime.restore_checkpoint(lane, self.authority, target["sha"],
                        copy.deepcopy(self.runtime_spec), target["id"], action["id"],
                        expected_deployment_id=state["lanes"][lane].get("deployment_id"))
                else:
                    observed = self.runtime.start(lane, self.authority, target["sha"], copy.deepcopy(self.runtime_spec))
                if (not isinstance(observed, dict) or observed.get("sha") != target["sha"]
                        or observed.get("runtime_spec") != self.runtime_spec or observed.get("healthy") is not True):
                    raise ValueError("Restored deployment did not confirm its revision, recipe and health")
                self._accepted(state, lane, target["sha"], observed)
                row = state["lanes"][lane]
                row.update(action_version=action["expected_version"] + 1, qualified=target["qualified"],
                           last_restore={"checkpoint_id": target["id"], "sha": target["sha"], "mode": target["mode"],
                                         "at": time.time(), "kind": "rollback" if lane == "live" else "restore"})
                self._finish_lifecycle(state, action, {"sha": target["sha"], "previous_sha": expected_sha,
                    "checkpoint_id": target["id"], "mode": target["mode"],
                    "kind": "rollback" if lane == "live" else "restore",
                    "protected_ref_unchanged": state["qualification_sha"]})
            except Exception as exc:
                self._failed(self._state(), lane, expected_sha, exc)
                raise
        return self.snapshot()

    def _failed(self, state: dict, lane: str, sha: str | None, error: Exception, *, test: bool = False) -> None:
        message = str(error)[:600]
        state["last_error"] = message
        state["lanes"][lane].update(error=message, last_attempt={"sha": sha, "passed": False, "at": time.time()})
        if test:
            state["last_test_attempt"] = {"sha": sha, "passed": False, "error": message, "checks": [], "at": time.time()}
        self._save(state, "attempt.failed", {"lane": lane, "sha": sha, "error": message})

    def provision(self, branch: str = "candidate", *, candidate: Path | None = None) -> dict:
        """Bind an explicit candidate and start its selected named development ref."""
        with self._operation():
            state = self._state()
            self._no_pending("rapid-dev")
            if candidate is not None:
                self.candidate = Path(candidate)
            sha = None
            try:
                branch = _branch(branch)
                if not state["configured"] and branch == "candidate" and self.candidate is not None:
                    branch = self._default_branch(self.candidate)
                source, sha = self._source(state, branch)
                if not state["configured"]:
                    self._initialize_authority(source, state)
                    stat = source.stat()
                    state.update(configured=True, source={"path": str(source), "identity": [stat.st_dev, stat.st_ino]}, branch=branch)
                    self._save(state, "provisioned", {"branch": branch, "sha": sha, "runtime_spec": self.runtime_spec})
                self._import(source, sha, state)
                current_runtime = self.runtime.snapshot().get("rapid-dev", {})
                if (state["branch"] == branch and state["lanes"]["rapid-dev"]["sha"] == sha
                        and current_runtime.get("status") == "running" and current_runtime.get("sha") == sha
                        and current_runtime.get("runtime_spec") == self.runtime_spec and current_runtime.get("healthy") is True):
                    return self.snapshot()
                self.ledger.record("environment.start.requested", "environments", {"actor": "owner", "lane": "rapid-dev", "sha": sha})
                observed = self._runtime("rapid-dev", self.authority, sha)
                state["branch"] = branch
                self._accepted(state, "rapid-dev", sha, observed)
                self._save(state, "started", {"lane": "rapid-dev", "sha": sha, "branch": branch})
            except Exception as exc:
                self._failed(state, "rapid-dev", sha, exc)
                raise
        return self.snapshot()

    def test(self, expected_sha: str) -> dict:
        """Independently qualify one current development SHA, then CAS the protected ref."""
        with self._operation():
            state = self._state()
            self._no_pending("rapid-test")
            sha = _sha(expected_sha)
            started = False
            advanced = False
            previous = copy.deepcopy(state["lanes"]["rapid-test"])
            try:
                self._recover(state, sha)
                source, current = self._source(state)
                self._protection(state)
                if current != sha or state["lanes"]["rapid-dev"]["sha"] != sha:
                    raise ValueError("Development revision changed; start the current pinned branch before testing")
                if state["qualification_sha"] == sha and (state["last_test"] or {}).get("passed") is True:
                    return self._start_locked(state, "rapid-test", sha)
                self._import(source, sha, state)
                self.ledger.record("environment.test.requested", "environments", {"actor": "owner", "sha": sha})
                proof = self.qualify(sha, self.authority)
                if (not isinstance(proof, dict) or proof.get("passed") is not True or proof.get("sha") != sha
                        or not isinstance(proof.get("checks"), list) or not proof["checks"]):
                    raise ValueError("Independent qualification did not pass for the exact revision")
                if self._source(state)[1] != sha:
                    raise ValueError("Development ref changed during qualification")
                observed = self._runtime("rapid-test", self.authority, sha)
                started = True
                if self._source(state)[1] != sha:
                    raise ValueError("Development ref changed during runtime start")
                self._protection(state)
                old = state["qualification_sha"] or "0" * len(sha)
                self.ledger.record("environment.qualification.requested", "environments", {
                    "actor": "controller", "sha": sha, "previous_sha": state["qualification_sha"], "checks": proof["checks"]})
                state["transition"] = {"sha": sha, "previous_sha": state["qualification_sha"],
                                       "proof": copy.deepcopy(proof), "runtime": copy.deepcopy(observed),
                                       "runtime_spec": copy.deepcopy(self.runtime_spec)}
                self._save(state, "qualification.prepared", {"sha": sha, "previous_sha": state["qualification_sha"]})
                self._git(self.authority, "update-ref", QUALIFIED_REF, sha, old)
                advanced = True
                state["qualification_sha"] = sha
                self._accepted(state, "rapid-test", sha, observed)
                state["last_test"] = {**copy.deepcopy(proof), "passed": True, "sha": sha, "at": time.time()}
                state["last_test_attempt"] = copy.deepcopy(state["last_test"])
                state["transition"] = None
                self._save(state, "qualified", {"sha": sha, "previous_sha": None if set(old) == {"0"} else old,
                                                "checks": proof["checks"], "runtime_spec": self.runtime_spec})
            except Exception as exc:
                if started and not advanced:
                    self._restore("rapid-test", previous)
                if advanced:
                    state = self._state()
                self._failed(state, "rapid-test", sha, exc, test=True)
                raise
        return self.snapshot()

    def _recover(self, state: dict, expected_sha: str) -> None:
        """Reconcile only an explicit retry with a durably prepared Git CAS."""
        pending = state.get("transition")
        if not pending:
            return
        if pending.get("sha") != expected_sha or pending.get("runtime_spec") != self.runtime_spec:
            raise ValueError("Retry the exact pending qualification revision")
        proof = pending.get("proof", {})
        if proof.get("passed") is not True or proof.get("sha") != expected_sha or not proof.get("checks"):
            raise ValueError("Pending qualification lacks its independent proof")
        probe = copy.deepcopy(state)
        actual = self._authority_sha()
        probe["qualification_sha"] = actual
        probe["transition"] = None
        self._protection(probe)
        if actual == expected_sha:
            state["qualification_sha"] = expected_sha
            self._accepted(state, "rapid-test", expected_sha, pending["runtime"])
            state["last_test"] = {**proof, "sha": expected_sha, "passed": True, "at": time.time()}
            state["last_test_attempt"] = copy.deepcopy(state["last_test"])
        elif actual != pending.get("previous_sha"):
            raise ValueError("Protected qualification ref differs from the pending CAS")
        state["transition"] = None
        self._save(state, "qualification.reconciled", {"sha": expected_sha, "cas_applied": actual == expected_sha,
                                                       "runtime_replayed": False})

    def _restore(self, lane: str, previous: dict) -> None:
        try:
            if previous.get("status") == "running" and previous.get("sha"):
                self._runtime(lane, self.authority, previous["sha"])
            else:
                self.runtime.stop(lane)
        except Exception as exc:
            self.ledger.record("environment.restore.uncertain", "environments", {"actor": "controller", "lane": lane, "error": str(exc)[:600]})

    def promote(self, lane: str, expected_sha: str | None, confirmation: str | None = None) -> dict:
        """Promote only the current tested ref; live also needs that exact staged SHA."""
        if lane not in {"stage", "live"}:
            raise ValueError("Promotion target must be stage or live")
        with self._operation():
            state = self._state()
            sha = expected_sha
            try:
                sha = _sha(sha)
                self._protection(state)
                if sha != state["qualification_sha"] or state["lanes"]["rapid-test"]["sha"] != sha:
                    raise ValueError("Promote the exact currently qualified test revision")
                if lane == "live":
                    staged = self.runtime.snapshot().get("stage", {})
                    if (state["lanes"]["stage"]["sha"] != sha or confirmation != "live"
                            or staged.get("sha") != sha or staged.get("status") != "running"
                            or staged.get("healthy") is not True or staged.get("runtime_spec") != self.runtime_spec):
                        raise ValueError("Live requires the exact healthy running staged revision and typed confirmation live")
                return self._start_locked(state, lane, sha)
            except Exception as exc:
                self._failed(state, lane, sha, exc)
                raise

    def _start_locked(self, state: dict, lane: str, sha: str) -> dict:
        self._no_pending(lane)
        observed = self.runtime.snapshot().get(lane, {})
        if (state["lanes"][lane]["sha"] == sha and observed.get("status") == "running"
                and observed.get("sha") == sha and observed.get("runtime_spec") == self.runtime_spec
                and observed.get("healthy") is True and state["lanes"][lane].get("deployment_id")
                and observed.get("deployment_id") == state["lanes"][lane].get("deployment_id")):
            return self.snapshot()
        self.ledger.record("environment.start.requested", "environments", {"actor": "owner", "lane": lane, "sha": sha})
        result = self._runtime(lane, self.authority, sha)
        self._accepted(state, lane, sha, result)
        self._save(state, "started", {"lane": lane, "sha": sha, "runtime_spec": self.runtime_spec})
        return self.snapshot()

    def start(self, lane: str, expected_sha: str) -> dict:
        """Restart a previously accepted revision without silently promoting another."""
        if lane not in LANES:
            raise ValueError("Unknown environment lane")
        with self._operation():
            state = self._state()
            sha = _sha(expected_sha)
            try:
                self._protection(state)
                if state["lanes"][lane].get("deleted"):
                    raise ValueError("Use Restore or a gated new provision/promotion for a deleted deployment")
                if lane == "rapid-dev":
                    source, current = self._source(state)
                    if current != sha:
                        raise ValueError("Development branch changed")
                    self._import(source, sha, state)
                elif state["lanes"][lane]["sha"] != sha:
                    raise ValueError("Start only the lane's previously accepted revision")
                return self._start_locked(state, lane, sha)
            except Exception as exc:
                self._failed(state, lane, sha, exc)
                raise

    def stop(self, lane: str) -> dict:
        """Stop only this selected lane and retain its last accepted revision."""
        if lane not in LANES:
            raise ValueError("Unknown environment lane")
        with self._operation():
            state = self._state()
            self.ledger.record("environment.stop.requested", "environments", {"actor": "owner", "lane": lane})
            try:
                self.runtime.stop(lane)
                state["lanes"][lane].update(status="stopped", url=None, port=None, error="", healthy=False)
                self._save(state, "stopped", {"lane": lane, "sha": state["lanes"][lane]["sha"]})
            except Exception as exc:
                self._failed(state, lane, state["lanes"][lane]["sha"], exc)
                raise
        return self.snapshot()

    def snapshot(self) -> dict:
        """Read existing refs and runtime observations; never provision or launch."""
        state = self._state()
        branches: list[str] = []
        candidate_sha = None
        error = ""
        source = self.candidate or (Path(state["source"]["path"]) if state.get("source") else None)
        if source and source.is_dir():
            branches = self._git(source, "for-each-ref", "--format=%(refname:short)", "refs/heads", check=False).splitlines()
            selected = state["branch"] if state["configured"] else self._default_branch(source)
            value = self._git(source, "rev-parse", "--verify", "refs/heads/" + selected + "^{commit}", check=False)
            candidate_sha = value if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value) else None
        else:
            selected = state["branch"]
        if state["configured"]:
            try:
                self._protection(state)
            except (OSError, ValueError) as exc:
                error = str(exc)[:600]
        observed = self.runtime.snapshot()
        rows = []
        for name in LANES:
            row = copy.deepcopy(state["lanes"][name])
            live = observed.get(name, {})
            row["healthy"] = live.get("healthy") is True
            row["health_checked_at"] = live.get("health_checked_at")
            if live.get("status") == "running" and live.get("sha") == row["sha"]:
                row.update(status="running", url=live.get("url"), port=live.get("port", row.get("port")))
            elif row["status"] == "running":
                row.update(status="stopped", url=None, port=None)
            if live.get("status") == "running" and live.get("sha") != row["sha"]:
                row.update(status="uncertain", url=None, port=None, error="Runtime revision differs from the accepted lane")
            elif live.get("status") == "running" and live.get("healthy") is not True:
                row.update(status="unhealthy", url=None, port=None)
            row["action_version"] = int(row.get("action_version", 0))
            row["deleted"] = bool(row.get("deleted"))
            row["deployment_present"] = bool(row.get("sha")) and not row["deleted"] and live.get("status") != "deleted"
            pending = self._pending(name)
            row["pending_action"] = ({key: pending.get(key) for key in
                                      ("id", "kind", "expected_sha", "expected_version", "checkpoint_id")} if pending else None)
            if pending:
                row.update(status="deleting" if pending["kind"] == "delete" else "restoring", url=None, port=None)
            choices = self._checkpoints(name)
            row["checkpoints"] = [{key: item.get(key) for key in
                                   ("id", "sha", "created_at", "reason", "mode", "source_action_version")} for item in choices[:32]]
            try:
                choice = self._restore_choice(state, name)
            except ValueError:
                choice = None
            row.update(restore_available=choice is not None,
                       restore_sha=choice["sha"] if choice else None,
                       restore_checkpoint_id=choice["id"] if choice else None,
                       restore_mode=choice["mode"] if choice else None,
                       restore_checkpoint=next((item for item in row["checkpoints"] if choice and item["id"] == choice["id"]), None))
            rows.append(row)
        return {"configured": state["configured"], "default_branch": selected, "branches": branches,
                "candidate_sha": candidate_sha, "qualification_sha": self._authority_sha(),
                "runtime_spec": copy.deepcopy(state["runtime_spec"]), "lanes": rows,
                "last_test": state["last_test"], "last_test_attempt": state.get("last_test_attempt"),
                "transition_pending": bool(state.get("transition")), "last_error": error or state["last_error"],
                "authority_valid": state["configured"] and not error}

    def close(self) -> None:
        """Close this controller's runtime owner; never touch another service."""
        with self.lock:
            self._closed = True
            self.runtime.close()
