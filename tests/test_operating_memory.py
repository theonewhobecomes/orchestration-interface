"""Frozen guidance applies to actual worker input and rechecks original sources."""

import json
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch

from orchestration_interface import knowledge
from orchestration_interface.memory import graph_view, recall
from orchestration_interface.organization import actors
import test_knowledge


class OperatingMemoryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_knowledge.KnowledgeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ledger = self.fixture.ledger
        self.missions = self.fixture.missions
        self.experience, self.lesson, _, self.archive, _ = self.fixture.adopted()

    def proposal(self):
        return self.fixture.proposal(workflow="interface_change", objective="Use browser source evidence for a bounded change")

    def test_current_scope_freezes_adopted_guidance_and_provider_input_uses_it(self):
        mission = self.proposal()
        self.assertEqual(mission["adopted_guidance"], [{"id": self.lesson["id"], "sha256": self.lesson["sha256"]}])
        changed = {**mission, "adopted_guidance": []}
        with self.assertRaises(sqlite3.IntegrityError):
            self.missions._save(changed)
        captured = []
        def result(role, task, *_args, **_kwargs):
            captured.append(task)
            return {"output": {"controlled": True}, "receipt": {"provider": "controlled-test"}}
        role = next(row for row in actors() if row["id"] == "builder")
        with patch.object(self.missions.providers, "_run", side_effect=result):
            self.missions.providers.run(role, {"objective": mission["objective"], "execution_context": {"run_id": mission["id"]}},
                                        threading.Event(), time.monotonic() + 5)
        applied = captured[0]["adopted_guidance"]["lessons"][0]
        self.assertEqual(applied["id"], self.lesson["id"])
        self.assertEqual(applied["scope"], self.experience["scope"])
        self.assertTrue(applied["limits"])

    def test_missing_original_holds_before_provider_submission_and_graph_retains_invalidation(self):
        mission = self.proposal()
        source, held = self.archive / "report.private.json", self.archive.parent / "held-source.private.json"
        source.rename(held)
        role = next(row for row in actors() if row["id"] == "builder")
        try:
            with patch.object(self.missions.providers, "_run") as submit:
                with self.assertRaises(ValueError):
                    self.missions.providers.run(role, {"objective": mission["objective"], "execution_context": {"run_id": mission["id"]}},
                                                threading.Event(), time.monotonic() + 5)
                submit.assert_not_called()
            view = graph_view(self.ledger, self.lesson["id"])
            self.assertEqual(next(n["kind"] for n in view["nodes"] if n["id"] == self.lesson["id"]), "lesson_invalidated")
        finally:
            held.rename(source)
        self.assertEqual(knowledge.lesson_review(self.ledger, self.lesson["id"])["state"], "invalidated")

    def test_provider_revision_change_during_approved_work_holds(self):
        mission = self.proposal()
        mission.update(approved=True, status="running", approved_at=time.time(), deadline_at=time.time() + 60)
        self.missions._save(mission)
        self.missions.providers.configure([{"id": "default", "provider": "codex", "model": "gpt-6-luna", "effort": "low"}])
        with self.assertRaisesRegex(ValueError, "Provider routing changed"):
            self.missions._check(mission)
        role = next(row for row in actors() if row["id"] == "builder")
        with patch.object(self.missions.providers, "_run") as submit:
            with self.assertRaisesRegex(ValueError, "Provider routing changed"):
                self.missions.providers.run(role, {"execution_context": {"run_id": mission["id"]}},
                                            threading.Event(), time.monotonic() + 5)
            submit.assert_not_called()

    def test_operational_mission_retains_actual_results_relations_and_experience(self):
        mission = self.fixture.proposal(workflow="operational_review", objective="Inspect retained browser evidence and the operational baseline")
        self.assertEqual(mission["bounds"]["max_turns"], 0)
        self.assertEqual(mission["bounds"]["deployment"], "none")
        self.assertEqual(len(mission["runbook"]["steps"]), 9)
        changed = json.loads(json.dumps(mission))
        changed["runbook"]["steps"][0]["parameters"] = {"unapproved": True}
        with self.assertRaises(sqlite3.IntegrityError):
            self.missions._save(changed)
        with patch.object(self.missions.providers, "run") as provider:
            self.missions.start(mission["id"])
            self.missions.worker.join(10)
            provider.assert_not_called()
        self.assertFalse(self.missions.worker.is_alive())
        finished = self.missions.get(mission["id"])
        self.assertEqual(finished["status"], "completed", finished.get("error"))
        self.assertTrue(finished["attention_required"])
        self.assertEqual(finished["progress"]["completed"], 9)
        self.assertEqual(finished["progress"]["actual_model_calls"], 0)
        self.assertEqual(finished["operation_report"]["deployments"], 0)
        self.assertEqual(len(finished["operation_report"]["steps"]), 9)
        with self.ledger.connect() as db:
            records = [json.loads(row[0]) for row in db.execute("SELECT data FROM mission_records WHERE mission_id=?", (mission["id"],))]
        from tools.qualify_installation import read_only_proof
        self.assertEqual(read_only_proof(finished, records)["completed_steps"],
                         [step["id"] for step in mission["runbook"]["steps"]])
        self.assertEqual(finished["experience"]["outcome"], "completed")
        example = (self.missions.directory / mission["id"] / "archive" / "example.md").read_text()
        self.assertIn("recorded controller operations", example)
        self.assertNotIn("four environment gates", example)
        reviewed = knowledge.experience_review(self.ledger, finished["experience"]["id"])
        self.assertTrue(reviewed["source_health"]["valid"], reviewed)
        graph = graph_view(self.ledger, "mission:" + mission["id"], limit=100)
        results = [node for node in graph["nodes"] if node["kind"] == "controller_operation"]
        self.assertEqual(len(results), 27)
        self.assertTrue(any("baseline.compare" in node["excerpt"] for node in results))
        self.assertTrue(any(edge["rel"] == "observed" for edge in graph["edges"]))
        self.assertTrue(any(node["kind"] == "experience" for node in graph["nodes"]))


if __name__ == "__main__":
    unittest.main()
