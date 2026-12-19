"""Real HTTP and Chromium checks with controlled transport evidence, no inference."""

import base64
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from orchestration_interface.browser_checks import Browser
from orchestration_interface.ledger import Ledger
from orchestration_interface.projects import Projects
from orchestration_interface.runtime import Director
from orchestration_interface.runbooks import execute_runbook, invoke_operation
from orchestration_interface.server import make_server


@unittest.skipUnless(os.environ.get("OI_BROWSER_TESTS") == "1" and shutil.which("chromium"),
                     "Set OI_BROWSER_TESTS=1 for actual Chromium activity checks")
class ActivityBrowserTests(unittest.TestCase):
    def setUp(self):
        output = Path(os.environ.get("OI_TEST_ARTIFACT_DIR") or os.environ.get("RAIS_ARTIFACT_DIR") or tempfile.gettempdir())
        self.output = output / "operating-workflows-20261217" / "activity-ui"
        self.output.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="activity-", dir=self.output)
        self.root = Path(self.temp.name)
        self.project = self.root / "workspace"
        self.project.mkdir()
        self.ledger = Ledger(self.root / "state")
        self.ledger.set("onboarding", json.dumps({"status": "ready", "approved": True}))
        self.director = Director(self.ledger, self.project)
        def capture(*args):
            projects = Projects(*args)
            self.ws = projects.home
            return projects
        with patch("orchestration_interface.server.Projects", side_effect=capture):
            self.server = make_server(self.ledger, self.director, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:" + str(self.server.server_port)
        self.browser = Browser(self.root / "browser", seconds=75)
        self.browser.call("Page.navigate", {"url": self.url})
        self.wait("Boolean(window.oiFleetBoard) && document.querySelectorAll('#teams .agent-tile').length > 0")

    def tearDown(self):
        self.browser.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def wait(self, expression):
        until = time.monotonic() + 10
        while time.monotonic() < until:
            if self.browser.evaluate(expression):
                return
            time.sleep(.05)
        self.fail("Browser condition did not become true: " + expression)

    def refresh(self):
        self.browser.evaluate("window.oiFleetBoard.refresh()")

    def event(self, kind, receipt_id, role="builder", **values):
        self.ledger.record(kind, receipt_id, {
            "id": receipt_id, "role_id": role, "run_id": "controlled-transport-fixture",
            "task_id": receipt_id, "controller_instance": self.ws.missions.providers.instance_id,
            "deadline_at": time.time() + 120, "provider": "codex", "model": "controlled-fixture",
            **values})

    def open_team(self):
        self.browser.evaluate("if(document.querySelector('#fleet-panel').hidden)document.querySelector('#fleet-toggle').click()")
        self.wait("!document.querySelector('#fleet-panel').hidden")

    def screenshot(self, name):
        body = self.browser.call("Page.captureScreenshot", {"format": "png"})["data"]
        (self.output / name).write_bytes(base64.b64decode(body, validate=True))

    def test_real_grid_activity_card_focus_and_reduced_motion(self):
        self.browser.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        self.open_team()
        with urlopen(self.url + "/api/fleet-board", timeout=5) as reply:
            board = json.load(reply)
        self.assertEqual(self.browser.evaluate("document.querySelectorAll('#teams .agent-tile').length"), len(board["agents"]))
        self.assertNotEqual(self.browser.evaluate("getComputedStyle(document.querySelector('.fleet-board-wrap')).display"), "none")
        self.assertEqual(self.browser.evaluate("document.querySelectorAll('#teams [data-active=true]').length"), 0)
        self.assertEqual(self.browser.evaluate("getComputedStyle(document.querySelector('#teams .agent-tile'),'::before').backgroundColor"), "rgb(94, 142, 199)")
        self.director.state = "ready"  # Controlled connected/idle fixture, no native process.
        self.refresh()
        self.assertEqual(self.browser.evaluate("document.querySelector('[data-agent=director]').dataset.activity"), "idle")
        self.assertEqual(self.browser.evaluate("document.querySelector('[data-agent=director]').dataset.active"), "false")
        self.browser.evaluate("window.addEventListener('oi:actor-selected', e=>window.selectedActorFixture=e.detail.id)")
        self.event("worker.turn.submitted", "fixture-native", status="submitted")
        self.refresh()
        self.wait("document.querySelector('[data-agent=builder]').dataset.activity === 'queued'")
        self.assertEqual(self.browser.evaluate("document.querySelector('[data-agent=builder]').dataset.active"), "false")
        self.event("worker.turn.started", "fixture-native", status="started", activity="model_turn",
                   remote_execution_confirmed=True, thread_id="fixture-thread", turn_id="fixture-turn")
        self.refresh()
        self.wait("document.querySelector('[data-agent=builder]').dataset.activity === 'working'")
        self.browser.evaluate("document.querySelector('[data-agent=builder]').click()")
        self.assertEqual(self.browser.evaluate("window.selectedActorFixture"), "builder")
        self.assertIn("fixture-native", self.browser.evaluate("document.querySelector('#agent-activity').textContent"))
        self.assertIn("Native model turn", self.browser.evaluate("document.querySelector('#agent-activity').textContent"))
        self.assertTrue(self.browser.evaluate("document.querySelector('[data-agent=builder]').getAttribute('aria-label').includes('Working')"))
        self.browser.evaluate("window.retainedTileFixture=document.querySelector('[data-agent=builder]');retainedTileFixture.focus()")
        self.refresh()
        self.assertTrue(self.browser.evaluate("window.retainedTileFixture === document.querySelector('[data-agent=builder]') && document.activeElement === retainedTileFixture"))
        self.browser.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]})
        self.assertEqual(self.browser.evaluate("getComputedStyle(document.querySelector('[data-agent=builder]'),'::before').animationName"), "role-working")
        self.screenshot("working-desktop.png")
        self.browser.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        self.assertEqual(self.browser.evaluate("getComputedStyle(document.querySelector('[data-agent=builder]'),'::before').animationName"), "none")
        self.event("worker.turn.finished", "fixture-native", status="completed", inference_verified=True)
        self.refresh()
        self.wait("document.querySelector('[data-agent=builder]').dataset.activity === 'completed'")
        self.assertEqual(self.browser.evaluate("document.querySelector('[data-agent=builder]').dataset.active"), "false")
        self.assertIn("Completed · idle now", self.browser.evaluate("document.querySelector('#agent-card-state').textContent"))
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.browser.errors, [])

    def test_phone_grid_and_unconfirmed_provider_or_failure_never_fake_inference(self):
        self.browser.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        self.open_team()
        self.assertNotEqual(self.browser.evaluate("getComputedStyle(document.querySelector('.fleet-board-wrap')).display"), "none")
        self.event("worker.turn.started", "fixture-http", role="reviewer", status="started",
                   provider="local", activity="provider_request", remote_execution_confirmed=False)
        self.refresh()
        self.browser.evaluate("document.querySelector('[data-agent=reviewer]').click()")
        self.wait("document.querySelector('[data-agent=reviewer]').dataset.activity === 'checking'")
        self.assertEqual(self.browser.evaluate("document.querySelector('#agent-card-state').textContent"), "Awaiting provider")
        self.assertIn("remote execution unconfirmed", self.browser.evaluate("document.querySelector('#agent-activity').textContent"))
        self.assertFalse(self.browser.evaluate("document.documentElement.scrollWidth > innerWidth"))
        self.assertFalse(self.browser.evaluate("document.querySelector('#fleet-panel').scrollWidth > document.querySelector('#fleet-panel').clientWidth"))
        self.screenshot("provider-phone.png")
        self.event("worker.turn.finished", "fixture-http", role="reviewer", status="uncertain", provider="local", http_status=503)
        self.refresh()
        self.wait("document.querySelector('[data-agent=reviewer]').dataset.activity === 'uncertain'")
        self.assertEqual(self.browser.evaluate("document.querySelector('[data-agent=reviewer]').dataset.active"), "false")
        self.assertEqual(self.browser.evaluate("getComputedStyle(document.querySelector('[data-agent=reviewer]'),'::before').animationName"), "none")
        self.event("worker.turn.finished", "fixture-rejected", role="reviewer", status="failed", http_status=400)
        self.refresh()
        self.wait("document.querySelector('[data-agent=reviewer]').dataset.activity === 'blocked'")
        self.browser.evaluate("document.querySelector('#full-catalog-toggle').click()")
        self.assertEqual(self.browser.evaluate("getComputedStyle(document.querySelector('.fleet-board-wrap')).display"), "none")
        self.browser.evaluate("document.querySelector('#full-catalog-toggle').click()")
        self.assertNotEqual(self.browser.evaluate("getComputedStyle(document.querySelector('.fleet-board-wrap')).display"), "none")
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.browser.errors, [])

    def test_real_controller_runbook_step_lights_its_owner_without_a_model(self):
        self.open_team()
        entered, release = threading.Event(), threading.Event()
        results = []
        book = {"schema_version": 1, "id": "activity_validation", "version": 1,
                "name": "Validate this actual activity fixture", "writes": [],
                "steps": [{"id": "validate", "operation": "runbook.validate", "version": 1,
                           "needs": [], "parameters": {}}]}
        item = {"id": str(uuid.uuid4()), "runbook": book, "writes": [], "approved": True,
                "bounds": {"scope": "workspace", "automatic_retries": 0, "max_seconds": 20, "max_agents": 1},
                "objective": "Validate the supplied runbook through the real controller adapter"}
        def bounded_operation(operation, context, parameters):
            entered.set()
            if not release.wait(8):
                raise RuntimeError("The owned activity fixture did not release its operation")
            return invoke_operation(operation, context, parameters)
        def work():
            try:
                results.append(execute_runbook(self.ws, item, time.monotonic() + 20,
                                              threading.Event(), lambda _record: None))
            except Exception as exc:
                results.append(exc)
        with patch("orchestration_interface.runbooks.invoke_operation", side_effect=bounded_operation):
            worker = threading.Thread(target=work, daemon=True)
            worker.start()
            try:
                self.assertTrue(entered.wait(3), results)
                self.refresh()
                self.browser.evaluate("document.querySelector('[data-agent=\"workflows.workflow_validator\"]').click()")
                self.wait("document.querySelector('[data-agent=\"workflows.workflow_validator\"]').dataset.active === 'true'")
                self.assertEqual(self.browser.evaluate("document.querySelector('#agent-card-state').textContent"), "Controller checking")
                self.assertIn("runbook.validate", self.browser.evaluate("document.querySelector('#agent-activity').textContent"))
                self.screenshot("actual-controller-operation.png")
            finally:
                release.set()
                worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(results), 1)
        self.assertIsInstance(results[0], dict, results)
        self.assertEqual(results[0]["model_calls"], 0)
        self.refresh()
        self.wait("document.querySelector('[data-agent=\"workflows.workflow_validator\"]').dataset.activity === 'completed'")
        self.assertEqual(self.browser.evaluate("document.querySelector('[data-agent=\"workflows.workflow_validator\"]').dataset.active"), "false")
        self.assertIn("Controller or human evidence", self.browser.evaluate("document.querySelector('#agent-activity').textContent"))
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.browser.errors, [])


if __name__ == "__main__":
    unittest.main()
