"""Exact-revision projection and real HTTP/browser pipeline presentation."""

import base64
import copy
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.pipeline import LANES, project_pipeline

A, B = "a" * 40, "b" * 40


def board_fixture():
    return {"configured": True, "source": "controlled-source", "authority_valid": True,
            "candidate_sha": A, "qualification_sha": A, "default_branch": "candidate",
            "branches": ["candidate"], "last_error": "",
            "last_test": {"sha": A, "passed": True, "checks": ["independent fixture check"], "at": 10},
            "lanes": [{"name": name, "status": "running", "healthy": True, "sha": A,
                       "served": True, "port": 41000 + index, "url": "http://127.0.0.1:" + str(41000 + index),
                       "branch": "candidate", "last_attempt": {"sha": A, "passed": True, "at": 10}}
                      for index, name in enumerate(LANES)]}


def release_fixture():
    return {"sha": A, "ready": True, "manifest_sha256": "c" * 64, "published_at": 10}


class PipelineProjectionTests(unittest.TestCase):
    def test_matching_shas_without_receipts_never_pass_a_gate(self):
        board = board_fixture()
        board.pop("last_test")
        for lane in board["lanes"]:
            lane.pop("last_attempt")
        result = project_pipeline(board, release=release_fixture())
        self.assertTrue(all(lane["health"] == "healthy" for lane in result["lanes"]))
        self.assertNotIn("passed", [edge["state"] for edge in result["edges"]])

    def test_exact_qualification_runtime_and_live_activation_receipts_pass(self):
        result = project_pipeline(board_fixture(), release=release_fixture())
        self.assertEqual([edge["state"] for edge in result["edges"]], ["passed"] * 3)
        self.assertTrue(all(edge["evidence"] for edge in result["edges"]))
        self.assertTrue(result["live"]["consistent"])

    def test_failed_new_test_keeps_old_healthy_live_visible(self):
        board = board_fixture()
        board["candidate_sha"] = B
        board["lanes"][0]["sha"] = B
        board["lanes"][1]["last_attempt"] = {"sha": B, "passed": False, "at": 20}
        board["last_test_attempt"] = {"sha": B, "passed": False, "checks": [], "at": 20}
        result = project_pipeline(board, release=release_fixture())
        self.assertEqual([edge["state"] for edge in result["edges"]], ["failed", "blocked", "blocked"])
        live = result["lanes"][-1]
        self.assertEqual((live["current_sha"], live["desired_sha"], live["health"]), (A, B, "healthy"))
        self.assertFalse(result["lanes"][1]["last_attempt"]["current_revision"])

    def test_new_candidate_has_pending_gates_despite_old_passing_proof(self):
        board = board_fixture()
        board["candidate_sha"] = B
        result = project_pipeline(board, release=release_fixture())
        self.assertEqual([edge["state"] for edge in result["edges"]], ["pending"] * 3)

    def test_unbuilt_change_never_projects_existing_release_as_its_pass(self):
        mission = {"id": "controlled-mission", "approved": True, "writes": ["theme.css"], "phase": "managers", "status": "running", "steps": []}
        result = project_pipeline(board_fixture(), mission, release_fixture())
        self.assertTrue(result["desired_pending"])
        self.assertIsNone(result["desired_sha"])
        self.assertEqual([edge["state"] for edge in result["edges"]], ["pending"] * 3)

    def test_unapproved_proposal_is_explicitly_awaiting_approval(self):
        mission = {"id": "proposed", "approved": False, "writes": ["theme.css"], "status": "reviewed", "steps": []}
        result = project_pipeline(board_fixture(), mission, release_fixture())
        self.assertEqual(result["intent"], "proposed")
        self.assertTrue(result["desired_pending"])
        self.assertTrue(all(edge["state"] == "pending" and "awaits approval" in edge["reason"] for edge in result["edges"]))

    def test_partial_unconfigured_source_error_and_health_are_explicit(self):
        empty = project_pipeline({})
        self.assertFalse(empty["configured"])
        self.assertEqual([lane["name"] for lane in empty["lanes"]], list(LANES))
        self.assertTrue(all(lane["health"] == "unknown" for lane in empty["lanes"]))
        self.assertTrue(all(edge["state"] == "unknown" for edge in empty["edges"]))
        board = board_fixture()
        board["authority_valid"] = False
        board["lanes"] = [{"name": "live", "status": "stopped", "sha": A, "healthy": False}]
        result = project_pipeline(board)
        self.assertEqual(result["source_status"], "error")
        self.assertTrue(all(edge["state"] == "blocked" for edge in result["edges"]))
        self.assertEqual(result["lanes"][-1]["health"], "stopped")
        self.assertEqual(result["lanes"][0]["health"], "unknown")
        board["lanes"] = [{"name": "rapid-dev", "status": "running", "sha": B, "healthy": False},
                          {"name": "stage", "status": "failed", "sha": B, "healthy": False}]
        result = project_pipeline(board)
        self.assertEqual(result["lanes"][0]["health"], "unhealthy")
        self.assertEqual(result["lanes"][2]["health"], "failed")

    def test_live_activation_and_runtime_remain_distinct(self):
        result = project_pipeline(board_fixture(), release={"sha": B, "ready": True})
        self.assertFalse(result["live"]["consistent"])
        self.assertNotEqual(result["edges"][-1]["state"], "passed")

    def test_browser_failure_overrides_healthy_stage_start_and_blocks_live(self):
        board = board_fixture()
        board["lanes"][-1]["last_attempt"] = None
        mission = {"id": "held-browser", "approved": True, "writes": ["theme.css"], "candidate": {"sha": A},
                   "phase": "stage", "status": "needs_attention", "steps": []}
        result = project_pipeline(board, mission, release_fixture())
        self.assertEqual([edge["state"] for edge in result["edges"]], ["passed", "failed", "blocked"])
        self.assertEqual(result["lanes"][2]["health"], "healthy")
        self.assertEqual(result["edges"][1]["evidence"][-1]["id"], "held-browser")

    def test_running_gate_is_checking_read_only_is_skipped_and_inputs_are_immutable(self):
        board = board_fixture()
        board["candidate_sha"] = B
        mission = {"id": "running", "approved": True, "writes": ["theme.css"], "candidate": {"sha": B},
                   "phase": "rapid-test", "status": "running", "steps": []}
        before = copy.deepcopy(board)
        self.assertEqual(project_pipeline(board, mission)["edges"][0]["state"], "checking")
        self.assertEqual(board, before)
        mission.update(writes=[], handler="operational_review")
        self.assertTrue(all(edge["state"] == "skipped" for edge in project_pipeline(board, mission)["edges"]))


