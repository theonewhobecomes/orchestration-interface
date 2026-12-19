"""Phase review has real material identities and cannot erase an adverse verdict."""

import copy
import hashlib
import json
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

from orchestration_interface.contract_review import (
    LATER_GATES, PLAN_PATH, ReviewHeld, affected_roles, review_task, validate_verdict,
)
from orchestration_interface.organization import actors


class ContractReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "candidate"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Test controller")
        self.git("config", "user.email", "controller@example.invalid")
        (self.repo / "baseline.txt").write_text("The accepted baseline\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Baseline")
        self.base = self.git("rev-parse", "HEAD")
        self.actors = [
            {"id": "owner", "kind": "role", "independent_check_role_id": "manager.verification"},
            {"id": "manager.verification", "kind": "manager", "independent_check_role_id": "owner"},
        ]
        self.observations = [{"id": "observation:installation:actual-source", "kind": "installation",
                              "data": {"workspace_available": True}}]
        self.contracts = {
            role["id"]: {
                "responsibility": ["Check supplied operating evidence for the assigned role."],
                "inputs": ["The approved mission and observed installation."],
                "outputs": ["A scoped, attributable check and a useful follow-on procedure."],
                "procedure": ["Compare observed facts with the approved scope; preserve unknowns."],
                "bounds": ["The original approved workspace grant only; no host authority."],
                "independent_check": [role["independent_check_role_id"]],
                "escalation": ["Return unresolved scope decisions to the human owner."],
                "evidence": [self.observations[0]["id"]],
            } for role in self.actors
        }
        self.mission = {
            "id": str(uuid.uuid4()), "contract_sha256": "a" * 64, "approved": True,
            "base_sha": self.base, "source": str(self.repo), "writes": [PLAN_PATH],
            "objective": "Assemble operating contracts, then prove a local release",
            "acceptance": ["Every role has a checked contract", "Real browsers and all four lane gates pass"],
            "bounds": {"scope": "workspace", "max_seconds": 1800, "max_agents": 3,
                       "automatic_retries": 0, "deployment": "local live"},
        }
        plan = {"schema_version": 1, "mission_id": self.mission["id"],
                "contract_sha256": self.mission["contract_sha256"], "contracts": self.contracts}
        path = self.repo / PLAN_PATH
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(plan, indent=2) + "\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Prepared operating contracts")
        self.candidate = {"sha": self.git("rev-parse", "HEAD"), "base": self.base,
                          "files": {PLAN_PATH: hashlib.sha256(path.read_bytes()).hexdigest()}}

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args],
                                       stderr=subprocess.DEVNULL).decode().strip()

    def task(self, **overrides):
        return review_task(overrides.get("contracts", self.contracts),
                           overrides.get("actors", self.actors), self.observations,
                           overrides.get("mission", self.mission),
                           overrides.get("candidate", self.candidate))

    def test_exact_phase_proof_preserves_every_final_acceptance_and_deferred_gate(self):
        task = self.task()
        self.assertEqual(task["phase"], "operating_contract_review")
        self.assertEqual(task["frozen_mission"]["acceptance"], self.mission["acceptance"])
        self.assertEqual(task["frozen_mission"]["bounds"], self.mission["bounds"])
        self.assertEqual(task["candidate"]["sha"], self.candidate["sha"])
        proof = task["controller_proof"]["data"]
        self.assertEqual(proof["coverage"]["expected_ids_sha256"],
                         proof["coverage"]["actual_ids_sha256"])
        self.assertEqual(proof["coverage"]["missing"], [])
        self.assertEqual(proof["coverage"]["extra"], [])
        self.assertTrue(proof["checker_mapping_matches"])
        self.assertTrue(proof["candidate"]["file_readback_verified"])
        self.assertEqual([r["gate"] for r in task["later_mandatory_gates"]], list(LATER_GATES))
        self.assertTrue(all(r["status"] == "pending" for r in task["later_mandatory_gates"]))
        self.assertIn("not an execution dependency DAG", task["checker_semantics"])
        self.assertNotIn(str(self.repo), json.dumps(task))
        task["frozen_mission"]["acceptance"].append("modified caller data")
        self.assertEqual(len(self.mission["acceptance"]), 2)

    def test_complete_catalog_material_fits_without_truncation_and_oversize_holds(self):
        self.actors = actors()
        self.observations[0]["data"]["role_catalog"] = [
            {"id": role["id"], "team": role["team_id"],
             "checker": role["independent_check_role_id"], "execution": role["execution"]}
            for role in self.actors]
        fields = ("responsibility", "inputs", "outputs", "procedure", "bounds", "escalation")
        for width in (270, 630):
            self.contracts = {}
            for role in self.actors:
                contract = {field: [(f"Controlled {role['id']} {field}: compare the supplied café evidence. "
                                     + "Preserve the approved scope and record the concrete result. " * 12)[:width]]
                            for field in fields}
                contract["independent_check"] = [role["independent_check_role_id"]]
                contract["evidence"] = [self.observations[0]["id"]]
                self.contracts[role["id"]] = contract
            self.git("reset", "--hard", self.base)
            path = self.repo / PLAN_PATH
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"schema_version": 1, "mission_id": self.mission["id"],
                "contract_sha256": self.mission["contract_sha256"], "contracts": self.contracts},
                ensure_ascii=False) + "\n")
            self.git("add", ".")
            self.git("commit", "-qm", "Prepare complete bounded review fixture")
            self.candidate.update(sha=self.git("rev-parse", "HEAD"),
                files={PLAN_PATH: hashlib.sha256(path.read_bytes()).hexdigest()})
            if width == 630:
                with self.assertRaisesRegex(ValueError, "input budget"):
                    self.task()
                continue
            task = self.task()
            self.assertEqual(task["contracts"], self.contracts)
            task["owner_profile"] = {"instructions": "Bounded explicit owner guidance. " * 24}
            task["execution_context"] = {"run_id": self.mission["id"], "task_id": self.mission["id"] + ":integrated_review"}
            wire = json.dumps({"role": self.actors[-1], "assignment": task},
                              separators=(",", ":"), ensure_ascii=False).encode()
            self.assertLessEqual(len(wire), 256 * 1024)
            proof = task["controller_proof"]
            reference = task["evidence"][0]
            self.assertEqual(reference["id"], proof["id"])
            self.assertEqual(reference["sha256"], proof["sha256"])
            self.assertEqual(reference["data_location"], "controller_proof.data")
            self.assertTrue(proof["data"]["coverage"]["actual_ids_equal_expected"])
            expected = {role["id"]: role["independent_check_role_id"] for role in self.actors}
            encoded = json.dumps(expected, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
            self.assertEqual(proof["data"]["checker_mapping_sha256"], hashlib.sha256(encoded).hexdigest())
            self.assertTrue(all(self.contracts[role["id"]]["independent_check"] == [role["independent_check_role_id"]]
                                for role in self.actors))

    def test_real_missing_extra_or_changed_checker_fail_before_any_model_call(self):
        for mutation in [lambda c: c.pop("owner"),
                         lambda c: c.update(unknown=copy.deepcopy(c["owner"])),
                         lambda c: c["owner"].update(independent_check=["owner"])]:
            contracts = copy.deepcopy(self.contracts)
            mutation(contracts)
            with self.assertRaises(ValueError):
                self.task(contracts=contracts)

    def test_candidate_and_full_changed_material_must_be_real_and_exact(self):
        for mutation in [lambda c: c.update(sha="f" * 40),
                         lambda c: c.update(base="b" * 40),
                         lambda c: c["files"].update({PLAN_PATH: "0" * 64}),
                         lambda c: c["files"].update({"outside.txt": "0" * 64})]:
            candidate = copy.deepcopy(self.candidate)
            mutation(candidate)
            with self.assertRaises(ValueError):
                self.task(candidate=candidate)
        contracts = copy.deepcopy(self.contracts)
        contracts["owner"]["procedure"] = ["Different material that was not committed"]
        with self.assertRaisesRegex(ValueError, "committed contract material"):
            self.task(contracts=contracts)

    def test_out_of_scope_candidate_diff_cannot_hide_behind_one_file_receipt(self):
        (self.repo / "outside.txt").write_text("Unapproved change")
        self.git("add", ".")
        self.git("commit", "--amend", "-qm", "Contracts plus an unapproved file")
        candidate = {**self.candidate, "sha": self.git("rev-parse", "HEAD")}
        with self.assertRaisesRegex(ValueError, "outside its frozen contract scope"):
            self.task(candidate=candidate)

    def test_model_adverse_or_unsupported_claims_are_held_not_rewritten(self):
        task = self.task()
        evidence = [task["evidence"][0]["id"]]
        passed = {"passed": True, "issues": [], "evidence": evidence}
        self.assertEqual(validate_verdict(passed, task), passed)
        for verdict in [
            {"passed": False, "issues": ["A real unsafe proposed procedure"], "evidence": evidence},
            {"passed": False, "issues": ["Unsupported model assertion that a supplied role is absent"], "evidence": evidence},
            {"passed": True, "issues": ["Unresolved defect"], "evidence": evidence},
            {"passed": True, "issues": [], "evidence": ["invented-source"]},
            {"passed": True, "issues": [], "evidence": []},
        ]:
            original = copy.deepcopy(verdict)
            with self.assertRaises(ValueError):
                validate_verdict(verdict, task)
            self.assertEqual(verdict, original)

    def test_no_unapproved_contract_or_mismatched_material_can_enter_review(self):
        mission = {**self.mission, "approved": False}
        with self.assertRaises(ValueError):
            self.task(mission=mission)
        mission = {**self.mission, "contract_sha256": "b" * 64}
        with self.assertRaisesRegex(ValueError, "committed contract material"):
            self.task(mission=mission)

    def test_affected_roles_resolves_only_exact_existing_model_ids(self):
        roles = [{"id": "frontend.implementer", "execution": "model"},
                 {"id": "manager.frontend", "execution": "model"},
                 {"id": "owner", "execution": "human"}]
        verdict = {"passed": False, "issues": [
            "`manager.frontend` needs a clearer handoff to frontend.implementer.",
            "frontend.implementer omits an observed workspace input.",
        ], "evidence": ["observed"]}
        original = copy.deepcopy(verdict)
        self.assertEqual(affected_roles(verdict, roles), ["manager.frontend", "frontend.implementer"])
        self.assertEqual(verdict, original)
        with self.assertRaises(ValueError):
            affected_roles(verdict, roles, limit=1)

    def test_affected_roles_holds_fake_paths_global_and_human_issues(self):
        roles = [{"id": "frontend.implementer", "execution": "model"},
                 {"id": "owner", "execution": "human"}]
        for issue in ["frontend.implementer.retired needs an update",
                      "frontend.implementer_fake needs an update",
                      "retired.worker is missing",
                      "Read /tmp/frontend.implementer/AGENTS.md to fix it",
                      "Read C:\\temp\\frontend.implementer\\AGENTS.md to fix it",
                      "éfrontend.implementer is not an exact role address",
                      "The full environment is missing acceptance evidence",
                      "owner should grant more permissions"]:
            with self.assertRaises(ValueError, msg=issue):
                affected_roles({"passed": False, "issues": [issue]}, roles)
        mixed = {"passed": False, "issues": ["frontend.implementer needs a clearer output",
                                             "The full environment has an unidentified defect"]}
        with self.assertRaises(ValueError):
            affected_roles(mixed, roles)

    def test_typed_targets_do_not_treat_explanatory_owner_words_as_targets(self):
        roles = [{"id": "backend.implementer", "execution": "model"},
                 {"id": "owner", "execution": "human"}]
        verdict = {"passed": False, "issues": [{
            "role_ids": ["backend.implementer"], "field": "procedure",
            "message": "backend.implementer must preserve owner approval in its procedure.",
            "evidence": ["known-observation"]}], "evidence": ["known-observation"]}
        self.assertEqual(affected_roles(verdict, roles), ["backend.implementer"])
        verdict["issues"][0]["role_ids"] = ["owner"]
        with self.assertRaises(ValueError):
            affected_roles(verdict, roles)
        verdict["issues"][0].update(role_ids=[], field="global")
        with self.assertRaises(ValueError):
            affected_roles(verdict, roles)

    def test_only_valid_typed_adverse_verdicts_expose_reviewheld(self):
        task = self.task()
        known = task["evidence"][0]["id"]
        verdict = {"passed": False, "issues": [{
            "role_ids": ["manager.verification"], "field": "procedure",
            "message": "The proposed procedure needs a specific observation check.",
            "evidence": [known]}], "evidence": [known]}
        with self.assertRaises(ReviewHeld) as held:
            validate_verdict(verdict, task)
        self.assertEqual(held.exception.verdict, verdict)
        held.exception.verdict["issues"][0]["message"] = "Changed outside the original"
        self.assertNotEqual(held.exception.verdict, verdict)
        for key, value in [("role_ids", ["retired.fake"]), ("field", "file/system/path"),
                           ("evidence", ["fabricated-source"])]:
            invalid = copy.deepcopy(verdict)
            invalid["issues"][0][key] = value
            with self.assertRaises(ValueError) as caught:
                validate_verdict(invalid, task)
            self.assertNotIsInstance(caught.exception, ReviewHeld)
        self.assertEqual(task["output_schema"]["properties"]["issues"]["items"]["type"], "object")


if __name__ == "__main__":
    unittest.main()
