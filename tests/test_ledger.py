import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from orchestration_interface.contracts import fleet_manifest, validate_contract
from orchestration_interface.ledger import Ledger
from orchestration_interface.runtime import Director


def contract():
    return {"schema_version": 1, "objective": "Inspect a proposed component",
            "team": "verification", "scope": ["No edits; supplied component only"],
            "acceptance": ["Return evidence for each finding"],
            "budget": {"max_seconds": 60, "max_turns": 2, "max_tool_calls": 3}}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.ledger = Ledger(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_concurrent_duplicate_submission_creates_one_order_and_event(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.ledger.submit(contract(), "same-request"), range(16)))
        self.assertEqual(len({r["id"] for r in results}), 1)
        self.assertEqual(len(self.ledger.snapshot()["orders"]), 1)
        self.assertEqual(len(self.ledger.snapshot()["events"]), 1)

    def test_idempotency_conflict_rejected(self):
        self.ledger.submit(contract(), "one")
        other = contract()
        other["objective"] = "Different work"
        with self.assertRaises(ValueError):
            self.ledger.submit(other, "one")

    def test_persistence_and_cancellation_revision(self):
        order = self.ledger.submit(contract(), "one")
        reopened = Ledger(self.path)
        reopened.cancel(order["id"], 1)
        with self.assertRaises(ValueError):
            reopened.cancel(order["id"], 1)
        result = reopened.snapshot()["orders"][0]
        self.assertEqual((result["status"], result["revision"]), ("cancelled", 2))
        self.assertEqual(len(reopened.snapshot()["events"]), 2)

    def test_events_cannot_be_modified_or_deleted_through_sql(self):
        self.ledger.record("test", "one", {})
        for statement in ("DELETE FROM events", "UPDATE events SET kind='changed'"):
            with self.assertRaises(sqlite3.IntegrityError):
                with self.ledger.connect() as db:
                    db.execute(statement)

    def test_reject_unknown_fields_and_invalid_bounds(self):
        for edit in ({"extra": "ignored?"}, {"schema_version": True}, {"scope": []},
                     {"team": "invented"}, {"objective": " "},
                     {"budget": {"max_seconds": True, "max_turns": 1, "max_tool_calls": 0}}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                validate_contract({**contract(), **edit})

    def test_fleet_has_ten_distinct_teams_and_no_director_delegation(self):
        fleet = fleet_manifest()
        self.assertEqual(len({t["id"] for t in fleet["teams"]}), 10)
        self.assertTrue(all(1 <= t["max_specialists"] <= 8 for t in fleet["teams"]))
        self.assertGreater(len({t["max_specialists"] for t in fleet["teams"]}), 1)
        self.assertEqual(fleet["director"]["subagents"], 0)
        self.assertEqual(fleet["policy"]["specialist_subagents"], 0)

    def test_previous_inflight_turn_is_not_replayed(self):
        self.ledger.set("inflight", "1")
        director = Director(self.ledger, self.path)
        self.assertEqual(director.state, "disconnected")
        self.assertIsNone(director.worker)
        self.assertIn("not replayed", self.ledger.snapshot()["messages"][0]["text"])
        self.assertEqual(self.ledger.get("inflight"), "0")

    def test_state_cannot_resume_into_another_project(self):
        Director(self.ledger, self.path)
        with self.assertRaises(ValueError):
            Director(self.ledger, self.path / "elsewhere")

    def test_state_requires_private_directory(self):
        public = self.path / "public"
        public.mkdir(mode=0o755)
        public.chmod(0o755)
        with self.assertRaises(ValueError):
            Ledger(public)

    def test_transcript_returns_recent_messages_in_order(self):
        for i in range(110):
            self.ledger.add_message("user", str(i))
        messages = self.ledger.snapshot()["messages"]
        self.assertEqual(len(messages), 100)
        self.assertEqual((messages[0]["text"], messages[-1]["text"]), ("10", "109"))


if __name__ == "__main__":
    unittest.main()
