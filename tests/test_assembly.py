"""Independent checks for reviewed, local-only application assembly."""

import json
import os
import re
import select
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import urlopen

from orchestration_interface.assembly import Assembly
from orchestration_interface.ledger import Ledger


class AssemblyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir(mode=0o700)
        self.ledger = Ledger(self.root / "private-state")
        self.previous_cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(os.chdir, self.previous_cwd)
        self.assembly = Assembly(self.ledger, self.project)

    def test_environment_source_respects_existing_owner_directory(self):
        target = self.project / "environment-source"
        target.mkdir()
        marker = target / "owner.md"
        marker.write_text("owner")
        self.assertIsNone(self.assembly.environment_source())
        with self.assertRaisesRegex(ValueError, "unused directory"):
            self.assembly.environment_source(create=True)
        self.assertEqual(marker.read_text(), "owner")
        self.assertIsNone(self.ledger.get("environment_source"))
        self.assertIsNone(self.ledger.get("environment_seed_started"))

    def test_environment_source_verified_once_and_identity_is_pinned(self):
        candidate = self.assembly.environment_source(create=True)
        self.assertEqual(candidate, self.project / "environment-source" / "candidate")
        self.assertEqual(self.assembly.environment_source(create=True), candidate)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='environment.seed.verified'").fetchone()[0], 1)
        candidate.rename(candidate.with_name("original"))
        candidate.mkdir()
        with self.assertRaisesRegex(ValueError, "changed identity"):
            self.assembly.environment_source()

    def choose(self, key, value):
        self.assembly.choice(key, value, self.assembly.snapshot()["revision"])

    def review(self, access="Build locally", folder="rapid-dev"):
        if self.assembly.snapshot()["choices"]["access"] != access:
            self.choose("access", access)
        if self.assembly.snapshot()["choices"]["folder"] != folder:
            self.choose("folder", folder)
        self.assembly.review(self.assembly.snapshot()["revision"])
        plan = self.assembly.snapshot()["latest"]
        self.assertEqual(plan["status"], "reviewed")
        return plan

    def build(self, folder="rapid-dev"):
        plan = self.review(folder=folder)
        self.assembly.build(plan["id"])
        result = self.assembly.snapshot()["latest"]
        self.assertNotEqual(result["status"], "failed", result)
        self.assertIsInstance(result["result"], dict)
        return result

    def git(self, directory, *args):
        return subprocess.check_output(
            ["git", "-C", str(directory), *args], text=True,
            stderr=subprocess.STDOUT, timeout=10,
        ).strip()

    def assert_rejected_build(self, plan_id):
        try:
            self.assembly.build(plan_id)
        except (ValueError, RuntimeError):
            return
        plan = self.assembly.snapshot()["latest"]
        self.assertEqual(plan["status"], "failed", plan)

    def test_defaults_are_dormant_and_state_survives_reopening(self):
        initial = self.assembly.snapshot()
        self.assertEqual(initial["revision"], 0)
        # Generated installations inherit display choices and reset authority.
        public = Path(__file__).resolve().parents[1] / "orchestration_interface" / "preferences.json"
        expected = json.loads(public.read_text()) if public.exists() else {"theme": "Sage", "intent": "Develop"}
        self.assertEqual(initial["choices"], {
            "theme": expected["theme"], "intent": expected["intent"],
            "access": "Plan only", "folder": "rapid-dev",
        })
        self.assertIsNone(initial["latest"])
        self.assertEqual(list(self.project.iterdir()), [])
        self.assembly.open()
        self.choose("folder", "workbench")
        restored = Assembly(Ledger(self.ledger.directory), self.project).snapshot()
        self.assertEqual(restored["choices"]["folder"], "workbench")
        self.assertEqual(restored["revision"], self.assembly.snapshot()["revision"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_plan_only_never_materializes_a_build(self):
        plan = self.review(access="Plan only")
        self.assert_rejected_build(plan["id"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_review_freezes_and_records_the_template_and_exact_scope(self):
        self.choose("theme", "Violet")
        plan = self.review(folder="chosen-project")
        self.assertEqual(plan["project"], str(self.project / "chosen-project"))
        self.assertEqual(plan["choices"], self.assembly.snapshot()["choices"])
        self.assertRegex(plan["template_digest"], r"^[0-9a-f]{64}$")
        self.assembly.review(self.assembly.snapshot()["revision"])
        self.assertEqual(self.assembly.snapshot()["latest"], plan)
        events = [e for e in self.assembly.snapshot()["events"]
                  if e["kind"] == "assembly.plan.reviewed" and e["subject"] == plan["id"]]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["template_digest"], plan["template_digest"])
        self.assertEqual(events[0]["payload"]["choices"], plan["choices"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_stale_choice_and_review_are_rejected_without_overwriting(self):
        revision = self.assembly.snapshot()["revision"]
        self.choose("folder", "accepted")
        accepted = self.assembly.snapshot()
        for action in (
            lambda: self.assembly.choice("folder", "stale", revision),
            lambda: self.assembly.review(revision),
        ):
            with self.subTest(action=action), self.assertRaises((ValueError, RuntimeError)):
                action()
        current = self.assembly.snapshot()
        self.assertEqual(current["choices"], accepted["choices"])
        self.assertEqual(current["revision"], accepted["revision"])
        self.assertIsNone(current["latest"])

    def test_snapshot_mutation_cannot_grant_build_authority(self):
        plan = self.review(access="Plan only")
        plan["choices"]["access"] = "Build locally"
        snapshot = self.assembly.snapshot()
        snapshot["choices"]["access"] = "Build locally"
        self.assert_rejected_build(plan["id"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_new_preferences_cannot_redirect_an_already_reviewed_plan(self):
        plan = self.review(folder="approved")
        self.choose("folder", "unreviewed")
        try:
            self.assembly.build(plan["id"])
        except (ValueError, RuntimeError):
            pass
        self.assertFalse((self.project / "unreviewed").exists())
        latest = self.assembly.snapshot()["latest"]
        if latest and latest["id"] == plan["id"]:
            self.assertEqual(latest["choices"]["folder"], "approved")

    def test_later_access_choice_does_not_widen_an_old_plan(self):
        plan = self.review(access="Plan only")
        self.choose("access", "Build locally")
        self.assert_rejected_build(plan["id"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_unknown_choices_and_escaping_destinations_are_rejected(self):
        for key, value in (
            ("extra", "yes"), ("access", "All files"),
            ("folder", "../escape"), ("folder", str(self.root / "absolute")),
        ):
            with self.subTest(key=key, value=value):
                before = self.assembly.snapshot()
                with self.assertRaises((ValueError, RuntimeError)):
                    self.assembly.choice(key, value, before["revision"])
                self.assertEqual(self.assembly.snapshot()["choices"], before["choices"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_existing_destination_is_preserved(self):
        destination = self.project / "occupied"
        destination.mkdir()
        keeper = destination / "owner-work.txt"
        keeper.write_bytes(b"Existing owner work must survive.\n")
        original = keeper.read_bytes()
        try:
            plan = self.review(folder="occupied")
        except (ValueError, RuntimeError):
            pass
        else:
            self.assert_rejected_build(plan["id"])
        self.assertEqual(keeper.read_bytes(), original)
        self.assertEqual(sorted(p.name for p in destination.iterdir()), ["owner-work.txt"])

    def test_symlink_destination_cannot_write_outside_the_project(self):
        outside = self.root / "outside"
        outside.mkdir()
        marker = outside / "keep.txt"
        marker.write_bytes(b"Do not touch.\n")
        destination = self.project / "linked"
        destination.symlink_to(outside, target_is_directory=True)
        try:
            plan = self.review(folder="linked")
        except (ValueError, RuntimeError):
            pass
        else:
            self.assert_rejected_build(plan["id"])
        self.assertTrue(destination.is_symlink())
        self.assertEqual(marker.read_bytes(), b"Do not touch.\n")
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["keep.txt"])

    def test_replaced_project_identity_invalidates_the_old_approval(self):
        plan = self.review()
        original = self.root / "original-project"
        self.project.rename(original)
        self.project.mkdir(mode=0o700)
        self.assert_rejected_build(plan["id"])
        self.assertEqual(list(original.iterdir()), [])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_host_request_does_not_read_until_approved_and_reuse_does_not_reread(self):
        with patch("orchestration_interface.assembly.os.uname") as uname, patch(
            "orchestration_interface.assembly.os.cpu_count", return_value=2,
        ) as cpu_count:
            self.assembly.open()
            self.assembly.snapshot()
            self.review(access="Plan only")
            request = self.assembly.host_request()
            uname.assert_not_called()
            cpu_count.assert_not_called()

            def approved_system():
                events = [event for event in self.assembly.snapshot()["events"]
                          if event["subject"] == request["id"]]
                self.assertEqual(
                    [event["kind"] for event in reversed(events)],
                    ["assembly.host.requested", "assembly.host.approved"],
                )
                return SimpleNamespace(sysname="TestOS", machine="test-architecture")

            uname.side_effect = approved_system
            observed = self.assembly.host_read(request["id"])
            replay = self.assembly.host_read(request["id"])
            self.assertEqual(observed["observations"], {
                "os_family": "TestOS", "cpu_architecture": "test-architecture",
                "logical_cpus": 2,
            })
            self.assertEqual(replay["observations"], observed["observations"])
            self.assertEqual(replay["id"], observed["id"])
            uname.assert_called_once_with()
            cpu_count.assert_called_once_with()
        events = [event for event in self.assembly.snapshot()["events"]
                  if event["subject"] == request["id"]]
        self.assertEqual(len(events), 3)

    def test_unknown_expired_and_other_session_host_requests_do_not_read(self):
        with patch("orchestration_interface.assembly.os.uname") as uname, patch(
            "orchestration_interface.assembly.os.cpu_count",
        ) as cpu_count:
            for identifier in (None, "unknown-request"):
                with self.subTest(identifier=identifier), self.assertRaises((ValueError, RuntimeError)):
                    self.assembly.host_read(identifier)
            with patch("orchestration_interface.assembly.time.time", return_value=1000.0):
                expired = self.assembly.host_request()
            with patch("orchestration_interface.assembly.time.time",
                       return_value=expired["expires_at"]):
                with self.assertRaises((ValueError, RuntimeError)):
                    self.assembly.host_read(expired["id"])
            current = self.assembly.host_request()
            restarted = Assembly(Ledger(self.ledger.directory), self.project)
            with self.assertRaises((ValueError, RuntimeError)):
                restarted.host_read(current["id"])
            uname.assert_not_called()
            cpu_count.assert_not_called()
        self.assertFalse(any(event["kind"] == "assembly.host.approved"
                             for event in self.assembly.snapshot()["events"]))

    def test_failed_host_read_consumes_approval_without_an_automatic_retry(self):
        request = self.assembly.host_request()
        with patch("orchestration_interface.assembly.os.uname",
                   side_effect=OSError("Synthetic host-read failure")) as uname, patch(
            "orchestration_interface.assembly.os.cpu_count",
        ) as cpu_count:
            with self.assertRaises(OSError):
                self.assembly.host_read(request["id"])
            with self.assertRaises((ValueError, RuntimeError)):
                self.assembly.host_read(request["id"])
            uname.assert_called_once_with()
            cpu_count.assert_not_called()
        events = [event for event in self.assembly.snapshot()["events"]
                  if event["subject"] == request["id"]]
        self.assertEqual(
            [event["kind"] for event in reversed(events)],
            ["assembly.host.requested", "assembly.host.approved", "assembly.host.failed"],
        )

    def test_failed_seed_startup_gate_prevents_candidate_creation(self):
        plan = self.review()
        real_run = subprocess.run
        probe_calls = []

        def fail_probe(command, *args, **kwargs):
            if (len(command) >= 5 and command[:4] == [sys.executable, "-I", "-S", "-B"]
                    and Path(command[4]).name == "seed_probe.py"):
                probe_calls.append(command)
                return subprocess.CompletedProcess(
                    command, 1, stdout="", stderr="Synthetic isolated startup failure\n",
                )
            return real_run(command, *args, **kwargs)

        with patch("orchestration_interface.seed.subprocess.run", side_effect=fail_probe):
            result = self.assembly.build(plan["id"])
        self.assertEqual(result["status"], "failed")
        self.assertIn("startup", result["result"]["summary"].lower())
        self.assertEqual(len(probe_calls), 1)
        destination = Path(plan["project"])
        self.assertTrue((destination / "seed" / "start.py").is_file())
        self.assertFalse((destination / "candidate").exists())
        self.assertEqual(self.git(destination / "seed", "branch", "--list", "candidate"), "")
        events = [event for event in self.assembly.snapshot()["events"]
                  if event["subject"] == plan["id"]]
        self.assertFalse(any(event["kind"] == "assembly.startup.passed" for event in events))
        self.assertFalse(any(event["kind"] == "assembly.git.requested"
                             and event["payload"]["args"][0] == "worktree"
                             for event in events))

    def test_restart_marks_interrupted_build_uncertain_and_never_replays(self):
        plan = self.review()
        partial = Path(plan["project"]) / "seed" / "partial.txt"

        def interrupted(*args, **kwargs):
            partial.parent.mkdir(parents=True)
            partial.write_bytes(b"Retain the interrupted build.\n")
            raise KeyboardInterrupt("Synthetic controller interruption")

        with patch("orchestration_interface.assembly.seed.assemble", side_effect=interrupted) as assemble:
            with self.assertRaises(KeyboardInterrupt):
                self.assembly.build(plan["id"])
            assemble.assert_called_once()
        self.assertEqual(self.assembly.snapshot()["latest"]["status"], "building")
        with patch("orchestration_interface.assembly.seed.assemble") as assemble:
            restarted = Assembly(Ledger(self.ledger.directory), self.project)
            self.assertEqual(restarted.snapshot()["latest"]["status"], "uncertain")
            self.assertEqual(restarted.build(plan["id"])["status"], "uncertain")
            assemble.assert_not_called()
        self.assertEqual(partial.read_bytes(), b"Retain the interrupted build.\n")
        self.assertFalse((partial.parent.parent / "candidate").exists())
        events = [event for event in restarted.snapshot()["events"]
                  if event["subject"] == plan["id"]]
        self.assertEqual(sum(event["kind"] == "assembly.build.approved" for event in events), 1)
        self.assertEqual(sum(event["kind"] == "assembly.build.uncertain" for event in events), 1)

    def test_build_has_real_clean_linked_git_candidate_and_is_idempotent(self):
        # These deliberately untracked fixtures must never enter the template.
        (self.project / ".env").write_text("TEST_ONLY_DO_NOT_COPY=assembly-fixture\n")
        (self.project / "owner-notes.txt").write_text("PRIVATE_TEST_FIXTURE\n")
        plan = self.build()
        seed = Path(plan["result"]["seed"])
        candidate = Path(plan["result"]["candidate"])
        for directory in (seed, candidate):
            self.assertTrue(directory.is_absolute())
            self.assertTrue(directory.is_relative_to(self.project))
            self.assertTrue((directory / "start.py").is_file())
            self.assertFalse((directory / ".env").exists())
            self.assertFalse((directory / "owner-notes.txt").exists())
            self.assertFalse((directory / "ledger.sqlite3").exists())
            self.assertEqual(self.git(directory, "status", "--porcelain"), "")
        self.assertNotEqual(seed.resolve(), candidate.resolve())
        self.assertTrue((candidate / ".git").is_file())
        common = Path(self.git(candidate, "rev-parse", "--git-common-dir"))
        if not common.is_absolute():
            common = candidate / common
        self.assertEqual(common.resolve(), (seed / ".git").resolve())
        self.assertRegex(plan["template_digest"], r"^[0-9a-f]{64}$")
        before = self.git(seed, "worktree", "list", "--porcelain")
        files_before = {str(p.relative_to(self.project)): p.stat().st_mtime_ns
                        for p in self.project.rglob("*") if p.is_file()}
        self.assembly.build(plan["id"])
        again = self.assembly.snapshot()["latest"]
        self.assertEqual(again["id"], plan["id"])
        self.assertEqual(again["result"], plan["result"])
        self.assertEqual(self.git(seed, "worktree", "list", "--porcelain"), before)
        self.assertEqual(
            {str(p.relative_to(self.project)): p.stat().st_mtime_ns
             for p in self.project.rglob("*") if p.is_file()}, files_before,
        )

    def test_seed_serves_its_actual_ui_without_external_credentials(self):
        plan = self.build()
        seed = Path(plan["result"]["seed"])
        process = subprocess.Popen(
            [sys.executable, "-u", "start.py", "--port", "0"], cwd=seed,
            env={"PATH": os.defpath, "PYTHONUNBUFFERED": "1"},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True,
        )
        try:
            deadline = time.monotonic() + 8
            output = ""
            address = None
            while time.monotonic() < deadline:
                if select.select([process.stdout], [], [], 0.1)[0]:
                    output += process.stdout.readline()
                    match = re.search(r"http://(?:127\.0\.0\.1|localhost):\d+", output)
                    if match:
                        address = match.group(0)
                        break
                if process.poll() is not None:
                    break
            self.assertIsNotNone(address, output)
            with urlopen(address, timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.assertIn("text/html", response.headers.get("Content-Type", ""))
                self.assertIn("<html", response.read(200_000).decode().lower())
        finally:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            process.stdout.close()


if __name__ == "__main__":
    unittest.main()
