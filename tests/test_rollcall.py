"""Protocol-fixture checks: these tests never contact a model provider."""

import copy
import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.rollcall import (
    EFFORT, ESCALATION_MODEL, HARD_MAX_AGENTS, MAX_AGENTS, MAX_SECONDS,
    MAX_TOTAL_TOKENS, MODEL, MODEL_CEILING, CALENDAR_ROLE, MAX_ROLES, RollCall,
)
from orchestration_interface.seed import catalog

FACTS = {"os_family": "TestOS", "cpu_architecture": "test-architecture", "logical_cpus": 4}
CONTEXT = {"baseline_id": "baseline-test", "month": "2026-12", "evidence": [
    {"id": "fact-host", "kind": "host", "facts": copy.deepcopy(FACTS)},
    {"id": "fact-services", "kind": "services", "facts": {
        "observation_basis": "local_controller_records", "workflow": "idle_record"}},
]}


def roles(count=3, team="test"):
    return [{"id": "test.role" + str(index), "team_id": team, "name": "Test role",
             "instructions": "Acknowledge the bounded, supplied handoff only."}
            for index in range(count)]


class RollCallProtocol:
    instances = []
    lock = threading.Lock()
    active = 0
    peak = 0
    active_teams = set()
    mixed_teams = False
    hold = False
    authenticated = True
    behavior = {}
    turns = []
    usage = {"inputTokens": 8, "cachedInputTokens": 3, "outputTokens": 2,
             "reasoningOutputTokens": 1, "totalTokens": 10}

    def __init__(self, executable, notify, **kwargs):
        self.notify = notify
        self.calls = []
        self.closed = False
        self.thread_id = "native-" + uuid.uuid4().hex
        self.model = None
        self.data = None
        self.live = False
        self.started = threading.Event()
        self.process = SimpleNamespace(poll=lambda: None)
        self.instances.append(self)

    def models(self):
        return [{"model": model, "supportedReasoningEfforts": [{"reasoningEffort": "low"}]}
                for model in (MODEL, ESCALATION_MODEL)]

    def request(self, method, params, **kwargs):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "account/read":
            return {"account": {"type": "chatgpt"} if self.authenticated else None}
        if method == "thread/start":
            self.model = params["model"]
            return {"thread": {"id": self.thread_id}}
        if method == "turn/start":
            self.data = json.loads(params["input"][0]["text"])
            turn_id = "turn-" + uuid.uuid4().hex
            self.turns.append({**copy.deepcopy(self.data), "model": self.model})
            with self.lock:
                self.live = True
                type(self).active += 1
                type(self).peak = max(self.peak, self.active)
                self.active_teams.add(self.data["team"])
                if len(self.active_teams) > 1:
                    type(self).mixed_teams = True
            self.notify("turn/started", {"threadId": self.thread_id, "turn": {"id": turn_id}})
            self.started.set()
            if not self.hold:
                threading.Thread(target=self.finish, args=(turn_id,), daemon=True).start()
            return {"turn": {"id": turn_id}}
        if method == "turn/interrupt":
            self.notify("turn/completed", {"threadId": self.thread_id,
                        "turn": {"id": params["turnId"], "status": "interrupted"}})
            return {}
        raise AssertionError(method)

    def finish(self, turn_id):
        time.sleep(.01)
        if self.closed:
            return
        action = self.behavior.get((self.data["role"], self.model), "valid")
        payload = {"role": self.data["role"], "nonce": self.data["nonce"],
                   "observed": self.data["predecessor"],
                   "handoff": "Verified acknowledgement by " + self.data["role"]}
        if "planning_context" in self.data:
            context = self.data["planning_context"]
            evidence_id = context["evidence"][0]["id"]
            payload["finding"] = {"summary": "Qualification is needed within " + self.data["role"],
                "evidence_ids": [evidence_id], "milestones": [{
                    "title": "Review " + self.data["role"], "due_date": context["month"] + "-15",
                    "kind": "verified" if action == "claimed-verified" else "proposed",
                    "evidence_ids": [evidence_id], "next_action": "Inspect the referenced observation under a new bounded contract."}]}
            if self.data["role"] == CALENDAR_ROLE:
                references = [{"role_id": item["role_id"], "milestone_index": index}
                              for item in self.data["findings"]
                              for index, _ in enumerate(item["finding"]["milestones"])]
                payload["calendar"] = {"groups": [{"title": "Next qualification", "priority": 1,
                    "milestone_refs": references}] if references else [],
                    "fallback": {"title": "Proposed follow-up backlog", "priority": 3}}
            if action == "evidence":
                payload["finding"]["evidence_ids"] = ["unknown-source"]
            elif action == "date":
                payload["finding"]["milestones"][0]["due_date"] = context["month"] + "-32"
            elif action == "extra":
                payload["finding"]["host_action"] = "not permitted"
            elif action == "calendar":
                payload["calendar"]["groups"] = [{"title": "Invalid reference", "priority": 1,
                    "milestone_refs": [{"role_id": "invented-role", "milestone_index": 0}]}]
            elif action == "fallback":
                payload["calendar"]["groups"] = []
            elif action == "different-evidence":
                payload["finding"]["milestones"][0]["evidence_ids"] = [context["evidence"][1]["id"]]
        if action == "nonce":
            payload["nonce"] = "incorrect"
        if action == "handoff":
            payload["observed"] = {**payload["observed"], "sha256": "incorrect"}
        if action == "tool":
            self.notify("item/started", {"threadId": self.thread_id, "turnId": turn_id,
                        "item": {"type": "commandExecution"}})
        text = "invalid JSON" if action == "invalid" else "x" * 17000 if action == "excess" else json.dumps(payload)
        self.notify("item/agentMessage/delta", {"threadId": self.thread_id,
                    "turnId": turn_id, "delta": text})
        self.notify("thread/tokenUsage/updated", {"threadId": self.thread_id,
                    "tokenUsage": {"total": self.usage}})
        self.end_active()
        self.notify("turn/completed", {"threadId": self.thread_id,
                    "turn": {"id": turn_id, "status": "failed" if action == "quota" else "completed",
                             **({"error": {"message": "Quota exceeded"}} if action == "quota" else {})}})

    def end_active(self):
        with self.lock:
            if self.live:
                self.live = False
                type(self).active -= 1
                self.active_teams.clear()
                self.active_teams.update(instance.data["team"] for instance in self.instances
                                         if instance.live)

    def close(self, **kwargs):
        self.closed = True
        self.end_active()
        self.notify("connection/closed", {})


class RollCallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = Ledger(Path(self.temp.name) / "state")
        RollCallProtocol.instances = []
        RollCallProtocol.turns = []
        RollCallProtocol.active = RollCallProtocol.peak = 0
        RollCallProtocol.active_teams = set()
        RollCallProtocol.mixed_teams = RollCallProtocol.hold = False
        RollCallProtocol.authenticated = True
        RollCallProtocol.behavior = {}
        RollCallProtocol.usage = {"inputTokens": 8, "cachedInputTokens": 3,
                                 "outputTokens": 2, "reasoningOutputTokens": 1, "totalTokens": 10}
        self.patch = patch("orchestration_interface.rollcall.CodexRPC", RollCallProtocol)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.rollcall = RollCall(self.ledger, "test-only-codex")
        self.addCleanup(self.rollcall.close)

    def join(self, timeout: float = 8) -> dict:
        self.rollcall.worker.join(timeout=timeout)
        self.assertFalse(self.rollcall.worker.is_alive())
        return self.rollcall.snapshot()["latest"]

    def test_receipt_rolls_back_if_its_snapshot_fails_before_dispatch(self):
        with self.ledger.connect() as db:
            db.executescript("""
                CREATE TRIGGER block_request BEFORE UPDATE ON roll_call_runs
                WHEN EXISTS(SELECT 1 FROM events WHERE kind='roll_call.role.requested')
                BEGIN SELECT RAISE(ABORT, 'controlled snapshot failure'); END;
            """)
        self.rollcall.start("atomic-receipt", roles(1), FACTS)
        result = self.join()
        self.assertEqual(result["status"], "failed")
        self.assertIn("controlled snapshot failure", result["error"])
        self.assertEqual(RollCallProtocol.turns, [])
        for rows in (self.ledger.receipts(), result["events"]):
            self.assertNotIn("roll_call.role.requested", [row["kind"] for row in rows])

    def test_full_catalog_produces_native_specialist_replies_and_local_owner_checks(self):
        roster = [{**role, "instructions": "Team: " + str(role["team_id"]) + "; role: " + role["id"]}
                  for role in catalog()["roles"]]
        self.assertEqual({r['id'] for r in roster}, {r['id'] for r in catalog()['roles']})
        self.rollcall.start("approved-full-roster", roster, FACTS)
        result = self.join(timeout=60)
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertTrue(all(role["status"] == "verified" and role["presence"] == "offline"
                            for role in result["roles"]))
        actual = [role for role in result["roles"] if role["kind"] == "model"]
        self.assertEqual(len(actual), len(catalog()["roles"]) - 3)
        self.assertEqual(len(RollCallProtocol.turns), len(catalog()["roles"]) - 3)
        self.assertEqual(len({turn["nonce"] for turn in RollCallProtocol.turns}), len(catalog()["roles"]) - 3)
        self.assertEqual(len({role["attempts"][0]["thread_id"] for role in actual}), len(catalog()["roles"]) - 3)
        self.assertEqual(RollCallProtocol.turns[-1]["role"], CALENDAR_ROLE)
        self.assertEqual(result["facts"], FACTS)
        self.assertEqual(result["usage"]["total_tokens"], (len(catalog()["roles"]) - 3) * 10)
        self.assertTrue(result["usage"]["complete"])
        by_id = {role["id"]: role for role in result["roles"]}
        self.assertEqual(by_id["owner"]["check"], "local_check")
        self.assertEqual(by_id["assessor"]["attempts"], [])
        self.assertEqual(by_id["director"]["check"], "rpc_health")
        self.assertFalse(RollCallProtocol.mixed_teams)
        self.assertLessEqual(RollCallProtocol.peak, MAX_AGENTS)
        with self.ledger.connect() as db:
            events = db.execute("SELECT payload FROM events WHERE kind='roll_call.role.finished'").fetchall()
        self.assertEqual(len(events), len(catalog()["roles"]) - 3)
        self.assertTrue(all(json.loads(event["payload"])["token_usage"]["total"]["totalTokens"] == 10
                            for event in events))

    def test_native_policy_is_explicit_read_only_ephemeral_and_schema_constrained(self):
        self.rollcall.start("policy", roles(1), FACTS)
        result = self.join()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["model_ceiling"], MODEL_CEILING)
        self.assertEqual(result["max_seconds"], MAX_SECONDS)
        self.assertEqual(result["max_total_tokens"], MAX_TOTAL_TOKENS)
        self.assertLessEqual(MAX_AGENTS, HARD_MAX_AGENTS)
        for rpc in RollCallProtocol.instances:
            for method, params in rpc.calls:
                if method == "thread/start":
                    self.assertEqual(params["sandbox"], "read-only")
                    self.assertTrue(params["ephemeral"])
                    self.assertFalse(params["config"]["agents.enabled"])
                    self.assertFalse(params["config"]["features.shell_tool"])
                    self.assertEqual(params["config"]["web_search"], "disabled")
                    self.assertTrue(Path(params["cwd"]).is_relative_to(self.ledger.directory))
                    self.assertFalse(Path(params["cwd"]).exists())
                if method == "turn/start":
                    self.assertEqual(params["sandboxPolicy"], {"type": "readOnly", "networkAccess": False})
                    self.assertEqual(params["effort"], EFFORT)
                    self.assertEqual(params["outputSchema"]["additionalProperties"], False)

    def test_batches_forward_actual_verified_predecessors_before_next_team(self):
        roster = roles(5, "first") + [{**roles(1)[0], "id": "next.role", "team_id": "second"}]
        self.rollcall.start("handoffs", roster, FACTS)
        result = self.join()
        self.assertEqual(result["status"], "completed")
        by_id = {turn["role"]: turn for turn in RollCallProtocol.turns}
        self.assertEqual(by_id["test.role4"]["predecessor"]["id"], "test.role3")
        self.assertEqual(by_id["next.role"]["predecessor"]["id"], "test.role4")
        self.assertFalse(RollCallProtocol.mixed_teams)
        self.assertEqual(RollCallProtocol.peak, 4)

    def test_duplicate_plan_does_not_repeat_or_widen_its_work(self):
        first = self.rollcall.start("once", roles(1), FACTS)
        self.join()
        replay = self.rollcall.start("once", roles(4), {**FACTS, "logical_cpus": 99})
        self.assertEqual(first["id"], replay["id"])
        self.assertEqual(len(RollCallProtocol.turns), 1)
        self.assertEqual(replay["facts"], FACTS)

    def test_only_one_generation_failure_can_use_the_higher_model(self):
        roster = roles(1, "first") + [{**roles(1)[0], "id": "other.role", "team_id": "second"}]
        RollCallProtocol.behavior = {("test.role0", MODEL): "invalid", ("other.role", MODEL): "nonce"}
        self.rollcall.start("one-escalation", roster, FACTS)
        result = self.join()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["escalations"], 1)
        self.assertEqual([turn["model"] for turn in RollCallProtocol.turns], [MODEL, ESCALATION_MODEL, MODEL])
        self.assertEqual(result["roles"][0]["status"], "warning")

    def test_mismatched_handoff_never_becomes_verified_even_after_escalation(self):
        RollCallProtocol.behavior = {("test.role0", model): "handoff" for model in (MODEL, ESCALATION_MODEL)}
        self.rollcall.start("bad-handoff", roles(1), FACTS)
        result = self.join()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["roles"][0]["check"], "not_run")
        self.assertNotIn("handoff", result["roles"][0])

    def test_one_recovered_generation_is_reported_with_both_native_attempts(self):
        RollCallProtocol.behavior = {("test.role0", MODEL): "invalid"}
        self.rollcall.start("recovered-generation", roles(1), FACTS)
        result = self.join()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["roles"][0]["status"], "warning")
        self.assertEqual(result["roles"][0]["check"], "native_reply")
        self.assertEqual(result["roles"][0]["model"], MODEL_CEILING)
        self.assertEqual(len(result["roles"][0]["attempts"]), 2)
        self.assertEqual(result["usage"]["total_tokens"], 20)

    def test_tool_attempt_stops_without_escalation_or_claiming_a_verified_role(self):
        RollCallProtocol.behavior = {("test.role0", MODEL): "tool"}
        self.rollcall.start("forbidden-tool", roles(1), FACTS)
        result = self.join()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["escalations"], 0)
        self.assertIn("Forbidden tool", result["error"])
        self.assertEqual(result["roles"][0]["check"], "not_run")

    def test_quota_and_output_excess_stop_without_higher_model_dispatch(self):
        for action in ("quota", "excess"):
            with self.subTest(action=action):
                RollCallProtocol.behavior = {("test.role0", MODEL): action}
                roster = roles(1, "first") + [{**roles(1)[0], "id": "later.role", "team_id": "later"}]
                before = len(RollCallProtocol.turns)
                self.rollcall.start("stop-" + action, roster, FACTS)
                result = self.join()
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["escalations"], 0)
                self.assertEqual(len(RollCallProtocol.turns) - before, 1)
                self.assertEqual(result["roles"][1]["status"], "offline")

    def test_missing_auth_stops_before_native_generation(self):
        RollCallProtocol.authenticated = False
        self.rollcall.start("no-auth", roles(1), FACTS)
        result = self.join()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(RollCallProtocol.turns, [])
        self.assertEqual(result["escalations"], 0)

    def test_unknown_usage_stays_unknown_and_reported_token_excess_stops(self):
        RollCallProtocol.usage = {}
        self.rollcall.start("unknown-usage", roles(1), FACTS)
        self.assertFalse(self.join()["usage"]["complete"])
        RollCallProtocol.usage = {"totalTokens": MAX_TOTAL_TOKENS}
        self.rollcall.start("token-limit", roles(1), FACTS)
        result = self.join()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["escalations"], 0)

    def test_stop_closes_only_owned_sessions_and_never_starts_another_team(self):
        other = RollCallProtocol("other-session", lambda *_: None)
        self.addCleanup(other.close)
        RollCallProtocol.hold = True
        roster = roles(4) + [{**roles(1)[0], "id": "later.role", "team_id": "later"}]
        self.rollcall.start("stop-owned", roster, FACTS)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and RollCallProtocol.active < 4:
            time.sleep(.01)
        self.assertEqual(RollCallProtocol.active, 4)
        self.rollcall.stop()
        result = self.join()
        self.assertEqual(result["status"], "stopped")
        self.assertFalse(other.closed)
        self.assertTrue(all(rpc.closed for rpc in RollCallProtocol.instances if rpc is not other))
        self.assertEqual(len(RollCallProtocol.turns), 4)

    def test_deadline_stops_without_retry_and_new_approval_cannot_overlap(self):
        RollCallProtocol.hold = True
        self.rollcall.start("deadline", roles(1), FACTS)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not RollCallProtocol.turns:
            time.sleep(.01)
        with self.assertRaises(ValueError):
            self.rollcall.start("overlap", roles(1), FACTS)
        self.rollcall._deadline = time.monotonic() - 1
        result = self.join()
        self.assertEqual(result["status"], "timed_out")
        self.assertEqual(len(RollCallProtocol.turns), 1)
        self.assertTrue(all(rpc.closed for rpc in RollCallProtocol.instances))

    def test_restart_marks_inflight_uncertain_without_replaying_a_plan(self):
        saved = {"id": "interrupted", "plan_id": "saved-plan", "status": "running",
                 "created": time.time(), "roles": [{"id": "partial", "status": "active", "presence": "active"}]}
        with self.ledger.connect() as db:
            db.execute("INSERT INTO roll_call_runs VALUES (?,?,?,?,?)",
                       (saved["id"], saved["plan_id"], "running", saved["created"], json.dumps(saved)))
        restarted = RollCall(self.ledger, "test-only-codex")
        self.addCleanup(restarted.close)
        result = restarted.start("saved-plan", roles(1), FACTS)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["roles"][0]["presence"], "offline")
        self.assertEqual(RollCallProtocol.instances, [])

    def test_validation_and_snapshot_never_start_models_or_read_host_facts(self):
        with patch("os.uname", side_effect=AssertionError("No host inspection")), patch(
            "os.cpu_count", side_effect=AssertionError("No host inspection"),
        ):
            self.assertIsNone(self.rollcall.snapshot()["active"])
            for roster, facts in ((roles(MAX_ROLES + 1), FACTS), (roles(1) * 2, FACTS),
                                  (roles(1), {**FACTS, "extra": "no"}), (roles(1), {})):
                with self.subTest(roster=roster[:1], facts=facts), self.assertRaises(ValueError):
                    self.rollcall.start("invalid", roster, facts)
        self.assertEqual(RollCallProtocol.instances, [])

    def test_analysis_findings_are_grounded_durable_and_calendar_runs_last(self):
        calendar = {"id": CALENDAR_ROLE, "team_id": "decomposition", "name": "Calendar specialist",
                    "instructions": "Group existing milestone references only."}
        roster = [calendar] + roles(2, "implementation") + [
            {**roles(1)[0], "id": "pipeline.checker", "team_id": "pipeline"}]
        callbacks = []

        def terminal(run):
            self.assertEqual(self.rollcall.snapshot()["latest"]["status"], "completed")
            callbacks.append(run)

        original = copy.deepcopy(CONTEXT)
        self.rollcall.start("analysis", roster, FACTS, CONTEXT, terminal)
        CONTEXT["evidence"][0]["facts"]["logical_cpus"] = 999
        try:
            result = self.join()
        finally:
            CONTEXT.clear()
            CONTEXT.update(original)
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual(result["planning_context"], original)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(RollCallProtocol.turns[-1]["role"], CALENDAR_ROLE)
        final = RollCallProtocol.turns[-1]
        self.assertEqual(len(final["findings"]), 3)
        self.assertTrue(all("finding" in role for role in result["roles"]))
        calendar_result = next(role for role in result["roles"] if role["id"] == CALENDAR_ROLE)
        self.assertEqual(len(calendar_result["calendar"]["groups"][0]["milestone_refs"]), 3)
        receipts = self.ledger.receipts(subject=result["id"])
        self.assertEqual(sum(e["kind"] == "roll_call.finding.recorded" for e in receipts), 4)
        proof = next(e for e in receipts if e["kind"] == "roll_call.calendar.validated")
        self.assertFalse(proof["payload"]["controller_verified"])
        self.rollcall.start("analysis", [], {}, None, terminal)
        self.assertEqual(len(callbacks), 1)
        self.assertFalse(RollCallProtocol.mixed_teams)
        self.assertLessEqual(result["peak_active"], MAX_AGENTS)

    def test_unknown_evidence_bad_dates_and_extra_output_cannot_become_findings(self):
        for action in ("evidence", "date", "extra"):
            with self.subTest(action=action):
                RollCallProtocol.behavior = {("test.role0", model): action for model in (MODEL, ESCALATION_MODEL)}
                self.rollcall.start("invalid-finding-" + action, roles(1), FACTS, CONTEXT)
                result = self.join()
                self.assertEqual(result["status"], "failed")
                self.assertNotIn("finding", result["roles"][0])
                self.assertEqual(result["escalations"], 1)

    def test_calendar_cannot_omit_duplicate_or_invent_prior_milestones(self):
        from orchestration_interface.rollcall import _Generation, _validate_calendar
        findings = [{"role_id": "builder", "finding": {"milestones": [{"title": "A"}]}}]
        invalid = [[], [{"role_id": "invented", "milestone_index": 0}]]
        for refs in invalid:
            with self.subTest(refs=refs), self.assertRaises(_Generation):
                _validate_calendar({"groups": [{"title": "Group", "priority": 1, "milestone_refs": refs}]}, findings)
        with self.assertRaises(_Generation):
            _validate_calendar({"groups": [
                {"title": "A", "priority": 1, "milestone_refs": [{"role_id": "builder", "milestone_index": 0}]},
                {"title": "B", "priority": 2, "milestone_refs": [{"role_id": "builder", "milestone_index": 0}]},
            ], "fallback": {"title": "Other", "priority": 3}}, findings)
        calendar = {"id": CALENDAR_ROLE, "team_id": "decomposition", "name": "Calendar", "instructions": "Group"}
        RollCallProtocol.behavior = {(CALENDAR_ROLE, model): "calendar" for model in (MODEL, ESCALATION_MODEL)}
        self.rollcall.start("bad-calendar", roles(1) + [calendar], FACTS, CONTEXT)
        result = self.join()
        self.assertEqual(result["status"], "failed")
        self.assertIn("finding", result["roles"][0])
        self.assertNotIn("calendar", result["roles"][1])

    def test_short_aliases_resolve_to_sealed_ids_and_union_independent_milestone_refs(self):
        RollCallProtocol.behavior = {("test.role0", MODEL): "different-evidence"}
        self.rollcall.start("alias-union", roles(1), FACTS, CONTEXT)
        result = self.join()
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual(result["escalations"], 0)
        role = result["roles"][0]
        self.assertEqual(role["finding"]["evidence_ids"], ["fact-host", "fact-services"])
        self.assertEqual(role["finding"]["milestones"][0]["evidence_ids"], ["fact-services"])
        self.assertEqual(role["attempts"][0]["wire_reply"]["finding"]["evidence_ids"], ["host"])
        self.assertEqual([e["id"] for e in RollCallProtocol.turns[0]["planning_context"]["evidence"]], ["host", "services"])
        self.assertEqual(result["planning_context"], CONTEXT)

    def test_calendar_fallback_groups_all_unassigned_milestones_without_manual_copy(self):
        calendar = {"id": CALENDAR_ROLE, "team_id": "decomposition", "name": "Calendar", "instructions": "Group"}
        RollCallProtocol.behavior = {(CALENDAR_ROLE, MODEL): "fallback"}
        self.rollcall.start("fallback-calendar", roles(3) + [calendar], FACTS, CONTEXT)
        result = self.join()
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual(result["escalations"], 0)
        role = next(r for r in result["roles"] if r["id"] == CALENDAR_ROLE)
        self.assertEqual(role["calendar"]["groups"][0]["title"], "Proposed follow-up backlog")
        self.assertEqual(role["calendar"]["groups"][0]["priority"], 3)
        self.assertEqual(len(role["calendar"]["groups"][0]["milestone_refs"]), 3)
        self.assertEqual(role["calendar_proof"]["fallback_count"], 3)
        self.assertEqual(role["attempts"][0]["wire_reply"]["calendar"]["groups"], [])

    def test_analysis_schema_is_explicit_and_model_verified_claim_stays_a_proposal(self):
        RollCallProtocol.behavior = {("test.role0", MODEL): "claimed-verified"}
        self.rollcall.start("claimed-observation", roles(1, "verification"), FACTS, CONTEXT)
        result = self.join()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["roles"][0]["finding"]["milestones"][0]["kind"], "verified")
        proof = next(e for e in self.ledger.receipts(subject=result["id"]) if e["kind"] == "roll_call.finding.recorded")
        self.assertFalse(proof["payload"]["controller_verified"])
        turn = next(params for rpc in RollCallProtocol.instances for method, params in rpc.calls if method == "turn/start")
        self.assertEqual(set(turn["outputSchema"]["required"]), {"role", "nonce", "observed", "handoff", "finding"})
        self.assertFalse(turn["outputSchema"]["properties"]["finding"]["additionalProperties"])

    def test_all_catalog_specialists_deliver_findings_before_final_calendar(self):
        roster = [{**role, "instructions": role["purpose"]} for role in catalog()["roles"]]
        self.rollcall.start("full-operational-analysis", roster, FACTS, CONTEXT)
        result = self.join(timeout=60)
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual(len(RollCallProtocol.turns), len(catalog()["roles"]) - 3)
        final = RollCallProtocol.turns[-1]
        self.assertEqual(final["role"], CALENDAR_ROLE)
        self.assertEqual(len(final["findings"]), len(catalog()["roles"]) - 4)
        self.assertEqual({finding["role_id"] for finding in final["findings"]},
                         {role["id"] for role in result["roles"] if role["kind"] == "model" and role["id"] != CALENDAR_ROLE})
        self.assertTrue(all(role.get("finding") for role in result["roles"] if role["kind"] == "model"))
        calendar = next(role for role in result["roles"] if role["id"] == CALENDAR_ROLE)
        self.assertEqual(len(calendar["calendar"]["groups"][0]["milestone_refs"]), len(catalog()["roles"]) - 4)
        self.assertTrue(all(turn["duty"] for turn in RollCallProtocol.turns))
        self.assertLessEqual(calendar["attempts"][0]["input_bytes"], 256 * 1024)
        self.assertTrue(calendar["attempts"][0]["input_sha256"])

    def test_context_rejects_unapproved_metadata_before_any_native_process(self):
        for mutation in (lambda c: c.update(extra="not allowed"),
                         lambda c: c["evidence"][0].update(kind="raw_files"),
                         lambda c: c["evidence"][0]["facts"].update(credentials="secret"),
                         lambda c: c["evidence"].append(copy.deepcopy(c["evidence"][0])),
                         lambda c: c.update(month="2026-13")):
            context = copy.deepcopy(CONTEXT)
            mutation(context)
            with self.assertRaises(ValueError):
                self.rollcall.start("invalid-context", roles(1), FACTS, context)
        self.assertEqual(RollCallProtocol.instances, [])

    def test_terminal_callback_preserves_partial_failure_and_records_persistence_error(self):
        RollCallProtocol.behavior = {("later.role", model): "evidence" for model in (MODEL, ESCALATION_MODEL)}
        roster = roles(1, "first") + [{**roles(1)[0], "id": "later.role", "team_id": "later"}]
        callbacks = []

        def terminal(run):
            callbacks.append(run)
            raise RuntimeError("Planning write unavailable")

        self.rollcall.start("partial-analysis", roster, FACTS, CONTEXT, terminal)
        result = self.join()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(callbacks), 1)
        self.assertIn("finding", callbacks[0]["roles"][0])
        self.assertEqual(callbacks[0]["status"], "failed")
        self.assertIn("Planning write unavailable", result["persistence_error"])


if __name__ == "__main__":
    unittest.main()
