"""Real local Git transitions with independent runtime/qualification fixtures."""

import copy
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.environments import (
    DEFAULT_RUNTIME_SPEC, QUALIFIED_REF, Environments,
)
from orchestration_interface.ledger import Ledger


class RuntimeFixture:
    def __init__(self):
        self.lanes = {}
        self.calls = []
        self.qualification_calls = []
        self.fail_lanes = set()
        self.fail_qualification = False
        self.wrong_qualification_sha = False
        self.closed = False
        self.wait = None
        self.started = threading.Event()
        self.checkpoints = {}
        self.operations = {}

    def checkpoint(self, lane, row, identifier=None):
        identifier = identifier or uuid.uuid4().hex
        descriptor = {"id": identifier, "lane": lane, "sha": row["sha"],
                      "deployment_id": row["deployment_id"], "mode": "state_and_revision", "created_at": 1 + len(self.checkpoints)}
        self.checkpoints[identifier] = {"summary": descriptor, "state": copy.deepcopy(row)}
        return copy.deepcopy(descriptor)

    def previous_checkpoint(self, lane, deployment_id):
        matches = [value["summary"] for value in self.checkpoints.values()
                   if value["summary"]["lane"] == lane and value["summary"]["deployment_id"] == deployment_id]
        return copy.deepcopy(matches[-1]) if matches else None

    def qualify(self, sha, repo):
        self.qualification_calls.append((sha, repo))
        self.started.set()
        if self.wait:
            self.wait.wait(3)
        return {"sha": "f" * 40 if self.wrong_qualification_sha else sha,
                "passed": not self.fail_qualification, "checks": ["independent fixture HTTP health"],
                "mode": "test-fixture"}

    def start(self, lane, repo, sha, runtime_spec):
        self.calls.append(("start", lane, repo, sha, copy.deepcopy(runtime_spec)))
        if lane in self.fail_lanes:
            raise ValueError("Replacement qualification failed")
        previous = self.lanes.get(lane)
        checkpoint = self.checkpoint(lane, previous) if previous and previous.get("deployment_id") and previous.get("status") != "deleted" else None
        # Read exact committed bytes; deliberately never open worktree files.
        body = subprocess.check_output(["git", "-C", str(repo), "show", sha + ":app.txt"], text=True)
        row = {"status": "running", "healthy": True, "url": "http://127.0.0.1:" + str(41000 + len(self.calls)),
               "port": 41000 + len(self.calls), "sha": sha, "runtime_spec": copy.deepcopy(runtime_spec),
               "mode": "test-fixture", "body": body, "deployment_id": uuid.uuid4().hex,
               "brief": previous.get("brief", "") if previous and previous.get("sha") == sha and previous.get("status") != "deleted" else ""}
        self.lanes[lane] = row
        return {**copy.deepcopy(row), "previous_checkpoint": checkpoint}

    def delete_deployment(self, lane, sha, operation_id):
        if operation_id in self.operations:
            return copy.deepcopy(self.operations[operation_id])
        row = self.lanes[lane]
        if row["sha"] != sha or row.get("ownership_changed"):
            raise ValueError("Deployment ownership changed")
        self.calls.append(("delete", lane, sha))
        checkpoint = self.checkpoint(lane, row, operation_id)
        result = {"status": "deleted", "sha": sha, "data_quarantined": True,
                  "deployment_id": row["deployment_id"], "checkpoint": checkpoint}
        row.update(status="deleted", healthy=False, url=None, port=None, brief="")
        self.operations[operation_id] = result
        return copy.deepcopy(result)

    def restore_checkpoint(self, lane, repo, sha, spec, checkpoint_id, operation_id,
                           *, expected_deployment_id=None):
        if operation_id in self.operations:
            return copy.deepcopy(self.operations[operation_id])
        if lane in self.fail_lanes:
            raise ValueError("Restore health failed")
        if expected_deployment_id is not None and self.lanes[lane].get("deployment_id") != expected_deployment_id:
            raise ValueError("Attached deployment changed")
        saved = self.checkpoints[checkpoint_id]
        if saved["summary"]["lane"] != lane or saved["summary"]["sha"] != sha:
            raise ValueError("Wrong saved deployment")
        old = self.lanes.get(lane)
        previous = self.checkpoint(lane, old) if old and old.get("status") != "deleted" else None
        self.calls.append(("restore", lane, sha))
        row = copy.deepcopy(saved["state"])
        row.update(status="running", healthy=True, runtime_spec=copy.deepcopy(spec),
                   deployment_id=uuid.uuid4().hex, port=42000 + len(self.calls),
                   url="http://127.0.0.1:" + str(42000 + len(self.calls)))
        self.lanes[lane] = row
        result = {**copy.deepcopy(row), "previous_checkpoint": previous,
                  "restore_mode": "state_and_revision", "restored_checkpoint_id": checkpoint_id}
        self.operations[operation_id] = result
        return copy.deepcopy(result)

    def stop(self, lane):
        self.calls.append(("stop", lane))
        if lane in self.lanes:
            self.lanes[lane].update(status="stopped", healthy=False, url=None, port=None)
        return {"status": "stopped"}

    def snapshot(self):
        return copy.deepcopy(self.lanes)

    def close(self):
        self.closed = True
        for lane in self.lanes:
            self.lanes[lane].update(status="stopped", healthy=False, url=None, port=None)


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.addCleanup(self.temp.cleanup)
        self.source = self.root / "candidate"
        self.source.mkdir()
        self.git_env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
                        "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@localhost",
                        "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@localhost"}
        self.git("init", "--template=", "--initial-branch=candidate", ".")
        self.git("remote", "add", "origin", "https://example.invalid/original.git")
        self.first = self.commit("first committed version\n")
        self.original_config = (self.source / ".git/config").read_bytes()
        self.ledger = Ledger(self.root / "state")
        self.runtime = RuntimeFixture()
        self.manager = Environments(self.ledger, self.source, self.runtime, self.runtime.qualify)
        self.addCleanup(self.manager.close)

    def git(self, *args, repo=None, check=True):
        result = subprocess.run(["git", "-C", str(repo or self.source), *args], env=self.git_env,
                                capture_output=True, text=True, timeout=10)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip() if check else result

    def commit(self, text):
        (self.source / "app.txt").write_text(text)
        self.git("add", "app.txt")
        self.git("commit", "--no-gpg-sign", "-m", "Fixture change")
        return self.git("rev-parse", "HEAD")

    def qualified(self):
        self.manager.provision()
        self.manager.test(self.first)

    @staticmethod
    def lane(board, name):
        return next(row for row in board["lanes"] if row["name"] == name)

    def test_snapshot_never_provisions_changes_a_ref_or_starts_runtime(self):
        before = self.git("show-ref")
        for _ in range(3):
            board = self.manager.snapshot()
            self.assertFalse(board["configured"])
            self.assertEqual(board["default_branch"], "candidate")
            self.assertEqual(board["branches"], ["candidate"])
        self.assertEqual(self.git("show-ref"), before)
        self.assertFalse(self.manager.authority.exists())
        self.assertEqual(self.runtime.calls, [])

    def test_symbolic_head_default_and_dirty_files_never_reach_runtime(self):
        self.git("branch", "-m", "main")
        (self.source / "app.txt").write_text("UNCOMMITTED PRIVATE TEST FIXTURE\n")
        (self.source / "owner-notes.txt").write_text("Do not consume this worktree file")
        self.assertEqual(self.manager.snapshot()["default_branch"], "main")
        board = self.manager.provision()
        self.assertEqual(board["default_branch"], "main")
        self.assertEqual(self.runtime.lanes["rapid-dev"]["body"], "first committed version\n")
        self.assertEqual(self.runtime.calls[0][2], self.manager.authority)
        self.assertIn("UNCOMMITTED", (self.source / "app.txt").read_text())
        self.manager.test(self.first)
        self.assertEqual((self.source / ".git/config").read_bytes(), self.original_config.replace(b'candidate', b'main'))

    def test_real_qualification_protection_denies_push_force_and_delete(self):
        self.qualified()
        self.assertEqual(self.git("rev-parse", QUALIFIED_REF, repo=self.manager.authority), self.first)
        second = self.commit("second committed version\n")
        for refspec, extra in ((second + ":" + QUALIFIED_REF, []),
                               (second + ":" + QUALIFIED_REF, ["--force"]),
                               (":" + QUALIFIED_REF, [])):
            reply = self.git("push", *extra, str(self.manager.authority), refspec, check=False)
            self.assertNotEqual(reply.returncode, 0)
        self.assertEqual(self.git("rev-parse", QUALIFIED_REF, repo=self.manager.authority), self.first)
        self.assertEqual(self.git("config", "--get", "receive.denyNonFastForwards", repo=self.manager.authority), "true")
        self.assertEqual((self.source / ".git/config").read_bytes(), self.original_config)

    def test_same_runtime_recipe_and_test_stage_live_are_idempotent(self):
        self.qualified()
        count = len(self.runtime.calls)
        self.manager.test(self.first)
        self.assertEqual(len(self.runtime.qualification_calls), 1)
        self.assertEqual(len(self.runtime.calls), count)
        self.manager.promote("stage", self.first)
        self.manager.promote("stage", self.first)
        self.manager.promote("live", self.first, "live")
        count = len(self.runtime.calls)
        board = self.manager.promote("live", self.first, "live")
        self.assertEqual(len(self.runtime.calls), count)
        self.assertEqual(board["qualification_sha"], self.first)
        self.assertTrue(all(row["sha"] == self.first for row in board["lanes"]))
        self.assertTrue(all(call[-1] == DEFAULT_RUNTIME_SPEC for call in self.runtime.calls if call[0] == "start"))

    def test_live_needs_exact_running_healthy_stage_and_typed_confirmation(self):
        self.qualified()
        for sha in (None, "", self.first[:8]):
            with self.assertRaises(ValueError):
                self.manager.promote("stage", sha)
        with self.assertRaises(ValueError):
            self.manager.promote("live", self.first, "live")
        self.manager.promote("stage", self.first)
        with self.assertRaises(ValueError):
            self.manager.promote("live", self.first)
        self.manager.stop("stage")
        with self.assertRaises(ValueError):
            self.manager.promote("live", self.first, "live")
        self.manager.start("stage", self.first)
        self.runtime.lanes["stage"]["healthy"] = False
        with self.assertRaises(ValueError):
            self.manager.promote("live", self.first, "live")
        self.runtime.lanes["stage"]["healthy"] = True
        self.assertEqual(self.lane(self.manager.promote("live", self.first, "live"), "live")["sha"], self.first)

    def test_stale_development_sha_and_wrong_qualification_never_advance_authority(self):
        self.manager.provision()
        second = self.commit("second version\n")
        for sha in (self.first, second):
            with self.assertRaises(ValueError):
                self.manager.test(sha)
        self.assertEqual(self.runtime.qualification_calls, [])
        self.manager.start("rapid-dev", second)
        self.runtime.wrong_qualification_sha = True
        with self.assertRaises(ValueError):
            self.manager.test(second)
        self.assertIsNone(self.manager.snapshot()["qualification_sha"])

    def test_failed_test_retains_good_qualification_runtime_and_last_test(self):
        self.qualified()
        second = self.commit("second version\n")
        self.manager.start("rapid-dev", second)
        self.runtime.fail_qualification = True
        with self.assertRaises(ValueError):
            self.manager.test(second)
        board = self.manager.snapshot()
        self.assertEqual(board["qualification_sha"], self.first)
        self.assertEqual(board["last_test"]["sha"], self.first)
        self.assertTrue(board["last_test"]["passed"])
        self.assertEqual(board["last_test_attempt"]["sha"], second)
        self.assertFalse(board["last_test_attempt"]["passed"])
        self.assertEqual(self.lane(board, "rapid-test")["sha"], self.first)
        self.assertTrue(self.lane(board, "rapid-test")["healthy"])

    def test_failed_replacement_preserves_prior_stage_and_scoped_stop(self):
        self.qualified()
        self.manager.promote("stage", self.first)
        self.manager.promote("live", self.first, "live")
        previous_url = self.runtime.lanes["stage"]["url"]
        second = self.commit("second version\n")
        self.manager.start("rapid-dev", second)
        self.manager.test(second)
        self.runtime.fail_lanes.add("stage")
        with self.assertRaises(ValueError):
            self.manager.promote("stage", second)
        board = self.manager.snapshot()
        self.assertEqual(self.lane(board, "stage")["sha"], self.first)
        self.assertEqual(self.lane(board, "stage")["url"], previous_url)
        self.assertTrue(self.lane(board, "stage")["error"])
        self.manager.stop("rapid-dev")
        board = self.manager.snapshot()
        self.assertEqual(self.lane(board, "rapid-dev")["status"], "stopped")
        self.assertEqual(self.lane(board, "live")["status"], "running")

    def test_new_descendant_branch_qualifies_but_local_rewind_is_not_authority(self):
        self.qualified()
        second = self.commit("new branch version\n")
        self.git("branch", "work/reviewed-change", second)
        self.manager.provision("work/reviewed-change")
        self.manager.test(second)
        self.git("update-ref", "refs/heads/work/reviewed-change", self.first)
        with self.assertRaises(ValueError):
            self.manager.provision("work/reviewed-change")
        with self.assertRaises(ValueError):
            self.manager.promote("stage", self.first)
        self.assertEqual(self.lane(self.manager.promote("stage", second), "stage")["sha"], second)

    def test_bypassed_bare_ref_edit_and_hook_tampering_fail_closed(self):
        self.qualified()
        second = self.commit("unqualified version\n")
        self.manager.start("rapid-dev", second)
        self.git("update-ref", QUALIFIED_REF, second, repo=self.manager.authority)
        self.assertFalse(self.manager.snapshot()["authority_valid"])
        with self.assertRaises(ValueError):
            self.manager.promote("stage", second)
        self.git("update-ref", QUALIFIED_REF, self.first, repo=self.manager.authority)
        (self.manager.authority / "hooks/pre-receive").write_text("#!/bin/sh\nexit 0\n")
        with self.assertRaises(ValueError):
            self.manager.test(second)

    def test_compare_and_swap_survives_database_finalization_failure_without_retesting(self):
        self.manager.provision()
        original = self.manager._save

        def fail_completion(state, kind, payload):
            if kind == "qualified":
                raise RuntimeError("Simulated database completion loss")
            return original(state, kind, payload)

        with patch.object(self.manager, "_save", side_effect=fail_completion):
            with self.assertRaises(RuntimeError):
                self.manager.test(self.first)
        self.assertEqual(self.manager.snapshot()["qualification_sha"], self.first)
        self.assertTrue(self.manager.snapshot()["transition_pending"])
        count = len(self.runtime.calls)
        board = self.manager.test(self.first)
        self.assertFalse(board["transition_pending"])
        self.assertTrue(board["authority_valid"])
        self.assertEqual(len(self.runtime.qualification_calls), 1)
        self.assertEqual(len(self.runtime.calls), count)

    def test_duplicate_concurrent_tests_use_one_trusted_qualification(self):
        self.manager.provision()
        other = Environments(self.ledger, self.source, self.runtime, self.runtime.qualify)
        self.runtime.wait = threading.Event()
        errors = []

        def test(manager):
            try:
                manager.test(self.first)
            except Exception as exc:
                errors.append(exc)

        one = threading.Thread(target=test, args=(self.manager,))
        two = threading.Thread(target=test, args=(other,))
        one.start()
        self.assertTrue(self.runtime.started.wait(2))
        two.start()
        self.runtime.wait.set()
        one.join(5)
        two.join(5)
        self.assertFalse(one.is_alive() or two.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(self.runtime.qualification_calls), 1)
        self.assertEqual(sum(c[:2] == ("start", "rapid-test") for c in self.runtime.calls), 1)

    def test_delete_is_precise_recoverable_and_old_delete_cannot_remove_restored_same_sha(self):
        self.qualified()
        self.manager.promote("stage", self.first)
        self.manager.promote("live", self.first, "live")
        self.runtime.lanes["stage"]["brief"] = "Meaningful staged project brief"
        before = self.manager.snapshot()
        row = self.lane(before, "stage")
        for sha, version, confirmation in ((self.first, row["action_version"], "live"),
                                           (self.first, None, "stage"), ("f" * 40, row["action_version"], "stage")):
            with self.assertRaises(ValueError):
                self.manager.delete("stage", sha, confirmation, action_version=version)
        removed = self.manager.delete("stage", self.first, "stage", action_version=row["action_version"])
        deleted = self.lane(removed, "stage")
        self.assertTrue(deleted["deleted"] and deleted["restore_available"])
        self.assertEqual(deleted["restore_mode"], "state_and_revision")
        self.assertEqual(self.lane(removed, "live")["status"], "running")
        calls = len(self.runtime.calls)
        self.manager.delete("stage", self.first, "stage", action_version=row["action_version"])
        self.assertEqual(len(self.runtime.calls), calls)
        restored = self.manager.restore("stage", self.first, action_version=deleted["action_version"])
        self.assertEqual(self.runtime.lanes["stage"]["brief"], "Meaningful staged project brief")
        self.assertFalse(self.lane(restored, "stage")["deleted"])
        self.assertEqual(self.lane(restored, "stage")["action_version"], row["action_version"] + 2)
        with self.assertRaises(ValueError):
            self.manager.delete("stage", self.first, "stage", action_version=row["action_version"])
        self.assertEqual(self.git("rev-parse", QUALIFIED_REF, repo=self.manager.authority), self.first)
        self.assertEqual((self.source / ".git/config").read_bytes(), self.original_config)

    def test_live_restore_is_served_history_rollback_not_new_publication(self):
        self.qualified()
        self.manager.promote("stage", self.first)
        self.manager.promote("live", self.first, "live")
        self.runtime.lanes["live"]["brief"] = "Earlier proven live value"
        second = self.commit("Second qualified code\n")
        self.manager.start("rapid-dev", second)
        self.manager.test(second)
        self.manager.promote("stage", second)
        self.manager.promote("live", second, "live")
        row = self.lane(self.manager.snapshot(), "live")
        self.assertEqual(row["restore_sha"], self.first)
        with self.assertRaises(ValueError):
            self.manager.restore("live", second, row["restore_checkpoint_id"], action_version=row["action_version"])
        restored = self.manager.restore("live", second, row["restore_checkpoint_id"], "live", action_version=row["action_version"])
        self.assertEqual(self.lane(restored, "live")["sha"], self.first)
        self.assertEqual(self.runtime.lanes["live"]["brief"], "Earlier proven live value")
        self.assertEqual(self.lane(restored, "stage")["sha"], second)
        self.assertEqual(restored["qualification_sha"], second)
        self.assertEqual(self.lane(restored, "live")["last_restore"]["kind"], "rollback")
        with self.assertRaises(ValueError):
            self.manager.promote("live", self.first, "live")
        self.manager.promote("live", second, "live")

    def test_lifecycle_receipt_loss_replays_once_and_checkpoint_records_are_immutable(self):
        self.qualified()
        row = self.lane(self.manager.snapshot(), "rapid-dev")
        with patch.object(self.manager, "_finish_lifecycle", side_effect=RuntimeError("Receipt interruption")):
            with self.assertRaises(RuntimeError):
                self.manager.delete("rapid-dev", self.first, "rapid-dev", action_version=row["action_version"])
        other = Environments(self.ledger, self.source, self.runtime, self.runtime.qualify)
        completed = other.delete("rapid-dev", self.first, "rapid-dev", action_version=row["action_version"])
        self.assertEqual(sum(call[0] == "delete" for call in self.runtime.calls), 1)
        deleted = self.lane(completed, "rapid-dev")
        with patch.object(other, "_finish_lifecycle", side_effect=RuntimeError("Restore receipt interruption")):
            with self.assertRaises(RuntimeError):
                other.restore("rapid-dev", self.first, action_version=deleted["action_version"])
        result = other.restore("rapid-dev", self.first, action_version=deleted["action_version"])
        self.assertEqual(sum(call[0] == "restore" for call in self.runtime.calls), 1)
        self.assertIsNone(self.lane(result, "rapid-dev")["pending_action"])
        with self.ledger.connect() as db:
            identifier = db.execute("SELECT id FROM environment_checkpoints LIMIT 1").fetchone()[0]
            with self.assertRaises(Exception):
                db.execute("DELETE FROM environment_checkpoints WHERE id=?", (identifier,))

    def test_migrated_receipt_acquires_owned_state_on_start_and_delete_is_then_available(self):
        self.qualified()
        self.manager.promote("stage", self.first)
        state = self.manager._state()
        state["lanes"]["stage"].pop("deployment_id")
        state["lanes"]["stage"].pop("action_version")
        self.manager._save(state, "test.migration.fixture", {})
        self.runtime.lanes["stage"].pop("deployment_id")
        self.runtime.lanes["stage"].update(status="uncertain", healthy=False)
        with self.assertRaises(ValueError):
            self.manager.delete("stage", self.first, "stage", action_version=0)
        self.assertIsNone(self.manager._pending("stage"))
        started = self.manager.start("stage", self.first)
        row = self.lane(started, "stage")
        self.assertTrue(row["deployment_id"])
        self.assertEqual(row["action_version"], 1)
        self.assertFalse(row["restore_available"])
        self.assertTrue(self.lane(self.manager.delete("stage", self.first, "stage", action_version=1), "stage")["restore_available"])

    def test_restore_cannot_cross_lanes_or_overwrite_unreviewed_runtime_identity(self):
        self.qualified()
        self.manager.promote("stage", self.first)
        dev = self.lane(self.manager.snapshot(), "rapid-dev")
        deleted = self.manager.delete("rapid-dev", self.first, "rapid-dev", action_version=dev["action_version"])
        dev = self.lane(deleted, "rapid-dev")
        stage = self.lane(deleted, "stage")
        with self.assertRaises(ValueError):
            self.manager.restore("stage", self.first, dev["restore_checkpoint_id"], action_version=stage["action_version"])
        self.runtime.lanes["rapid-dev"]["deployment_id"] = uuid.uuid4().hex
        with self.assertRaises(ValueError):
            self.manager.restore("rapid-dev", self.first, dev["restore_checkpoint_id"], action_version=dev["action_version"])


