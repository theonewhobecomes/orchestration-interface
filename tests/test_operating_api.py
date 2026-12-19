"""Owner API and actual primary-source graph over controlled qualification fixtures."""

import http.client
import json
import re
import threading
import unittest
from contextlib import closing

from orchestration_interface import knowledge
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server
import test_knowledge


class OperatingApiTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_knowledge.KnowledgeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ledger = self.fixture.ledger
        self.ledger.set("project_directory", str(self.fixture.source))
        self.mission, self.check, _ = self.fixture.terminal()
        self.experience = knowledge.record_experience(self.ledger, self.mission)
        self.director = Director(self.ledger, self.fixture.source)
        self.server = make_server(self.ledger, self.director, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.port = self.server.server_address[1]
        _, page = self.request("GET", "/")
        self.token = re.search(r'name="oi-token" content="([^"]+)"', page.decode())[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, method, path, payload=None, *, authorized=True):
        headers = {"Content-Type": "application/json"}
        if payload is not None and authorized:
            headers["X-OI-Token"] = self.token
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)) as conn:
            conn.request(method, path, json.dumps(payload) if payload is not None else None, headers)
            reply = conn.getresponse()
            return reply.status, reply.read()

    def candidate(self):
        payload = {"experience_id": self.experience["id"], "statement": "Use browser evidence inside the exact recorded scope",
                   "limits": ["This controlled check establishes source binding, not real browser quality"]}
        status, body = self.request("POST", "/api/knowledge/propose", payload)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def test_actual_owner_lifecycle_is_separate_from_candidate_and_evidence_check(self):
        lesson = self.candidate()
        adopt = {"id": lesson["id"], "sha256": lesson["sha256"], "decision": "adopt"}
        self.assertEqual(self.request("POST", "/api/knowledge/adopt", adopt, authorized=False)[0], 403)
        self.assertEqual(self.request("POST", "/api/knowledge/adopt", adopt)[0], 400)
        status, body = self.request("POST", "/api/knowledge/verify", {"id": lesson["id"], "receipt_id": self.check})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["state"], "evidence_verified")
        self.assertEqual(self.request("POST", "/api/knowledge/adopt", {**adopt, "sha256": "0" * 64})[0], 400)
        status, body = self.request("POST", "/api/knowledge/adopt", adopt)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["state"], "adopted")
        self.assertEqual(json.loads(body)["claim_support"], "not_independently_assessed")
        self.assertEqual(self.request("POST", "/api/knowledge/adopt", adopt)[0], 200)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='knowledge.owner_decision'").fetchone()[0], 1)

    def test_graph_is_real_bounded_and_has_no_invented_endpoints(self):
        lesson = self.candidate()
        status, body = self.request("GET", "/api/graph?limit=30")
        self.assertEqual(status, 200, body)
        value = json.loads(body)
        nodes = {node["id"] for node in value["nodes"]}
        self.assertIn(lesson["id"], nodes)
        self.assertIn(self.experience["id"], nodes)
        self.assertTrue(all(edge["src"] in nodes and edge["dst"] in nodes for edge in value["edges"]))
        self.assertEqual(self.request("GET", "/api/graph?limit=201")[0], 400)
        absent = json.loads(self.request("GET", "/api/graph?focus=actor:unconfigured")[1])
        self.assertEqual(absent["nodes"], [])

    def test_runbooks_are_discoverable_and_validation_cannot_create_an_executor(self):
        status, body = self.request("GET", "/api/runbooks")
        self.assertEqual(status, 200, body)
        book = json.loads(body)["runbooks"][0]
        self.assertEqual(len(book["steps"]), 9)
        book.pop("definition_sha256")
        status, result = self.request("POST", "/api/runbooks/validate", {"definition": book})
        self.assertEqual(status, 200, result)
        self.assertFalse(json.loads(result)["execution_started"])
        book["steps"][0]["operation"] = "shell.execute"
        self.assertEqual(self.request("POST", "/api/runbooks/validate", {"definition": book})[0], 400)
        operations = json.loads(self.request("GET", "/api/operations")[1])["operations"]
        remote = next(row for row in operations if row["id"] == "remote.deploy")
        self.assertFalse(remote["implemented"])
        self.assertFalse(remote["qualified"])


if __name__ == "__main__":
    unittest.main()
