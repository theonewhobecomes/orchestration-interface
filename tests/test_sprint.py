"""Opt-in project intake, native provenance and atomic proposed calendars without providers."""

import copy
import json
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path

from orchestration_interface.coordination import Coordination, MODEL, SPRINT_ROLES
from orchestration_interface.ledger import Ledger
from orchestration_interface.sprint import PHASES


OBSERVED = {"authenticated": True, "model_available": True, "model": MODEL}


class SprintNative:
    def __init__(self):
        self.calls = []
        self.edit = None

    def __call__(self, packet, cancel):
        self.calls.append(copy.deepcopy(packet))
        source = packet["input"]["proposal"]["sources"][0]["id"]
        output = {"alias": packet["alias"], "nonce": packet["nonce"], "role_id": packet["role_id"],
                  "summary": "Advisory assessment of supplied project evidence", "evidence_ids": [source]}
        phase = packet["phase"]
        if phase == "decomposer":
            output["units"] = [{"id": "bounded_task", "title": "Inspect current acceptance evidence",
                "intent": "Resolve the owner's next evidence gap", "depends_on": [], "evidence_ids": [source]}]
        elif phase == "planner":
            output.update(work=[{"unit_id": "bounded_task", "title": "Inspect current acceptance evidence",
                "owner_role_id": "builder", "acceptance": ["One linked acceptance receipt"],
                "depends_on": [], "forecast_days": 2, "evidence_ids": [source]}],
                assumptions=["Duration is a planning estimate"], risks=["Execution evidence may be incomplete"])
        elif phase == "validator":
            output.update(decision="accepted", checks=[{"unit_id": "bounded_task", "accepted": True,
                "rationale": "The proposal has a bounded independent check", "evidence_ids": [source]}])
        elif phase == "truthsayer":
            output.update(assessment="unverified", assessments=[{"target": "builder",
                "dimension": dimension, "claim": "No execution receipt supplied for this proposed work",
                "assessment": "unverified", "evidence_ids": [source]}
                for dimension in ("performance", "output", "execution", "communication")])
        elif phase == "teacher":
            output["feedback_by_audience"] = {audience: {"target": target, "observation": "Evidence remains bounded",
                "change": "Link one explicit acceptance receipt in the next report",
                "verification": "Check the cited receipt against the reported claim", "evidence_ids": [source]}
                for audience, target in (("worker", "builder"), ("manager", "manager.implementation"), ("director", "director"))}
        else:
            output["entries"] = [{"unit_id": "bounded_task", "title": "Inspect current acceptance evidence",
                "date": packet["input"]["proposal"]["today_utc"], "owner_role_id": "builder",
                "detail": "Proposed evidence review; execution remains unverified", "next_action": "Review the proposed scope",
                "priority": 1, "group": "Next sprint", "evidence_ids": [source], "existing_milestone_id": None}]
        response = {"output": output, "receipt": {**OBSERVED, "model": MODEL, "effort": "low",
            "session_id": packet["session_id"], "role_id": packet["role_id"],
            "thread_id": "native-" + uuid.uuid4().hex, "turn_id": "turn-" + uuid.uuid4().hex}}
        if self.edit:
            self.edit(packet, response)
        return response


class SprintTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name) / "project"
        self.project.mkdir()
        self.ledger = Ledger(Path(self.temp.name) / "state")
        self.now = 1796515200.0
        self.native = SprintNative()
        self.coord = Coordination(self.ledger, self.project, self.native, tick_seconds=60, clock=lambda: self.now)
        self.addCleanup(self.coord.close)

    def register(self):
        for alias in {role["manager"] for role in SPRINT_ROLES.values()}:
            self.coord.controller.register_manager(alias, "session-" + alias + "-" + uuid.uuid4().hex, OBSERVED)

    def enable(self, text="Plan the next bounded project sprint"):
        self.ledger.add_message("user", text)
        self.coord.configure_intake(True, context="Owner handoff: preserve project evidence and plan concrete acceptance.")

    def finish(self):
        for _ in range(3):
            self.coord.tick()

    def test_opt_in_and_idle_polling_spend_zero_turns(self):
        self.register()
        self.ledger.add_message("user", "Unfunded work must not dispatch")
        self.coord.tick()
        self.assertEqual(self.native.calls, [])
        self.assertFalse(self.coord.intake_status()["enabled"])
        with self.ledger.connect() as db:
            db.execute("DELETE FROM messages")
        self.coord.configure_intake(True)
        for _ in range(3):
            self.coord.tick()
        self.assertEqual(self.native.calls, [])
        self.assertEqual(self.coord.intake_status()["last_status"], "idle")

    def test_retry_reuses_decomposition_and_excludes_manager_work_assignments(self):
        self.register()
        self.enable()
        self.native.edit = lambda p, r: r["output"]["work"][0].update(owner_role_id="manager.execution") if p["phase"] == "planner" else None
        self.finish()
        failed = self.coord.intake_status()["latest"]
        self.assertEqual(failed["status"], "failed")
        self.native.edit = None
        retry = self.coord.intake.retry(failed["id"])
        self.assertEqual(self.coord.intake.retry(failed["id"]), retry)
        self.finish()
        latest = self.coord.intake_status()["latest"]
        self.assertEqual(latest["id"], retry["id"])
        self.assertEqual(latest["status"], "completed")
        self.assertEqual(latest["turns_used"], 5)
        self.assertEqual(latest["record_ids"][0], failed["record_ids"][0])
        self.assertEqual(sum(p["phase"] == "decomposer" for p in self.native.calls), 1)
        choices = self.native.calls[1]["output_schema"]["properties"]["work"]["items"]["properties"]["owner_role_id"]["enum"]
        self.assertIn("builder", choices)
        self.assertNotIn("manager.execution", choices)

    def test_six_distinct_native_roles_publish_one_source_linked_proposed_calendar(self):
        self.register()
        self.enable()
        self.finish()
        latest = self.coord.intake_status()["latest"]
        self.assertEqual(latest["status"], "completed")
        self.assertEqual([packet["phase"] for packet in self.native.calls], list(PHASES))
        self.assertEqual(len({record["receipt"]["thread_id"] for record in latest["records"]}), 6)
        self.assertEqual(latest["turns_used"], 6)
        self.assertEqual([row["role"] for row in latest["roles"]], [role["title"] for role in SPRINT_ROLES.values()])
        for phase, packet in zip(PHASES, self.native.calls):
            self.assertEqual(packet["role_id"], SPRINT_ROLES[phase]["role_id"])
            self.assertEqual(packet["alias"], SPRINT_ROLES[phase]["manager"])
            self.assertFalse(packet["input"]["execution_authorized"])
            self.assert_schema_required(packet["output_schema"])
        scheduler = self.native.calls[-1]
        self.assertIsNotNone(scheduler["input"]["validated_proposal"])
        self.assertEqual([record["phase"] for record in scheduler["input"]["records"]], list(PHASES[:-1]))
        self.assertIn("NO build instructions", SPRINT_ROLES["truthsayer"]["responsibilities"])
        calendar = self.coord.intake_calendar("2026-12")
        self.assertEqual(len(calendar["items"]), 1)
        item = calendar["items"][0]
        self.assertTrue(item["proposed"])
        self.assertEqual(item["status"], "proposed")
        self.assertTrue(item["evidence"])
        self.assertEqual(len(latest["records"]), 6)
        for record in latest["records"]:
            self.assertEqual(record["role_id"], record["receipt"]["role_id"])
            self.assertFalse(record["measured"])
        self.assertEqual(self.native.calls[3]["phase"], "truthsayer")
        # Unverified execution claims are advisory and do not prohibit planning.
        self.assertEqual(latest["records"][3]["output"]["assessment"], "unverified")

    def assert_schema_required(self, schema):
        if schema.get("type") == "object":
            self.assertEqual(set(schema["required"]), set(schema["properties"]))
            self.assertFalse(schema["additionalProperties"])
            for child in schema["properties"].values():
                self.assert_schema_required(child)
        elif schema.get("type") == "array":
            self.assert_schema_required(schema["items"])
        for child in schema.get("anyOf", []):
            self.assert_schema_required(child)

    def test_missing_registration_and_capacity_do_not_dispatch(self):
        self.enable()
        self.coord.tick()
        self.assertEqual(self.native.calls, [])
        self.assertEqual(self.coord.intake_status()["latest"]["status"], "queued")
        self.register()
        from contextlib import nullcontext
        self.coord.capacity = lambda: nullcontext(False)
        self.coord.tick()
        self.assertEqual(self.native.calls, [])
        self.coord.capacity = lambda: nullcontext(True)
        self.finish()
        self.assertEqual(len(self.native.calls), 6)

    def test_schema_and_source_failures_stop_all_downstream_without_calendar(self):
        for phase, mutation in (
            ("decomposer", lambda output: output["evidence_ids"].append("invented:reference")),
            ("planner", lambda output: output["work"][0].update(owner_role_id="invented.worker")),
            ("validator", lambda output: output["checks"][0].update(accepted=False)),
            ("truthsayer", lambda output: output.update(build_instructions="Unauthorized output field")),
            ("teacher", lambda output: output["feedback_by_audience"].pop("director")),
            ("scheduler", lambda output: output["entries"][0].update(date="2099-01-01")),
        ):
            with self.subTest(phase=phase):
                self.register()
                self.ledger.add_message("user", "New project work " + phase)
                self.coord.configure_intake(True)
                self.native.calls.clear()
                self.native.edit = lambda packet, response: mutation(response["output"]) if packet["phase"] == phase else None
                self.finish()
                self.assertEqual(self.coord.intake_status()["latest"]["status"], "failed")
                self.assertEqual(len(self.native.calls), PHASES.index(phase) + 1)
                self.assertEqual(self.coord.intake_calendar("2026-12")["items"], [])
                self.now += 3601

    def test_expired_receipt_and_reused_threads_are_rejected(self):
        self.register()
        self.enable()

        def same_thread(packet, response):
            response["receipt"]["thread_id"] = "same-native-thread"

        self.native.edit = same_thread
        self.finish()
        self.assertEqual(len(self.native.calls), 2)
        self.assertEqual(self.coord.intake_status()["latest"]["status"], "failed")
        self.assertIn("distinct native thread", self.coord.intake_status()["latest"]["error"])

    def test_valid_native_validator_revision_gets_advisory_oversight_and_withholds_scheduler(self):
        self.register()
        self.enable()

        def revise(packet, response):
            if packet["phase"] == "validator":
                response["output"].update(decision="revise", summary="Name concrete UI state transitions and error acceptance checks")
                response["output"]["checks"][0].update(accepted=False, rationale="The proposed acceptance lacks observable states")

        self.native.edit = revise
        self.finish()
        latest = self.coord.intake_status()["latest"]
        self.assertEqual(latest["status"], "escalated")
        self.assertEqual(len(self.native.calls), 5)
        self.assertEqual(latest["records"][2]["output"]["decision"], "revise")
        self.assertIn("concrete UI state", latest["roles"][2]["summary"])
        for packet in self.native.calls[3:]:
            self.assertIsNone(packet["input"]["validated_proposal"])
            self.assertEqual(packet["input"]["planning_status"], "revision_requested")
            self.assertIn("remains unvalidated", packet["input"]["oversight_scope"])
        self.assertEqual([packet["phase"] for packet in self.native.calls[-2:]], ["truthsayer", "teacher"])
        saved = self.coord.read(latest["id"])
        self.assertIsNone(saved["validated_proposal"])
        self.assertIsNone(saved["calendar"])

    def test_pause_before_next_turn_and_no_publication_from_disabled_scheduler(self):
        self.register()
        self.enable()

        def pause(packet, response):
            if packet["phase"] == "validator":
                self.coord.configure_intake(False)

        self.native.edit = pause
        self.finish()
        self.assertEqual(len(self.native.calls), 3)
        self.assertFalse(self.coord.intake_status()["enabled"])
        self.assertEqual(self.coord.intake_calendar("2026-12")["items"], [])
        self.now += 3601
        self.register()
        self.enable("A separate later owner request")
        self.native.edit = lambda packet, response: self.coord.configure_intake(False) if packet["phase"] == "scheduler" else None
        self.finish()
        self.assertEqual(len(self.native.calls), 9)
        self.assertEqual(self.coord.intake_calendar("2026-12")["items"], [])

    def test_self_feedback_is_suppressed_and_new_work_is_rate_limited(self):
        self.register()
        self.enable()
        self.finish()
        old = self.coord.intake_status()["latest"]["id"]
        for _ in range(4):
            self.coord.tick()
        self.assertEqual(len(self.native.calls), 6)
        self.ledger.record("manager.usage.finished", "owned-intake-turn", {"status": "completed"})
        self.ledger.add_message("assistant", "The scheduler has proposed a calendar")
        self.now += 3601
        self.register()
        self.coord.tick()
        self.assertEqual(len(self.native.calls), 6)
        self.ledger.add_message("user", "One more scoped project improvement")
        self.finish()
        self.assertEqual(len(self.native.calls), 12)
        self.assertNotEqual(old, self.coord.intake_status()["latest"]["id"])
        self.ledger.add_message("user", "New work inside the hour must wait")
        self.coord.tick()
        self.assertEqual(len(self.native.calls), 12)
        self.assertEqual(self.coord.intake_status()["last_status"], "rate_limited")
        self.assertEqual(len(self.coord.intake_calendar("2026-12")["items"]), 1)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM intake_calendars").fetchone()[0], 2)

    def test_terminal_evidence_triggers_once_and_frozen_sources_have_truthful_bounds(self):
        self.register()
        self.coord.configure_intake(True)
        self.ledger.record("run.finished", "local-run", {"status": "failed", "error": "Local test evidence"})
        self.finish()
        latest = self.coord.intake_status()["latest"]
        self.assertEqual(latest["status"], "completed")
        self.assertTrue(any(identifier.startswith("receipt:") for identifier in latest["source_ids"]))
        self.assertIn("files were not reopened", latest["bounds"]["artifact_scope"])
        with self.ledger.connect() as db:
            row = db.execute("SELECT data,digest FROM intake_proposals WHERE id=?", (latest["proposal_id"],)).fetchone()
            proposal = json.loads(row[0])
            self.assertTrue(all(len(source["sha256"]) == 64 for source in proposal["sources"]))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE intake_proposals SET data='{}'")
        self.now += 3601
        self.register()
        self.coord.tick()
        self.assertEqual(len(self.native.calls), 6)

    def test_terminal_progress_and_finished_receipts_for_one_run_do_not_repeat_intake(self):
        self.register()
        self.coord.configure_intake(True)
        self.ledger.record("run.progress", "same-terminal-run", {"status": "completed"})
        self.finish()
        self.ledger.record("run.finished", "same-terminal-run", {"status": "completed"})
        self.now += 3601
        self.register()
        self.finish()
        self.assertEqual(len(self.native.calls), 6)

    def test_restart_marks_active_work_uncertain_without_replaying(self):
        self.register()
        self.enable()
        self.coord.tick()
        self.assertEqual(len(self.native.calls), 3)
        restarted = Coordination(self.ledger, self.project, self.native, tick_seconds=60, clock=lambda: self.now)
        self.addCleanup(restarted.close)
        self.assertEqual(restarted.intake_status()["latest"]["status"], "uncertain")
        self.now += 3601
        restarted.tick()
        self.assertEqual(len(self.native.calls), 3)
        self.assertEqual(restarted.intake_calendar("2026-12")["items"], [])

    def test_failed_scheduler_keeps_previous_calendar_and_validated_records_immutable(self):
        self.register()
        self.enable()
        self.finish()
        old = self.coord.intake_calendar("2026-12")
        self.now += 3601
        self.register()
        self.ledger.add_message("user", "Another project request")
        self.native.edit = lambda packet, response: response["output"]["entries"][0].update(owner_role_id="director") if packet["phase"] == "scheduler" else None
        self.finish()
        self.assertEqual(self.coord.intake_status()["latest"]["status"], "failed")
        self.assertEqual(self.coord.intake_calendar("2026-12"), old)
        with self.ledger.connect() as db:
            for table in ("intake_validated", "intake_calendars", "coord_requests", "coord_records"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("DELETE FROM " + table)

    def test_context_limit_and_month_validation(self):
        with self.assertRaises(ValueError):
            self.coord.configure_intake(True, "x" * 24001)
        for month in ("2026-13", "2026-1", "../../", True):
            with self.assertRaises((ValueError, TypeError)):
                self.coord.intake_calendar(month)

    def test_durable_proposal_read_preserves_original_message_and_context(self):
        self.register()
        original = self.ledger.add_message("user", "The exact owner intent to freeze")
        self.coord.configure_intake(True, context="Selected owner conversation handoff")
        self.coord.tick()
        latest = self.coord.intake_status()["latest"]
        frozen = self.coord.read(latest["proposal_id"])
        self.assertEqual(frozen["proposal"]["sources"][0]["data"]["text"], "The exact owner intent to freeze")
        with self.ledger.connect() as db:
            db.execute("UPDATE messages SET text='Changed after freezing' WHERE sequence=?", (original,))
        self.assertEqual(self.coord.read(latest["id"])["proposal"], frozen["proposal"])
        self.assertEqual(len(frozen["records"]), 3)
        self.assertIsNotNone(frozen["validated_proposal"])

    def test_deadline_and_invalid_transport_receipt_stop_further_turns(self):
        self.enable()
        self.coord.tick()
        self.now += 241
        self.register()
        self.coord.tick()
        self.assertEqual(self.native.calls, [])
        self.assertEqual(self.coord.intake_status()["latest"]["status"], "timed_out")
        self.now += 3601
        self.register()
        self.ledger.add_message("user", "Later separately funded work")
        self.native.edit = lambda packet, response: response["receipt"].update(role_id="wrong.role")
        self.finish()
        self.assertEqual(len(self.native.calls), 1)
        self.assertEqual(self.coord.intake_status()["latest"]["status"], "failed")

    def test_existing_milestones_are_explicitly_retained_and_never_rewritten(self):
        from orchestration_interface.planning import Planning
        Planning(self.ledger, self.project)
        milestone = {"id": "existing", "title": "Inspect current acceptance evidence", "date": "2026-12-06",
            "role_id": "builder", "status": "proposed", "proposed": True}
        with self.ledger.connect() as db:
            db.execute("INSERT INTO planning_milestones VALUES (?,?,?,?,?,?)", (
                "existing", "old-finding", "old-run", milestone["role_id"], milestone["date"], json.dumps(milestone)))
        self.register()
        self.enable()

        def retain(packet, response):
            if packet["phase"] == "scheduler":
                item = response["output"]["entries"][0]
                item.update(date=milestone["date"], existing_milestone_id="milestone:existing")

        self.native.edit = retain
        self.finish()
        latest = self.coord.intake_status()["latest"]
        self.assertEqual(latest["status"], "completed")
        saved = self.coord.read(latest["id"])
        self.assertEqual(saved["calendar"]["retained_milestone_ids"], ["milestone:existing"])
        self.assertEqual(self.coord.intake_calendar("2026-12")["items"], [])
        with self.ledger.connect() as db:
            self.assertEqual(json.loads(db.execute("SELECT data FROM planning_milestones WHERE id='existing'").fetchone()[0]), milestone)

    def test_calendar_concurrent_milestone_change_aborts_publication(self):
        from orchestration_interface.planning import Planning
        Planning(self.ledger, self.project)
        self.register()
        self.enable()

        def insert_after_freeze(packet, response):
            if packet["phase"] == "scheduler":
                entry = response["output"]["entries"][0]
                item = {"id": "concurrent", "title": entry["title"], "role_id": entry["owner_role_id"], "date": entry["date"]}
                with self.ledger.connect() as db:
                    db.execute("INSERT INTO planning_milestones VALUES (?,?,?,?,?,?)", (
                        "concurrent", "finding", "external-run", item["role_id"], item["date"], json.dumps(item)))

        self.native.edit = insert_after_freeze
        self.finish()
        latest = self.coord.intake_status()["latest"]
        self.assertEqual(latest["status"], "failed")
        self.assertIn("changed after intake freeze", latest["error"])
        self.assertEqual(len(latest["records"]), 5)
        self.assertEqual(self.coord.intake_calendar("2026-12")["items"], [])


if __name__ == "__main__":
    unittest.main()
