"""Durable workflow boundaries, independent of a model or running server."""

import copy
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from orchestration_interface.ledger import Ledger


def proposal(objective="Produce a concise implementation brief"):
    return {
        "objective": objective,
        "acceptance": ["Explain the implementation boundary", "List observable checks"],
        "workflow": "brief",
        "max_seconds": 600,
        "max_agents": 2,
        "max_retries": 0,
        "roles": [
            {"name": "implementer", "model": "gpt-6-astra", "effort": "medium"},
            {"name": "reviewer", "model": "gpt-6-astra", "effort": "medium"},
        ],
        "risk": "Private artifact generation only",
        "estimate": "Bounded by the approved time and agent limits",
    }


class WorkflowLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.ledger = Ledger(self.directory)

    def tearDown(self):
        self.temp.cleanup()

    def test_approved_snapshot_does_not_follow_mutable_caller_data(self):
        source = proposal()
        saved = self.ledger.save_proposal(source)
        original = copy.deepcopy(saved)
        source["acceptance"].append("Injected after approval")
        saved["roles"][0]["model"] = "unapproved-model"
        self.assertEqual(self.ledger.get_proposal(original["id"]), original)
        forged = {**original, "objective": "Changed objective", "acceptance": ["Accept anything"]}
        run = self.ledger.create_run(forged)
        self.assertEqual(run["proposal"], original)

    def test_same_proposal_starts_one_run_even_under_concurrency(self):
        saved = self.ledger.save_proposal(proposal())
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.ledger.create_run(saved), range(16)))
        self.assertEqual(len({run["id"] for run in results}), 1)
        self.assertEqual(len(self.ledger.run_snapshot()["runs"]), 1)
        events = self.ledger.snapshot()["events"]
        self.assertEqual(sum(event["kind"] == "run.approved" for event in events), 1)

    def test_distinct_proposals_cannot_obtain_two_active_runs(self):
        proposals = [self.ledger.save_proposal(proposal(str(i))) for i in range(8)]

        def start(saved):
            try:
                return self.ledger.create_run(saved)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(start, proposals))
        self.assertEqual(sum(run is not None for run in results), 1)
        self.assertEqual(len(self.ledger.run_snapshot()["runs"]), 1)

    def test_run_cannot_rewrite_approved_work_or_resume_terminal_state(self):
        saved = self.ledger.save_proposal(proposal())
        run = self.ledger.create_run(saved)
        for field, value in (("proposal", proposal("Injected")), ("objective", "Injected"),
                             ("acceptance", ["Injected"]), ("max_agents", 8),
                             ("roles", []), ("proposal_id", "another")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.ledger.update_run(run["id"], **{field: value})
        self.ledger.update_run(run["id"], status="stopped", phase="stopped")
        with self.assertRaises(ValueError):
            self.ledger.update_run(run["id"], status="running", phase="implementation")
        self.assertEqual(self.ledger.get_run(run["id"])["status"], "stopped")

    def test_restart_recovers_uncertain_without_new_run_or_proposal(self):
        saved = self.ledger.save_proposal(proposal())
        run = self.ledger.create_run(saved)
        reopened = Ledger(self.directory)
        reopened.recover_runs()
        self.assertEqual(reopened.get_run(run["id"])["status"], "uncertain")
        first = reopened.run_snapshot()
        reopened.recover_runs()
        second = reopened.run_snapshot()
        self.assertIsNone(second["active"])
        self.assertEqual(len(second["runs"]), 1)
        self.assertEqual(len(second["proposals"]), 1)
        self.assertEqual(first["runs"], second["runs"])
        events = reopened.snapshot()["events"]
        self.assertEqual(sum(event["kind"] == "run.recovered_uncertain" for event in events), 1)

    def test_proposal_is_immutable_even_through_normal_sql_updates(self):
        saved = self.ledger.save_proposal(proposal())
        for statement in ("UPDATE proposals SET data='{}'", "DELETE FROM proposals"):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                with self.ledger.connect() as db:
                    db.execute(statement)
        self.assertEqual(self.ledger.get_proposal(saved["id"]), saved)

    def test_preexisting_database_symlink_cannot_write_outside_state(self):
        outside = self.directory / "outside.db"
        outside.write_bytes(b"preserve this file")
        state = self.directory / "new-state"
        state.mkdir(mode=0o700)
        (state / "ledger.sqlite3").symlink_to(outside)
        with self.assertRaises((ValueError, OSError)):
            Ledger(state)
        self.assertEqual(outside.read_bytes(), b"preserve this file")


if __name__ == "__main__":
    unittest.main()
