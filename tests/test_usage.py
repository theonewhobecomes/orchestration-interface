"""Quota reads and receipt-scoped estimates without provider model turns."""

import copy
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.usage import Usage


LIMITS = {
    "accountId": "PRIVATE_ACCOUNT_FIXTURE_DO_NOT_EXPORT",
    "ordinaryUsageAllowed": True,
    "rateLimitsByLimitId": {
        "codex": {"limitId": "codex", "primary": {
            "usedPercent": 20, "windowDurationMins": 300, "resetsAt": 1900000000},
            "secondary": {"usedPercent": 70, "windowDurationMins": 10080, "resetsAt": 1900010000},
            "credits": {"hasCredits": True, "unlimited": False, "balance": "0.5200560000"}},
        "separate_feature": {"limitId": "separate_feature", "primary": {
            "usedPercent": 99, "windowDurationMins": 60, "resetsAt": 1900020000}},
    },
    "rateLimitResetCredits": {"availableCount": 8},
}


class AccountProtocol:
    instances = []
    response = LIMITS
    hold = False
    error = False

    def __init__(self, executable, notify, **kwargs):
        self.calls = []
        self.closed = False
        self.started = threading.Event()
        self.release = threading.Event()
        self.instances.append(self)

    def request(self, method, params, **kwargs):
        self.calls.append((method, params))
        if method != "account/rateLimits/read":
            raise AssertionError("A usage read attempted a model or unrelated request")
        self.started.set()
        if self.hold:
            self.release.wait(3)
        if self.error:
            raise RuntimeError("Account service unavailable")
        return copy.deepcopy(self.response)

    def close(self, **kwargs):
        self.closed = True
        self.release.set()


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.temp.name))
        self.patch = patch("orchestration_interface.usage.CodexRPC", AccountProtocol)
        self.patch.start()
        AccountProtocol.instances = []
        AccountProtocol.response = copy.deepcopy(LIMITS)
        AccountProtocol.hold = AccountProtocol.error = False
        self.usage = Usage(self.ledger)

    def tearDown(self):
        self.usage.close()
        self.patch.stop()
        self.temp.cleanup()

    def refresh(self):
        self.usage.refresh()
        self.usage.worker.join(3)
        self.assertFalse(self.usage.worker.is_alive())
        return self.usage.snapshot()

    @staticmethod
    def counters(input_tokens=1000, cached=400, output=100, reasoning=50):
        return {"total": {"inputTokens": input_tokens, "cachedInputTokens": cached,
                          "outputTokens": output, "reasoningOutputTokens": reasoning,
                          "totalTokens": input_tokens + output}}

    def workflow(self, usage, model="gpt-6-luna", tier="default"):
        proposal = self.ledger.save_proposal({"model": model, "service_tier": tier, "acceptance": ["Observable outcome"]})
        run = self.ledger.create_run(proposal)
        agent = {"id": "builder-session", "model": model, "service_tier": tier,
                 "role": "builder", "effort": "low", "status": "completed", "token_usage": usage}
        self.ledger.update_run(run["id"], status="completed", agents=[agent])
        self.ledger.add_run_event(run["id"], "session.finished", {
            "agent_id": agent["id"], "role": "builder", "token_usage": usage, "status": "completed"})
        return run

    def roll_call(self, session, usage, model="gpt-6.2-astra", tier="default"):
        self.ledger.record("roll_call.role.finished", "roll-call-request", {
            "actor": "controller", "session_id": session, "thread_id": "thread-" + session,
            "role": "director", "model": model, "service_tier": tier, "effort": "low",
            "token_usage": usage, "status": "completed"})

    def test_polling_is_offline_and_unknown_is_not_zero(self):
        for _ in range(3):
            state = self.usage.snapshot()
            self.assertIsNone(state["remaining_percent"])
            self.assertIsNone(state["credits_remaining"])
            self.assertIsNone(state["tokens"])
            self.assertIsNone(state["estimated_credits"])
        self.assertEqual(AccountProtocol.instances, [])

    def test_main_codex_most_restrictive_window_and_exact_balance(self):
        state = self.refresh()
        self.assertEqual(state["remaining_percent"], 30)
        self.assertEqual(state["window_minutes"], 10080)
        self.assertIn("7-day", state["window_label"])
        self.assertEqual(len(state["windows"]), 2)
        self.assertEqual(len(state["account"]["windows"]), 3)
        self.assertEqual(state["credits_remaining"], "0.5200560000")
        self.assertEqual(state["credits_status"], "remaining")
        self.assertNotIn("PRIVATE_ACCOUNT", str(state))
        self.assertNotIn("PRIVATE_ACCOUNT", str(self.ledger.receipts()))

    def test_refresh_coalesces_and_reuses_owned_reader_without_turns(self):
        AccountProtocol.hold = True
        self.usage.refresh()
        while not AccountProtocol.instances:
            threading.Event().wait(.005)
        rpc = AccountProtocol.instances[0]
        self.assertTrue(rpc.started.wait(1))
        for _ in range(4):
            self.usage.snapshot()
            self.usage.refresh()
        self.assertEqual(len(AccountProtocol.instances), 1)
        self.assertEqual(len(rpc.calls), 1)
        rpc.release.set()
        self.usage.worker.join(3)
        AccountProtocol.hold = False
        self.refresh()
        self.assertEqual(len(AccountProtocol.instances), 1)
        self.assertEqual(rpc.calls, [("account/rateLimits/read", {})] * 2)

    def test_credits_unlimited_and_missing_balance_are_distinct(self):
        bucket = AccountProtocol.response["rateLimitsByLimitId"]["codex"]
        bucket["credits"] = {"hasCredits": True, "unlimited": True, "balance": None}
        state = self.refresh()
        self.assertTrue(state["unlimited"])
        self.assertEqual(state["credits_status"], "unlimited")
        self.assertIsNone(state["credits_remaining"])
        bucket["credits"] = {"hasCredits": False, "unlimited": False}
        state = self.refresh()
        self.assertIsNone(state["credits_remaining"])
        self.assertEqual(state["credits_status"], "unavailable")
        self.assertIsNone(state["unlimited"])

    def test_explicit_zero_balance_is_available_and_reset_credits_are_not_balance(self):
        AccountProtocol.response["rateLimitsByLimitId"]["codex"]["credits"]["balance"] = "0"
        state = self.refresh()
        self.assertEqual(state["credits_remaining"], "0")
        self.assertFalse(state["unlimited"])
        self.assertEqual(state["credits_status"], "remaining")

    def test_legacy_single_bucket_is_supported_and_separate_bucket_not_substituted(self):
        AccountProtocol.response = {"rateLimits": copy.deepcopy(LIMITS["rateLimitsByLimitId"]["codex"])}
        self.assertEqual(self.refresh()["remaining_percent"], 30)
        AccountProtocol.response = {"rateLimitsByLimitId": {
            "separate_feature": LIMITS["rateLimitsByLimitId"]["separate_feature"]}}
        state = self.refresh()
        self.assertIsNone(state["remaining_percent"])
        self.assertIsNone(state["credits_remaining"])

    def test_account_failure_drops_current_values_without_automatic_retries(self):
        self.refresh()
        AccountProtocol.error = True
        state = self.refresh()
        self.assertEqual(state["account"]["status"], "error")
        self.assertIsNone(state["remaining_percent"])
        self.assertIsNone(state["credits_remaining"])
        self.assertEqual(len(AccountProtocol.instances), 1)
        self.assertTrue(AccountProtocol.instances[0].closed)
        self.usage.snapshot()
        self.assertEqual(len(AccountProtocol.instances), 1)

    def test_invalid_numeric_quota_or_balance_remains_unavailable(self):
        bucket = AccountProtocol.response["rateLimitsByLimitId"]["codex"]
        bucket["primary"]["usedPercent"] = True
        bucket["secondary"]["usedPercent"] = -1
        bucket["credits"]["balance"] = "NaN"
        state = self.refresh()
        self.assertIsNone(state["remaining_percent"])
        self.assertIsNone(state["credits_remaining"])

    def test_workflow_receipt_and_snapshot_are_counted_once_cache_not_double_billed(self):
        self.workflow(self.counters())
        state = self.usage.snapshot()
        # 600 uncached * 2.5 + 400 cached * .25 + 100 output * 12.5.
        self.assertAlmostEqual(state["estimated_credits"], .00285)
        self.assertEqual(state["tokens"], 1100)
        self.assertEqual(state["scope"]["session_count"], 1)
        self.assertEqual(state["scope"]["tokens"]["reasoning_output_tokens"], 50)
        self.assertEqual(state["by_role"][0]["role"], "builder")
        self.assertIsNotNone(state["scope"]["sessions"][0]["receipt_sequence"])
        self.assertEqual(AccountProtocol.instances, [])

    def test_roll_call_deduplicates_cumulative_session_reports_and_separates_models(self):
        self.workflow(self.counters())
        self.roll_call("attempt-1", self.counters(), "gpt-6.2-astra")
        self.roll_call("attempt-1", self.counters(), "gpt-6.2-astra")
        state = self.usage.snapshot()
        self.assertEqual(state["scope"]["session_count"], 2)
        self.assertEqual(state["tokens"], 2200)
        self.assertAlmostEqual(state["estimated_credits"], .22685)
        self.assertEqual(len(state["scope"]["per_model"]), 2)
        self.assertEqual(len(state["by_role"]), 2)

    def test_unknown_rate_tier_and_missing_counters_do_not_become_zero_cost(self):
        self.workflow(self.counters())
        self.roll_call("unknown-model", self.counters(), "unknown-model")
        self.roll_call("unknown-speed", self.counters(), "gpt-6.2-astra", "priority")
        self.roll_call("missing-usage", {}, "gpt-6-luna")
        state = self.usage.snapshot()
        self.assertIsNone(state["estimated_credits"])
        self.assertEqual(state["estimate_status"], "partial")
        self.assertAlmostEqual(state["known_estimated_credits"], .00285)
        self.assertEqual(state["tokens_status"], "partial")
        self.assertEqual(state["scope"]["priced_sessions"], 1)

    def test_missing_cached_counter_and_invalid_cached_subset_are_unpriced(self):
        usage = self.counters()
        usage["total"].pop("cachedInputTokens")
        self.roll_call("missing-cache", usage)
        self.roll_call("invalid-cache", self.counters(cached=1001))
        state = self.usage.snapshot()
        self.assertEqual(state["estimate_status"], "unavailable")
        self.assertIsNone(state["estimated_credits"])

    def test_director_counts_known_turns_separately_without_inventing_stale_usage(self):
        def record(turn, counters):
            self.ledger.record("director.usage.finished", "native-director-thread", {
                "session_id": turn, "role": "director", "model": "gpt-6.2-astra",
                "effort": "medium", "service_tier": "default",
                "token_usage": counters, "status": "completed"})
        record("turn-one", self.counters())
        record("turn-one", self.counters())
        record("turn-two", self.counters(input_tokens=2000, cached=0, output=200))
        state = self.usage.snapshot()
        self.assertEqual(state["tokens"], 3300)
        self.assertEqual(state["scope"]["session_count"], 2)
        self.assertAlmostEqual(state["estimated_credits"], .824)
        self.assertEqual(state["by_role"][0]["role"], "director")
        self.assertEqual({s["source"] for s in state["scope"]["sessions"]}, {"director"})
        record("turn-three-unknown", {})
        state = self.usage.snapshot()
        self.assertEqual(state["tokens"], 3300)
        self.assertEqual(state["tokens_status"], "partial")
        self.assertIsNone(state["estimated_credits"])
        self.assertAlmostEqual(state["known_estimated_credits"], .824)

    def test_close_preserves_ledger_and_rejects_new_refresh(self):
        self.refresh()
        self.usage.close()
        self.assertTrue(AccountProtocol.instances[0].closed)
        with self.assertRaises(RuntimeError):
            self.usage.refresh()
        self.assertTrue(self.ledger.path.exists())


if __name__ == "__main__":
    unittest.main()