@unittest.skipUnless(os.environ.get("OI_BROWSER_TESTS") == "1" and shutil.which("chromium"),
                     "Set OI_BROWSER_TESTS=1 for real pipeline browser checks")
class PipelineBrowserTests(unittest.TestCase):
    def setUp(self):
        from orchestration_interface.browser_checks import Browser
        from orchestration_interface.ledger import Ledger
        from orchestration_interface.projects import Projects
        from orchestration_interface.runtime import Director
        from orchestration_interface.server import make_server

        output = Path(os.environ.get("OI_TEST_ARTIFACT_DIR") or os.environ.get("RAIS_ARTIFACT_DIR") or tempfile.gettempdir())
        self.output = output / "concurrency-operations-20261217" / "pipeline-ui"
        self.output.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="pipeline-", dir=self.output)
        self.root = Path(self.temp.name)
        self.project = self.root / "workspace"
        self.project.mkdir()
        self.ledger = Ledger(self.root / "state")
        self.ledger.set("onboarding", json.dumps({"status": "ready", "approved": True}))
        self.board = board_fixture()
        self.board["candidate_sha"] = B
        self.board["last_test_attempt"] = {"sha": B, "passed": False, "checks": [], "at": 20}
        self.board["lanes"][1].update(status="stopped", healthy=False, url=None,
            last_attempt={"sha": B, "passed": False, "at": 20})
        self.board["pipeline"] = project_pipeline(self.board, release=release_fixture())
        self.director = Director(self.ledger, self.project)
        def capture(*args):
            projects = Projects(*args)
            self.ws = projects.home
            self.ws.environment_board = lambda *a, **k: copy.deepcopy(self.board)
            self.ws.pipeline_projection = lambda board: project_pipeline(board, release=release_fixture())
            return projects
        with patch("orchestration_interface.server.Projects", side_effect=capture):
            self.server = make_server(self.ledger, self.director, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:" + str(self.server.server_port)
        self.browser = Browser(self.root / "browser", seconds=90)
        self.browser.call("Page.navigate", {"url": self.url})
        self.wait("document.querySelectorAll('#running-environments .pipeline-lane').length === 4")

    def tearDown(self):
        self.browser.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def wait(self, expression):
        until = time.monotonic() + 12
        while time.monotonic() < until:
            if self.browser.evaluate(expression):
                return
            time.sleep(.05)
        self.fail("Browser condition did not become true: " + expression)

    def screenshot(self, name):
        raw = self.browser.call("Page.captureScreenshot", {"format": "png"})["data"]
        (self.output / name).write_bytes(base64.b64decode(raw, validate=True))

    def test_desktop_shows_all_lanes_failed_gate_and_healthy_old_live_without_iframe(self):
        self.browser.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        self.assertEqual(self.browser.evaluate("document.querySelector('#running-environments [data-environment=live]').dataset.health"), "healthy")
        self.assertEqual(self.browser.evaluate("document.querySelector('#running-environments .pipeline-gate').dataset.gate"), "failed")
        self.assertIn("current revision " + A, self.browser.evaluate("document.querySelector('#running-environments [data-environment=rapid-test]').getAttribute('aria-label')"))
        self.assertIn("accepted Live aaaaaaaa", self.browser.evaluate("document.querySelector('#running-environments .pipeline-release').textContent"))
        self.screenshot("desktop-strip.png")
        self.browser.evaluate("document.querySelector('#running-environments [data-environment=rapid-test]').click()")
        self.wait("document.querySelector('#environments-dialog').open && document.activeElement?.dataset.lane === 'rapid-test'")
        self.assertTrue(self.browser.evaluate("document.querySelector('#environment-preview').hidden"))
        self.browser.evaluate("document.querySelector('#environments-close').click();document.querySelector('#running-environments [data-environment=live]').click()")
        self.wait("document.querySelector('#environment-preview-description')?.textContent.includes('Live is the interface you are using')")
        self.assertIsNone(self.browser.evaluate("document.querySelector('#environment-frame').getAttribute('src')"))
        self.assertFalse(self.browser.evaluate("document.documentElement.scrollWidth > innerWidth"))
        self.assertTrue(self.browser.evaluate("Array.from(document.querySelectorAll('#running-environments .pipeline-gate')).every(b=>b.scrollWidth<=b.clientWidth)"))
        self.screenshot("desktop-pipeline.png")

    def test_phone_focus_reduced_motion_and_observation_failure_retain_four_lanes(self):
        self.browser.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        self.browser.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        self.assertFalse(self.browser.evaluate("document.documentElement.scrollWidth > innerWidth"))
        self.assertEqual(self.browser.evaluate("getComputedStyle(document.querySelector('#running-environments .pipeline-flow')).display"), "grid")
        self.assertEqual(self.browser.evaluate("getComputedStyle(document.querySelector('#running-environments .pipeline-lane')).animationName"), "none")
        self.browser.evaluate("document.querySelector('#running-environments [data-environment=live]').focus()")
        self.board["lanes"][0]["status"] = "uncertain"
        self.board["pipeline"] = project_pipeline(self.board, release=release_fixture())
        self.wait("document.querySelector('#running-environments [data-environment=rapid-dev]').dataset.health === 'unknown'")
        self.assertEqual(self.browser.evaluate("document.activeElement?.dataset.environment"), "live")
        self.browser.evaluate("window.pipelineOriginalFetch=window.fetch;window.fetch=(url,...rest)=>String(url).includes('/api/environments')?Promise.reject(new Error('Controlled observation failure')):window.pipelineOriginalFetch(url,...rest);window.oiEnvironments.open()")
        self.wait("document.querySelector('#running-environments').dataset.observation === 'unavailable'")
        self.assertFalse(self.browser.evaluate("document.querySelector('#running-environments').hidden"))
        self.assertEqual(self.browser.evaluate("document.querySelectorAll('#running-environments .pipeline-lane').length"), 4)
        self.assertTrue(self.browser.evaluate("Array.from(document.querySelectorAll('#running-environments .pipeline-lane')).every(b=>b.dataset.health==='unknown')"))
        self.assertIn("unavailable", self.browser.evaluate("document.querySelector('#running-environments').textContent"))
        self.browser.evaluate("window.fetch=window.pipelineOriginalFetch;window.oiEnvironments.open()")
        self.wait("document.querySelector('#running-environments').dataset.observation === 'observed'")
        self.browser.evaluate("document.querySelector('#environments-close').click()")
        self.screenshot("phone-pipeline.png")


if __name__ == "__main__":
    unittest.main()
