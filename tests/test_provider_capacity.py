"""Real controlled HTTP requests prove scheduling, pressure and unknown outcomes."""

import concurrent.futures
import json
import tempfile
import threading
import time
import unittest
import urllib.error
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.capacity import ModelSlots
from orchestration_interface.ledger import Ledger
from orchestration_interface.provider_workers import ProviderAdmission, ProviderWorkers, WorkerFailure


def wait_for(predicate, seconds=2):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Controlled provider did not reach the expected state")
        time.sleep(.004)


class ProviderCapacityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.temp.name) / "state")
        self.workers = ProviderWorkers(self.ledger)
        self.global_pool, self.workspace = ModelSlots(3), ModelSlots(3)
        self.workers.capacity_pools = lambda: [self.workspace, self.global_pool]
        self.release = threading.Event()
        self.entered = threading.Event()
        self.calls, self.active, self.peak = [], 0, 0
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                role = json.loads(data["messages"][1]["content"])["role"]["id"]
                with owner.lock:
                    owner.calls.append(role)
                    owner.active += 1
                    owner.peak = max(owner.peak, owner.active)
                try:
                    if role == "block":
                        owner.entered.set()
                        owner.release.wait(3)
                    if role == "limited":
                        response, status = {"error": self.headers.get("Authorization")}, 429
                    else:
                        response, status = {"id": "fixture-" + role, "model": data["model"],
                            "choices": [{"message": {"content": json.dumps({"answer": role})},
                                         "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 7, "completion_tokens": 3}}, 200
                    body = json.dumps(response).encode()
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except BrokenPipeError:
                        pass
                finally:
                    with owner.lock:
                        owner.active -= 1

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:" + str(self.server.server_port) + "/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.configure()

    def tearDown(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.temp.cleanup()

    def configure(self, maximum=1, aliases=False):
        routes = [{"id": "default", "provider": "local", "model": "fixture-model",
                   "endpoint": self.url, "key": "credential-canary", "max_concurrency": maximum}]
        if aliases:
            routes.append({"id": "alias", "provider": "compatible", "model": "fixture-model",
                           "endpoint": self.url.replace("127.0.0.1", "localhost") + "/",
                           "role_ids": ["alias-one", "alias-two"], "max_concurrency": 3})
        self.workers.configure(routes)

    def run_role(self, role, priority="normal", stop=None, deadline=None):
        return self.workers.run({"id": role}, {"execution_context": {"priority": priority}},
                                stop or threading.Event(), deadline or time.monotonic() + 4)

    def test_aliases_share_one_physical_cap_and_queue_consumes_no_global_slots(self):
        self.configure(aliases=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            first = pool.submit(self.run_role, "block")
            self.assertTrue(self.entered.wait(1))
            rest = [pool.submit(self.run_role, name) for name in ["alias-one", "normal", "alias-two"]]
            wait_for(lambda: self.workers.operations_snapshot()["resources"][0]["queued"] == 3)
            view = self.workers.operations_snapshot()
            self.assertEqual(self.global_pool.active, 1)
            self.assertEqual(self.workspace.active, 1)
            self.assertIs(self.workers.route_slots["default"], self.workers.route_slots["alias"])
            self.assertEqual({row["resource_hard_limit"] for row in view["routes"]}, {1})
            self.assertEqual(len(view["requests"]), 4)
            self.assertEqual(sum(row["status"] == "provider_inflight" for row in view["requests"]), 1)
            self.assertNotIn("credential-canary", json.dumps(view))
            self.assertNotIn(self.url, json.dumps(view))
            self.release.set()
            for future in [first, *rest]:
                self.assertTrue(future.result()["receipt"]["inference_verified"])
        self.assertEqual(self.peak, 1)
        self.assertEqual(len(self.calls), 4)

    def test_projects_share_canonical_resource_with_strict_minimum_alias_caps(self):
        other = ProviderWorkers(Ledger(Path(self.temp.name) / "other-state"))
        other_workspace = ModelSlots(3)
        other.capacity_pools = lambda: [other_workspace, self.global_pool]
        other.configure([{"id": "other", "provider": "compatible", "model": "fixture-model",
                          "endpoint": self.url.replace("127.0.0.1", "localhost"), "max_concurrency": 3}])
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.run_role, "block")
            self.assertTrue(self.entered.wait(1))
            second = pool.submit(other.run, {"id": "other-project"}, {}, threading.Event(), time.monotonic() + 3)
            wait_for(lambda: other.operations_snapshot()["routes"][0]["queued"] == 1)
            self.assertIs(self.workers.route_slots["default"], other.route_slots["other"])
            self.assertEqual(other.operations_snapshot()["routes"][0]["resource_hard_limit"], 1)
            self.assertEqual(self.global_pool.active, 1)
            self.assertEqual(other_workspace.active, 0)
            self.release.set()
            first.result()
            second.result()
        self.assertEqual(self.peak, 1)
        isolated = ProviderWorkers(Ledger(Path(self.temp.name) / "isolated-state"))
        separate_installation = ModelSlots(3)
        isolated.capacity_pools = lambda: [ModelSlots(3), separate_installation]
        isolated.configure([{"id": "isolated", "provider": "local", "model": "fixture-model",
                             "endpoint": self.url, "max_concurrency": 3}])
        self.assertIsNot(isolated.route_slots["isolated"], self.workers.route_slots["default"])

    def test_retired_route_stops_limiting_other_projects(self):
        other = ProviderWorkers(Ledger(Path(self.temp.name) / "other-state"))
        other.capacity_pools = lambda: [self.global_pool]
        other.configure([{"id": "other", "provider": "local", "model": "fixture-model",
                          "endpoint": self.url, "max_concurrency": 16}])
        self.assertEqual(other.route_slots["other"].limit, 1)
        self.workers.configure([{"id": "new", "provider": "local", "model": "replacement",
                                 "endpoint": self.url, "max_concurrency": 10}])
        self.assertEqual(other.route_slots["other"].limit, 16)
        self.assertEqual(set(self.workers.route_slots), {"new"})
        resources = self.workers.operations_snapshot()["resources"]
        self.assertEqual([row["model"] for row in resources], ["replacement"])
        self.assertEqual(self.calls, [])

    def test_recovery_reads_one_hold_snapshot_across_routes_and_active_workers(self):
        self.configure(maximum=3, aliases=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            running = [pool.submit(self.run_role, "block") for _ in range(2)]
            try:
                wait_for(lambda: self.active == 2)
                with patch.object(self.workers, "_unresolved", wraps=self.workers._unresolved) as scan:
                    self.assertEqual(self.workers.recover_capacity()["unresolved"], 2)
                    scan.assert_called_once()
                    scan.reset_mock()
                    self.assertEqual(len(self.workers.operations_snapshot()["requests"]), 2)
                    scan.assert_called_once()
            finally:
                self.release.set()
            for future in running:
                future.result()
        self.assertEqual(self.workers.held_groups, {})
        self.assertEqual(self.global_pool.active, 0)

    def test_workflow_priority_competes_before_atomic_resource_admission(self):
        self.global_pool.configure(1)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            with self.global_pool.admit(time.monotonic() + 3, threading.Event()):
                background = pool.submit(self.run_role, "background", "background")
                wait_for(lambda: self.workers.operations_snapshot()["routes"][0]["waiting_global"] == 1)
                high = pool.submit(self.run_role, "high", "high")
                wait_for(lambda: self.workspace.snapshot()["queued"] == 2)
                self.assertEqual(self.workers.route_slots["default"].active, 0)
                self.assertEqual(self.calls, [])
            self.assertEqual(high.result()["receipt"]["priority"], "high")
            background.result()
        self.assertEqual(self.calls, ["high", "background"])

    def test_cancelled_http_keeps_physical_occupancy_until_late_reply_is_discarded(self):
        stop = threading.Event()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.run_role, "block", "normal", stop)
            self.assertTrue(self.entered.wait(1))
            stop.set()
            with self.assertRaises(WorkerFailure) as caught:
                first.result()
        receipt = caught.exception.receipt
        self.assertEqual(receipt["status"], "uncertain")
        view = self.workers.operations_snapshot()
        self.assertEqual(len(view["quarantines"]), 1)
        self.assertEqual(self.global_pool.active, 1)
        self.assertEqual(self.active, 1)
        with self.assertRaises(RuntimeError):
            self.run_role("must-not-start", deadline=time.monotonic() + .04)
        self.assertEqual(self.calls, ["block"])
        self.release.set()
        wait_for(lambda: self.global_pool.active == 0)
        self.assertEqual(self.workers.operations_snapshot()["quarantines"], [])
        with self.ledger.connect() as db:
            original = json.loads(db.execute("SELECT payload FROM events WHERE kind='worker.turn.finished'").fetchone()[0])
            terminal = json.loads(db.execute("SELECT payload FROM events WHERE kind='workers.capacity.terminal'").fetchone()[0])
        self.assertEqual(original["status"], "uncertain")
        self.assertFalse(terminal["output_accepted"])
        self.assertTrue(terminal["terminal_evidence"]["output_discarded"])
        self.assertEqual(len(self.calls), 1)

    def test_unknown_transport_is_recovered_held_and_owner_assertion_is_not_terminal_proof(self):
        def lost_request(*args, on_submitted=None):
            on_submitted()
            raise urllib.error.URLError("lost connection")
        with patch.object(self.workers, "_http", side_effect=lost_request):
            with self.assertRaises(WorkerFailure) as caught:
                self.run_role("lost")
        receipt = caught.exception.receipt
        restarted = ProviderWorkers(self.ledger)
        fresh_workspace, fresh_installation = ModelSlots(3), ModelSlots(3)
        restarted.capacity_pools = lambda: [fresh_workspace, fresh_installation]
        restarted.recover_capacity()
        self.assertEqual(fresh_installation.active, 1)
        self.assertEqual(len(restarted.operations_snapshot()["quarantines"]), 1)
        with self.assertRaises(ValueError):
            restarted.configure([{"id": "bypass", "provider": "local", "model": "fixture-model", "endpoint": self.url}])
        with self.assertRaises(ValueError):
            restarted.record_terminal(receipt["id"], {"kind": "http_response", "physical_terminal": False})
        with self.assertRaises(ValueError):
            restarted.reconcile(receipt["id"], {"note": "Controlled server stopped"})
        resolved = restarted.reconcile(receipt["id"], {"note": "Operator verified the controlled fixture has no backend work"}, True)
        self.assertEqual(resolved["state"], "owner_reconciled")
        self.assertFalse(resolved["physical_terminal_verified"])
        self.assertEqual(fresh_installation.active, 0)
        self.assertEqual(receipt["status"], "uncertain")
        self.assertEqual(self.calls, [])
        self.workers.held_groups[receipt["id"]].release()

    def test_real_429_reduces_target_with_no_retry_and_does_not_quarantine_rejection(self):
        self.configure(maximum=4)
        with self.assertRaises(WorkerFailure) as caught:
            self.run_role("limited")
        self.assertEqual(caught.exception.receipt["http_status"], 429)
        self.assertEqual(caught.exception.receipt["status"], "failed")
        view = self.workers.operations_snapshot()
        self.assertEqual(view["routes"][0]["effective_limit"], 2)
        self.assertEqual(view["routes"][0]["rate_limited"], 1)
        self.assertEqual(view["routes"][0]["scaling"]["reason"], "rate_limited")
        self.assertEqual(view["quarantines"], [])
        self.assertEqual(self.global_pool.active, 0)
        time.sleep(.03)
        self.assertEqual(self.calls, ["limited"])
        self.assertNotIn("credential-canary", json.dumps(view))

    def test_chat_lifecycle_persists_hold_even_when_body_catches_its_exception(self):
        with self.workers.admit_chat("local", "fixture-model", self.url, time.monotonic() + 2,
                                     threading.Event()) as admission:
            admission.mark_submitted("owned-chat-receipt")
            with self.assertRaises(ValueError):
                self.workers.reconcile("owned-chat-receipt", {"note": "An active known request is not an unknown hold"}, True)
            self.assertEqual(self.global_pool.active, 1)
            admission.hold("Caught transport failure without physical terminal evidence")
        self.assertEqual(self.global_pool.active, 1)
        self.assertEqual(len(self.workers.operations_snapshot()["quarantines"]), 1)
        with self.assertRaises(ValueError):
            self.workers.record_terminal("owned-chat-receipt", {"kind": "http_response", "response_received": False})
        self.workers.record_terminal("owned-chat-receipt", {"kind": "http_response", "response_received": True,
                                                            "status": "completed", "output_discarded": True})
        self.assertEqual(self.global_pool.active, 0)
        self.assertEqual(self.calls, [])

    def test_cancel_before_background_submission_closes_admission_without_a_late_request(self):
        ready, allow_submission = threading.Event(), threading.Event()
        original = ProviderAdmission.mark_submitted
        def delayed(admission, receipt_id=None):
            ready.set()
            allow_submission.wait(2)
            return original(admission, receipt_id)
        stop = threading.Event()
        with patch.object(ProviderAdmission, "mark_submitted", delayed):
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.run_role, "cancel-before-submit", "normal", stop)
                self.assertTrue(ready.wait(1))
                stop.set()
                with self.assertRaises(WorkerFailure) as caught:
                    future.result()
                self.assertFalse(caught.exception.receipt["provider_request_attempted"])
                self.assertEqual(self.global_pool.active, 0)
                allow_submission.set()
                time.sleep(.03)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.workers.operations_snapshot()["quarantines"], [])

    def test_missing_required_key_fails_before_actual_submission_without_a_quarantine(self):
        self.workers.configure([{"id": "missing-key", "provider": "featherless", "model": "fixture-model"}])
        with self.assertRaises(WorkerFailure) as caught:
            self.run_role("key-missing")
        self.assertFalse(caught.exception.receipt["provider_request_attempted"])
        self.assertEqual(caught.exception.receipt["status"], "failed")
        self.assertEqual(self.global_pool.active, 0)
        self.assertEqual(self.workers.operations_snapshot()["quarantines"], [])
        self.assertEqual(self.calls, [])

    def test_unmatched_chat_resource_recovers_its_cap_without_exposing_endpoint_or_keys(self):
        self.workers.configure([{"id": "native", "provider": "codex", "model": "gpt-6-luna"}])
        with self.workers.admit_chat("local", "fixture-model", self.url, time.monotonic() + 2,
                                     threading.Event()) as original:
            original.mark_submitted("chat-only-unknown")
            original.hold("Controlled unknown chat outcome")
        self.addCleanup(original.group.release)
        restarted = ProviderWorkers(self.ledger)
        workspace, installation = ModelSlots(3), ModelSlots(3)
        restarted.capacity_pools = lambda: [workspace, installation]
        restarted.recover_capacity()
        self.assertEqual(installation.active, 1)
        held = restarted.operations_snapshot()
        self.assertEqual(len(held["quarantines"]), 1)
        binding = held["quarantines"][0]["resource_binding"]
        self.assertEqual(binding["hard_limit"], 1)
        self.assertNotIn(self.url, json.dumps(held))
        self.assertNotIn("credential-canary", json.dumps(held))
        self.assertEqual(next(row for row in held["resources"] if row["resource_id"] == binding["resource_id"])["active"], 1)
        with self.assertRaises(RuntimeError):
            with restarted.admit_chat("compatible", "fixture-model", self.url.replace("127.0.0.1", "localhost"),
                                       time.monotonic() + .04, threading.Event()):
                self.fail("A restart lost the unmatched chat resource's physical occupancy")
        self.assertEqual(installation.active, 1)
        restarted.reconcile("chat-only-unknown", {"note": "Controller-only fixture has no actual provider execution"}, True)
        self.assertEqual(installation.active, 0)
        self.assertEqual(self.calls, [])

    def test_two_argument_legacy_capacity_hook_is_preserved(self):
        self.workers.capacity_pools = None
        calls = []
        self.workers.capacity = lambda deadline, cancel: (calls.append((deadline, cancel)) or nullcontext())
        result = self.run_role("legacy", "high")
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["receipt"]["priority"], "high")
        self.assertEqual(result["receipt"]["routing_rule"], "default")
        self.assertEqual(result["output"]["answer"], "legacy")


if __name__ == "__main__":
    unittest.main()
