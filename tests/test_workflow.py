"""Exercise bounded orchestration using protocol messages, without model calls."""

import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestration_interface.coordination import Coordination
from orchestration_interface.ledger import Ledger
from orchestration_interface.workflow import Workflow, _validate_bundle


CRITERIA = ["Explain the implementation boundary", "List observable checks"]


class WorkflowProtocol:
    instances = []
    hold = False
    unknown_criterion = False
    needs_manager = False

    def __init__(self, executable, notify, **kwargs):
        self.notify = notify
        self.process = SimpleNamespace(poll=lambda: None)
        self.calls = []
        self.threads = {}
        self.started = threading.Event()
        self.closed = False
        self.instances.append(self)

    def models(self):
        efforts = [{"reasoningEffort": effort} for effort in ("low", "medium", "high", "xhigh")]
        return [{"model": model, "supportedReasoningEfforts": efforts}
                for model in ("gpt-6-luna", "gpt-6-astra", "gpt-6-sol", "gpt-6.2-sol", "gpt-6.2-astra")]

    def request(self, method, params, timeout=30):
        self.calls.append((method, params))
        if method == "account/read":
            return {"account": {"type": "fixture"}}
        if method == "thread/start":
            thread = "thread-" + str(len(self.threads))
            role = re.search(r"Your role is (\w+)\.", params["developerInstructions"]).group(1)
            self.threads[thread] = role
            return {"thread": {"id": thread}}
        if method == "turn/start":
            thread = params["threadId"]
            turn = "turn-" + str(len(self.calls))
            data = json.loads(params["input"][0]["text"])
            self.notify("turn/started", {"threadId": thread, "turn": {"id": turn}})
            self.started.set()
            if not self.hold:
                role = self.threads[thread]
                if role == "builder":
                    if data.get("workflow") == "scaffold":
                        output = {"files": [
                            {"name": "index.html", "content": '<html><link href="styles.css"><script src="app.js"></script></html>'},
                            {"name": "styles.css", "content": "body { color: black; }"},
                            {"name": "app.js", "content": "document.title = 'Private scaffold';"},
                        ]}
                    else:
                        output = {"brief": "A private implementation brief and observable checks."}
                        if self.needs_manager:
                            output["escalation"] = "Which acceptance evidence should we retain?"
                elif role == "reviewer":
                    criteria = ["Injected criterion"] if self.unknown_criterion else CRITERIA
                    output = {"passed": True, "summary": "Reviewed the supplied artifact.",
                              "checks": [{"criterion": item, "passed": True,
                                          "evidence": "The brief explicitly describes this boundary."}
                                         for item in criteria]}
                elif role == "archivist":
                    output = {"lesson": "Preserve bounded artifact-only execution."}
                else:
                    output = {"observations": ["Use the approved acceptance criteria."]}
                self.notify("item/agentMessage/delta", {"threadId": thread,
                            "turnId": turn, "delta": json.dumps(output)})
                self.notify("turn/completed", {"threadId": thread,
                            "turn": {"id": turn, "status": "completed"}})
            return {"turn": {"id": turn}}
        if method == "turn/interrupt":
            self.notify("turn/completed", {"threadId": params["threadId"],
                        "turn": {"id": params["turnId"], "status": "interrupted"}})
            return {}
        raise AssertionError(method)

    def close(self, **kwargs):
        self.closed = True
        self.notify("connection/closed", {})


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.project = self.directory / "project"
        self.project.mkdir()
        self.ledger = Ledger(self.directory / "state")
        WorkflowProtocol.instances = []
        WorkflowProtocol.hold = WorkflowProtocol.unknown_criterion = False
        self.patch = patch("orchestration_interface.workflow.CodexRPC", WorkflowProtocol)
        self.patch.start()
        self.workflow = Workflow(self.ledger, self.project)

    def tearDown(self):
        self.workflow.close()
        self.patch.stop()
        self.temp.cleanup()

    def assess(self, **changes):
        return self.workflow.assess({"objective": "Produce a concise implementation brief",
            "acceptance": CRITERIA, "workflow": "brief", "max_seconds": 600,
            "max_agents": 2, "max_retries": 0, **changes})

    def join(self):
        self.workflow.worker.join(timeout=5)
        self.assertFalse(self.workflow.worker.is_alive(), "Fixture workflow did not stop")

    def test_assessment_enforces_time_agent_retry_bounds_without_inference(self):
        for name, values in {"max_seconds": (True, 0, 59, 1801, 3.5),
                             "max_agents": (True, 0, 9, 2.5),
                             "max_retries": (True, -1, 3, 1.5)}.items():
            for value in values:
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    self.assess(**{name: value})
        self.assess(max_seconds=60, max_agents=1, max_retries=0)
        self.assess(max_seconds=1800, max_agents=8, max_retries=2)
        self.assertEqual(WorkflowProtocol.instances, [])

    def test_active_worker_escalates_to_its_manager_and_lease_ends(self):
        coord = Coordination(self.ledger, self.project)
        self.workflow.coordination = coord
        self.workflow.worker_managers = {"builder": "implementation"}
        try:
            coord.watch(True)
            with patch.object(WorkflowProtocol, "needs_manager", True):
                run = self.workflow.start(self.assess()["id"])
                self.join()
            self.assertEqual(self.ledger.get_run(run["id"])["status"], "completed")
            snapshot = coord.snapshot()
            mail, = snapshot["mail"]
            self.assertEqual((mail["source"], mail["alias"], mail["status"]),
                             ("worker:builder", "implementation", "queued"))
            self.assertIn(run["id"], mail["evidence"])
            lease, = snapshot["sessions"]
            self.assertEqual(lease["status"], "revoked")
            self.assertIsNone(lease["alias"])
        finally:
            coord.close()

    def test_completed_brief_has_separate_review_and_no_project_writes(self):
        saved = self.assess()
        started = self.workflow.start(saved["id"])
        self.join()
        run = self.ledger.get_run(started["id"])
        self.assertEqual(run["status"], "completed")
        roles = [role for rpc in WorkflowProtocol.instances for role in rpc.threads.values()]
        self.assertIn("builder", roles)
        self.assertIn("reviewer", roles)
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertTrue(any(item["name"] == "brief.md" for item in run["artifacts"]))
        artifact = self.ledger.directory / "runs" / run["id"] / "brief.md"
        self.assertTrue(artifact.is_file())
        self.assertEqual(artifact.stat().st_mode & 0o077, 0)
        for rpc in WorkflowProtocol.instances:
            for method, params in rpc.calls:
                if method == "thread/start":
                    self.assertEqual(params["sandbox"], "read-only")
                    self.assertFalse(params["config"]["agents.enabled"])

    def test_duplicate_start_does_not_duplicate_model_work_and_stop_is_terminal(self):
        WorkflowProtocol.hold = True
        saved = self.assess()
        run = self.workflow.start(saved["id"])
        self.assertEqual(self.workflow.start(saved["id"])["id"], run["id"])
        for _ in range(200):
            if WorkflowProtocol.instances and WorkflowProtocol.instances[0].started.wait(.01):
                break
            threading.Event().wait(.005)
        self.assertTrue(WorkflowProtocol.instances[0].started.is_set())
        self.workflow.stop()
        self.join()
        terminal = self.ledger.get_run(run["id"])
        self.assertEqual(terminal["status"], "stopped")
        rpc = WorkflowProtocol.instances[0]
        rpc.notify("turn/completed", {"threadId": next(iter(rpc.threads)),
                   "turn": {"id": "late-turn", "status": "completed"}})
        self.assertEqual(self.ledger.get_run(run["id"]), terminal)
        self.assertEqual(sum(method == "turn/start" for method, _ in rpc.calls), 1)
        self.assertTrue(rpc.closed)

    def test_new_start_during_previous_thread_cleanup_does_not_orphan_run(self):
        previous = self.ledger.create_run(self.assess())
        self.ledger.update_run(previous["id"], status="completed")
        next_proposal = self.assess(objective="Prepare the next brief")
        # A finished outcome can be durable while its worker finishes cleanup.
        self.workflow.worker = SimpleNamespace(is_alive=lambda: True)
        try:
            self.assertEqual(self.workflow.start(previous["proposal_id"])["id"], previous["id"])
            with self.assertRaises(ValueError):
                self.workflow.start(next_proposal["id"])
        finally:
            self.workflow.worker = None
        self.assertEqual(len(self.ledger.run_snapshot()["runs"]), 1)
        self.assertIsNone(self.ledger.run_snapshot()["active"])
        self.assertEqual(WorkflowProtocol.instances, [])

    def test_reviewer_cannot_accept_unknown_criteria(self):
        WorkflowProtocol.unknown_criterion = True
        run = self.workflow.start(self.assess()["id"])
        self.join()
        self.assertNotEqual(self.ledger.get_run(run["id"])["status"], "completed")

    def test_retries_are_bounded_even_when_reviewer_invents_criteria(self):
        WorkflowProtocol.unknown_criterion = True
        run = self.workflow.start(self.assess(max_retries=2)["id"])
        self.join()
        roles = [role for rpc in WorkflowProtocol.instances for role in rpc.threads.values()]
        self.assertEqual(roles.count("builder"), 3)
        self.assertEqual(roles.count("reviewer"), 3)
        self.assertEqual(self.ledger.get_run(run["id"])["status"], "escalated")

    def test_scaffold_writes_only_the_three_allowed_static_files(self):
        run = self.workflow.start(self.assess(workflow="scaffold")["id"])
        self.join()
        saved = self.ledger.get_run(run["id"])
        self.assertEqual(saved["status"], "completed")
        output = self.ledger.directory / "runs" / run["id"]
        self.assertEqual({path.name for path in output.iterdir()}, {"index.html", "styles.css", "app.js"})
        self.assertEqual(list(self.project.iterdir()), [])

    def test_scaffold_never_exceeds_approved_active_agent_limit(self):
        WorkflowProtocol.hold = True
        run = self.workflow.start(self.assess(workflow="scaffold", max_agents=2)["id"])
        for _ in range(200):
            started = [rpc for rpc in WorkflowProtocol.instances if rpc.started.is_set()]
            if len(started) == 2:
                break
            threading.Event().wait(.01)
        self.assertEqual(len(started), 2)
        self.assertEqual(len(self.ledger.get_run(run["id"])["agents"]), 2)
        self.workflow.stop()
        self.join()
        self.assertEqual(len(WorkflowProtocol.instances), 2)
        self.assertTrue(all(rpc.closed for rpc in WorkflowProtocol.instances))

    def test_elapsed_controller_deadline_ends_owned_work_without_retry(self):
        WorkflowProtocol.hold = True
        run = self.workflow.start(self.assess(max_retries=2)["id"])
        for _ in range(200):
            if WorkflowProtocol.instances and WorkflowProtocol.instances[0].started.is_set():
                break
            threading.Event().wait(.01)
        self.assertTrue(WorkflowProtocol.instances[0].started.is_set())
        # Simulate the approved deadline having elapsed, without a real minute wait.
        self.workflow._deadline = time.monotonic() - 1
        self.join()
        self.assertEqual(self.ledger.get_run(run["id"])["status"], "timed_out")
        self.assertEqual(len(WorkflowProtocol.instances), 1)
        self.assertTrue(WorkflowProtocol.instances[0].closed)

    def test_preexisting_artifact_root_symlink_is_rejected_before_model_work(self):
        outside = self.directory / "outside"
        outside.mkdir()
        (self.ledger.directory / "runs").symlink_to(outside, target_is_directory=True)
        run = self.workflow.start(self.assess()["id"])
        self.join()
        self.assertEqual(self.ledger.get_run(run["id"])["status"], "failed")
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(WorkflowProtocol.instances, [])

    def test_artifact_writer_refuses_leaf_symlink_and_replaced_root(self):
        directory = self.workflow._artifact_directory("owned-test-run")
        outside = self.directory / "outside.md"
        outside.write_text("preserve")
        (directory / "brief.md").symlink_to(outside)
        with self.assertRaises((ValueError, OSError)):
            self.workflow._write_artifacts(directory, {"brief.md": "replace"})
        self.assertEqual(outside.read_text(), "preserve")
        (directory / "brief.md").unlink()
        root = self.ledger.directory / "runs"
        held = self.ledger.directory / "runs-held"
        root.rename(held)
        root.symlink_to(held, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            self.workflow._write_artifacts(directory, {"brief.md": "through symlink"})
        self.assertFalse((held / "owned-test-run" / "brief.md").exists())

    def test_model_bundle_is_data_and_rejects_executable_or_traversal_names(self):
        marker = self.directory / "executed"
        code = "__import__('pathlib').Path(" + repr(str(marker)) + ").touch()"
        self.assertEqual(_validate_bundle({"brief": code}, "brief"), {"brief.md": code})
        self.assertFalse(marker.exists())
        for name in ("../escape", "/tmp/escape", "sub/index.html", "task.py", "..\\escape"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                _validate_bundle({"files": [{"name": name, "content": "unsafe"}]}, "scaffold")


if __name__ == "__main__":
    unittest.main()
