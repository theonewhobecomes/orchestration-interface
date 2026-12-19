import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.runtime import Director


class ProtocolFixture:
    """Protocol boundary fixture; never used by application runtime."""

    hold = False
    instances = []

    def __init__(self, executable, notify):
        self.notify = notify
        self.process = SimpleNamespace(poll=lambda: None)
        self.calls = []
        self.started = threading.Event()
        self.closed = False
        self.instances.append(self)

    def models(self):
        return [{"model": "gpt-6-luna", "supportedReasoningEfforts": [{"reasoningEffort": "low"}]}]

    def request(self, method, params, timeout=30):
        self.calls.append((method, params))
        if method in {"thread/start", "thread/resume"}:
            return {"thread": {"id": "test-thread"}}
        if method == "turn/start":
            self.notify("turn/started", {"threadId": "test-thread", "turn": {"id": "test-turn"}})
            self.started.set()
            if not self.hold:
                self.notify("item/agentMessage/delta", {"threadId": "test-thread", "delta": json.dumps({"reply": "A bounded proposal.", "proposal": None})})
                self.notify("turn/completed", {"threadId": "test-thread", "turn": {"id": "test-turn", "status": "completed"}})
            return {"turn": {"id": "test-turn"}}
        if method == "turn/interrupt":
            self.notify("turn/completed", {"threadId": "test-thread", "turn": {"id": "test-turn", "status": "interrupted"}})
            return {}
        raise AssertionError(method)

    def close(self):
        self.closed = True
        self.notify("connection/closed", {})


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.temp.name))
        self.director = Director(self.ledger, Path(self.temp.name))
        self.director.configure_chat("codex")
        ProtocolFixture.instances, ProtocolFixture.hold = [], False
        self.patch = patch('orchestration_interface.runtime.CodexRPC', ProtocolFixture)
        self.patch.start()

    def tearDown(self):
        self.director.close()
        self.patch.stop()
        self.temp.cleanup()

    def join(self):
        self.director.worker.join(timeout=3)
        self.assertFalse(self.director.worker.is_alive())

    def test_check_only_enumerates_models(self):
        self.director.check()
        self.join()
        self.assertEqual(self.director.state, "ready")
        self.assertEqual(ProtocolFixture.instances[0].calls, [])
        self.assertEqual(self.ledger.snapshot()["messages"], [])

    def test_chat_preserves_thread_and_commits_reply_once(self):
        self.director.chat("Plan a component")
        self.join()
        self.director.chat("Refine the boundary")
        self.join()
        calls = ProtocolFixture.instances[0].calls
        self.assertEqual([name for name, _ in calls], ["thread/start", "turn/start", "thread/resume", "turn/start"])
        self.assertEqual(calls[0][1]["sandbox"], "read-only")
        self.assertFalse(calls[0][1]["config"]["agents.enabled"])
        self.assertEqual([m["role"] for m in self.ledger.snapshot()["messages"]], ["user", "assistant", "user", "assistant"])
        self.assertEqual(self.ledger.get("director_thread"), "test-thread")
        self.assertEqual(self.ledger.get("inflight"), "0")

    def test_concurrent_turn_rejected_and_stop_acknowledged(self):
        ProtocolFixture.hold = True
        self.director.chat("Wait for a decision")
        for _ in range(100):
            if ProtocolFixture.instances:
                break
            threading.Event().wait(.01)
        self.assertTrue(ProtocolFixture.instances[0].started.wait(2))
        with self.assertRaises(ValueError):
            self.director.chat("Do not duplicate this")
        self.director.stop()
        self.join()
        self.assertEqual(self.director.state, "ready")
        self.assertTrue(any("interrupted" in m["text"] for m in self.ledger.snapshot()["messages"]))
        self.assertEqual(sum(name == "turn/start" for name, _ in ProtocolFixture.instances[0].calls), 1)

    def test_connection_loss_reports_failure_without_retry(self):
        ProtocolFixture.hold = True
        self.director.chat("Investigate")
        for _ in range(100):
            if ProtocolFixture.instances:
                break
            threading.Event().wait(.01)
        fixture = ProtocolFixture.instances[0]
        self.assertTrue(fixture.started.wait(2))
        fixture.notify("connection/closed", {})
        self.join()
        self.assertEqual(self.director.state, "error")
        self.assertEqual(sum(name == "turn/start" for name, _ in fixture.calls), 1)
        self.assertEqual(self.ledger.get("inflight"), "0")

    def test_explicit_unfinished_http_generation_cannot_release_or_deliver(self):
        from orchestration_interface.capacity import ModelSlots
        from orchestration_interface.provider_workers import ProviderWorkers

        slots = ModelSlots(1)
        workers = ProviderWorkers(self.ledger)
        workers.capacity_pools = lambda: [slots]
        self.director.configure_chat("local", "controlled-model", endpoint="http://127.0.0.1:12345/v1")
        self.director.turn_capacity = lambda deadline, cancel: workers.admit_chat(
            "local", "controlled-model", "http://127.0.0.1:12345/v1", deadline, cancel,
            request=self.director.admission_request)
        delivered = []
        self.director.action_handler = delivered.append

        def unfinished(*args, **kwargs):
            kwargs["on_submitted"]()
            return {"choices": [{"message": {"content": json.dumps({"reply": "Discard this answer.",
                "proposal": {"workflow": "interface_change", "bounds": {}, "priority": None}})},
                "finish_reason": "stop"}], "provider_evidence": {"physical_terminal": False,
                "status": "running", "job_id": "controlled-unfinished-job"}}

        with patch.object(self.director.chat_adapter(), "complete", side_effect=unfinished) as complete:
            self.director.chat("Prepare a change only after confirmed generation")
            self.join()
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(self.director.state, "error")
        self.assertIn("output was discarded", self.director.error)
        self.assertEqual(delivered, [])
        self.assertFalse(any(row["role"] == "assistant" for row in self.ledger.snapshot()["messages"]))
        self.assertEqual(slots.snapshot()["active"], 1)
        self.assertEqual(slots.snapshot()["quarantined"], 1)
        self.assertEqual(len(workers.operations_snapshot()["holds"]), 1)

    def test_late_old_terminal_cannot_finish_new_unacknowledged_turn(self):
        resolved = []
        self.director.thread_id = "shared-thread"
        self.director.state = "busy"
        self.director.native_submission_activity = "new-receipt"
        self.director.native_capacity_requests["old-turn"] = "old-receipt"
        self.director.capacity_terminal = lambda receipt, evidence: resolved.append((receipt, evidence))
        self.director._notify("turn/completed", {"threadId": "shared-thread", "turn": {
            "id": "old-turn", "status": "completed"}})
        self.assertEqual([receipt for receipt, _ in resolved], ["old-receipt"])
        self.assertFalse(self.director.finished.is_set())
        self.assertFalse(self.director.generation_terminal_confirmed)
        self.director._notify("turn/started", {"threadId": "shared-thread", "turn": {"id": "new-turn"}})
        self.director._notify("turn/completed", {"threadId": "shared-thread", "turn": {
            "id": "old-turn", "status": "completed"}})
        self.director._notify("item/agentMessage/delta", {"threadId": "shared-thread", "turnId": "old-turn", "delta": "old output"})
        self.assertEqual(self.director.partial, "")
        self.assertFalse(self.director.finished.is_set())
        self.director._notify("turn/completed", {"threadId": "shared-thread", "turn": {"status": "completed"}})
        self.assertFalse(self.director.finished.is_set())
        self.director._notify("turn/completed", {"threadId": "shared-thread", "turn": {
            "id": "new-turn", "status": "completed"}})
        self.assertTrue(self.director.finished.is_set())
        self.assertTrue(self.director.generation_terminal_confirmed)
        self.assertEqual([receipt for receipt, _ in resolved], ["old-receipt", "new-receipt"])


if __name__ == "__main__":
    unittest.main()