@unittest.skipUnless(shutil.which("bwrap", path=os.defpath), "bubblewrap unavailable")
class IsolatedRestoreTests(unittest.TestCase):
    def test_real_private_brief_and_conversation_survive_delete_restore(self):
        from orchestration_interface.environment_host import EnvironmentHost
        from orchestration_interface.seed import sources

        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            source = root / "candidate"
            source.mkdir(mode=0o700)
            for name, body in sources().items():
                if name.startswith("orchestration_interface/"):
                    target = source / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(body)
            git_env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                       "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@localhost",
                       "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@localhost"}
            def git(*args):
                return subprocess.check_output(["git", "-C", str(source), *args], env=git_env, stderr=subprocess.DEVNULL, text=True).strip()
            git("init", "--template=", "--initial-branch=candidate", ".")
            git("add", "orchestration_interface")
            git("commit", "--no-gpg-sign", "-m", "Isolated public restore fixture")
            sha = git("rev-parse", "HEAD")
            ledger = Ledger(root / "controller-state")
            host = EnvironmentHost(root / "host", "http://127.0.0.1:45678")
            manager = Environments(ledger, source, host, host.qualify)
            try:
                board = manager.provision()
                row = next(item for item in board["lanes"] if item["name"] == "rapid-dev")
                def request(port, path, payload=None, token=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
                    try:
                        headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:" + str(port)}
                        if token:
                            headers["X-OI-Token"] = token
                        conn.request("POST" if payload is not None else "GET", path,
                                     json.dumps(payload).encode() if payload is not None else None, headers)
                        response = conn.getresponse()
                        return response.status, response.read()
                    finally:
                        conn.close()
                page = request(row["port"], "/")[1]
                token = re.search(rb'<meta name="oi-token" content="([^"]+)"', page)[1].decode()
                brief = "Preserve the workshop lighting experiment and its next camera test."
                chat = "Remember: compare the warm key light with the previous neutral reference."
                self.assertEqual(request(row["port"], "/api/project/brief", {"text": brief}, token)[0], 200)
                self.assertEqual(request(row["port"], "/api/chat", {"text": chat}, token)[0], 202)
                removed = manager.delete("rapid-dev", sha, "rapid-dev", action_version=row["action_version"])
                deleted = next(item for item in removed["lanes"] if item["name"] == "rapid-dev")
                self.assertTrue(deleted["deleted"])
                restored = manager.restore("rapid-dev", sha, deleted["restore_checkpoint_id"],
                                           action_version=deleted["action_version"])
                row = next(item for item in restored["lanes"] if item["name"] == "rapid-dev")
                self.assertEqual(row["restore_mode"], "state_and_revision")
                setup = json.loads(request(row["port"], "/api/assembly")[1])
                state = json.loads(request(row["port"], "/api/state")[1])
                self.assertEqual(setup["brief"], brief)
                self.assertTrue(any(item["role"] == "user" and item["text"] == chat for item in state["messages"]))
                self.assertEqual(request(row["port"], "/api/coordination")[0], 200)
                self.assertEqual(git("rev-parse", "HEAD"), sha)
            finally:
                manager.close()


if __name__ == "__main__":
    unittest.main()
