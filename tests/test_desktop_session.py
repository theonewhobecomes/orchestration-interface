"""Exercise project desktop grants and role settings through the local HTTP API."""

import http.client
import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.desktop import DesktopController
from orchestration_interface.ledger import Ledger
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server
from test_desktop import FakeDesktop


class ProjectDesktopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ledger = Ledger(self.root / "state")
        self.director = Director(self.ledger, self.root)
        self.addCleanup(self.director.close)
        self.role = "manager.implementation"
        self.adapter = FakeDesktop()
        for target, kwargs in [
                ("orchestration_interface.desktop_session.DesktopController", {"side_effect":
                    lambda **kwargs: DesktopController(adapter=self.adapter, **kwargs)}),
                ("orchestration_interface.desktop_session.CodexRPC", {}),
                ("orchestration_interface.desktop_session.observed", {"return_value":
                    {"authenticated": True, "model_available": True, "model": "gpt-6.1-sol"}})]:
            mock = patch(target, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)
        self.server = make_server(self.ledger, self.director, port=0)
        self.addCleanup(self.server.server_close)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request("GET", "/")
        page = conn.getresponse().read().decode()
        conn.close()
        self.headers = {"Content-Type": "application/json", "X-OI-Token": re.search(
            r'name="oi-token" content="([^"]+)"', page)[1]}
    def api(self, path, data=None, expected=200):
        connection = http.client.HTTPConnection("127.0.0.1", self.port)
        connection.request("POST" if data is not None else "GET", path,
                           json.dumps(data) if data is not None else None, headers=self.headers)
        response = connection.getresponse()
        result = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, expected, result)
        return result

    def profile(self, mode):
        return self.api("/api/fleet/role", {"id": self.role, "name": "Intake",
                        "instructions": "Check the visible result", "desktop": mode})

    def start(self, mode, expected=200):
        return self.api("/api/desktop/start", {"role_id": self.role, "monitor_id": "right", "mode": mode}, expected)

    def test_full_send_allows_only_named_input_and_replay_is_idempotent(self):
        self.start("safe", 400)
        self.profile("full-send")
        grant = self.start("full-send")
        self.assertNotIn("capability", grant)
        public = self.api("/api/desktop")
        self.assertEqual(public["sessions"][0]["role_id"], self.role)
        self.assertNotIn("capability", json.dumps(public))
        request = {"id": grant["id"], "task": "Describe the selected monitor", "request_id": "observe-001"}
        result = {"action": "click", "summary": "Selected a visible button", "x": 48, "y": 48}
        with patch("orchestration_interface.coordination_native.NativeManagers.dispatch",
                   return_value={"output": result, "receipt": {"turn_id": "unit-test"}}) as native:
            self.api("/api/desktop/step", request, 400)
            self.assertFalse(self.adapter.actions)
            time.sleep(0.51)  # The controller rate-limits capture to two frames per second.
            request.update(task="Click the selected button", request_id="click-0001")
            self.api("/api/desktop/step", request)
            self.api("/api/desktop/step", request)
            self.assertEqual(len(self.adapter.actions), 1)
            self.assertEqual(native.call_count, 2)
        self.profile("off")
        self.assertFalse(self.api("/api/desktop")["sessions"])
        self.api("/api/desktop/frame", {"id": grant["id"]}, 400)

    def test_safe_mode_resists_pointer_and_cross_project_requests(self):
        self.profile("safe")
        self.start("full-send", 400)
        grant = self.start("safe")
        second = self.root / "another"
        second.mkdir()
        item = self.api("/api/projects", {"path": str(second)})
        url = "/p/" + item["id"]
        self.api(url + "/api/desktop/frame", {"id": grant["id"]}, 400)
        with patch("orchestration_interface.coordination_native.NativeManagers.dispatch",
                   return_value={"output": {"action": "move", "summary": "move", "x": 20, "y": 20},
                                 "receipt": {"turn_id": "test"}}):
            self.api("/api/desktop/step", {"id": grant["id"], "task": "Move pointer",
                                          "request_id": "move-0001"}, 400)
        self.assertFalse(self.adapter.actions)
        self.api("/api/desktop/stop", {"id": grant["id"]})
