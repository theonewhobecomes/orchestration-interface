"""Drive actual GUI controls in a private browser without spending model turns."""

import argparse
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.missions import Missions, recipes
from orchestration_interface.onboarding import Onboarding
from orchestration_interface.organization import team_index
from orchestration_interface.provider_workers import ProviderWorkers
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server
from tools.on_screen_qualification import VisibleQualification


@unittest.skipUnless(shutil.which("chromium"), "Chromium required for actual GUI proof")
class OnScreenQualificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        project = self.root / "workspace"
        project.mkdir()
        self.ledger = Ledger(self.root / "state")
        self.director = Director(self.ledger, project)
        self.server = make_server(self.ledger, self.director, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.args = argparse.Namespace(url=self.url, artifact_dir=self.root / "browser", seconds=1200,
                                      until=None, headless=True, approve=False, show_setup=False,
                                      mission="assemble_environment", mission_seconds=60, concurrency=2)
        self.runner = VisibleQualification(self.args)

    def tearDown(self):
        self.runner.browser.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.director.close()
        self.temp.cleanup()

    def test_show_only_has_a_fresh_profile_and_no_model_work(self):
        self.assertFalse(self.runner.record["model_work_approved"])
        self.assertFalse(self.runner.record["existing_user_browser_attached"])
        self.assertTrue(self.runner.browser.profile.is_relative_to(self.args.artifact_dir))
        self.assertIsNone(self.director.rpc)
        self.runner.click("setup-open")
        self.runner.wait("document.querySelector('#setup-dialog').open")
        self.assertTrue(self.runner.browser.evaluate("document.querySelector('#setup-dialog').open"))
        self.assertFalse(self.runner.client.request("/api/onboarding").get("run"))
        self.assertEqual(self.ledger.snapshot()["messages"], [])

    def test_no_approval_and_unprivate_commands_fail_before_submission(self):
        with self.assertRaisesRegex(ValueError, "explicit approved"):
            self.runner.run_workflow({"mission": "assemble_environment", "approved": False})
        self.runner.commands.write_text('{"action":"close"}\n')
        self.runner.commands.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "owner-private"):
            self.runner.read_commands()
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.ledger.snapshot()["messages"], [])

    def test_real_gui_setup_chat_and_mission_approval(self):
        owner = self
        fixture = {"latest": None, "starts": [], "setup_starts": []}
        def setup_start(setup, identity, origin, resume=False):
            fixture["setup_starts"].append(identity)
            item = setup._read()
            item.update(approved=True, status="ready", current_step=None)
            setup._save(item)
            return item
        def snapshot(missions):
            return {"recipes": recipes(), "organization": team_index(),
                    "latest": fixture["latest"], "active": None,
                    "provider_routes": missions.providers.configuration(),
                    "setup_ready": json.loads(owner.ledger.get("onboarding") or "{}").get("status") == "ready"}
        def chat(director, prompt):
            sequence = director.ledger.add_message("user", prompt)
            director.ledger.add_message("assistant", "The bounded assembly proposal is ready.")
            fixture["latest"] = {"id": "11111111-1111-4111-8111-111111111111",
                "workflow": "assemble_environment", "objective": prompt, "source_message": sequence,
                "acceptance": ["The supplied fixture control path completes"],
                "bounds": {"max_seconds": 60, "max_agents": 2, "host_facts": False},
                "status": "reviewed", "approved": False,
                "progress": {"completed": 0, "total": 103, "actual_model_calls": 0},
                "steps": [{"name": "scope", "status": "pending"}]}
        def start(missions, identity):
            fixture["starts"].append(identity)
            fixture["latest"].update(status="completed", approved=True, phase="completed")
            return fixture["latest"]
        with patch.object(Onboarding, "start", setup_start), \
             patch.object(Missions, "snapshot", snapshot), \
             patch.object(Missions, "start", start), \
             patch.object(Missions, "get", lambda self, identity: fixture["latest"]), \
             patch.object(Director, "chat", chat):
            self.runner.run_workflow({"approved": True, "mission": "assemble_environment",
                                      "max_seconds": 60, "max_agents": 2})
        self.assertEqual(len(fixture["setup_starts"]), 1)
        self.assertEqual(fixture["starts"], [fixture["latest"]["id"]])
        controls = [row.get("control") for row in self.runner.record["operations"] if row["action"] == "gui_click"]
        for identity in ["setup-review-button", "setup-launch", "send", "mission-open", "mission-start"]:
            self.assertIn(identity, controls)
        self.assertEqual(self.runner.record["status"], "completed")
        self.assertIsNone(self.director.rpc)

    def test_gui_keep_choice_preserves_preconfigured_worker_routes(self):
        workers = ProviderWorkers(self.ledger)
        workers.configure([
            {"id": "default", "provider": "codex", "model": "gpt-6-luna", "effort": "low",
             "role_ids": [], "team_ids": []},
            {"id": "local-review", "provider": "local", "model": "fixture-advertised-local",
             "endpoint": "http://127.0.0.1:12456/v1", "key": "synthetic-private-fixture-key",
             "role_ids": ["reviewer"], "team_ids": []},
        ])
        before = (self.ledger.directory / "worker-routes.private.json").read_bytes()
        revision = workers.configuration()["revision"]
        def setup_start(setup, identity, origin, resume=False):
            item = setup._read()
            item.update(approved=True, status="ready", current_step=None)
            setup._save(item)
            return item
        with patch.object(Onboarding, "start", setup_start), \
             patch.object(ProviderWorkers, "configure", side_effect=AssertionError("GUI tried to overwrite existing routes")) as changed:
            self.runner.setup({"chat_provider": "codex", "keep_worker_routes": True})
            changed.assert_not_called()
        self.assertEqual((self.ledger.directory / "worker-routes.private.json").read_bytes(), before)
        self.assertEqual(workers.configuration()["revision"], revision)
        self.assertEqual(self.runner.browser.evaluate("document.querySelector('#setup-worker-provider').value"), "keep")
        self.assertTrue(any(row["action"] == "worker_routes_selection" and row["selection"] == "keep"
                            for row in self.runner.record["operations"]))
        self.assertNotIn("synthetic-private-fixture-key", json.dumps(self.runner.record))
        self.assertIsNone(self.director.rpc)


if __name__ == "__main__":
    unittest.main()
