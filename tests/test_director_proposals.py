"""Controlled transport responses exercise chat proposals without real inference."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.runtime import Director


class NativeReplyFixture:
    """Implement the native protocol boundary, with explicit terminal outcomes."""

    instances = []
    answer = ""
    hold = False

    def __init__(self, executable, notify):
        self.notify = notify
        self.process = SimpleNamespace(poll=lambda: None)
        self.calls = []
        self.started = threading.Event()
        self.instances.append(self)

    def models(self):
        return [{"model": "gpt-6-luna", "supportedReasoningEfforts": [{"reasoningEffort": "low"}]}]

    def request(self, method, params, timeout=30):
        self.calls.append((method, params))
        if method in {"thread/start", "thread/resume"}:
            return {"thread": {"id": "proposal-fixture-thread"}}
        if method == "turn/start":
            self.notify("turn/started", {"threadId": "proposal-fixture-thread", "turn": {"id": "proposal-fixture-turn"}})
            self.notify("item/agentMessage/delta", {"threadId": "proposal-fixture-thread", "delta": self.answer})
            self.started.set()
            if not self.hold:
                self.finish("completed")
            return {"turn": {"id": "proposal-fixture-turn"}}
        if method == "turn/interrupt":
            self.finish("interrupted")
            return {}
        raise AssertionError(method)

    def finish(self, status):
        self.notify("turn/completed", {"threadId": "proposal-fixture-thread", "turn": {"id": "proposal-fixture-turn", "status": status}})

    def close(self):
        self.notify("connection/closed", {})


class DirectorProposalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ledger = Ledger(self.root / "private")
        self.director = Director(self.ledger, self.root)
        self.director.configure_chat("codex")
        self.addCleanup(self.director.close)
        self.proposed = []
        self.director.action_handler = self.capture
        self.director.workflow_context = lambda: {"setup_ready": True, "latest": None}
        NativeReplyFixture.instances = []
        NativeReplyFixture.hold = False
        NativeReplyFixture.answer = ""
        self.protocol = patch("orchestration_interface.runtime.CodexRPC", NativeReplyFixture)
        self.protocol.start()
        self.addCleanup(self.protocol.stop)

    def capture(self, action, source_message):
        """Record a reviewed draft boundary; this fixture has no execution path."""
        if (not isinstance(action, dict) or action.get("workflow") not in
                {"assemble_environment", "interface_change", "environment_check"} or
                set(action) - {"workflow", "objective", "acceptance"}):
            raise ValueError("Unsupported workflow proposal")
        self.proposed.append({"action": action, "source_message": source_message})
        return {"id": "reviewed-fixture", "workflow": action["workflow"], "approved": False, "status": "reviewed"}

    @staticmethod
    def envelope(proposal=None):
        return json.dumps({"reply": "Review the proposal before any work starts.", "proposal": proposal})

    def join(self):
        self.director.worker.join(3)
        self.assertFalse(self.director.worker.is_alive())

    def assistants(self):
        return [message["text"] for message in self.ledger.snapshot()["messages"] if message["role"] == "assistant"]

    def http(self, content, prompt="Assess and assemble this workspace", finish_reason="stop", complete=None, usage=None):
        self.director.configure_chat("compatible", "fixture/http-model", endpoint="http://127.0.0.1:12345/v1")
        response = {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}], "usage": usage or {}}
        with patch.object(self.director.compatible, "complete", side_effect=complete, return_value=response) as provider:
            self.director.chat(prompt)
            self.join()
        return provider

    def test_native_schema_reply_creates_one_unapproved_proposal_at_the_actual_user_message(self):
        self.ledger.add_message("user", "An earlier unrelated question")
        action = {"workflow": "assemble_environment", "objective": "Assess this workspace and assemble its operating contracts"}
        NativeReplyFixture.answer = self.envelope(action)
        self.director.chat("Assess and assemble this workspace")
        self.join()
        self.assertEqual(self.director.state, "ready", self.director.error)
        self.assertEqual(self.assistants(), ["Review the proposal before any work starts."])
        user = [message for message in self.ledger.snapshot()["messages"] if message["role"] == "user"][-1]
        self.assertEqual(self.proposed, [{"action": action, "source_message": user["sequence"]}])
        calls = NativeReplyFixture.instances[0].calls
        turn = next(params for method, params in calls if method == "turn/start")
        self.assertIsInstance(turn.get("outputSchema"), dict)
        self.assertEqual(sum(method == "turn/start" for method, _ in calls), 1)
        self.assertNotIn("approved", self.proposed[0]["action"])

    def test_http_structured_reply_preserves_exact_acceptance_without_json_in_history(self):
        action = {"workflow": "interface_change", "objective": "Use cyan and magenta in the interface", "acceptance": ["The main chat remains readable on a phone"]}
        provider = self.http(self.envelope(action), "Use cyan and magenta")
        self.assertEqual(self.director.state, "ready", self.director.error)
        self.assertEqual(self.proposed[0]["action"], action)
        self.assertEqual(self.proposed[0]["source_message"], self.ledger.snapshot()["messages"][0]["sequence"])
        self.assertEqual(self.assistants(), ["Review the proposal before any work starts."])
        self.assertIn("proposal", provider.call_args.args[0][0]["content"])
        self.assertIn("JSON", provider.call_args.args[0][0]["content"])

    def test_http_prose_wrapped_single_envelope_preserves_the_proposal_and_actual_source(self):
        self.ledger.add_message("user", "An earlier question unrelated to the new proposal")
        action = {"workflow": "environment_check", "objective": "Compare the observed workspace to its accepted baseline",
                  "acceptance": ['Report the literal evidence label {"ready":true} without changing services']}
        content = "I have prepared the requested bounded review.\n" + self.envelope(action)
        self.http(content, "Check this environment against its accepted baseline")
        self.assertEqual(self.director.state, "ready", self.director.error)
        source = [row for row in self.ledger.snapshot()["messages"] if row["role"] == "user"][-1]["sequence"]
        self.assertEqual(self.proposed, [{"action": action, "source_message": source}])
        self.assertEqual(self.assistants(), ["Review the proposal before any work starts."])
        events = [json.loads(row["payload"]) for row in self.ledger.snapshot()["events"]
                  if row["kind"] == "director.workflow.proposed"]
        self.assertEqual(events, [{"source_message": source, "workflow": "environment_check", "approved": False}])

    def test_http_prose_and_fences_around_one_envelope_do_not_leak_machine_data(self):
        action = {"workflow": "assemble_environment", "objective": "Assemble the workspace operating contracts"}
        self.http("Here is the scoped proposal.\n```json\n" + self.envelope(action) + "\n```\nReview it before execution.")
        self.assertEqual(self.proposed[0]["action"], action)
        self.assertEqual(self.assistants(), ["Review the proposal before any work starts."])

    def test_http_two_envelopes_or_unrelated_json_and_an_envelope_are_ambiguous(self):
        action = {"workflow": "assemble_environment", "objective": "Assemble the workspace operating contracts"}
        valid = self.envelope(action)
        for content in ("Two possible replies:\n" + valid + "\n" + valid,
                        'Metadata: {"note":"unrelated object"}\n' + valid,
                        valid + '\nMetadata: {"note":"unrelated object"}'):
            with self.subTest(content=content):
                self.http(content)
                self.assertEqual(self.proposed, [])
                self.assertEqual(self.assistants(), [])
                self.assertEqual(self.director.state, "error")

    def test_http_wrapped_malformed_or_unknown_envelope_fails_closed(self):
        invalid = [
            'A proposed answer follows: {"reply":"Unfinished","proposal":',
            'Here is a result: {"status":"not a reply envelope"}',
            'A result follows: ' + json.dumps({"reply": "Review", "proposal": None, "approved": True}),
            '{"reply":"broken prefix","proposal":\n' + self.envelope({"workflow": "environment_check", "objective": "Check sources"}),
        ]
        for content in invalid:
            with self.subTest(content=content):
                self.http(content)
                self.assertEqual(self.proposed, [])
                self.assertEqual(self.assistants(), [])
                self.assertEqual(self.director.state, "error")

    def test_invalid_http_reply_keeps_reported_usage_before_parse_failure_without_replay(self):
        usage = {"prompt_tokens": 211, "completion_tokens": 43, "total_tokens": 254}
        provider = self.http('The answer is malformed: {"reply":"incomplete","proposal":', usage=usage)
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(self.proposed, [])
        self.assertEqual(self.assistants(), [])
        events = [json.loads(row["payload"]) for row in self.ledger.snapshot()["events"]
                  if row["kind"] == "compatible.turn.finished"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["provider_usage"], usage)
        self.assertEqual(self.ledger.get("inflight"), "0")

    def test_natural_question_with_null_proposal_never_dispatches_even_if_reply_names_workflow(self):
        content = json.dumps({"reply": "assemble_environment is a recipe; it has not started.", "proposal": None})
        for provider in ("codex", "compatible"):
            with self.subTest(provider=provider):
                if provider == "codex":
                    NativeReplyFixture.answer = content
                    self.director.chat("What does assemble_environment mean?")
                    self.join()
                else:
                    self.http(content, "What does assemble_environment mean?")
                self.assertEqual(self.proposed, [])
                self.assertEqual(self.assistants()[-1], "assemble_environment is a recipe; it has not started.")

    def test_native_partial_json_and_interrupted_reply_are_not_visible_or_proposed(self):
        NativeReplyFixture.hold = True
        content = self.envelope({"workflow": "assemble_environment", "objective": "Assess this workspace"})
        NativeReplyFixture.answer = content[:-2]
        self.director.chat("Assess this workspace")
        for _ in range(100):
            if NativeReplyFixture.instances:
                break
            threading.Event().wait(.005)
        self.assertTrue(NativeReplyFixture.instances[0].started.wait(2))
        self.assertEqual(self.director.snapshot()["partial"], "")
        NativeReplyFixture.instances[0].notify("item/agentMessage/delta", {
            "threadId": "proposal-fixture-thread", "delta": content[-2:]})
        self.assertEqual(self.director.snapshot()["partial"], "Review the proposal before any work starts.")
        self.director.stop()
        self.join()
        self.assertEqual(self.proposed, [])
        self.assertFalse(any('"proposal"' in message for message in self.assistants()))
        self.assertFalse(any(message.lstrip().startswith("{") for message in self.assistants()))

    def test_native_connection_loss_does_not_file_structured_partial_as_a_reply(self):
        NativeReplyFixture.hold = True
        NativeReplyFixture.answer = '{"reply":"Still incomplete","proposal":'
        self.director.chat("Assess this workspace")
        for _ in range(100):
            if NativeReplyFixture.instances:
                break
            threading.Event().wait(.005)
        fixture = NativeReplyFixture.instances[0]
        self.assertTrue(fixture.started.wait(2))
        fixture.notify("connection/closed", {})
        self.join()
        self.assertEqual(self.proposed, [])
        self.assertEqual(self.assistants(), [])
        self.assertEqual(sum(method == "turn/start" for method, _ in fixture.calls), 1)

    def test_http_stopped_response_never_prepares_its_proposal(self):
        content = self.envelope({"workflow": "assemble_environment", "objective": "Assess this workspace"})
        def completed_after_stop(*args, **kwargs):
            kwargs["on_submitted"]()
            self.director.stop()
            return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
        self.http(content, complete=completed_after_stop)
        self.assertEqual(self.proposed, [])
        self.assertEqual(self.assistants(), [])

    def test_truncated_http_generation_cannot_prepare_an_apparently_complete_proposal(self):
        self.http(self.envelope({"workflow": "assemble_environment", "objective": "Assess this workspace"}), finish_reason="length")
        self.assertEqual(self.proposed, [])
        self.assertFalse(any('"proposal"' in message for message in self.assistants()))

    def test_malformed_or_authority_expanding_envelope_never_dispatches_or_leaks_json(self):
        invalid = [
            '{"reply":"Review the proposal","proposal":',
            json.dumps({"reply": 17, "proposal": None}),
            json.dumps({"reply": "Review", "proposal": None, "approved": True}),
            self.envelope({"workflow": "assemble_environment", "objective": "Assess", "approved": True}),
        ]
        for content in invalid:
            with self.subTest(content=content):
                self.http(content)
                self.assertEqual(self.proposed, [])
                self.assertFalse(any(message.lstrip().startswith("{") for message in self.assistants()))

    def test_legacy_fenced_proposal_remains_compatible_and_machine_block_is_hidden(self):
        action = {"workflow": "environment_check", "objective": "Compare the workspace to its accepted baseline"}
        source = self.ledger.add_message("user", "Compare this environment with its accepted baseline")
        self.director._deliver("Review this read-only check.\n```oi-workflow\n" + json.dumps(action) + "\n```", source)
        self.assertEqual(self.proposed[0]["action"], action)
        self.assertEqual(self.assistants(), ["Review this read-only check."])


if __name__ == "__main__":
    unittest.main()
