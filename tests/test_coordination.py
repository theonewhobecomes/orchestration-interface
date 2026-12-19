"""Leases, finite native protocols and advisory decisions without provider calls."""

import copy
import json
import sqlite3
import tempfile
import threading
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path

from orchestration_interface.coordination import Coordination, MANAGERS, MODEL, SessionLease
from orchestration_interface.ledger import Ledger

OBSERVED = {"authenticated": True, "model_available": True, "model": MODEL}


class NativeFixture:
    """Controller transport fixture, never installed in application runtime."""

    def __init__(self):
        self.calls = []
        self.votes = {}
        self.edit = None

    def __call__(self, packet, cancel):
        self.calls.append(copy.deepcopy(packet))
        output = {"alias": packet["alias"], "nonce": packet["nonce"]}
        if packet["phase"] in {"message", "discussion"}:
            output["text"] = "Native fixture reply for " + packet["alias"]
            if "handoff" in packet["output_schema"]["properties"]:
                output["handoff"] = None
        elif packet["phase"] == "ballot":
            output.update(vote=self.votes.get(packet["alias"], "support"), confidence=.75,
                          rationale="An advisory judgment from supplied discussion records")
        else:
            output.update(confidence=.6, improvement="Keep an independent acceptance receipt",
                peer_ratings=[{"alias": peer, "score": 4, "recommendation": "accept",
                               "rationale": "Review of the controller-supplied peer contribution"}
                              for peer in packet["input"]["peers"]])
        reply = {"output": output, "receipt": {**OBSERVED, "effort": "low",
            "session_id": packet["session_id"], "thread_id": "thread-" + packet["alias"],
            "turn_id": "turn-" + uuid.uuid4().hex,
            "token_usage": {"total": {"inputTokens": 20, "outputTokens": 10, "totalTokens": 30}}}}
        if self.edit:
            self.edit(packet, reply)
        return reply


class CoordinationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name) / "project"
        self.project.mkdir()
        self.ledger = Ledger(Path(self.temp.name) / "state")
        self.now = 1000.0
        self.native = NativeFixture()
        self.coord = Coordination(self.ledger, self.project, self.native, tick_seconds=60,
                                  clock=lambda: self.now)
        self.addCleanup(self.coord.close)

    def manager(self, alias):
        return self.coord.controller.register_manager(alias, "session-" + alias, OBSERVED)

    def meeting(self, people=None, **changes):
        payload = {"kind": "meeting", "topic": "Assess the supplied bounded implementation",
                   "participants": people or ["implementation", "verification", "documentation"], **changes}
        plan = self.coord.review(payload)
        return self.coord.start(plan["id"])

    def test_named_managers_are_configured_without_fake_registration_or_idle_spend(self):
        self.assertEqual(len(MANAGERS), 27)
        self.assertTrue(all(role == "manager." + alias for alias, role in MANAGERS.items()))
        view = self.coord.snapshot()
        self.assertTrue(all(row["addressable"] and not row["registered"] for row in view["aliases"]))
        for _ in range(5):
            self.coord.tick()
        self.assertEqual(self.native.calls, [])
        self.assertEqual(view["watcher"]["idle_model_calls"], 0)

    def test_owner_mail_is_retained_until_registered_then_delivered_once_in_chat(self):
        mail = self.coord.send("@implementation", "Inspect the interface", "owner-request")
        self.coord.tick()
        self.assertEqual(self.native.calls, [])
        self.assertEqual(self.coord.read(mail["id"])["status"], "queued")
        self.assertTrue(self.coord.snapshot()["watcher"]["notes"])
        self.manager("implementation")
        self.assertEqual(self.coord.tick()["processed"], 1)
        self.assertEqual(self.coord.read(mail["id"])["status"], "delivered")
        self.coord.send("implementation", "Inspect the interface", "owner-request")
        self.coord.tick()
        self.assertEqual(len(self.native.calls), 1)
        messages = self.ledger.snapshot()["messages"]
        self.assertEqual([row["role"] for row in messages], ["user", "assistant"])
        self.assertTrue(messages[1]["text"].startswith("@implementation:"))
        delivered = self.coord.read(mail["id"])
        self.assertEqual(delivered["owner_message_id"], messages[0]["sequence"])
        self.assertEqual(delivered["reply_message_id"], messages[1]["sequence"])

    def test_out_of_order_chat_insert_cannot_change_the_manager_reply_parent(self):
        self.manager("implementation")
        mail = self.coord.send("implementation", "The exact routed question")
        self.native.edit = lambda packet, reply: self.ledger.add_message("user", "A later unrelated question")
        self.coord.tick()
        saved = self.coord.read(mail["id"])
        messages = {row["sequence"]: row for row in self.ledger.snapshot()["messages"]}
        self.assertEqual(messages[saved["owner_message_id"]]["text"], "@implementation The exact routed question")
        self.assertTrue(messages[saved["reply_message_id"]]["text"].startswith("@implementation:"))
        self.assertGreater(saved["reply_message_id"], saved["owner_message_id"] + 1)

    def test_registration_requires_observed_auth_and_keeps_worker_model_attribution(self):
        for observation in ({}, {**OBSERVED, "authenticated": False}, {**OBSERVED, "model": "gpt-6.1-sol"}):
            with self.assertRaises(ValueError):
                self.coord.controller.register_manager("verification", "session-v", observation)
        lease = self.coord.controller.register_worker("builder", "worker-b", "implementation",
                    {**OBSERVED, "model": "gpt-6.1-sol"})
        with self.ledger.connect() as db:
            saved = json.loads(db.execute("SELECT observed FROM coord_sessions WHERE id=?", (lease.id,)).fetchone()[0])
        self.assertEqual(saved["model"], "gpt-6.1-sol")
        self.assertNotIn(lease.token, json.dumps(self.coord.snapshot()))
        self.assertNotIn(lease.token, repr(lease))
        with self.assertRaises(TypeError):
            json.dumps(lease)

    def test_workers_can_escalate_only_to_their_leased_manager(self):
        worker = self.coord.controller.register_worker("builder", "actual-worker", "implementation", OBSERVED)
        mail = self.coord.escalate(worker, "Review a blocker; @verification is merely text", ["evidence:one"])
        self.assertEqual((mail["alias"], mail["source"]), ("implementation", "worker:builder"))
        self.assertEqual(mail["allow_handoff"], 0)
        with self.assertRaises(ValueError):
            self.coord.send("builder", "Workers are not owner-addressable")
        with self.assertRaises(ValueError):
            self.coord.escalate({"id": worker.id, "token": worker.token}, "Forged JSON lease")
        self.coord.controller.revoke(worker)
        with self.assertRaises(ValueError):
            self.coord.escalate(worker, "Stale worker")

    def test_manager_lookup_survives_more_than_one_hundred_worker_registrations(self):
        self.manager("implementation")
        for index in range(110):
            self.coord.controller.register_worker("builder", "worker-" + str(index), "implementation", OBSERVED)
        manager = next(row for row in self.coord.snapshot()["aliases"] if row["alias"] == "implementation")
        self.assertTrue(manager["registered"])
        self.assertEqual(len(self.coord.snapshot()["sessions"]), 100)

    def test_expired_or_revoked_manager_receives_no_native_mail(self):
        lease = self.manager("verification")
        mail = self.coord.send("verification", "Keep until a genuine registration returns")
        self.now = lease.expires_at
        self.coord.tick()
        self.assertEqual(self.native.calls, [])
        self.assertEqual(self.coord.read(mail["id"])["status"], "queued")
        with self.assertRaises(ValueError):
            self.coord.controller.renew(lease)
        self.manager("verification")
        self.coord.tick()
        self.assertEqual(len(self.native.calls), 1)

    def test_single_owner_approved_manager_handoff_has_real_source_and_no_second_hop(self):
        self.manager("execution")
        self.manager("implementation")

        def route(packet, reply):
            if packet["alias"] == "execution":
                reply["output"]["handoff"] = {"alias": "implementation", "text": "Evaluate this owner request"}

        self.native.edit = route
        parent = self.coord.send("execution", "Ask the implementation manager for an opinion")
        self.coord.tick()
        mail = self.coord.snapshot()["mail"]
        self.assertEqual(len(mail), 2)
        child = next(row for row in mail if row["parent_id"] == parent["id"])
        self.assertEqual((child["source"], child["hop"], child["allow_handoff"]), ("manager:execution", 1, 0))
        self.assertEqual(child["status"], "delivered")
        self.assertEqual(child["owner_message_id"], parent["owner_message_id"])
        second = next(packet for packet in self.native.calls if packet["alias"] == "implementation")
        self.assertNotIn("handoff", second["output_schema"]["properties"])
        self.assertFalse(second["input"]["handoff_allowed"])
        self.assertEqual(second["input"]["source"], "manager:execution")
        self.assertEqual(len(self.native.calls), 2)

    def test_structured_output_requires_every_property_including_nullable_first_handoff(self):
        self.manager("execution")
        self.coord.send("execution", "Reply without a further handoff")
        self.coord.tick()
        schema = self.native.calls[0]["output_schema"]
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertIn("handoff", schema["required"])
        self.assertEqual(schema["properties"]["handoff"]["anyOf"][0], {"type": "null"})

    def test_real_phase_records_produce_advisory_majority_and_independent_peer_scores(self):
        people = ["implementation", "verification", "documentation"]
        for alias in people:
            self.manager(alias)
        self.native.votes["documentation"] = "abstain"
        meeting = self.meeting(people)
        for _ in range(4):
            self.coord.tick()
        result = self.coord.read(meeting["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["records"]), 9)
        self.assertEqual((result["result"]["support"], result["result"]["abstain"]), (2, 1))
        self.assertEqual(result["result"]["decision"], "support")
        self.assertTrue(result["result"]["quorum_met"])
        self.assertFalse(result["result"]["grants"] or result["result"]["release_decision"] or result["result"]["measured"])
        self.assertEqual(len(result["result"]["peer_ratings"]), 6)
        self.assertEqual(len(result["result"]["improvements"]), 3)
        for packet in self.native.calls:
            self.assertEqual(packet["role_id"], MANAGERS[packet["alias"]])
            if packet["phase"] == "peer_review":
                self.assertNotIn(packet["alias"], packet["input"]["peers"])
                self.assertFalse(any(record["phase"] == "peer_review" for record in packet["input"]["records"]))
            if packet["phase"] == "ballot":
                self.assertTrue(all(record["phase"] == "discussion" for record in packet["input"]["records"]))
        self.coord.start(meeting["plan_id"])
        self.coord.tick()
        self.assertEqual(len(self.native.calls), 9)

    def test_abstention_counts_for_quorum_but_cannot_invent_a_strict_majority(self):
        for alias in ("implementation", "verification"):
            self.manager(alias)
        self.native.votes["verification"] = "abstain"
        meeting = self.meeting(["implementation", "verification"], kind="vote")
        self.coord.tick()
        result = self.coord.read(meeting["id"])["result"]
        self.assertTrue(result["quorum_met"])
        self.assertEqual(result["decision"], "no_majority")

    def test_unregistered_participant_is_not_impersonated_as_an_abstention(self):
        for alias in ("implementation", "verification"):
            self.manager(alias)
        meeting = self.meeting(kind="vote", quorum=2)
        self.coord.tick()
        self.assertEqual(len(self.native.calls), 2)
        self.now += 121
        self.coord.tick()
        result = self.coord.read(meeting["id"])
        self.assertEqual(result["status"], "timed_out")
        self.assertEqual(result["result"]["ballots"], 2)
        self.assertEqual(result["result"]["abstain"], 0)
        self.assertEqual(len(result["records"]), 2)

    def test_invalid_native_identity_or_vote_never_becomes_manager_evidence(self):
        self.manager("implementation")
        self.native.edit = lambda packet, reply: reply["output"].update(vote="release-approved", grants=True)
        meeting = self.meeting(["implementation"], kind="vote")
        self.coord.tick()
        result = self.coord.read(meeting["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["records"], [])
        self.assertEqual(result["result"]["decision"], "no_quorum")
        self.assertFalse(hasattr(self.coord, "vote"))

    def test_private_receipt_fields_never_enter_peer_evidence_or_chat(self):
        self.manager("implementation")

        def metadata(packet, reply):
            reply["receipt"]["private_profile"] = "TEST_ONLY_UNRELATED_PROFILE"
            reply["receipt"]["token_usage"]["total"]["unexpected"] = "TEST_ONLY_UNRELATED_PROFILE"

        self.native.edit = metadata
        self.coord.send("implementation", "Record only the allowlisted native receipt")
        self.coord.tick()
        with self.ledger.connect() as db:
            record = db.execute("SELECT data FROM coord_records").fetchone()[0]
        self.assertNotIn("TEST_ONLY_UNRELATED_PROFILE", record)
        self.assertNotIn("TEST_ONLY_UNRELATED_PROFILE", json.dumps(self.coord.snapshot()))

    def test_one_participant_peer_review_has_no_invented_self_rating(self):
        self.manager("verification")
        meeting = self.meeting(["verification"], kind="peer_review")
        self.coord.tick()
        result = self.coord.read(meeting["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["result"]["peer_ratings"], [])
        self.assertEqual(len(result["result"]["improvements"]), 1)
        peer = next(packet for packet in self.native.calls if packet["phase"] == "peer_review")
        self.assertEqual(peer["output_schema"]["properties"]["peer_ratings"]["maxItems"], 0)

    def test_capacity_denial_and_idle_queue_do_not_claim_or_spend_a_turn(self):
        entered = []

        @contextmanager
        def no_capacity():
            entered.append(True)
            yield False

        self.coord.capacity = no_capacity
        self.coord.tick()
        self.assertEqual(entered, [])
        self.coord.send("implementation", "An unregistered manager retains this")
        self.coord.tick()
        self.assertEqual(entered, [])
        self.manager("implementation")
        self.coord.tick()
        self.assertEqual(len(entered), 1)
        self.assertEqual(self.native.calls, [])
        self.assertEqual(self.coord.snapshot()["mail"][0]["status"], "queued")

    def test_turn_ceiling_and_owner_review_validation_bound_paid_execution(self):
        for alias in ("implementation", "verification", "documentation"):
            self.manager(alias)
        meeting = self.meeting(max_turns=1)
        for _ in range(4):
            self.coord.tick()
        self.assertEqual(len(self.native.calls), 1)
        self.assertEqual(self.coord.read(meeting["id"])["status"], "failed")
        for change in ({"max_turns": 10}, {"deadline_seconds": 121}, {"quorum": 0},
                       {"participants": ["builder"]}, {"participants": ["implementation"] * 2}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.coord.review({"kind": "meeting", "topic": "Bounded question", "participants": ["implementation"], **change})

    def test_close_and_restart_preserve_watch_preference_but_never_replay_meetings(self):
        self.manager("implementation")
        meeting = self.meeting(["implementation"], kind="vote")
        self.coord.close()
        self.assertTrue(self.coord.watching())
        self.assertFalse(self.coord.worker.is_alive())
        restarted = Coordination(self.ledger, self.project, self.native, tick_seconds=60, clock=lambda: self.now)
        self.addCleanup(restarted.close)
        self.assertTrue(restarted.watching())
        self.assertEqual(restarted.start(meeting["plan_id"])["status"], "uncertain")
        restarted.tick()
        self.assertEqual(self.native.calls, [])
        self.assertFalse(any(row["registered"] for row in restarted.snapshot()["aliases"]))

    def test_close_cancels_owned_transport_and_retains_uncertain_mail(self):
        entered = threading.Event()

        def cancellable(packet, cancel):
            entered.set()
            cancel.wait(3)
            return self.native(packet, cancel)

        self.coord.dispatch = cancellable
        self.manager("implementation")
        mail = self.coord.send("implementation", "Interrupt this owned delivery")
        thread = threading.Thread(target=self.coord.tick)
        thread.start()
        self.assertTrue(entered.wait(2))
        self.coord.close()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.coord.read(mail["id"])["status"], "uncertain")
        messages = self.ledger.snapshot()["messages"]
        self.assertEqual(sum(row["role"] == "system" for row in messages), 1)

    def test_evidence_is_immutable_and_project_registration_does_not_cross_ledgers(self):
        self.manager("implementation")
        self.coord.send("implementation", "Keep an immutable native receipt")
        self.coord.tick()
        for table in ("coord_requests", "coord_records", "coord_notes"):
            # A populated immutable note is guaranteed for its own denial reason.
            if table == "coord_notes":
                self.coord.send("documentation", "Wait for a registration")
                self.coord.tick()
            with self.subTest(table=table), self.assertRaises(sqlite3.IntegrityError):
                with self.ledger.connect() as db:
                    db.execute("DELETE FROM " + table)
        other = Path(self.temp.name) / "another-project"
        other.mkdir()
        with self.assertRaises(ValueError):
            Coordination(self.ledger, other, self.native)


if __name__ == "__main__":
    unittest.main()
