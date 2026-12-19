"""Actual controller evidence, rather than assignment or connection, lights roles."""

import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.activity import project_activity
from orchestration_interface.ledger import Ledger


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = Ledger(Path(self.temp.name) / "state")
        self.ws = types.SimpleNamespace(
            ledger=self.ledger,
            roster=types.SimpleNamespace(roles={key: {} for key in
                ("builder", "reviewer", "owner", "knowledge.retrieval_curator", "director")}),
            managers=types.SimpleNamespace(roles={"manager.verification": {}}),
            director=types.SimpleNamespace(instance_id="current-director", snapshot=lambda: {"status": "ready"}),
            missions=types.SimpleNamespace(providers=types.SimpleNamespace(instance_id="current-controller")))
        self.created = 100
        with self.ledger.connect() as db:
            db.executescript("""
                CREATE TABLE missions(id TEXT PRIMARY KEY,status TEXT,data TEXT);
                CREATE TABLE mission_records(id INTEGER PRIMARY KEY,mission_id TEXT,
                    role_id TEXT,phase TEXT,data TEXT,created REAL);
                CREATE TABLE coord_sessions(id TEXT,role_id TEXT,session_id TEXT,status TEXT,expires REAL);
                CREATE TABLE operation_runs(run_id TEXT,status TEXT);
            """)
        self.mission("mission")

    def mission(self, run_id, status="running"):
        with self.ledger.connect() as db:
            db.execute("INSERT OR REPLACE INTO missions VALUES (?,?,?)", (
                run_id, status, json.dumps({"id": run_id, "status": status, "deadline_at": 2000})))

    def record(self, role, status="assigned", **extra):
        self.created += 1
        with self.ledger.connect() as db:
            db.execute("INSERT INTO mission_records(mission_id,role_id,phase,data,created) VALUES (?,?,?,?,?)",
                       ("mission", role, "analysis", json.dumps({"status": status, **extra}), self.created))

    def event(self, kind, receipt_id, role="builder", **extra):
        self.created += 1
        value = {"id": receipt_id, "role_id": role, "run_id": "mission", "task_id": receipt_id,
                 "deadline_at": 2000, "controller_instance": "current-controller", "provider": "codex",
                 "model": "fixture-transport", **extra}
        with self.ledger.connect() as db:
            db.execute("INSERT INTO events(created,kind,subject,payload) VALUES (?,?,?,?)",
                       (self.created, kind, receipt_id, json.dumps(value)))

    def activity(self):
        with patch("orchestration_interface.activity.time.time", return_value=1000):
            return project_activity(self.ws)

    def test_configured_and_registered_seats_are_not_model_work(self):
        with self.ledger.connect() as db:
            db.execute("INSERT INTO coord_sessions VALUES ('lease','builder','session','registered',1500)")
        values = self.activity()
        self.assertEqual(len(values), 6)
        self.assertEqual(values["builder"]["state"], "idle")
        self.assertEqual(values["knowledge.retrieval_curator"]["state"], "configured")
        self.assertTrue(all(not row["active"] for row in values.values()))

    def test_assignment_and_preauth_admission_wait_for_an_actual_start(self):
        self.record("builder")
        self.assertEqual(self.activity()["builder"]["state"], "queued")
        self.event("worker.turn.submitted", "turn", status="submitted", provider_request_attempted=False)
        self.assertFalse(self.activity()["builder"]["active"])
        self.event("worker.turn.started", "turn", status="started", activity="model_turn",
                   remote_execution_confirmed=True, thread_id="thread", turn_id="native-turn")
        working = self.activity()["builder"]
        self.assertEqual(working["state"], "working")
        self.assertTrue(working["active"])
        self.assertEqual(working["run_id"], "mission")
        self.assertEqual(working["evidence"][0]["kind"], "worker.turn.started")
        self.event("worker.turn.finished", "turn", status="completed", inference_verified=True)
        done = self.activity()["builder"]
        self.assertEqual(done["state"], "completed")
        self.assertFalse(done["active"])
        self.assertEqual(done["last_result"]["verification"], "inference")
        self.assertEqual(done["counts"]["completed"], 1)

    def test_finishing_one_turn_does_not_hide_another_real_turn(self):
        for receipt in ("one", "two"):
            self.event("worker.turn.started", receipt, activity="model_turn", remote_execution_confirmed=True)
        self.event("worker.turn.finished", "two", status="completed", inference_verified=True)
        value = self.activity()["builder"]
        self.assertTrue(value["active"])
        self.assertEqual(value["receipt_id"], "one")
        self.assertEqual(value["last_result"]["receipt_id"], "two")

    def test_http_requests_do_not_claim_remote_model_execution(self):
        self.event("worker.turn.started", "http", role="reviewer", provider="local",
                   activity="provider_request", remote_execution_confirmed=False)
        value = self.activity()["reviewer"]
        self.assertTrue(value["active"])
        self.assertEqual(value["state"], "checking")
        self.assertIn("Awaiting provider", value["operation"])
        self.assertFalse(value["remote_execution_confirmed"])

    def test_definite_failure_and_uncertain_transport_remain_distinct(self):
        self.event("worker.turn.finished", "rejected", status="failed", http_status=400)
        self.assertEqual(self.activity()["builder"]["state"], "blocked")
        self.event("worker.turn.finished", "unknown", status="uncertain", http_status=503)
        value = self.activity()["builder"]
        self.assertEqual(value["state"], "uncertain")
        self.assertFalse(value["active"])
        self.assertEqual(value["counts"], {"completed": 0, "failed": 1, "uncertain": 1})

    def test_stopped_request_is_idle_and_is_not_counted_as_a_failed_operation(self):
        self.event("worker.turn.started", "stop", activity="model_turn", remote_execution_confirmed=True)
        self.event("worker.turn.finished", "stop", status="stopped")
        value = self.activity()["builder"]
        self.assertEqual(value["state"], "idle")
        self.assertFalse(value["active"])
        self.assertEqual(value["last_result"]["status"], "stopped")
        self.assertEqual(value["counts"]["failed"], 0)

    def test_old_controller_or_expired_run_never_glows(self):
        self.event("worker.turn.started", "old", controller_instance="previous-controller",
                   activity="model_turn", remote_execution_confirmed=True)
        self.assertEqual(self.activity()["builder"]["state"], "uncertain")
        self.event("worker.turn.started", "expired", deadline_at=900,
                   activity="model_turn", remote_execution_confirmed=True)
        self.assertFalse(self.activity()["builder"]["active"])
        self.mission("mission", "uncertain")
        self.event("worker.turn.started", "interrupted", activity="model_turn", remote_execution_confirmed=True)
        self.assertEqual(self.activity()["builder"]["state"], "uncertain")

    def test_controller_operations_are_attributed_without_model_claims(self):
        with self.ledger.connect() as db:
            db.execute("INSERT INTO operation_runs VALUES ('mission','running')")
        self.event("operation.step.started", "read", role="knowledge.retrieval_curator",
                   provider="controller", model=None, operation="memory.recall", controller_instance="operation-owner")
        with patch("orchestration_interface.runbooks.active_run_ids", return_value={"mission"}):
            value = self.activity()["knowledge.retrieval_curator"]
        self.assertEqual(value["activity_kind"], "controller_operation")
        self.assertTrue(value["active"])
        self.assertFalse(value["remote_execution_confirmed"])
        self.assertEqual(value["operation"], "memory.recall")
        self.assertEqual(self.activity()["knowledge.retrieval_curator"]["state"], "uncertain")
        self.event("operation.step.finished", "read", role="knowledge.retrieval_curator",
                   provider="controller", status="completed", controller_instance="operation-owner")
        value = self.activity()["knowledge.retrieval_curator"]
        self.assertEqual(value["last_result"]["verification"], "controller")
        self.assertFalse(value["active"])

    def test_legacy_session_needs_a_real_turn_not_just_a_thread_or_lease(self):
        value = {"agents": [{"id": "legacy", "role": "builder", "status": "running", "started": 120,
                             "thread_id": "connected", "turn_id": None}]}
        with self.ledger.connect() as db:
            db.execute("INSERT INTO runs VALUES ('legacy-run','proposal','running',120,?)", (json.dumps(value),))
        self.assertEqual(self.activity()["builder"]["state"], "queued")
        value["agents"][0]["turn_id"] = "acknowledged"
        with self.ledger.connect() as db:
            db.execute("UPDATE runs SET data=? WHERE id='legacy-run'", (json.dumps(value),))
        self.assertTrue(self.activity()["builder"]["active"])
        with self.ledger.connect() as db:
            db.execute("UPDATE runs SET status='uncertain' WHERE id='legacy-run'")
        self.assertEqual(self.activity()["builder"]["state"], "uncertain")


    def test_director_ready_is_idle_and_only_its_current_request_lights_it(self):
        self.assertEqual(self.activity()["director"]["state"], "idle")
        self.event("director.turn.started", "chat", role="director", activity="provider_request",
                   provider="local", remote_execution_confirmed=False, controller_instance="current-director")
        current = self.activity()["director"]
        self.assertTrue(current["active"])
        self.assertIn("Awaiting provider", current["operation"])
        self.event("director.turn.finished", "chat", role="director", provider="local", status="completed",
                   controller_instance="current-director")
        self.assertFalse(self.activity()["director"]["active"])
        self.event("director.turn.started", "past-owner", role="director", activity="model_turn",
                   remote_execution_confirmed=True, controller_instance="old-director")
        self.assertEqual(self.activity()["director"]["state"], "uncertain")


if __name__ == "__main__":
    unittest.main()
