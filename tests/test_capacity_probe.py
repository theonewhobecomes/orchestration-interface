"""Controlled HTTP echo transport and real scheduler; no inference service."""

import copy
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestration_interface.capacity import ModelSlots
from orchestration_interface.capacity_probe import execute_capacity_probe
from orchestration_interface.ledger import Ledger
from orchestration_interface.provider_workers import ProviderWorkers


class CapacityProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.temp.name) / "state")
        self.slots = ModelSlots(8)
        self.workers = ProviderWorkers(self.ledger)
        self.workers.capacity_pools = lambda: [self.slots]
        self.ws = SimpleNamespace(ledger=self.ledger, model_slots=self.slots,
            shared_model_slots=None, missions=SimpleNamespace(providers=self.workers))
        self.lock = threading.RLock()
        self.calls, self.active, self.peak = [], 0, 0
        self.mode = "normal"
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                packet = json.loads(body["messages"][1]["content"])
                task = packet["assignment"]
                with owner.lock:
                    owner.calls.append({"path": self.path, "body": body, "packet": packet})
                    owner.active += 1
                    owner.peak = max(owner.peak, owner.active)
                time.sleep(.06)
                output = {"role_id": task["role_id"], "nonce": task["nonce"],
                          "acknowledged": "bounded_probe_acknowledged"}
                if owner.mode == "wrong_nonce":
                    output["nonce"] = "not-the-issued-nonce"
                if owner.mode == "wrong_role":
                    output["role_id"] = "frontend.implementer"
                payload = json.dumps({"id": "controlled-http-echo", "model": body["model"],
                    "choices": [{"message": {"content": json.dumps(output)}}],
                    **({"provider_evidence": {"physical_terminal": False}} if owner.mode == "nonterminal" else {}),
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                with owner.lock:
                    owner.active -= 1
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:" + str(self.server.server_port) + "/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.configure()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.temp.cleanup()

    def configure(self, maximum=8, alternate=False):
        routes = [{"id": "default", "provider": "local", "model": "controlled-echo",
                   "endpoint": self.url, "key": "private-canary", "max_concurrency": maximum}]
        if alternate:
            routes.append({"id": "explicit", "provider": "compatible", "model": "controlled-other",
                           "endpoint": self.url, "max_concurrency": maximum,
                           "role_ids": ["frontend.implementer"]})
        self.workers.configure(routes)

    def item(self, count=4, capacity=3, routes=None):
        return {"id": "controlled-probe", "workflow": "capacity_probe", "approved": True, "writes": [],
                "probe": {"route_ids": routes or ["default"], "count": count},
                "provider_revision": self.workers.configuration()["revision"],
                "bounds": {"max_agents": capacity, "priority": "background", "max_turns": count}}

    def execute(self, item=None, cancel=None, deadline=None):
        records = []
        result = execute_capacity_probe(self.ws, item or self.item(), deadline or time.monotonic() + 5,
                                        cancel or threading.Event(), records.append)
        return result, records

    @unittest.skipUnless(os.name == "posix", "Disposable executable requires a POSIX test directory")
    def test_native_stdio_keeps_twelve_disposable_workers_in_flight(self):
        """Use real subprocess pipes with a local protocol echo, never a signed-in account."""
        executable = Path(self.temp.name) / "controlled-server"
        executable.write_text("""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

directory = Path(__file__).parent
worker = str(os.getpid())
for raw in sys.stdin:
    call = json.loads(raw)
    if "id" not in call:
        continue
    method, params = call["method"], call["params"]
    result = {"initialize": {}, "account/read": {"account": {"type": "fixture"}},
              "model/list": {"data": [{"model": "echo", "supportedReasoningEfforts": [{"reasoningEffort": "low"}]}]},
              "thread/start": {"thread": {"id": worker}}, "turn/start": {"turn": {"id": worker}}}[method]
    print(json.dumps({"id": call["id"], "result": result}), flush=True)
    if method != "turn/start":
        continue
    task = json.loads(params["input"][0]["text"])["assignment"]
    answer = {key: task[key] for key in ("role_id", "nonce", "acknowledged")}
    (directory / ("ready-" + worker)).touch()
    until = time.monotonic() + 8
    while len(list(directory.glob("ready-*"))) < 12:
        if time.monotonic() >= until:
            sys.exit(1)
        time.sleep(.01)
    for event, data in [("item/agentMessage/delta", {"delta": json.dumps(answer)}),
                        ("turn/completed", {"turn": {"status": "completed", "id": worker}})]:
        print(json.dumps({"method": event, "params": {"threadId": worker, **data}}), flush=True)
""")
        executable.chmod(0o700)
        if not os.access(executable, os.X_OK):
            self.skipTest("Private temporary directory is mounted noexec")
        self.workers.executable = str(executable)
        self.workers.configure([{"id": "default", "provider": "codex", "model": "echo", "max_concurrency": 12}])
        self.slots.configure(12)
        report, _ = self.execute(self.item(count=12, capacity=12), deadline=time.monotonic() + 16)
        self.assertEqual(report["completed"], 12)
        self.assertEqual(len({r["receipt"]["turn_id"] for r in report["requests"]}), 12)
        self.assertEqual(self.slots.peak, 12)
        self.assertEqual(self.slots.active, 0)
        self.assertIsNone(report["peak"]["physical_remote_peak"])
        self.assertEqual(self.calls, [])

    def test_one_and_three_admissions_produce_measured_http_overlap(self):
        reports = []
        for maximum in (1, 3):
            self.slots.configure(maximum)
            self.calls, self.peak = [], 0
            report, records = self.execute(self.item(count=6, capacity=maximum))
            self.assertEqual(report["status"], "completed")
            self.assertEqual((report["attempted_requests"], report["completed"]), (6, 6))
            self.assertEqual(self.peak, maximum)
            self.assertEqual(report["peak"]["observed_probe_admitted"], maximum)
            self.assertEqual(report["peak"]["observed_probe_provider_inflight"], maximum)
            self.assertIsNone(report["peak"]["physical_remote_peak"])
            self.assertEqual(len([row for row in records if row["status"] == "assigned"]), 6)
            self.assertEqual(report["latencies"]["queue_wait_seconds"]["samples"], 6)
            self.assertEqual(report["latencies"]["adapter_duration_seconds"]["samples"], 6)
            self.assertEqual(report["latencies"]["provider_request_seconds"]["samples"], 0)
            self.assertGreater(report["wall_throughput_requests_per_second"], 0)
            reports.append(report)
        self.assertGreater(reports[0]["elapsed_seconds"], reports[1]["elapsed_seconds"])

    def test_explicit_route_override_rotating_actual_roles_and_unique_echoes(self):
        self.configure(alternate=True)
        report, records = self.execute(self.item(count=4, routes=["explicit", "default"]))
        self.assertEqual([row["route_id"] for row in report["requests"]], ["explicit", "default"] * 2)
        self.assertEqual(len({row["nonce"] for row in report["requests"]}), 4)
        self.assertEqual(len({row["task_id"] for row in report["requests"]}), 4)
        self.assertTrue(all(row["role_id"].startswith(("inference.", "manager.inference")) for row in report["requests"]))
        self.assertEqual({row["receipt"]["routing_rule"] for row in report["requests"]}, {"explicit_route"})
        for row in report["requests"]:
            self.assertEqual(row["output"]["nonce"], row["nonce"])
            self.assertEqual(row["receipt"]["priority"], "background")
            self.assertEqual(row["receipt"]["route_id"], row["route_id"])
        self.assertNotIn(self.url, json.dumps(report))
        self.assertNotIn("private-canary", json.dumps(report))
        self.assertEqual((report["deployments"], report["writes"], report["models_loaded_by_controller"]), (0, [], False))
        self.assertTrue(all(call["packet"]["assignment"]["execution_context"]["workflow"] == "capacity_probe" for call in self.calls))
        self.assertEqual(len([row for row in records if row["status"] == "completed"]), 4)

    def test_provider_resource_limit_stays_below_larger_probe_capacity(self):
        self.configure(maximum=1)
        report, _ = self.execute(self.item(count=4, capacity=3))
        self.assertEqual(self.peak, 1)
        self.assertEqual(report["peak"]["observed_probe_admitted"], 1)
        self.assertGreater(report["latencies"]["queue_wait_seconds"]["p95"], .02)

    def test_invalid_nonce_or_role_stops_unsubmitted_siblings_without_retry(self):
        for mode in ("wrong_nonce", "wrong_role"):
            with self.subTest(mode=mode):
                self.mode, self.calls = mode, []
                owner_cancel = threading.Event()
                report, records = self.execute(self.item(count=4, capacity=1), cancel=owner_cancel)
                self.assertEqual((report["status"], report["attempted_requests"], report["failed"], report["skipped"]),
                                 ("needs_attention", 1, 1, 3))
                self.assertEqual(len(self.calls), 1)
                self.assertFalse(owner_cancel.is_set())
                self.assertEqual(len([row for row in records if row["status"] == "failed"]), 1)
                self.assertTrue(report["requests"][0]["receipt"]["model_response_received"])

    def test_unknown_execution_is_preserved_and_queued_siblings_abort_promptly(self):
        self.configure(maximum=1)
        attempts = []
        def unknown(route, role, task, cancel, deadline, receipt, admission=None):
            attempts.append(task["nonce"])
            receipt["provider_request_attempted"] = True
            admission.mark_submitted(receipt["id"])
            raise RuntimeError("Controlled unknown physical outcome")
        owner_cancel = threading.Event()
        with patch.object(self.workers, "_complete_http", side_effect=unknown):
            report, records = self.execute(self.item(count=8, capacity=3), cancel=owner_cancel,
                                            deadline=time.monotonic() + 30)
        self.assertEqual((report["uncertain"], report["attempted_requests"], report["skipped"]), (1, 1, 7))
        self.assertEqual(len(attempts), 1)
        self.assertLess(report["elapsed_seconds"], 2)
        self.assertEqual(report["snapshots"]["after"]["workspace"]["quarantined"], 1)
        self.assertFalse(owner_cancel.is_set())
        self.assertEqual(len([row for row in records if row["status"] == "uncertain"]), 1)

    def test_owner_cancel_or_expired_deadline_starts_no_request(self):
        stopped = threading.Event()
        stopped.set()
        for options in ({"cancel": stopped}, {"deadline": time.monotonic() - 1}):
            report, records = self.execute(**options)
            self.assertEqual((report["status"], report["attempted_requests"], report["skipped"]), ("stopped", 0, 4))
            self.assertEqual(records, [])
            self.assertEqual(self.calls, [])

    def test_valid_echo_with_explicit_nonterminal_execution_remains_uncertain(self):
        self.configure(maximum=1)
        self.mode = "nonterminal"
        report, records = self.execute(self.item(count=4, capacity=3), deadline=time.monotonic() + 30)
        self.assertEqual((report["status"], report["completed"], report["uncertain"], report["skipped"]),
                         ("needs_attention", 0, 1, 3))
        # The first eligible thread can be any of the three parallel requests.
        request, = [row for row in report["requests"] if row["status"] == "uncertain"]
        self.assertEqual(request["output"]["nonce"], request["nonce"])
        self.assertEqual(request["receipt"]["status"], "completed")
        self.assertTrue(request["receipt"]["physical_execution_unconfirmed"])
        self.assertEqual(report["snapshots"]["after"]["workspace"]["quarantined"], 1)
        self.assertEqual(len(self.calls), 1)
        self.assertLess(report["elapsed_seconds"], 2)

    def test_invalid_frozen_bounds_routes_and_revision_are_rejected_before_requests(self):
        mutations = [lambda i: i.update(approved=False), lambda i: i.update(writes=["theme.css"]),
            lambda i: i["probe"].update(count=0), lambda i: i["probe"].update(count=33),
            lambda i: i["probe"].update(count=True), lambda i: i["probe"].update(route_ids=[]),
            lambda i: i["probe"].update(route_ids=["default", "default"]),
            lambda i: i["probe"].update(route_ids=["unknown"]),
            lambda i: i["probe"].update(count=1, route_ids=["default", "unknown"]),
            lambda i: i["bounds"].update(max_agents=33), lambda i: i["bounds"].update(max_agents=0),
            lambda i: i["bounds"].update(priority=[]), lambda i: i["bounds"].update(max_turns=1),
            lambda i: i.update(provider_revision="changed")]
        for mutate in mutations:
            item = copy.deepcopy(self.item())
            mutate(item)
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.execute(item)
        self.assertEqual(self.calls, [])

    def test_valid_boundary_counts_one_and_eight_and_unattributable_reply_is_not_success(self):
        for count in (1, 8):
            report, _ = self.execute(self.item(count=count, capacity=8))
            self.assertEqual(report["completed"], count)
        def fabricate(role, task, cancel, deadline, route_id=None):
            return {"output": {"role_id": role["id"], "nonce": task["nonce"],
                "acknowledged": "bounded_probe_acknowledged"}, "receipt": {
                "role_id": role["id"], "route_id": route_id, "provider": "local", "model": "controlled-echo",
                "status": "completed", "inference_verified": True, "provider_request_attempted": False}}
        with patch.object(self.workers, "run", side_effect=fabricate):
            report, _ = self.execute(self.item(count=1))
        self.assertEqual((report["completed"], report["attempted_requests"], report["failed"]), (0, 0, 1))


if __name__ == "__main__":
    unittest.main()
