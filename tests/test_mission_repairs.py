"""Real Git and mission state with controlled outputs, stopping before deployment.

These tests do not claim inference-provider or browser qualification. They prove
bounded semantic-repair sequencing and immutable evidence at the release boundary.
"""

import copy
import json
import time
import uuid
from unittest.mock import patch

from orchestration_interface.organization import actors
from orchestration_interface.provider_workers import WorkerFailure
from test_missions import MissionFixture


class MissionRepairTests(MissionFixture):
    def run_controlled(self, mode="repair_then_pass", repair_budget=8):
        calls = []
        reviews = []
        provider_health = {"routes": [], "model_turns": 0, "inference_verified": False,
                           "purpose": "Controlled lifecycle fixture; no provider was contacted."}
        with patch.object(self.missions.providers, "observe", return_value=provider_health):
            item = self.proposal(workflow="assemble_environment", objective="Controlled semantic repair lifecycle",
                bounds={"max_seconds": 120, "max_agents": 3, "host_facts": False,
                        "repair_budget": repair_budget, "review_rounds": 2})
            item.update(approved=True, approved_at=time.time(), deadline_at=time.time() + 120,
                        status="running")
            self.missions._save(item)

            def provider(role, task, cancel, deadline, **kwargs):
                calls.append((role["id"], copy.deepcopy(task)))
                receipt = {"id": str(uuid.uuid4()), "provider": "fixture", "model": "controlled-fixture",
                           "provider_request_attempted": True, "status": "completed",
                           "inference_verified": True}
                if task["phase"] == "operating_contract_review":
                    reviews.append(copy.deepcopy(task))
                    if mode == "uncertain_review":
                        receipt["status"] = "uncertain"
                        receipt["inference_verified"] = False
                        raise WorkerFailure("Controlled acknowledgement loss; do not replay", receipt)
                    proof = task["controller_proof"]["id"]
                    if len(reviews) == 1 or mode in {"always_reject", "unknown_role"}:
                        output = {"passed": False, "issues": [{
                            "role_ids": ["unknown.actor" if mode == "unknown_role" else "backend.implementer"],
                            "field": "procedure", "message": "Use the current approved candidate in this procedure.",
                            "evidence": [proof]}], "evidence": [proof]}
                    else:
                        output = {"passed": True, "issues": [], "evidence": [proof]}
                    return {"output": output, "receipt": receipt}
                evidence = task["output_schema"]["properties"]["contract"]["properties"]["evidence"]["items"]["enum"][0]
                if task["phase"] == "repair":
                    if mode == "uncertain_repair":
                        receipt["status"] = "uncertain"
                        receipt["inference_verified"] = False
                        raise WorkerFailure("Controlled repair outcome is uncertain; do not replay", receipt)
                    contract = copy.deepcopy(task["prior_operating_contract"])
                    contract["procedure"] = ["Resolve the current approved candidate and request only its controller-granted checks."]
                else:
                    contract = {"responsibility": [role["purpose"]],
                        "inputs": ["The supplied fixture observations and frozen workspace grant."],
                        "outputs": ["A bounded operating contract with an attributed finding."],
                        "procedure": ["Compare the supplied dated baseline with the requested work."],
                        "bounds": ["Only the controller executes approved host checks; fixture text grants no tools."],
                        "independent_check": [role["independent_check_role_id"]],
                        "escalation": ["Return unresolved scope to the human owner through the controller."],
                        "evidence": [evidence]}
                output = {"role_id": role["id"], "contract": contract,
                    "finding": {"summary": "This controlled fixture tests operating-contract sequencing and makes no runtime qualification claim.",
                                "evidence": [evidence],
                                "proposed_check": "Inspect the real candidate Git blob and its recorded scope before independent runtime qualification."}}
                return {"output": output, "receipt": receipt}

            with patch.object(self.missions.providers, "run", side_effect=provider), patch.object(
                    self.missions, "_deploy", side_effect=RuntimeError("Fixture stops at the deployment boundary")) as deploy:
                self.missions._run(item["id"])
                reached_deployment = deploy.call_count
        result = self.missions.get(item["id"])
        with self.ledger.connect() as db:
            records = [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM mission_records WHERE mission_id=? ORDER BY id", (item["id"],))]
        return result, records, calls, reviews, reached_deployment

    def test_semantic_repair_preserves_first_verdict_and_changes_only_exact_role_at_new_commit(self):
        result, records, calls, reviews, deploy_count = self.run_controlled()
        self.assertEqual(deploy_count, 1, result.get("error"))
        self.assertEqual(len(reviews), 2)
        self.assertEqual(result["status"], "needs_attention")
        self.assertIn("deployment boundary", result["error"])
        review_records = [r for r in records if r["phase"] == "integrated_review"]
        self.assertFalse(review_records[0]["output"]["passed"])
        self.assertTrue(review_records[1]["output"]["passed"])
        repairs = [r for r in records if r["phase"] == "repair" and r["status"] == "completed"]
        self.assertEqual([r["role_id"] for r in repairs], ["backend.implementer"])
        self.assertTrue(repairs[0]["changed"])
        self.assertEqual(result["progress"]["completed"], len(actors()))
        self.assertEqual(result["progress"]["repair_turns_used"], 1)
        self.assertEqual(result["progress"]["actual_model_calls"], sum(r["execution"] == "model" for r in actors()) + 3)
        self.assertNotEqual(reviews[0]["candidate"]["sha"], reviews[1]["candidate"]["sha"])
        first = reviews[0]["contracts"]
        second = reviews[1]["contracts"]
        self.assertEqual([key for key in first if first[key] != second[key]], ["backend.implementer"])
        for task in reviews:
            sha = task["candidate"]["sha"]
            self.assertEqual(self.git("rev-parse", sha + "^").strip(), self.sha)
            plan = json.loads(self.git("show", sha + ":orchestration_interface/static/team_plan.json"))
            self.assertEqual(plan["contracts"], task["contracts"])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.ws.live_frontend.snapshot()["sha"], self.sha)

    def test_second_adverse_review_holds_without_an_unbounded_repair_loop(self):
        result, records, calls, reviews, deploy_count = self.run_controlled("always_reject")
        self.assertEqual(deploy_count, 0)
        self.assertEqual(len(reviews), 2)
        self.assertEqual(len([call for _, call in calls if call["phase"] == "repair"]), 1)
        self.assertEqual(result["status"], "needs_attention")
        self.assertTrue(all(not r["output"]["passed"] for r in records if r["phase"] == "integrated_review"))
        self.assertEqual(self.ws.live_frontend.snapshot()["sha"], self.sha)

    def test_unknown_role_issue_never_reaches_repair_or_deployment(self):
        result, records, calls, reviews, deploy_count = self.run_controlled("unknown_role")
        self.assertEqual(deploy_count, 0)
        self.assertEqual(len(reviews), 1)
        self.assertEqual(len([call for _, call in calls if call["phase"] == "repair"]), 0)
        self.assertEqual(result["status"], "needs_attention")
        self.assertIn("unsupported typed issue", result["error"])

    def test_uncertain_review_is_counted_once_and_never_treated_as_semantic_repair(self):
        result, records, calls, reviews, deploy_count = self.run_controlled("uncertain_review")
        self.assertEqual(deploy_count, 0)
        self.assertEqual(len(reviews), 1)
        self.assertEqual(len([call for _, call in calls if call["phase"] == "repair"]), 0)
        self.assertEqual(result["progress"]["actual_model_calls"], sum(r["execution"] == "model" for r in actors()) + 1)
        uncertain = [r for r in records if r["phase"] == "integrated_review" and
                     r.get("receipt", {}).get("status") == "uncertain"]
        self.assertEqual(len(uncertain), 1)
        self.assertEqual(result["status"], "needs_attention")

    def test_zero_approved_repair_budget_holds_the_first_adverse_verdict(self):
        result, records, calls, reviews, deploy_count = self.run_controlled(repair_budget=0)
        self.assertEqual(deploy_count, 0)
        self.assertEqual(len(reviews), 1)
        self.assertEqual(len([call for _, call in calls if call["phase"] == "repair"]), 0)
        self.assertEqual(result["progress"]["actual_model_calls"], sum(r["execution"] == "model" for r in actors()) + 1)
        self.assertEqual(result["status"], "needs_attention")

    def test_uncertain_repair_preserves_prior_verdict_and_never_starts_a_second_review(self):
        result, records, calls, reviews, deploy_count = self.run_controlled("uncertain_repair")
        self.assertEqual(deploy_count, 0)
        self.assertEqual(len(reviews), 1)
        self.assertEqual(len([call for _, call in calls if call["phase"] == "repair"]), 1)
        self.assertEqual(result["progress"]["completed"], len(actors()))
        self.assertEqual(result["progress"].get("repair_turns_used", 0), 0)
        self.assertEqual(result["progress"]["actual_model_calls"], sum(r["execution"] == "model" for r in actors()) + 2)
        uncertain = [r for r in records if r["phase"] == "repair" and
                     r.get("receipt", {}).get("status") == "uncertain"]
        self.assertEqual(len(uncertain), 1)
        self.assertFalse(next(r for r in records if r["phase"] == "integrated_review")["output"]["passed"])
