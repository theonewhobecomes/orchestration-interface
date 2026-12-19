"""Actual project ledgers, with no externally connected providers."""
import hashlib
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from orchestration_interface import manifest
from orchestration_interface.ledger import Ledger
from orchestration_interface.provider_workers import ProviderWorkers, assignment_bytes
from orchestration_interface.runtime import Director


class ManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.ledger = Ledger(self.root / "state")

    def test_role_notes_have_one_attribution_and_leave_prose_local(self) -> None:
        with self.ledger.connect() as db:
            write = manifest.post_role
            with self.assertRaises(ValueError):
                write(db, "builder", "Use local evidence", "blocker", "check")
            db.execute("BEGIN IMMEDIATE")
            row = write(db, "builder", "Use local evidence", "blocker", "check")
            self.assertEqual(row, write(db, "builder", "Use local evidence", "blocker", "check"))
            for role, kind in (("owner", "lesson"), ("installer", "handoff"), ("builder", "decision")):
                with self.assertRaises(ValueError):
                    write(db, role, "Forbidden", kind, "invalid")
        self.assertEqual(row["actor"], row["thread"])
        self.assertEqual([row], manifest.snapshot(self.ledger, thread="builder")["entries"])
        self.assertFalse(manifest.owner_notes(self.ledger, "builder", 0))
        self.assertNotIn("Use local evidence", json.dumps(manifest.context(self.ledger)))

    def test_older_events_backfill_once_and_projects_stay_separate(self) -> None:
        self.ledger.record("mission.held", "first", {"error": "private"})
        with self.ledger.connect() as db:
            db.execute("DROP TABLE manifest_notes")
            db.execute("DROP TABLE manifest_index")
        for _ in range(2):
            existing = Ledger(self.root / "state")
            self.assertEqual([m["kind"] for m in manifest.snapshot(existing)["entries"]], ["mission.held"])
            self.assertEqual(len(existing.receipts()), 1)
        self.assertEqual(manifest.snapshot(Ledger(self.root / "second"))["entries"], [])

    def test_event_and_index_are_atomic_and_notes_do_not_dispatch(self) -> None:
        with self.assertRaises(RuntimeError), self.ledger.connect() as db:
            self.ledger._event(db, "mission.completed", "test", {})
            raise RuntimeError("Abort")
        self.assertFalse(manifest.snapshot(self.ledger)["entries"])
        for kind in ("handoff", "blocker", "lesson", "decision"):
            note = manifest.post(self.ledger, "Private draft", kind=kind)
            self.assertEqual(note, manifest.note(self.ledger, note["sequence"]))
        self.assertFalse(self.ledger.snapshot()["messages"])
        self.assertFalse(self.ledger.run_snapshot()["runs"])
        self.assertTrue(all(x["kind"].startswith("manifest.") for x in self.ledger.receipts()))

    def test_cannot_retarget_or_rewrite_an_existing_handoff(self) -> None:
        original = manifest.post(self.ledger, "Private handoff", thread="builder")
        for sql in ("UPDATE manifest_index SET thread='installer'", "DELETE FROM manifest_index",
                    "UPDATE manifest_notes SET body='Change the assignment'", "DELETE FROM manifest_notes"):
            with self.assertRaises(sqlite3.IntegrityError), self.ledger.connect() as db:
                db.execute(sql)
        self.assertEqual(manifest.note(self.ledger, original["sequence"]), original)
        self.assertEqual(manifest.owner_notes(self.ledger, "installer", 0), [])

    def test_same_request_concurrently_only_posts_once_per_actor(self) -> None:
        def send(_: int) -> dict:
            return manifest.post(self.ledger, "One assignment", thread="installer", request_key="same")
        with ThreadPoolExecutor(max_workers=8) as pool:
            entries = list(pool.map(send, range(16)))
        self.assertEqual(len({e["sequence"] for e in entries}), 1)
        self.assertEqual(len(self.ledger.receipts()), 1)
        with self.assertRaises(ValueError):
            manifest.post(self.ledger, "Other", request_key="same")
        installer = manifest.post_from_watch(self.ledger, "Answered", thread="installer", request_key="same")
        self.assertEqual(installer["actor"], "installer")
        with self.assertRaises(ValueError):
            manifest.note(self.ledger, installer["sequence"])

    def test_watch_filter_and_backward_pages_use_exclusive_cursors(self) -> None:
        first = manifest.post(self.ledger, "Earlier", thread="installer")
        manifest.post(self.ledger, "Other", thread="builder")
        second = manifest.post(self.ledger, "Question", thread="installer")
        manifest.post_from_watch(self.ledger, "Reply", thread="installer")
        third = manifest.post(self.ledger, "Next", thread="installer")
        self.assertEqual(manifest.owner_notes(self.ledger, "installer", first["sequence"]), [second, third])
        self.assertEqual(manifest.owner_notes(self.ledger, "installer", 0, limit=1), [first])
        latest = manifest.snapshot(self.ledger, thread="installer", limit=2)
        self.assertTrue(latest["more"])
        earlier = manifest.snapshot(self.ledger, before=latest["next_before"], thread="installer", limit=2)
        self.assertEqual(earlier["entries"], [first, second])
        self.assertFalse(earlier["more"])
        self.assertEqual(earlier["threads"], latest["threads"])
        self.assertEqual(earlier["latest"], third["sequence"])
        self.assertEqual(len(earlier["threads"]), 2)

    def test_invalid_filters_and_notes_fail_before_writing(self) -> None:
        for args in [{"thread": "absent"}, {"thread": []}, {"kind": "approval"}, {"kind": None},
                     {"request_key": ""}, {"request_key": "a"*129}]:
            with self.assertRaises(ValueError):
                manifest.post(self.ledger, "test", **args)
        for args in [{"thread": "absent"}, {"before": -1}, {"before": 2**100}, {"limit": True}, {"limit": 101}]:
            with self.assertRaises(ValueError):
                manifest.snapshot(self.ledger, **args)
        for body in ["", "  ", "A"*1201, "\x00", None, []]:
            with self.assertRaises(ValueError):
                manifest.post(self.ledger, body)
        self.assertFalse(self.ledger.receipts())

    def test_activity_history_cannot_disclose_arbitrary_payloads(self) -> None:
        private = "private-freeform"
        self.ledger.record("worker.turn.started", private,
                           {"role_id": "builder", "status": "awaiting_provider", "model": private})
        self.ledger.record("operation.step.finished", private,
                           {"role_id": "reviewer", "status": "verified", "phase": private})
        self.ledger.record("coordination.native.observed", private, {"alias": "implementation", "output": private})
        self.ledger.record("routine.completed", private, {"lesson_status": "candidate", "step": 2, "total": 2})
        self.ledger.record("delegation.granted", private, {"reason": private})
        self.ledger.record("worker.turn.finished", private,
                           {"role_id": private, "status": private, "model": private, "output": private})
        self.ledger.record("chat.provider.selected", private, {})
        snap = manifest.snapshot(self.ledger)
        self.assertEqual(len(snap["entries"]), 6)
        self.assertNotIn(private, json.dumps(snap))
        rows = {e["thread"]: e["summary"] for e in snap["threads"]}
        self.assertIn("unconfirmed", rows["builder"])
        self.assertIn("verified", rows["reviewer"])
        self.assertIn("Advisory", rows["manager.implementation"])
        self.assertIn("candidate", rows["routines"])
        self.assertIn("delegation", rows)
        manifest.post(self.ledger, private)
        for f in (manifest.context, manifest.brief):
            self.assertNotIn(private, json.dumps(f(self.ledger)))
        self.assertNotIn(private, json.dumps(self.ledger.receipts()[-1]))

    def test_native_checks_and_tool_reads_preserve_role_attribution(self) -> None:
        events = [
            ("roll_call.local.checked", {"role": "owner"}, "owner", "controller"),
            ("roll_call.role.finished", {"role": "builder", "status": "failed"}, "builder", "builder"),
            ("coordination.session.registered", {"alias": "implementation"}, "manager.implementation", "controller"),
            ("delegation.delegated", {"manager": "manager.implementation", "actor": "owner"}, "delegation", "owner"),
            ("delegation.used", {"role_id": "builder", "actor": "adapter"}, "delegation", "builder"),
            ("workers.capacity.quarantined", {}, "capacity", "controller"),
            ("workers.capacity.owner_reconciled", {}, "capacity", "owner"),
            ("knowledge.owner_decision", {"actor": "owner"}, "lessons", "owner"),
        ]
        for kind, body, _, _ in events:
            self.ledger.record(kind, "private-value", {**body, "reason": "private-value"})
        result = manifest.snapshot(self.ledger)
        self.assertNotIn("private-value", json.dumps(result))
        self.assertEqual([(row["kind"], row["thread"], row["actor"]) for row in result["entries"]],
                         [(kind, thread, actor) for kind, _, thread, actor in events])
        heads = {row["thread"]: row["summary"] for row in result["threads"]}
        self.assertIn("failed", heads["builder"])
        self.assertIn("unverified", heads["capacity"])

    def test_mission_receipts_exclude_other_subsystems_with_same_id(self) -> None:
        self.ledger.record("mission.step.blocked", "run", {"step": "build", "evidence": "private-value"})
        self.ledger.record("operation.run.finished", "run", {"status": "needs_attention"})
        self.ledger.record("intake.calendar.published", "run", {"run_id": "run", "role_id": "builder"})
        self.ledger.record("planning.interrupted", "run", {"run_id": "run"})
        assignment = manifest.assignment(self.ledger, "run")
        self.assertEqual([row["kind"] for row in assignment], ["operation.run.finished", "mission.step.blocked"])
        self.assertNotIn("private-value", json.dumps(assignment))
        heads = {row["thread"]: row["summary"] for row in manifest.brief(self.ledger)["threads"]}
        self.assertIn("Proposed", heads["builder"])
        self.assertIn("interrupted", heads["planning"])
        self.assertIn("blocked", heads["missions"])

    def test_share_receipts_and_role_triggers_use_only_known_labels(self) -> None:
        from orchestration_interface.workspace_mcp import TOOLS

        self.assertEqual(set(manifest._TOOL_ACTIONS), set(TOOLS))
        for action in ("granted", "delegated", "promoted", "revoked"):
            self.ledger.record("delegation." + action, "private", {
                "manager": "manager.implementation", "specialist": "builder" if action != "granted" else "",
                "reason": "private"})
        for status in (200, 404):
            self.ledger.record("delegation.used", "private", {
                "role_id": "builder", "tool": "workspace_manifest", "status": status, "sha256": "private"})
        self.ledger.record("delegation.used", "private", {"role_id": "private", "tool": ["private"], "status": "private"})
        for trigger in ("role_blocker", "role_handoff"):
            self.ledger.record("routine.ready", "private", {"trigger": trigger, "step": 1, "total": 2})
        rows = [row["summary"] for row in manifest.snapshot(self.ledger)["entries"]]
        self.assertNotIn("private", json.dumps(rows))
        self.assertEqual(rows[:6], [
            "Granted tools to manager.implementation.", "Delegated tools to builder.",
            "Expanded tools for builder.", "Revoked tools from builder.",
            "builder · Read Manifest · success", "builder · Read Manifest · failed (HTTP 404)"])
        self.assertIn("unconfirmed", rows[6])
        self.assertIn("role blocker", rows[7])
        self.assertIn("role handoff", rows[8])

    def test_catalog_heads_survive_an_unrelated_burst_within_context_budget(self) -> None:
        targets = manifest.snapshot(self.ledger)["targets"]
        with self.ledger.connect() as db:
            for thread in targets:
                self.ledger._event(db, "operation.step.finished", "run", {
                    "role_id": thread, "phase": "independent_review", "status": "needs_attention"})
            for _ in range(240):
                self.ledger._event(db, "worker.turn.submitted", "test", {"role_id": "reviewer"})
        populated = {h["thread"] for h in manifest.brief(self.ledger)["threads"]}
        for other in set(targets) - populated:
            manifest.post(self.ledger, "Private review", thread=other)
        for f, budget in [(manifest.context, 16384), (manifest.brief, 32768)]:
            info = f(self.ledger)
            self.assertFalse(info["truncated"])
            self.assertEqual(len(info["threads"]), len(targets))
            self.assertLessEqual(len(json.dumps(info)), budget)

    def test_director_turn_sees_new_manager_receipt_and_no_private_note(self) -> None:
        director = Director(self.ledger, self.root)
        self.addCleanup(director.close)
        director.configure_chat("compatible", "test", endpoint="http://127.0.0.1:1337/v1")
        manifest.post(self.ledger, "Private note body")
        self.ledger.record("coordination.native.observed", "m", {"alias": "implementation"})
        response = {"choices": [{"message": {"content": json.dumps({"reply": "Read", "proposal": None})},
                                 "finish_reason": "stop"}]}
        with patch.object(director.compatible, "complete", return_value=response) as provider:
            director.chat("What is the latest status?")
            director.worker.join(4)
        self.assertEqual(director.state, "ready", director.error)
        request = json.dumps(provider.call_args.args[0])
        self.assertIn("Manifest", request)
        self.assertIn("manager.implementation", request)
        self.assertNotIn("Private note body", request)

    def test_worker_receives_only_same_approved_mission_and_hash_covers_manifest(self) -> None:
        workers = ProviderWorkers(self.ledger)
        config = workers.configure([{"id": "local", "provider": "local", "model": "test",
                                     "endpoint": "http://127.0.0.1:1337/v1"}])
        with self.ledger.connect() as db:
            db.execute("CREATE TABLE missions (id TEXT PRIMARY KEY, data TEXT)")
            db.execute("INSERT INTO missions VALUES (?,?)", ("first", json.dumps({
                "approved": True, "workflow": "interface_change", "provider_revision": config["revision"]})))
        manifest.post(self.ledger, "Private note body", thread="builder")
        for role, run in [("manager.implementation", "first"), ("reviewer", "other")]:
            self.ledger.record("worker.turn.finished", "receipt", {
                "role_id": role, "run_id": run, "output": "Private verdict", "status": "completed"})
        role = {"id": "builder"}
        task = {"execution_context": {"run_id": "first"}, "objective": "Inspect evidence"}
        with patch.object(workers, "_complete_http", return_value=('{"answer":"seen"}', {})) as provider:
            result = workers.run(role, task, threading.Event(), time.monotonic()+5)
        sent = provider.call_args.args[2]
        self.assertNotIn("manifest", task)
        self.assertEqual([p["actor"] for p in sent["manifest"]], ["manager.implementation"])
        self.assertNotIn("Private", json.dumps(sent))
        self.assertEqual(result["receipt"]["task_sha256"], hashlib.sha256(assignment_bytes(role, sent)).hexdigest())

        def check_excluded() -> None:
            with patch.object(workers, "_complete_http", return_value=('{"answer":"seen"}', {})) as transport:
                workers.run(role, task, threading.Event(), time.monotonic()+5)
            self.assertNotIn("manifest", transport.call_args.args[2])

        with patch("orchestration_interface.provider_workers.MAX_ASSIGNMENT_BYTES", len(assignment_bytes(role, task))):
            check_excluded()
        with self.ledger.connect() as db:
            db.execute("UPDATE missions SET data=json_set(data,'$.workflow','capacity_probe')")
        check_excluded()
