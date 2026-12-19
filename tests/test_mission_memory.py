"""Real SQLite retrieval, attribution and archival over controlled mission records."""

import json
import sqlite3
import time

from orchestration_interface.memory import recall
from orchestration_interface.organization import actors
from test_missions import MissionFixture


class MissionMemoryTests(MissionFixture):
    def mission_with_record(self):
        message = self.ledger.add_message("user", "Assess the florentine workspace and record what is observed")
        mission = self.proposal(source_message=message)
        mission.update(approved=True, approved_at=time.time(), deadline_at=time.time() + 120, status="running")
        self.missions._save(mission)
        role = next(r for r in actors() if r["execution"] == "model" and r["team_id"] == "implementation")
        evidence_id = mission["observations"][0]["id"]
        contract = {"responsibility": ["Assess the florentine workspace using the supplied real observation."],
                    "evidence": [evidence_id], "independent_check": [role["independent_check_role_id"]]}
        record = {"role_id": role["id"], "phase": "specialists", "status": "completed",
                  "output": {"contract": contract,
                             "finding": {"summary": "The florentine fixture has a dated installation observation.", "evidence": [evidence_id]}},
                  "receipt": {"provider": "fixture", "submitted": False, "provider_request_attempted": False}}
        self.missions._record(mission["id"], record)
        return mission, message, role, evidence_id

    def graph(self):
        db = sqlite3.connect(self.ledger.directory / "memory.sqlite3")
        self.addCleanup(db.close)
        return db

    def test_real_retrieval_retains_request_observation_and_actor_source_ids(self):
        mission, message, role, evidence_id = self.mission_with_record()
        result = recall(self.ledger, "florentine installation")
        sources = {row["source"] for row in result["matches"]}
        self.assertIn("mission:" + mission["id"], sources)
        self.assertIn("mission_record:1", sources)
        graph = self.graph()
        edges = set(graph.execute("SELECT src,rel,dst FROM edges"))
        self.assertIn(("message:" + str(message), "requested", "mission:" + mission["id"]), edges)
        self.assertIn(("mission:" + mission["id"], "observed", evidence_id), edges)
        self.assertIn(("mission_record:1", "supported_by", evidence_id), edges)
        self.assertIn(("mission_record:1", "assigned_to", "actor:" + role["id"]), edges)
        self.assertIn(("mission:" + mission["id"], "authorized_by", "grant:" + mission["contract_sha256"]), edges)
        self.assertEqual(self.missions.get(mission["id"])["progress"]["actual_model_calls"], 0)

    def test_assigned_checker_is_not_misrepresented_as_a_completed_independent_check(self):
        mission, _, role, _ = self.mission_with_record()
        recall(self.ledger, "florentine")
        graph = self.graph()
        edges = set(graph.execute("SELECT src,rel,dst FROM edges"))
        target = "actor:" + role["independent_check_role_id"]
        self.assertIn(("mission_record:1", "assigned_checker", target), edges)
        self.assertNotIn(("mission_record:1", "checked_by", target), edges)
        self.assertIsNotNone(graph.execute("SELECT id FROM nodes WHERE id=?", (target,)).fetchone())

    def test_archival_lesson_is_linked_to_its_actual_mission_and_source_receipts(self):
        mission, _, _, _ = self.mission_with_record()
        archived = self.missions._archive(mission["id"], None, None)
        stored = self.missions.get(mission["id"])
        stored.update(status="completed", completed_at=time.time(), archive=archived)
        self.missions._save(stored)
        result = recall(self.ledger, "florentine")
        report = json.loads((self.missions.directory / mission["id"] / "archive" / "report.private.json").read_text())
        self.assertEqual(report["records"][0]["receipt"]["provider"], "fixture")
        self.assertIsNone(report["release"])
        with self.ledger.connect() as db:
            lesson_id = db.execute("SELECT id FROM lessons WHERE run_id=?", (mission["id"],)).fetchone()[0]
        graph = self.graph()
        edges = set(graph.execute("SELECT src,rel,dst FROM edges"))
        self.assertIn(("mission:" + mission["id"], "yielded_lesson", "lesson:" + str(lesson_id)), edges)
        self.assertIn(("mission:" + mission["id"], "archived_as", "archive:" + mission["id"]), edges)
        self.assertTrue(archived["retrieved_sources"])
        self.assertTrue(result["matches"])
        self.assertIn("not promoted", (self.missions.directory / mission["id"] / "archive" / "example.md").read_text())

    def test_records_and_retrieval_are_append_only_and_incrementally_idempotent(self):
        mission, _, _, _ = self.mission_with_record()
        recall(self.ledger, "florentine")
        graph = self.graph()
        before = graph.execute("SELECT count(*) FROM nodes").fetchone()[0], graph.execute("SELECT count(*) FROM edges").fetchone()[0]
        recall(self.ledger, "florentine")
        after = graph.execute("SELECT count(*) FROM nodes").fetchone()[0], graph.execute("SELECT count(*) FROM edges").fetchone()[0]
        self.assertEqual(before, after)
        for sql in ["UPDATE mission_records SET phase='rewritten'", "DELETE FROM mission_records"]:
            with self.ledger.connect() as db, self.assertRaises(sqlite3.IntegrityError):
                db.execute(sql)
        with self.assertRaises(ValueError):
            self.ledger.save_mission_lesson("missing-mission", "This has no approved source")
        unapproved = self.proposal(objective="An unrelated florentine draft")
        with self.assertRaises(ValueError):
            self.ledger.save_mission_lesson(unapproved["id"], "An unapproved draft cannot file an accepted source lesson")
