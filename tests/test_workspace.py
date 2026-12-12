import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from orchestration_interface import readiness
from orchestration_interface.ledger import Ledger


class WorkspaceTests(unittest.TestCase):
    def test_publish_exact_local_report_and_refuse_dirty_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / "candidate"
            project.mkdir()
            ledger = Ledger(root / "state")
            readiness._git(project, "init", "--template=", "--initial-branch=candidate")
            (project / "docs").mkdir()
            (project / "docs" / "README.md").write_text("Public fixture")
            readiness._git(project, "add", "docs")
            readiness._git(project, "commit", "-m", "Seed")
            base = readiness._git(project, "rev-parse", "HEAD").decode().strip()
            run_id, plan_id = str(uuid4()), str(uuid4())

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps(readiness.current_report(project)).encode())

                def log_message(self, *args):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            plan = {"status":"verified","choices":{"access":"Full send"},"project":str(root),"id":plan_id,
                    "local_improvement":"publish","result":{"candidate":str(project),"seed_commit":base}}
            run = {"status":"completed","id":run_id,"plan_id":plan_id,
                   "roles":[{"check":"native_reply","finding":{"summary":"private fixture text"}}]}
            replica = {"status":"ready","plan_id":plan_id,"url":f"http://127.0.0.1:{server.server_port}"}
            dirty = project / "owner.txt"
            dirty.write_text("owner edit")
            with self.assertRaisesRegex(ValueError, "local changes"):
                readiness.publish(ledger, plan, run, replica)
            dirty.unlink()
            result = readiness.publish(ledger, plan, run, replica)
            self.assertEqual(result["status"], "deployed")
            self.assertNotIn("private fixture text", (project / readiness.REPORT).read_text())
            self.assertEqual(readiness.publish(ledger, plan, run, replica), result)
            self.assertEqual(readiness._git(project, "rev-list", "--count", "HEAD"), b"2\n")
            self.assertEqual(readiness._git(project, "status", "--porcelain"), b"")

    def test_mcp_tools_are_read_only_and_require_initialization(self):
        requests = [{"id":1,"method":"tools/list"},
                    {"id":2,"method":"initialize","params":{"protocolVersion":"2025-11-25"}},
                    {"method":"notifications/initialized"},
                    {"id":3,"method":"tools/list"},
                    {"id":4,"method":"tools/call","params":{"name":"approve"}},
                    {"id":5,"method":"tools/call","params":{"name":"workspace_calendar","arguments":{"month":"../"}}}]
        data = "".join(json.dumps({"jsonrpc":"2.0", **r}) + "\n" for r in requests)
        command = [sys.executable, "-m", "orchestration_interface", "mcp", "--url"]
        result = subprocess.run(command + ["http://127.0.0.1:1"], input=data, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1,2,3,4,5])
        self.assertIn("error", replies[0])
        tools = replies[2]["result"]["tools"]
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
        self.assertEqual({t["name"] for t in tools}, {"workspace_calendar", "workspace_findings", "workspace_report", "workspace_environments", "workspace_coordination"})
        self.assertTrue(all("error" in r for r in replies[-2:]))
        self.assertNotEqual(subprocess.run(command+["https://example.org"], capture_output=True).returncode, 0)
