"""Real controller/HTTP boundaries over controlled providers, never inference."""

import concurrent.futures
import http.client
import json
import re
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.capacity import ModelSlots
from orchestration_interface.ledger import Ledger
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server
import test_missions
import test_runtime


def until(predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Controlled dispatch did not reach its expected state")
        time.sleep(.005)


class WorkflowPriorityTests(unittest.TestCase):
    def test_priority_and_adaptive_policy_are_frozen_and_forwarded(self):
        fixture = test_missions.MissionFixture()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        mission = fixture.proposal(priority="background", bounds={"max_seconds": 120,
            "max_agents": 2, "host_facts": False, "adaptive": False})
        self.assertEqual(mission["bounds"]["priority"], "background")
        self.assertFalse(mission["bounds"]["adaptive"])
        frozen = json.loads(json.dumps(mission))
        frozen["bounds"]["priority"] = "high"
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            fixture.missions._save(frozen)
        with patch.object(fixture.missions.providers, "run", return_value={"output": {}, "receipt": {}}) as worker:
            fixture.missions._turn(mission, {"id": "builder"}, {}, time.monotonic() + 2, "build")
        self.assertEqual(worker.call_args.args[1]["execution_context"]["priority"], "background")
        refined = fixture.missions.refine(mission["id"], {"priority": "high", "adaptive": True})
        self.assertNotEqual(refined["contract_sha256"], mission["contract_sha256"])
        self.assertEqual(refined["bounds"]["priority"], "high")
        for value in ("urgent", [], 1):
            with self.assertRaises(ValueError):
                fixture.proposal(bounds={"priority": value})

    def test_capacity_probe_freezes_routes_and_a_nonzero_bounded_budget(self):
        fixture = test_missions.MissionFixture()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        mission = fixture.proposal(workflow="capacity_probe", bounds={"max_agents": 3, "priority": "high"})
        self.assertEqual(mission["probe"]["count"], 6)
        self.assertEqual(mission["bounds"]["max_turns"], 6)
        self.assertEqual(mission["writes"], [])
        changed = json.loads(json.dumps(mission))
        changed["probe"]["route_ids"] = ["unreviewed"]
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            fixture.missions._save(changed)
        for route_ids in ([], ["default", "default"], ["not-configured"]):
            with self.assertRaises(ValueError):
                fixture.proposal(workflow="capacity_probe", bounds={"route_ids": route_ids})


class DispatchControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "workspace"
        self.project.mkdir()
        self.ledger = Ledger(self.root / "state")
        self.director = Director(self.ledger, self.project)
        self.calls, self.active, self.peak = [], 0, 0
        self.lock, self.release = threading.Lock(), threading.Event()
        self.status = 200
        self.block = False
        owner = self

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                try:
                    assignment = json.loads(body["messages"][1]["content"])
                except (ValueError, IndexError):
                    assignment = {}
                role = assignment.get("role", {}).get("id", "director")
                with owner.lock:
                    owner.calls.append(role)
                    owner.active += 1
                    owner.peak = max(owner.peak, owner.active)
                try:
                    if owner.block:
                        owner.release.wait(10)
                    answer = ({"answer": "Controlled worker result"} if role != "director" else
                              {"reply": "Controlled HTTP conversation, no inference.", "proposal": None})
                    task = assignment.get("assignment", {})
                    if task.get("phase") == "capacity_probe":
                        answer = {key: task[key] for key in ("role_id", "nonce", "acknowledged")}
                    output = json.dumps({"choices": [{"message": {"content": json.dumps(answer)},
                                                      "finish_reason": "stop"}]})
                    self.send_response(owner.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(output.encode())))
                    self.end_headers()
                    self.wfile.write(output.encode())
                finally:
                    with owner.lock:
                        owner.active -= 1

        self.provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.provider.daemon_threads = True
        self.provider_thread = threading.Thread(target=self.provider.serve_forever, daemon=True)
        self.provider_thread.start()
        self.endpoint = f"http://127.0.0.1:{self.provider.server_port}/v1"
        from orchestration_interface.projects import Projects
        def capture(*args):
            self.projects = Projects(*args)
            return self.projects
        with patch("orchestration_interface.server.Projects", side_effect=capture):
            self.server = make_server(self.ledger, self.director, port=0)
        self.ws = self.projects.home
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.configure(self.ws)
        _, page = self.request("GET", "/")
        self.token = re.search(rb'name="oi-token" content="([^"]+)"', page)[1].decode()
        self.addCleanup(self.close)

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(3)
        self.provider.shutdown()
        self.provider.server_close()
        self.provider_thread.join(3)

    def configure(self, ws):
        ws.director.configure_chat("local", "controlled-model", endpoint=self.endpoint)
        ws.missions.providers.configure([{"id": "default", "provider": "local", "model": "controlled-model",
            "endpoint": self.endpoint, "key": "private-canary", "max_concurrency": 1}])

    def request(self, method, path, data=None, authorized=True):
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)) as conn:
            conn.request(method, path, json.dumps(data) if data is not None else None,
                {"Content-Type": "application/json", **({"X-OI-Token": self.token} if data is not None and authorized else {})})
            response = conn.getresponse()
            return response.status, response.read()

    def restart_controller(self):
        """Restart only this controlled fixture; no model or provider is contacted."""
        from orchestration_interface.projects import Projects
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(3)
        self.director.close()
        self.director = Director(self.ledger, self.project)
        def capture(*args):
            self.projects = Projects(*args)
            return self.projects
        with patch("orchestration_interface.server.Projects", side_effect=capture):
            self.server = make_server(self.ledger, self.director, port=0)
        self.ws = self.projects.home
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        _, page = self.request("GET", "/")
        self.token = re.search(rb'name="oi-token" content="([^"]+)"', page)[1].decode()

    def unknown_project_fixture(self):
        path = self.root / "unwatched-project"
        path.mkdir()
        project_id = self.projects.register(str(path))["id"]
        child = self.projects.workspace(project_id)
        self.configure(child)
        # Lifecycle fixture only: there is deliberately no HTTP/model request.
        with child.missions.providers.admit_chat("local", "controlled-model", self.endpoint,
                time.monotonic() + 3, threading.Event()) as admission:
            admission.mark_submitted("controlled-inactive-project-unknown")
            admission.hold("Controller-only fixture with an unconfirmed provider outcome")
        self.addCleanup(admission.group.release)
        return project_id, path

    def test_inactive_project_hold_restores_before_home_admission_and_reuses_owner_on_open(self):
        from orchestration_interface.performance import performance_snapshot
        project_id, _ = self.unknown_project_fixture()
        self.restart_controller()
        self.assertNotIn(project_id, self.projects.opened)
        self.assertIn(project_id, self.projects.recovery_owners)
        recovered = self.projects.recovery_owners[project_id]
        self.assertEqual(self.projects.shared_model_slots.active, 1)
        code, body = self.request("GET", "/api/performance")
        self.assertEqual(code, 200, body)
        view = json.loads(body)
        self.assertTrue(any(row["receipt_id"] == "controlled-inactive-project-unknown" for row in view["holds"]))
        self.assertTrue(any(row.get("request", {}).get("project_id") == project_id for row in view["requests"]))
        with self.assertRaises(RuntimeError):
            self.ws.missions.providers.run({"id": "must-wait"}, {}, threading.Event(), time.monotonic() + .04)
        self.assertEqual(self.calls, [])
        child = self.projects.workspace(project_id)
        self.assertIs(child.missions.providers, recovered["provider"])
        self.assertIs(child.model_slots, recovered["pool"])
        self.assertNotIn(project_id, self.projects.recovery_owners)
        self.assertEqual(self.projects.shared_model_slots.active, 1)
        self.assertEqual(performance_snapshot(child, self.projects)["workspace"]["active"], 1)
        payload = {"receipt_id": "controlled-inactive-project-unknown", "owner_confirmed": True,
                   "evidence": {"note": "Operator confirms this controller-only fixture has no backend execution"}}
        code, body = self.request("POST", "/api/performance/reconcile", payload)
        self.assertEqual(code, 200, body)
        self.assertFalse(json.loads(body)["physical_terminal_verified"])
        self.assertEqual(self.projects.shared_model_slots.active, 0)
        self.assertEqual(child.model_slots.active, 0)
        self.assertEqual(self.request("POST", "/api/performance/reconcile", payload)[0], 400)

    def test_unopened_missing_source_project_hold_is_visible_and_reconcilable_from_home(self):
        project_id, path = self.unknown_project_fixture()
        path.rename(path.with_name("source-moved-by-owner"))
        self.restart_controller()
        self.assertNotIn(project_id, self.projects.opened)
        code, body = self.request("GET", "/api/performance")
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["global"]["active"], 1)
        payload = {"receipt_id": "controlled-inactive-project-unknown", "owner_confirmed": True,
                   "evidence": {"note": "Owner reconciles this controller-only fixture without opening a moved source"}}
        code, body = self.request("POST", "/api/performance/reconcile", payload)
        self.assertEqual(code, 200, body)
        self.assertEqual(self.projects.shared_model_slots.active, 0)
        self.assertEqual(self.calls, [])

    def test_unreadable_registered_capacity_state_fails_before_any_workspace_start(self):
        from orchestration_interface.projects import Projects
        from orchestration_interface.workflow import Workflow
        project_id, _ = self.unknown_project_fixture()
        child = self.projects.opened[project_id]
        child.ledger.set("provider.capacity.hold.corrupt-fixture", "not-json")
        director = Director(self.ledger, self.project, "/provider-disabled")
        workflow = Workflow(self.ledger, self.project, "/provider-disabled")
        self.addCleanup(director.close)
        self.addCleanup(workflow.close)
        with patch("orchestration_interface.projects.Workspace", side_effect=AssertionError("Startup resumed before validation")):
            with self.assertRaisesRegex(ValueError, "admission remains blocked"):
                Projects(self.ledger, director, workflow)
        self.assertEqual(self.calls, [])

    def test_registered_but_unopened_project_preserves_first_visit_without_loading_state(self):
        path = self.root / "registered-never-opened"
        path.mkdir()
        project_id = self.projects.register(str(path))["id"]
        self.restart_controller()
        self.assertNotIn(project_id, self.projects.opened)
        self.assertNotIn(project_id, self.projects.recovery_owners)
        self.assertFalse((self.ledger.directory / "projects" / project_id).exists())
        self.assertTrue(self.projects.listing("home", self.ledger)["first_visit"])
        self.assertEqual(self.calls, [])

    def test_home_hold_is_hydrated_before_workspace_can_resume_its_watcher(self):
        from orchestration_interface.projects import Workspace
        with self.ws.missions.providers.admit_chat("local", "controlled-model", self.endpoint,
                time.monotonic() + 2, threading.Event()) as original:
            original.mark_submitted("controlled-home-restart-unknown")
            original.hold("Controller-only fixture for startup ordering")
        self.addCleanup(original.group.release)
        constructor_occupancy = []
        def construct(*args, **kwargs):
            constructor_occupancy.append(args[5].snapshot()["active"])
            self.assertEqual(kwargs["recovered_model_slots"].active, 1)
            return Workspace(*args, **kwargs)
        with patch("orchestration_interface.projects.Workspace", side_effect=construct):
            self.restart_controller()
        self.assertEqual(constructor_occupancy, [1])
        self.assertEqual(self.projects.shared_model_slots.active, 1)
        with self.projects.native_capacity() as available:
            self.assertFalse(available)
        payload = {"receipt_id": "controlled-home-restart-unknown", "owner_confirmed": True,
                   "evidence": {"note": "No provider exists behind this controlled startup-order fixture"}}
        self.assertEqual(self.request("POST", "/api/performance/reconcile", payload)[0], 200)
        self.assertEqual(self.projects.shared_model_slots.active, 0)
        self.assertEqual(self.calls, [])

    def test_queued_chat_is_durable_and_cancelled_before_dispatch(self):
        self.ws.model_slots.configure(1)
        with self.ws.model_slots.admit(time.monotonic() + 3, threading.Event()):
            self.director.chat("Retain this queued user request", priority="background")
            until(lambda: self.ws.model_slots.snapshot()["queued"] == 1)
            self.assertEqual(self.ledger.snapshot()["messages"][-1]["text"], "Retain this queued user request")
            self.assertEqual(self.calls, [])
            self.director.stop()
            self.director.worker.join(2)
            self.assertFalse(self.director.worker.is_alive())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.ledger.get("inflight"), "0")

    def test_real_http_worker_and_chat_share_the_same_resource(self):
        self.block = True
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.ws.missions.providers.run, {"id": "worker"}, {}, threading.Event(), time.monotonic() + 4)
            until(lambda: len(self.calls) == 1)
            self.director.chat("A separately queued high-priority conversation", priority="high")
            until(lambda: any(row["priority"] == "high" and row["status"] == "queued"
                             for row in self.ws.missions.providers.operations_snapshot()["requests"]))
            self.assertEqual(self.calls, ["worker"])
            self.release.set()
            first.result(3)
            self.director.worker.join(3)
        self.assertEqual(self.calls, ["worker", "director"])
        self.assertEqual(self.peak, 1)
        self.assertEqual(self.projects.shared_model_slots.active, 0)
        self.assertEqual(self.director.state, "ready")

    def test_unknown_chat_capacity_requires_owner_reconciliation_not_replay(self):
        self.status = 503
        self.director.chat("One controlled failed HTTP request")
        self.director.worker.join(3)
        self.assertFalse(self.director.worker.is_alive())
        status, body = self.request("GET", "/api/performance")
        self.assertEqual(status, 200)
        view = json.loads(body)
        self.assertEqual(view["global"]["quarantined"], 1)
        self.assertFalse(view["management"]["route_capacity_allowed"])
        receipt = view["holds"][0]["receipt_id"]
        payload = {"receipt_id": receipt, "evidence": {"note": "Controlled server returned; the test confirmed no upstream job exists."}, "owner_confirmed": True}
        self.assertEqual(self.request("POST", "/api/performance/reconcile", payload, authorized=False)[0], 403)
        self.assertEqual(self.request("POST", "/api/performance/reconcile", {**payload, "owner_confirmed": False})[0], 400)
        code, result = self.request("POST", "/api/performance/reconcile", payload)
        self.assertEqual(code, 200, result)
        self.assertFalse(json.loads(result)["physical_terminal_verified"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.projects.shared_model_slots.active, 0)
        self.assertEqual(self.director.state, "error")
        self.assertNotIn("private-canary", body.decode())

    def test_two_projects_share_resource_capacity_while_both_chats_are_admitted_to_queue(self):
        second = self.root / "second-project"
        second.mkdir()
        item = self.projects.register(str(second))
        other = self.projects.workspace(item["id"])
        self.configure(other)
        self.block = True
        self.director.chat("First project")
        until(lambda: len(self.calls) == 1)
        self.assertTrue(self.projects.chat_available(other))
        other.director.chat("Second project", priority="background")
        until(lambda: self.projects.shared_model_slots.snapshot()["queued"] == 1)
        self.assertEqual(len(self.calls), 1)
        self.release.set()
        self.director.worker.join(3)
        other.director.worker.join(3)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.peak, 1)
        self.assertEqual(self.projects.shared_model_slots.active, 0)

    def test_lost_native_connection_retains_capacity_until_late_terminal(self):
        self.director.configure_chat("codex")
        test_runtime.ProtocolFixture.hold = True
        test_runtime.ProtocolFixture.instances = []
        with patch("orchestration_interface.runtime.CodexRPC", test_runtime.ProtocolFixture):
            self.director.chat("Controlled lost native transport")
            until(lambda: bool(test_runtime.ProtocolFixture.instances))
            protocol = test_runtime.ProtocolFixture.instances[0]
            self.assertTrue(protocol.started.wait(2))
            protocol.notify("connection/closed", {})
            self.director.worker.join(3)
            self.assertEqual(self.projects.shared_model_slots.snapshot()["quarantined"], 1)
            protocol.notify("turn/completed", {"threadId": "test-thread",
                                               "turn": {"id": "test-turn", "status": "interrupted"}})
            self.assertEqual(self.projects.shared_model_slots.active, 0)
            self.assertFalse(any(row["role"] == "assistant" for row in self.ledger.snapshot()["messages"]))
            self.assertEqual(sum(method == "turn/start" for method, _ in protocol.calls), 1)
            self.director.close()
        test_runtime.ProtocolFixture.hold = False

    def test_route_capacity_api_changes_only_idle_future_configuration(self):
        version = self.ws.missions.providers.configuration()["revision"]
        code, body = self.request("POST", "/api/performance/route-capacity", {"route_id": "default", "max_concurrency": 2})
        self.assertEqual(code, 200, body)
        self.assertNotEqual(self.ws.missions.providers.configuration()["revision"], version)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.request("POST", "/api/performance/route-capacity", {"route_id": "default", "max_concurrency": 33})[0], 400)
        with self.projects.shared_model_slots.admit(time.monotonic() + 2, threading.Event()):
            self.assertEqual(self.request("POST", "/api/performance/route-capacity", {"route_id": "default", "max_concurrency": 3})[0], 400)

    def test_controller_cap_needs_idle_fresh_review_and_survives_restart(self):
        action = "/api/performance/controller-capacity"
        choice = {"max_concurrency": 16, "previous": 8}
        original = self.ws.missions.review("capacity_probe", bounds={"max_agents": 16})
        self.assertEqual(original["bounds"]["controller_limit"], 8)
        self.assertEqual(self.request("POST", action, choice, authorized=False)[0], 403)
        for invalid in (0, 33, True, 2.5, "4"):
            self.assertEqual(self.request("POST", action, {**choice, "max_concurrency": invalid})[0], 400)
        with self.projects.shared_model_slots.admit(time.monotonic() + 2, threading.Event()):
            self.assertEqual(self.request("POST", action, choice)[0], 400)
        self.assertEqual(self.request("POST", action, choice)[0], 200)
        self.assertEqual(self.request("POST", action, choice)[0], 400)
        self.restart_controller()
        self.assertEqual(self.projects.shared_model_slots.limit, 16)
        with self.assertRaisesRegex(ValueError, "Controller capacity changed"):
            self.ws.missions.start(original["id"])
        updated = self.ws.missions.refine(original["id"], {})
        self.assertEqual(updated["bounds"]["controller_limit"], 16)
        self.assertNotEqual(updated["contract_sha256"], original["contract_sha256"])
        self.assertEqual(self.calls, [])

    def test_high_parallelism_uses_real_http_and_both_caps(self):
        from tools.qualify_installation import read_only_proof
        self.block = True
        for controller, route, width in [(12, 16, 16), (16, 10, 16), (32, 32, 32)]:
            with self.subTest(controller=controller, route=route):
                self.calls.clear()
                self.peak = 0
                self.release.clear()
                previous = self.projects.shared_model_slots.limit
                self.projects.set_capacity(controller, previous)
                self.ws.missions.providers.update_capacity("default", route)
                mission = self.ws.missions.review("capacity_probe", bounds={
                    "max_agents": width, "max_seconds": 60, "route_ids": ["default"]})
                self.assertEqual(mission["probe"]["count"], width)
                self.assertEqual(mission["bounds"]["max_turns"], width)
                self.assertEqual(self.calls, [])
                self.ws.missions.start(mission["id"])
                limit = min(controller, route, width)
                try:
                    until(lambda: self.active == limit, seconds=8)
                    snapshot = self.projects.shared_model_slots.snapshot()
                    self.assertEqual(snapshot["active"], limit)
                    self.assertEqual(snapshot["provider_inflight"], limit)
                finally:
                    self.release.set()
                    self.ws.missions.worker.join(12)
                result = self.ws.missions.get(mission["id"])
                self.assertEqual(result["status"], "completed", result.get("error"))
                self.assertEqual(self.peak, limit)
                self.assertEqual(len(self.calls), width)
                self.assertEqual(self.projects.shared_model_slots.active, 0)
                self.assertEqual(self.ws.model_slots.limit, 8)
                with self.ledger.connect() as db:
                    records = [json.loads(row[0]) for row in db.execute(
                        "SELECT data FROM mission_records WHERE mission_id=?", (mission["id"],))]
                proof = read_only_proof(result, records)
                self.assertEqual(proof["model_calls"], width)
                self.assertIsNone(proof["peak"]["physical_remote_peak"])

    def test_capacity_probe_real_controller_records_are_read_only_but_use_reviewed_models(self):
        from tools.qualify_installation import read_only_proof
        from orchestration_interface.knowledge import experience_review
        mission = self.ws.missions.review("capacity_probe", bounds={"max_agents": 3, "max_seconds": 60,
                                                                  "priority": "background"})
        self.ws.missions.start(mission["id"])
        self.ws.missions.worker.join(6)
        self.assertFalse(self.ws.missions.worker.is_alive())
        result = self.ws.missions.get(mission["id"])
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(len(self.calls), 6)
        self.assertEqual(result["progress"]["actual_model_calls"], 6)
        self.assertEqual(self.peak, 1)
        self.assertIsNone(result.get("release"))
        with self.ledger.connect() as db:
            records = [json.loads(row[0]) for row in db.execute("SELECT data FROM mission_records WHERE mission_id=?", (mission["id"],))]
        self.assertEqual(read_only_proof(result, records)["model_calls"], 6)
        self.assertTrue(experience_review(self.ledger, result["experience"]["id"])["source_health"]["valid"])
