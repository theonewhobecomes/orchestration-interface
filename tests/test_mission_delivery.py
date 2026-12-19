"""Fixture model outputs must survive real Git, isolated backends and browser gates."""

import copy
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.organization import actors
from orchestration_interface.projects import Projects
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server


@unittest.skipUnless(shutil.which("bwrap") and shutil.which("chromium"), "Real isolated runtime and Chromium required")
class MissionDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name).resolve()
        cls.repo = cls.root / "source"
        cls.repo.mkdir()
        source = Path(__file__).resolve().parents[1]
        shutil.copytree(source / "orchestration_interface", cls.repo / "orchestration_interface",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        cls.git("init", "--initial-branch=candidate", ".")
        cls.git("add", ".")
        cls.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Delivery fixture")
        cls.sha = cls.git("rev-parse", "HEAD")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def git(cls, *args):
        return subprocess.check_output(["git", "-C", str(cls.repo), *args], text=True,
                                       stderr=subprocess.DEVNULL).strip()

    def setUp(self):
        state = Path(tempfile.mkdtemp(dir=self.root))
        self.ledger = Ledger(state)
        self.director = Director(self.ledger, self.repo)
        def capture(*args):
            projects = Projects(*args)
            self.ws = projects.home
            return projects
        with patch("orchestration_interface.server.Projects", side_effect=capture):
            self.server = make_server(self.ledger, self.director, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.ws.origin = self.ws.url = self.url
        self.ws.environment_action("start", {"lane": "rapid-dev", "branch": "candidate"}, self.url)
        self.ws.environment_action("test", {"sha": self.sha}, self.url)
        self.ws.environment_action("promote", {"lane": "stage", "sha": self.sha}, self.url)
        self.ws.environment_action("promote", {"lane": "live", "sha": self.sha, "confirmation": "live"}, self.url)
        self.ledger.set("onboarding", json.dumps({"status": "ready"}))
        self.ledger.add_message("user", "Keep my conversation through the release")

    def tearDown(self):
        self.server.workflow.close()
        self.director.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def run_interface(self, content, review_check=None):
        mission = self.ws.missions.review("interface_change", "Use cyan and magenta in the chat")
        def model(role, task, cancel, deadline, **kwargs):
            if role["id"] != "builder" and review_check:
                review_check(task, mission)
            return {"output": {"content": content} if role["id"] == "builder" else {"passed": True, "issues": []},
                    "receipt": {"provider": "fixture", "model": "fixture-model", "submitted": True}}
        with patch.object(self.ws.missions.providers, "run", side_effect=model):
            self.ws.missions.start(mission["id"])
            self.ws.missions.worker.join(50)
        self.assertFalse(self.ws.missions.worker.is_alive(), "Owned mission failed to terminate")
        return self.ws.missions.get(mission["id"])

    def test_schema_failure_never_changes_live(self):
        mission = self.run_interface(42)
        self.assertEqual(mission["status"], "needs_attention")
        self.assertEqual(self.ws.live_frontend.snapshot()["sha"], self.sha)
        board = self.ws.environment_board(self.url)
        self.assertEqual(next(l for l in board["lanes"] if l["name"] == "live")["sha"], self.sha)

    def test_real_browser_failure_prevents_live_promotion(self):
        mission = self.run_interface("body{min-width:2300px !important}")
        self.assertEqual(mission["status"], "needs_attention")
        self.assertIn("browser", mission["error"].lower())
        self.assertEqual(self.ws.live_frontend.snapshot()["sha"], self.sha)
        report = json.loads((self.ws.missions.directory / mission["id"] / "stage-browser" / "browser-check.json").read_text())
        self.assertFalse(report["passed"])
        self.assertTrue(any(not c["passed"] and c["id"] == "no_horizontal_overflow" for c in report["checks"]))

    def test_actual_palette_mismatch_rejects_a_positive_model_verdict(self):
        mission = self.run_interface(".mark{color:#ff0000!important}.composer{border-color:#00ff00!important}")
        self.assertEqual(mission["status"], "needs_attention")
        self.assertIn("browser", mission["error"].lower())
        self.assertEqual(self.ws.live_frontend.snapshot()["sha"], self.sha)
        report = json.loads((self.ws.missions.directory / mission["id"] / "stage-browser" / "browser-check.json").read_text())
        self.assertTrue(any(c["id"] == "requested_color" and not c["passed"] for c in report["checks"]))

    def test_after_live_browser_failure_reports_the_actual_release(self):
        from orchestration_interface.browser_checks import browser_check
        def observed(url, artifacts, checks=None, **kwargs):
            if url.rstrip("/") == self.url:
                return {"passed": False, "error": "Injected failure after actual live promotion"}
            return browser_check(url, artifacts, checks, **kwargs)
        with patch("orchestration_interface.browser_checks.browser_check", side_effect=observed):
            mission = self.run_interface(".mark{color:#ff00ff!important}.composer{border-color:#00ffff!important}")
        self.assertIn(mission["status"], {"uncertain", "needs_attention"})
        accepted = self.ws.live_frontend.snapshot()["sha"]
        self.assertNotEqual(accepted, self.sha)
        self.assertEqual(mission["release"]["sha"], accepted)
        self.assertIn("main", mission["error"].lower())

    def test_real_pipeline_refresh_keeps_conversation_at_the_same_origin(self):
        stylesheet = ".mark{color:#ff00ff!important}.composer{border-color:#00ffff!important}"
        reviewed = []
        def review_scope(task, frozen):
            self.assertEqual(task["phase"], "implementation_review")
            self.assertEqual(task["frozen_mission"], {key: frozen[key] for key in
                             ("id", "objective", "acceptance", "bounds")})
            self.assertEqual(task["css"], stylesheet)
            self.assertEqual(task["css_sha256"], hashlib.sha256(stylesheet.encode()).hexdigest())
            self.assertTrue(task["phase_acceptance"])
            pending = {row["gate"]: row["status"] for row in task["later_mandatory_gates"]}
            self.assertEqual(pending, {name: "pending" for name in
                             ("candidate commit", "rapid-dev", "rapid-test", "stage browser",
                              "live promotion", "main browser", "archive")})
            self.assertIsNone(self.ws.missions.get(frozen["id"]).get("candidate"))
            self.assertEqual(self.ws.live_frontend.snapshot()["sha"], self.sha)
            reviewed.append(True)
        mission = self.run_interface(stylesheet, review_scope)
        self.assertEqual(mission["status"], "completed", mission.get("error"))
        self.assertEqual(mission["progress"]["total"], 2)
        self.assertEqual(mission["progress"]["completed"], 2)
        self.assertEqual(reviewed, [True])
        sha = mission["release"]["sha"]
        self.assertNotEqual(sha, self.sha)
        board = self.ws.environment_board(self.url)
        self.assertTrue(all(l["sha"] == sha and l["healthy"] for l in board["lanes"]))
        with urllib.request.urlopen(self.url, timeout=5) as reply:
            html = reply.read()
        self.assertIn(sha.encode(), html)
        self.assertNotIn(b'<iframe src=', html)
        actual = json.loads((self.ws.missions.directory / mission["id"] / "live-browser" / "browser-check.json").read_text())
        self.assertTrue(actual["passed"], actual)
        self.assertTrue(all(view["revision"] == sha for view in actual["viewports"]))
        with urllib.request.urlopen(self.url + "/theme.css?v=" + sha, timeout=5) as reply:
            self.assertIn(b"#ff00ff", reply.read())
        self.assertTrue(any(m["text"] == "Keep my conversation through the release" for m in self.ledger.snapshot()["messages"]))

    def test_assembled_contracts_activate_from_the_exact_live_team_plan(self):
        mission = self.ws.missions.review("assemble_environment")
        def fixture_contracts(roles, evidence, bounds, workers, cancel, deadline, on_result, *, execution_context=None):
            return {role["id"]: {"responsibility": [role["purpose"]], "inputs": ["Supplied installation evidence"],
                     "outputs": ["An evidence-linked role operating contract"], "procedure": ["Inspect observations and follow the frozen scoped workflow"],
                     "bounds": ["The approved workspace only; no capability expansion"],
                     "independent_check": [role["independent_check_role_id"]], "escalation": ["Owner"],
                     "evidence": [evidence[0]["id"]]} for role in roles}
        def reviewer(role, task, cancel, deadline, **kwargs):
            return {"output": {"passed": True, "issues": [], "evidence": [task["evidence"][0]["id"]]},
                    "receipt": {"provider": "fixture", "model": "fixture-reviewer", "submitted": True}}
        with patch("orchestration_interface.assessment.assemble_contracts", side_effect=fixture_contracts), \
             patch.object(self.ws.missions.providers, "run", side_effect=reviewer):
            self.ws.missions.start(mission["id"])
            self.ws.missions.worker.join(50)
        result = self.ws.missions.get(mission["id"])
        self.assertEqual(result["status"], "completed", result.get("error"))
        plan = self.ws.live_frontend.read_json("team_plan.json")
        self.assertEqual(set(plan["contracts"]), {r["id"] for r in actors()})
        self.assertEqual(plan["coverage"], {"managers": 27, "roles": 88})
        self.assertEqual(json.loads(self.ledger.get("accepted_team_plan"))["mission_id"], mission["id"])
        self.assertTrue((self.ledger.directory / "teams" / "frontend" / "frontend.implementer" / "AGENTS.md").is_file())

    @staticmethod
    def operating_contract_fixture(roles, evidence, bounds, workers, cancel, deadline, on_result, *, execution_context=None):
        """Return explicit fixture data; it never represents native role participation."""
        return {role["id"]: {"responsibility": [role["purpose"]],
                    "inputs": ["The actual installation observations supplied to this fixture"],
                    "outputs": ["An attributable fixture operating contract"],
                    "procedure": ["Compare the supplied workspace observations with the frozen scope."],
                    "bounds": ["The approved workspace only; no new capability grant"],
                    "independent_check": [role["independent_check_role_id"]],
                    "escalation": ["Return unresolved permission decisions to the owner"],
                    "evidence": [evidence[0]["id"]]} for role in roles}

    def test_typed_semantic_repair_preserves_first_candidate_and_checks_the_new_one(self):
        mission = self.ws.missions.review("assemble_environment")
        calls, reviewed = [], []
        target = "frontend.implementer"
        def model(role, task, cancel, deadline, **kwargs):
            calls.append({"role": role["id"], "phase": task.get("phase")})
            if task.get("phase") == "repair":
                self.assertEqual(role["id"], target)
                contract = copy.deepcopy(task["prior_operating_contract"])
                contract["procedure"] = ["Read the approved workspace UI and compare the observed controls with the frozen checks before proposing a change."]
                output = {"role_id": role["id"], "contract": contract, "finding": {
                    "summary": "The fixture repair adds a concrete scoped workspace UI readback step.",
                    "evidence": contract["evidence"],
                    "proposed_check": "Compare the new procedure with the recorded issue and the unchanged workspace grant."}}
            else:
                self.assertEqual(task["phase"], "operating_contract_review")
                reviewed.append(copy.deepcopy(task["candidate"]))
                issue = {"role_ids": [target], "field": "procedure",
                         "message": "frontend.implementer needs a specific workspace UI readback step while preserving owner approval.",
                         "evidence": [task["evidence"][0]["id"]]}
                output = {"passed": len(reviewed) > 1, "issues": [issue] if len(reviewed) == 1 else [],
                          "evidence": [task["evidence"][0]["id"]]}
            return {"output": output, "receipt": {"provider": "fixture", "model": "fixture-semantic-worker",
                     "provider_request_attempted": True, "inference_verified": False}}
        with patch("orchestration_interface.assessment.assemble_contracts", side_effect=self.operating_contract_fixture), \
             patch.object(self.ws.missions.providers, "run", side_effect=model):
            self.ws.missions.start(mission["id"])
            self.ws.missions.worker.join(60)
        result = self.ws.missions.get(mission["id"])
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual([row["phase"] for row in calls], ["operating_contract_review", "repair", "operating_contract_review"])
        self.assertEqual(len(reviewed), 2)
        self.assertNotEqual(reviewed[0]["sha"], reviewed[1]["sha"])
        self.assertTrue(all(candidate["base"] == self.sha for candidate in reviewed))
        self.assertEqual(result["candidate"]["sha"], reviewed[1]["sha"])
        self.assertEqual(result["release"]["sha"], reviewed[1]["sha"])
        self.assertEqual(self.git("rev-parse", "mission/" + mission["id"]), reviewed[0]["sha"])
        self.assertEqual(self.git("rev-parse", "mission/" + mission["id"] + "-repair-1"), reviewed[1]["sha"])
        with self.ledger.connect() as db:
            records = [json.loads(row[0]) for row in db.execute("SELECT data FROM mission_records WHERE mission_id=? ORDER BY id", (mission["id"],))]
        reviews = [r for r in records if r["phase"] == "integrated_review"]
        self.assertFalse(reviews[0]["output"]["passed"])
        self.assertEqual(reviews[0]["output"]["issues"][0]["role_ids"], [target])
        self.assertTrue(reviews[1]["output"]["passed"])
        self.assertEqual(result["progress"]["actual_model_calls"], 3)
        self.assertEqual(result["progress"]["repair_turns_used"], 1)
        self.assertEqual({r["receipt"]["provider"] for r in records if r.get("receipt", {}).get("provider_request_attempted")}, {"fixture"})

    def test_missing_original_archive_holds_maintenance_even_with_cached_team_plan(self):
        mission = self.ws.missions.review("assemble_environment")
        def reviewer(role, task, cancel, deadline, **kwargs):
            return {"output": {"passed": True, "issues": [], "evidence": [task["evidence"][0]["id"]]},
                    "receipt": {"provider": "fixture", "model": "fixture-reviewer", "provider_request_attempted": True}}
        with patch("orchestration_interface.assessment.assemble_contracts", side_effect=self.operating_contract_fixture), \
             patch.object(self.ws.missions.providers, "run", side_effect=reviewer):
            self.ws.missions.start(mission["id"])
            self.ws.missions.worker.join(60)
        result = self.ws.missions.get(mission["id"])
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertTrue(self.ws.missions.source_health()["valid"])
        accepted_sha = self.ws.live_frontend.snapshot()["sha"]
        report = self.ws.missions.directory / mission["id"] / "archive" / "report.private.json"
        inode = report.stat().st_ino
        held = self.ledger.directory / "held-original-report.private.json"
        report.rename(held)
        try:
            self.assertEqual(self.ws.live_frontend.read_json("team_plan.json")["mission_id"], mission["id"])
            self.assertFalse(self.ws.missions.source_health()["valid"])
            maintenance = self.ws.missions.review("environment_check")
            with patch.object(self.ws.missions.providers, "run") as models, \
                 patch.object(self.ws, "environment_action", wraps=self.ws.environment_action) as deployment:
                self.ws.missions.start(maintenance["id"])
                self.ws.missions.worker.join(20)
                models.assert_not_called()
                deployment.assert_not_called()
            observed = self.ws.missions.get(maintenance["id"])
            self.assertEqual(observed["status"], "needs_attention")
            self.assertEqual(observed["progress"]["actual_model_calls"], 0)
            self.assertEqual(self.ws.live_frontend.snapshot()["sha"], accepted_sha)
        finally:
            held.rename(report)
        self.assertEqual(report.stat().st_ino, inode)
        self.assertTrue(self.ws.missions.source_health()["valid"])
