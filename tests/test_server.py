import http.client
import json
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server
from test_ledger import contract


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.temp.name))
        self.director = Director(self.ledger, Path(self.temp.name))
        self.server = make_server(self.ledger, self.director, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        _, page = self.request("GET", "/")
        self.token = re.search(r'name="oi-token" content="([^"]+)"', page.decode())[1]

    def tearDown(self):
        self.server.workflow.close()
        self.director.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port)
        if body is not None:
            body = json.dumps(body)
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        result = response.status, response.read()
        connection.close()
        return result

    def headers(self):
        return {"Content-Type": "application/json", "X-OI-Token": self.token}

    def test_workshop_is_local_only_and_has_fixed_input(self):
        code, body = self.request("GET", "/api/workshop")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["incident"], "restore-001")
        path = "/api/workshop/rehearse"
        self.assertEqual(self.request("POST", path, {})[0], 403)
        self.assertEqual(self.request("POST", path, {"path": "ignored"}, self.headers())[0], 400)
        code, body = self.request("POST", path, {}, self.headers())
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["decision"], "hold")
        self.assertFalse(self.ledger.run_snapshot()["active"])
        self.assertFalse(list(self.ledger.directory.glob("**/memory-lab.sqlite3")))

    def test_environment_board_stays_idle_and_rejects_unapproved_start(self):
        status, body = self.request("GET", "/api/environments")
        self.assertEqual(status, 200)
        board = json.loads(body)
        self.assertEqual([row["name"] for row in board["lanes"]], ["rapid-dev", "rapid-test", "stage", "live"])
        self.assertTrue(all(row["url"] is None for row in board["lanes"]))
        self.assertFalse((self.ledger.directory / "environment-source").exists())
        status, _ = self.request("POST", "/api/environments/start", {"lane":"rapid-dev", "branch":"candidate"})
        self.assertEqual(status, 403)
        status, _ = self.request("POST", "/api/environments/promote", {"lane":"live", "sha":"0"*40}, self.headers())
        self.assertEqual(status, 400)
        self.assertIsNone(self.ledger.get("environment_source"))

    def test_mail_to_an_unregistered_manager_is_durable_and_idempotent(self):
        payload = {"text": "@Implementation: Keep the brief short.\nInclude the test result.",
                   "request_id": "test-manager-mail-001"}
        first = self.request("POST", "/api/chat", payload, self.headers())
        second = self.request("POST", "/api/chat", payload, self.headers())
        self.assertEqual(first[0], 202, first[1])
        self.assertEqual(second[0], 202, second[1])
        ack = json.loads(first[1])["addressed"]
        self.assertEqual(ack["alias"], "implementation")
        self.assertEqual(ack["id"], json.loads(second[1])["addressed"]["id"])
        state = json.loads(self.request("GET", "/api/state")[1])
        self.assertEqual(sum("Include the test result" in row["text"] for row in state["messages"]), 1)
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.request("POST", "/api/coordination/watch", {"enabled": True})[0], 403)

    def test_status_does_not_start_codex_or_invent_live_teams(self):
        status, body = self.request("GET", "/api/state")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(data["director"]["status"], "disconnected")
        self.assertEqual(data["capabilities"]["team_dispatch"], "approved_provider_neutral_workflows")
        self.assertIsNone(data["mission"])
        self.assertIsNone(data["workflow"]["active"])
        self.assertIsNone(self.director.rpc)

    def test_guide_click_opens_only_the_home_document(self):
        click = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate",
                 "Sec-Fetch-Dest": "document", "Sec-Fetch-User": "?1"}
        self.assertEqual(self.request("GET", "/", headers=click)[0], 200)
        for path in ("/?open=1", "/api/state", "/api/workshop", "/app.js", "/p/other/"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path, headers=click)[0], 403)
        for change in ({"Sec-Fetch-Mode": "cors"}, {"Sec-Fetch-Dest": "iframe"},
                       {"Sec-Fetch-User": ""}, {"Origin": "null"}, {"Host": "example.invalid"}):
            with self.subTest(change=change):
                self.assertEqual(self.request("GET", "/", headers={**click, **change})[0], 403)
        self.assertEqual(self.request("POST", "/api/workshop/rehearse", {},
                                      {**click, **self.headers()})[0], 403)

    def test_csrf_and_origin_and_host_checks(self):
        for headers in ({"Content-Type": "application/json"},
                        {**self.headers(), "Origin": "https://example.invalid"},
                        {**self.headers(), "Host": "attacker.invalid"},
                        {**self.headers(), "Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.request("POST", "/api/connect", {}, headers)[0], 403)
        self.assertIsNone(self.director.rpc)

    def test_full_work_order_roundtrip_does_not_dispatch(self):
        payload = {"contract": contract(), "request_key": "browser-test"}
        status, body = self.request("POST", "/api/orders", payload, self.headers())
        self.assertEqual(status, 201)
        order = json.loads(body)
        status, body = self.request("POST", "/api/orders", payload, self.headers())
        self.assertEqual(json.loads(body)["id"], order["id"])
        self.assertEqual(self.request("POST", "/api/orders/cancel", {"id": order["id"], "revision": 1}, self.headers())[0], 202)
        self.assertIsNone(self.director.rpc)

    def test_invalid_body_and_static_traversal(self):
        self.assertEqual(self.request("POST", "/api/orders", [], self.headers())[0], 400)
        self.assertEqual(self.request("GET", "/../ledger.sqlite3")[0], 404)

    def proposal(self):
        payload = {"objective": "Create a small useful brief",
                   "acceptance": ["State the next implementation step"],
                   "workflow": "brief", "max_seconds": 600,
                   "max_agents": 2, "max_retries": 1}
        status, body = self.request("POST", "/api/runs/assess", payload, self.headers())
        self.assertEqual(status, 201, body)
        return json.loads(body)

    def test_prepare_is_model_free_and_approval_cannot_change_budget(self):
        proposal = self.proposal()
        self.assertIsNone(self.director.rpc)
        self.assertIsNone(self.ledger.run_snapshot()["active"])
        self.assertEqual(self.request("POST", "/api/runs/start", {
            "proposal_id": proposal["id"], "max_agents": 8}, self.headers())[0], 400)
        self.assertEqual(self.ledger.run_snapshot()["runs"], [])

    def test_chat_and_run_cannot_overlap(self):
        proposal = self.proposal()
        self.director.state = "busy"
        self.assertEqual(self.request("POST", "/api/runs/start", {
            "proposal_id": proposal["id"]}, self.headers())[0], 400)
        self.director.state = "disconnected"
        with patch.object(self.server.workflow, "start", side_effect=lambda pid:
                          self.ledger.create_run(self.ledger.get_proposal(pid))):
            self.assertEqual(self.request("POST", "/api/runs/start", {
                "proposal_id": proposal["id"]}, self.headers())[0], 202)
        with patch.object(self.director, "chat") as chat:
            self.assertEqual(self.request("POST", "/api/chat", {"text": "Hello"},
                                          self.headers())[0], 400)
            chat.assert_not_called()
        self.assertIsNone(self.director.rpc)

    def test_artifacts_are_downloads_and_symlinks_are_rejected(self):
        proposal = self.proposal()
        run = self.ledger.create_run(proposal)
        directory = self.ledger.directory / "runs" / run["id"]
        directory.mkdir(parents=True)
        (directory / "index.html").write_text("<script>window.untrusted = true</script>")
        self.ledger.update_run(run["id"], artifacts=[{"name": "index.html"}])
        url = f'/api/artifacts?run_id={run["id"]}&name=index.html'
        connection = http.client.HTTPConnection("127.0.0.1", self.port)
        connection.request("GET", url)
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "application/octet-stream")
        self.assertIn("attachment", response.getheader("Content-Disposition"))
        response.read()
        connection.close()
        (directory / "index.html").unlink()
        (directory / "index.html").symlink_to(self.ledger.path)
        self.assertEqual(self.request("GET", url)[0], 404)
        self.assertEqual(self.request("GET", url.replace("index.html", "../ledger.sqlite3"))[0], 404)


if __name__ == "__main__":
    unittest.main()
