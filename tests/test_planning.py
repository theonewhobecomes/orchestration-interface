"""Project-local observation and scheduling checks; no provider or external writes."""

import copy
import json
import os
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.planning import ANALYSIS_SCOPE, Planning


def observations(review, deadline):
    """Small typed observations used only at the unit-test boundary."""
    yield "host", {"os_family": "TestOS", "cpu_architecture": "test", "kernel_release": "test",
                   "logical_cpus": 2, "memory_available_bytes": 1000, "memory_total_bytes": 2000,
                   "memory_source": "fixture", "project_disk_free_bytes": 3000}, "verified"
    yield "toolchain", {"python": {"present": True, "version": "3.11.0", "implementation": "cpython"},
                        "git": {"present": True, "version": "git version fixture"}}, "verified"
    yield "project_git", {"project": {"repository": False, "status": "not_repository"},
                          "candidate_links_seed": None}, "verified"
    yield "role_catalog", {"roles_count": 2, "teams_count": 2, "catalog_digest": "f" * 64,
        "roles": [{"id": "builder", "team_id": "implementation", "state": "pilot", "capabilities": ["return_structured_text"]},
                  {"id": "decomposition.calendar_specialist", "team_id": "decomposition", "state": "future", "capabilities": ["propose_scoped_work"]}]}, "verified"
    yield "services", {"observation_basis": "local_controller_records", "controller": "configured",
        "director": "not_observed", "workflow": "idle_record", "rollcall": "not_initialized",
        "calendar": "controller_single_writer"}, "verified"
    yield "delivery", {lane: {"bound": False, "project_id": None, "branch": None,
                              "qualification": "not_checked"} for lane in ("system", "target")}, "verified"


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.ledger = Ledger(self.root / "state")
        self.planning = Planning(self.ledger, self.project)

    def baseline(self):
        with patch.object(self.planning, "_capture", side_effect=observations):
            return self.planning.approve(self.planning.review()["id"])

    def save_run(self, status="completed", changes=None):
        baseline = self.baseline()
        context = self.planning.context(baseline["id"], "2027-01")
        evidence = context["evidence"][0]["id"]

        def finding(title):
            return {"summary": "Evidence suggests a bounded next action", "evidence_ids": [evidence],
                "milestones": [{"title": title, "due_date": "2027-01-10", "kind": "verified",
                    "evidence_ids": [evidence], "next_action": "Prepare an isolated acceptance check"}]}

        roles = [{"id": "builder", "name": "Component builder", "status": "verified", "check": "native_reply",
                  "finding": finding("Check the proposed component")},
                 {"id": "decomposition.calendar_specialist", "name": "Calendar specialist", "status": "verified",
                  "check": "native_reply", "finding": finding("Review the proposed schedule"),
                  "calendar": {"groups": [{"title": "Acceptance first", "priority": 1,
                      "milestone_refs": [{"role_id": "builder", "milestone_index": 0}]}]}}]
        run = {"id": "native-run-" + str(time.monotonic_ns()), "status": status,
               "planning_context": context, "roles": roles, "finished_at": time.time()}
        if changes:
            changes(run)
        with self.ledger.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS roll_call_runs (id TEXT PRIMARY KEY,plan_id TEXT UNIQUE,status TEXT,created REAL,data TEXT)")
            db.execute("INSERT INTO roll_call_runs VALUES (?,?,?,?,?)", (
                run["id"], run["id"], run["status"], time.time(), json.dumps(run)))
        return run

    def setup_plan(self, planning=None, project=None, output_root=None, changes=None):
        planning, project = planning or self.planning, project or self.project
        output_root = output_root or project
        target = output_root / "next-project"
        for label in ("seed", "candidate"):
            (target / label).mkdir(parents=True, exist_ok=True)
        bound_stat, output_stat = project.stat(), output_root.stat()
        plan = {"id": "setup-plan", "choices": {"access": "Full send", "folder": "next-project"},
                "bound_project": str(project), "bound_identity": [bound_stat.st_dev, bound_stat.st_ino],
                "project": str(target), "identity": [output_stat.st_dev, output_stat.st_ino],
                "analysis_scope": copy.deepcopy(ANALYSIS_SCOPE), "full_send": {"operational_analysis": True}}
        if changes:
            changes(plan)
        with planning.ledger.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS assembly_plans(id TEXT PRIMARY KEY,data TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS assembly_builds(id TEXT PRIMARY KEY,status TEXT,result TEXT)")
            db.execute("INSERT INTO assembly_plans VALUES (?,?)", (plan["id"], json.dumps(plan)))
            db.execute("INSERT INTO assembly_builds VALUES (?,'verified',?)", (
                plan["id"], json.dumps({label: str(target / label) for label in ("seed", "candidate")})))
        return plan

    def test_review_and_read_endpoints_never_inspect_before_owner_approval(self):
        with patch.object(self.planning, "_capture", side_effect=AssertionError("No approval")), patch(
            "orchestration_interface.planning.os.uname", side_effect=AssertionError("No host reads"),
        ), patch("orchestration_interface.planning.subprocess.run") as command:
            review = self.planning.review()
            self.assertEqual(review["status"], "reviewed")
            self.assertEqual(review["analysis_scope"], ANALYSIS_SCOPE)
            self.assertIsNone(self.planning.snapshot()["baseline"])
            self.assertEqual(self.planning.calendar()["items"], [])
            with self.assertRaises(ValueError):
                self.planning.approve("unknown")
            command.assert_not_called()

    def test_approval_has_stable_evidence_and_never_repeats_inspection(self):
        review = self.planning.review()
        with patch.object(self.planning, "_capture", side_effect=observations) as capture:
            baseline = self.planning.approve(review["id"])
            repeated = self.planning.approve(review["id"])
            capture.assert_called_once()
        self.assertEqual(baseline, repeated)
        self.assertEqual(baseline["status"], "verified")
        self.assertEqual(baseline["counts"]["evidence"], 6)
        self.assertEqual(baseline["counts"]["roles"], 2)
        self.assertEqual(len({e["id"] for e in baseline["evidence"]}), 6)
        self.assertEqual(self.planning.context(baseline["id"])["baseline_id"], baseline["id"])

    def test_replaced_project_and_cross_project_ledger_are_rejected(self):
        review = self.planning.review()
        self.project.rename(self.root / "original")
        self.project.mkdir()
        with patch.object(self.planning, "_capture") as capture:
            result = self.planning.approve(review["id"])
            self.assertEqual(result["status"], "failed")
            capture.assert_not_called()
        other = self.root / "other"
        other.mkdir()
        with self.assertRaises(ValueError):
            Planning(self.ledger, other)

    def test_readers_see_partial_progress_and_repeated_approval_does_not_fork(self):
        entered, release = threading.Event(), threading.Event()
        review = self.planning.review()

        def slow_capture(*args):
            iterator = observations(*args)
            yield next(iterator)
            entered.set()
            release.wait(3)
            yield from iterator

        with patch.object(self.planning, "_capture", side_effect=slow_capture) as capture:
            worker = threading.Thread(target=self.planning.approve, args=(review["id"],))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                snapshot = self.planning.snapshot()
                self.assertEqual(snapshot["active"]["status"], "inspecting")
                self.assertEqual(len(snapshot["baseline"]["evidence"]), 1)
                self.assertEqual(self.planning.approve(review["id"])["status"], "inspecting")
                self.assertEqual(self.planning.calendar()["items"], [])
                capture.assert_called_once()
            finally:
                release.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())

    def test_restart_preserves_partial_evidence_without_replaying(self):
        review = self.planning.review()
        value = {"id": "interrupted", "review_id": review["id"], "status": "inspecting", "counts": {}}
        with self.ledger.connect() as db:
            db.execute("INSERT INTO planning_baselines VALUES (?,?,?,?,?)", (
                value["id"], review["id"], "inspecting", time.time(), json.dumps(value)))
        with patch.object(Planning, "_capture", side_effect=AssertionError("No replay")):
            reopened = Planning(self.ledger, self.project)
            self.assertEqual(reopened.approve(review["id"])["status"], "uncertain")
            self.assertIsNone(reopened.snapshot()["active"])

    def test_actual_read_only_git_metadata_and_toolchain_are_recorded(self):
        for args in (("init", "--initial-branch=fixture", "."), ("add", "note.txt"),
                     ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "Fixture")):
            if args[0] == "add":
                (self.project / "note.txt").write_text("Tracked fixture\n")
            subprocess.run(["git", *args], cwd=self.project, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        before = (self.project / ".git/index").stat().st_mtime_ns
        (self.project / "note.txt").write_text("Changed tracked fixture\n")
        baseline = self.planning.approve(self.planning.review()["id"])
        self.assertIn(baseline["status"], {"verified", "warning"}, baseline)
        facts = {e["kind"]: e["facts"] for e in baseline["evidence"]}
        self.assertTrue(facts["project_git"]["project"]["root_matches"])
        self.assertTrue(facts["project_git"]["project"]["worktree_registered"])
        self.assertTrue(facts["project_git"]["project"]["tracked_dirty"])
        self.assertEqual(facts["project_git"]["project"]["tracked_changed_count"], 1)
        self.assertGreater(facts["host"]["project_disk_free_bytes"], 0)
        self.assertTrue(facts["toolchain"]["python"]["present"])
        self.assertEqual((self.project / ".git/index").stat().st_mtime_ns, before)
        self.assertLess(len(json.dumps(self.planning.context()).encode()), 40000)
        from orchestration_interface.rollcall import _planning_context
        self.assertEqual(_planning_context(self.planning.context()), self.planning.context())

    def test_git_commands_are_fixed_sanitized_and_non_shell(self):
        command_calls = []

        def git(command, **kwargs):
            command_calls.append((command, kwargs))
            values = {"--version": "git version fixture", "--show-toplevel": str(self.project),
                      "--verify": "a" * 40, "--abbrev-ref": "fixture", "--git-common-dir": ".git"}
            output = next((value for key, value in values.items() if key in command), "")
            if "worktree" in command:
                output = "worktree " + str(self.project) + "\nHEAD " + "a" * 40 + "\nbranch refs/heads/fixture\n"
            return SimpleNamespace(returncode=0, stdout=output)

        with patch("orchestration_interface.planning.subprocess.run", side_effect=git), patch(
            "orchestration_interface.planning.shutil.which", return_value="/usr/bin/git",
        ):
            self.planning.approve(self.planning.review()["id"])
        self.assertTrue(command_calls)
        for command, options in command_calls:
            self.assertIs(options["shell"], False)
            self.assertEqual(options["cwd"], self.project)
            self.assertLessEqual(options["timeout"], 2)
            self.assertEqual(options["env"]["GIT_CONFIG_GLOBAL"], os.devnull)
            self.assertEqual(options["env"]["GIT_OPTIONAL_LOCKS"], "0")
            self.assertIn("core.fsmonitor=false", command)
            self.assertFalse(any(word in command for word in ("fetch", "push", "config", "log", "show")))

    def test_verified_setup_requires_exact_new_scope_and_inspects_both_targets(self):
        plan = self.setup_plan()
        with patch.object(self.planning, "_capture", side_effect=observations) as capture:
            baseline = self.planning.approve_for_setup(plan["id"])
            target_paths = capture.call_args.args[0]["targets"]
            self.assertEqual(set(target_paths), {"seed", "candidate"})
            self.assertEqual(baseline["status"], "verified")
        for key, value in (("analysis_scope", None), ("full_send", {"operational_analysis": False})):
            with self.subTest(key=key), self.ledger.connect() as db:
                changed = {**plan, key: value}
                db.execute("UPDATE assembly_plans SET data=? WHERE id=?", (json.dumps(changed), plan["id"]))
            with patch.object(self.planning, "_capture") as capture, self.assertRaises(ValueError):
                self.planning.approve_for_setup(plan["id"])
            capture.assert_not_called()

    def test_generated_candidate_uses_only_exact_approved_sibling_outputs(self):
        parent = self.root / "generated"
        candidate = parent / "candidate"
        package = candidate / "orchestration_interface"
        package.mkdir(parents=True)
        (package / "preferences.json").write_text("{}")
        planning = Planning(Ledger(self.root / "generated-state"), candidate)
        plan = self.setup_plan(planning, candidate, parent)
        with patch.object(planning, "_capture", side_effect=observations):
            self.assertEqual(planning.approve_for_setup(plan["id"])["status"], "verified")
        with planning.ledger.connect() as db:
            output = json.loads(db.execute("SELECT result FROM assembly_builds").fetchone()[0])
            output["candidate"] = str(candidate)
            changed = {**plan, "id": "substituted-plan"}
            db.execute("INSERT INTO assembly_plans VALUES (?,?)", (changed["id"], json.dumps(changed)))
            db.execute("INSERT INTO assembly_builds VALUES (?,'verified',?)", (changed["id"], json.dumps(output)))
        # A fresh inspection authority may never substitute the original running candidate.
        with self.assertRaises(ValueError):
            planning.approve_for_setup(changed["id"])

    def test_calendar_records_native_proposals_with_evidence_and_exact_month_filter(self):
        run = self.save_run()
        self.planning.record_findings(run["id"], run["roles"])
        first = self.planning.calendar("2027-01")
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(all(item["proposed"] and item["status"] == "proposed" for item in first["items"]))
        self.assertTrue(all(item["requested_kind"] == "verified" for item in first["items"]))
        builder = next(item for item in first["items"] if item["role_id"] == "builder")
        self.assertEqual((builder["group"], builder["priority"]), ("Acceptance first", 1))
        self.assertEqual(self.planning.calendar("2027-02")["items"], [])
        self.assertEqual(len(self.planning.findings(run["id"])), 2)
        self.planning.record_findings(run["id"], run["roles"])
        self.assertEqual(self.planning.calendar("2027-01"), first)

    def test_failed_runs_preserve_findings_as_incomplete_proposals(self):
        run = self.save_run(status="failed")
        self.planning.record_findings(run["id"], run["roles"])
        items = self.planning.calendar("2027-01")["items"]
        self.assertTrue(all(item["incomplete_run"] and item["run_status"] == "failed" for item in items))

    def test_unverified_tampered_or_live_results_never_enter_calendar(self):
        run = self.save_run(status="running")
        with self.assertRaises(ValueError):
            self.planning.record_findings(run["id"], run["roles"])
        with self.ledger.connect() as db:
            run["status"] = "completed"
            db.execute("UPDATE roll_call_runs SET data=?,status='completed' WHERE id=?", (json.dumps(run), run["id"]))
        tampered = copy.deepcopy(run["roles"])
        tampered[0]["finding"]["summary"] = "Changed after native response"
        with self.assertRaises(ValueError):
            self.planning.record_findings(run["id"], tampered)
        self.assertEqual(self.planning.findings(), [])

    def test_unknown_evidence_dates_and_duplicate_calendar_refs_are_rejected_atomically(self):
        edits = [lambda run: run["roles"][0]["finding"]["evidence_ids"].append("unknown"),
                 lambda run: run["roles"][0]["finding"]["milestones"][0].update(due_date="2027-02-01"),
                 lambda run: run["roles"][1]["calendar"]["groups"][0]["milestone_refs"].append({"role_id": "builder", "milestone_index": 0})]
        for edit in edits:
            run = self.save_run(changes=edit)
            with self.subTest(run=run["id"]), self.assertRaises(ValueError):
                self.planning.record_findings(run["id"], run["roles"])
            self.assertEqual(self.planning.findings(run["id"]), [])

    def test_citations_are_canonicalized_to_the_union_of_sealed_sources(self):
        def separate_citations(run):
            records = run["planning_context"]["evidence"]
            finding = run["roles"][0]["finding"]
            finding["evidence_ids"] = [records[0]["id"]]
            finding["milestones"][0]["evidence_ids"] = [records[1]["id"]]

        run = self.save_run(changes=separate_citations)
        self.planning.record_findings(run["id"], run["roles"])
        finding = next(item for item in self.planning.findings(run["id"]) if item["role_id"] == "builder")
        expected = [record["id"] for record in run["planning_context"]["evidence"][:2]]
        self.assertEqual(finding["finding"]["evidence_ids"], expected)
        self.assertEqual([link["dst"] for link in finding["links"] if link["rel"] == "cites"], sorted(expected))
        self.assertTrue(any(link["rel"] == "authored_finding" and link["src"] == "role:builder"
                            for link in finding["links"]))
        self.assertTrue(any(link["rel"] == "produced_finding" and link["src"] == "run:" + run["id"]
                            for link in finding["links"]))

    def test_short_aliases_and_mutated_fact_payloads_cannot_cross_the_sealed_boundary(self):
        def aliases(run):
            finding = run["roles"][0]["finding"]
            finding["evidence_ids"] = ["host"]
            finding["milestones"][0]["evidence_ids"] = ["host"]

        def changed_context(run):
            record = run["planning_context"]["evidence"][0]
            record["facts"]["unapproved"] = "A changed observation"

        for edit in (aliases, changed_context):
            run = self.save_run(changes=edit)
            with self.subTest(run=run["id"]), self.assertRaises(ValueError):
                self.planning.record_findings(run["id"], run["roles"])
            self.assertEqual(self.planning.findings(run["id"]), [])

    def test_a_known_but_unsupplied_evidence_id_cannot_be_cited(self):
        def omitted_context(run):
            record = run["planning_context"]["evidence"].pop()
            run["roles"][0]["finding"]["evidence_ids"] = [record["id"]]

        run = self.save_run(changes=omitted_context)
        with self.assertRaises(ValueError):
            self.planning.record_findings(run["id"], run["roles"])
        self.assertEqual(self.planning.findings(run["id"]), [])

    def test_reviews_evidence_findings_and_milestones_are_immutable(self):
        run = self.save_run()
        self.planning.record_findings(run["id"], run["roles"])
        for table in ("planning_reviews", "planning_evidence", "planning_findings", "planning_milestones", "planning_groups", "planning_links"):
            update = " SET rel='changed'" if table == "planning_links" else " SET data='{}'"
            for statement in ("DELETE FROM " + table, "UPDATE " + table + update):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                    with self.ledger.connect() as db:
                        db.execute(statement)
        for month in ("2027-13", "2027-1", "../etc"):
            with self.assertRaises(ValueError):
                self.planning.calendar(month)


if __name__ == "__main__":
    unittest.main()
