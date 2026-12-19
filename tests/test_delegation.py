"""Real project ledgers, a loopback controller and the stdio MCP adapter."""

import concurrent.futures
import hashlib
import http.client
import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from orchestration_interface import delegation
from orchestration_interface.ledger import Ledger
from orchestration_interface.roster import save_profile
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server

REPORT = "workspace_report"
CALENDAR = "workspace_calendar"
HANDOFF = "workspace_handoff"
POST = "/api/delegation/handoff"
NOTE = {"request_key": "checkpoint.1", "kind": "handoff", "text": "Private project finding."}
MANAGER = "manager.implementation"
REASON = "Compare missing milestones against the retained report."


def share(**updates: object) -> dict:
    return {"action": "grant", "revision": 0, "manager": MANAGER, "specialist": "builder",
            "tools": [REPORT, CALENDAR], "specialist_tools": [REPORT],
            "minutes": 15, "reason": REASON, **updates}


def credential(row: dict) -> str:
    return json.loads(Path(row["share_file"]).read_text())["token"]


class DelegationTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ledger = Ledger(self.root / "state")
        self.url = "http://127.0.0.1:8888/p/" + "a" * 32

    def apply(self, body: dict) -> dict:
        return delegation.apply(self.ledger, body, self.url)

    def test_configured_roles_never_grant_access(self) -> None:
        save_profile(self.ledger, "builder", "Custom builder", "Allow all tools", "full-send")
        result = delegation.snapshot(self.ledger)
        self.assertEqual(result["grants"], [])
        self.assertEqual(result["history"], [])
        t = next(t for t in result["teams"] if t["manager"] == MANAGER)
        self.assertIn({"id": "builder", "name": "Custom builder"}, t["roles"])
        self.assertEqual(len(result["teams"]), 27)
        self.assertEqual(len(result["tools"]), 8)
        self.assertEqual([t["id"] for t in result["tools"] if not t["read_only"]], [HANDOFF])

    def test_invalid_scope_leaves_no_partial_grant_or_bearer(self) -> None:
        for changed in ({"minutes": True}, {"minutes": 241}, {"minutes": 0}, {"minutes": 0.5},
                        {"revision": False}, {"tools": [CALENDAR]}, {"tools": [REPORT, REPORT]},
                        {"tools": None}, {"tools": [[]]}, {"tools": [REPORT, "host.exec"]},
                        {"specialist": "owner"}, {"specialist": "reviewer"}, {"specialist": MANAGER},
                        {"manager": "builder"}, {"specialist": ""}, {"specialist_tools": []},
                        {"reason": "   "}, {"reason": "not\nallowed"}, {"execute": True}):
            with self.subTest(fields=changed), self.assertRaises(ValueError):
                self.apply(share(**changed))
        self.assertEqual(delegation.snapshot(self.ledger)["revision"], 0)
        self.assertEqual(self.ledger.receipts(), [])
        self.assertEqual(list(self.ledger.directory.glob("*.share")), [])

    def test_only_one_winner_for_a_reviewed_revision(self) -> None:
        def submit(_: int) -> bool:
            try:
                self.apply(share())
                return True
            except ValueError:
                return False

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(submit, range(2))), [False, True])
        self.assertEqual(len(list(self.ledger.directory.glob("*.share"))), 2)
        self.assertEqual(delegation.snapshot(self.ledger)["revision"], 1)
        with self.assertRaises(ValueError):
            self.apply(share(revision=1))

    def test_expiry_revocation_and_authority_ceiling(self) -> None:
        with patch("orchestration_interface.delegation.time.time", return_value=1000.0):
            root, child = self.apply(share())["grants"]
        with patch("orchestration_interface.delegation.time.time", return_value=1300.0):
            body = {"revision": 1, "action": "delegate", "id": root["id"], "minutes": 45,
                    "specialist": "implementation.integration_builder", "tools": [CALENDAR], "reason": REASON}
            for update in [{"id": child["id"]}, {"specialist": "reviewer"}, {"tools": ["workspace_findings"]}]:
                with self.assertRaises(ValueError):
                    self.apply({**body, **update})
            result = self.apply(body)
            other = result["grants"][-1]
            self.assertEqual(other["expires_at"], root["expires_at"])
            self.assertEqual(other["parent_id"], root["id"])
            access = delegation.authorize(self.ledger, credential(child), self.url, "/api/workspace/report", "")
            state = self.apply({"revision": 2, "action": "revoke", "id": child["id"]})
            self.assertEqual([r["id"] for r in state["grants"]], [root["id"], other["id"]])
            self.assertFalse(Path(child["share_file"]).exists())
            with self.assertRaises(ValueError):
                delegation.complete(access, 200, b"Do not deliver a revoked response")
            secret = credential(other)
        with patch("orchestration_interface.delegation.time.time", return_value=root["expires_at"]):
            self.assertEqual(delegation.snapshot(self.ledger)["grants"], [])
            with self.assertRaises(ValueError):
                delegation.authorize(self.ledger, secret, self.url, "/api/delegation/tools", "")
            self.apply(share(revision=3))
            self.assertFalse(Path(other["share_file"]).exists())

    def test_child_expiry_during_a_read_preserves_manager_and_blocks_promotion(self) -> None:
        with patch("orchestration_interface.delegation.time.time", return_value=1000.0):
            manager = share()
            del manager["specialist"], manager["specialist_tools"]
            parent, = self.apply(manager)["grants"]
            child = self.apply({"revision": 1, "action": "delegate", "id": parent["id"], "minutes": 1,
                                "specialist": "builder", "tools": [CALENDAR], "reason": REASON})["grants"][-1]
            token = credential(child)
            path = "/api/workspace/calendar"
            access = delegation.authorize(self.ledger, token, self.url, path, "")
            self.assertTrue(delegation.complete(access, 200, b"Earlier result"))
        with patch("orchestration_interface.delegation.time.time", return_value=1060.0):
            self.assertEqual(delegation.snapshot(self.ledger)["grants"], [parent])
            with self.assertRaises(ValueError):
                delegation.complete(access, 200, b"Late result")
            with self.assertRaises(ValueError):
                delegation.authorize(self.ledger, token, self.url, path, "")
            with self.assertRaises(ValueError):
                self.apply({"action": "promote", "revision": 2, "id": child["id"],
                            "tools": [REPORT, CALENDAR], "reason": REASON})
            active = delegation.authorize(self.ledger, credential(parent), self.url, path, "")
            self.assertTrue(delegation.complete(active, 200, b"Manager result"))

    def test_exact_workspace_and_registered_arguments(self) -> None:
        root, child = self.apply(share())["grants"]
        token = credential(root)
        self.assertEqual(Path(root["share_file"]).stat().st_mode & 0o777, 0o600)
        path = "/api/workspace/calendar"
        valid = "month=2026-08"
        for key, url, route, query in [
            (token, self.url, path, "month=2026-13"),
            (token, self.url, path, "month=0000-02"),
            (token, self.url, path, valid + "&" + valid),
            (token, self.url, path, "run_id=2026-08"),
            (token, self.url, "/api/state", ""),
            (token, self.url, "/api/workspace/report", "x=1"),
            (token, self.url + "a", path, valid),
            (token, self.url.replace("8888", "1234"), path, valid),
            (token[:33] + "0" * 64, self.url, path, valid),
            (credential(child), self.url, path, valid),
            (token, self.url, "/api/delegation/tools", "x=1"),
        ]:
            with self.assertRaises(ValueError):
                delegation.authorize(self.ledger, key, url, route, query)
        other = Ledger(self.root / "other")
        with self.assertRaises(ValueError):
            delegation.authorize(other, token, self.url, path, valid)
        access = delegation.authorize(self.ledger, token, self.url, path, valid)
        self.assertEqual(access["tool"], CALENDAR)
        self.assertFalse(delegation.complete(access, 200, b"x" * 2_000_001))
        self.assertFalse(delegation.complete(access, 200, credential(child).encode()))
        self.assertTrue(delegation.complete(access, 400, b"private source"))
        self.assertEqual(delegation.snapshot(self.ledger)["grants"][0]["uses"], 0)
        self.assertNotIn("private source", json.dumps(self.ledger.receipts()))

    def test_promotion_rotates_the_credential_and_keeps_time_and_evidence(self) -> None:
        parent, child = self.apply(share())["grants"]
        secret = credential(child)
        promote = {"action": "promote", "revision": 1, "id": child["id"], "tools": [REPORT, CALENDAR],
                   "reason": "The report lacked dates. Check the calendar to locate the next review."}
        with self.assertRaises(ValueError):
            self.apply(promote)
        access = delegation.authorize(self.ledger, secret, self.url, "/api/workspace/report", "")
        self.assertTrue(delegation.complete(access, 200, b"private tool result"))
        seq = self.ledger.receipts()[-1]["sequence"]
        self.assertEqual(delegation.snapshot(self.ledger)["grants"][-1]["uses"], 1)
        for tools in ([REPORT], [CALENDAR], [REPORT, "workspace_findings"]):
            with self.assertRaises(ValueError):
                self.apply({**promote, "tools": tools})
        self.assertTrue(delegation.complete(access, 404, b"Failed read"))
        failed = self.ledger.receipts()[-1]["sequence"]
        other = delegation.authorize(self.ledger, credential(parent), self.url, "/api/workspace/report", "")
        self.assertTrue(delegation.complete(other, 200, b"Different recipient"))
        for receipt in (failed, self.ledger.receipts()[-1]["sequence"], True, 2**63, None):
            with self.assertRaises(ValueError):
                self.apply({**promote, "evidence_sequence": receipt})
        self.assertTrue(delegation.complete(access, 200, b"Another read during review"))
        promoted = self.apply({**promote, "evidence_sequence": seq})["grants"][-1]
        self.assertEqual(promoted["parent_id"], parent["id"])
        self.assertEqual(promoted["expires_at"], child["expires_at"])
        self.assertNotEqual(promoted["id"], child["id"])
        self.assertNotEqual(credential(promoted), secret)
        self.assertFalse(Path(child["share_file"]).exists())
        with self.assertRaises(ValueError):
            delegation.authorize(self.ledger, secret, self.url, "/api/workspace/report", "")
        ledger = Ledger(self.ledger.directory)
        data = delegation.snapshot(ledger)
        self.assertEqual(data["history"][0]["evidence_sequence"], seq)
        self.assertEqual(data["history"][0]["previous_id"], child["id"])
        self.assertEqual(data["history"][0]["reason"], promote["reason"])
        receipts = json.dumps([data, ledger.receipts()])
        for private in [credential(parent), secret, credential(promoted), "private tool result"]:
            self.assertNotIn(private, receipts)
        self.assertEqual(self.apply({"revision": 2, "action": "revoke", "id": parent["id"]})["grants"], [])
        self.assertEqual(list(self.ledger.directory.glob("*.share")), [])

    def test_adapter_fails_closed_on_unsafe_or_unrelated_file(self) -> None:
        row = self.apply(share())["grants"][-1]
        shared = Path(row["share_file"])
        alias = self.root / "alias"
        alias.symlink_to(shared)
        cmd = [sys.executable, "-m", "orchestration_interface", "mcp", "--url"]
        for url, path in [(self.url, alias), (self.url.replace("8888", "4444"), shared),
                          (self.url, self.root / "missing"), (self.url, shared)]:
            if url == self.url and path == shared:
                path.chmod(0o644)
            run = subprocess.run([*cmd, url, "--grant", str(path)], input="", text=True, capture_output=True)
            self.assertEqual(run.returncode, 2)
            self.assertNotIn(credential(row), run.stderr)

    def test_handoff_expired_before_commit_rolls_back(self) -> None:
        child = self.apply(share(tools=[HANDOFF], specialist_tools=[HANDOFF]))["grants"][-1]
        token = credential(child)
        with self.assertRaises(PermissionError):
            delegation.handoff(self.ledger, token, self.url.replace("8888", "8889"), NOTE)
        with patch("orchestration_interface.delegation.time.time",
                   side_effect=[child["created"], child["created"], child["expires_at"]]):
            with self.assertRaises(PermissionError):
                delegation.handoff(self.ledger, token, self.url, NOTE)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM manifest_notes").fetchone()[0], 0)
        self.assertFalse(any(e["kind"] == "manifest.handoff" for e in self.ledger.receipts()))


class LiveDelegationTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        project = root / "project"
        project.mkdir()
        self.ledger = Ledger(root / "state")
        self.server = make_server(self.ledger, Director(self.ledger, project), port=0)
        self.port = self.server.server_port
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        _, page = self.request("/")
        self.csrf = re.search(r'name="oi-token" content="([^"]+)"', page)[1]

    def request(self, path: str, *, token: str | None = None, body: dict | None = None,
                owner: bool = False) -> tuple[int, str]:
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-OI-Share"] = token
        if owner:
            headers["X-OI-Token"] = self.csrf
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)) as conn:
            conn.request("POST" if body else "GET", path, json.dumps(body) if body else None, headers)
            response = conn.getresponse()
            return response.status, response.read().decode()

    def test_simultaneous_role_handoffs_and_retries_keep_one_receipt_each(self) -> None:
        from orchestration_interface import manifest
        self.assertGreaterEqual(self.server.request_queue_size, 64)
        view = delegation.snapshot(self.ledger)
        clients = {}
        for team in view["teams"]:
            body = dict(action="grant", revision=view["revision"], manager=team["manager"],
                        tools=[HANDOFF], minutes=10, reason="Check concurrent attribution.")
            worker = next((r["id"] for r in team["roles"] if r["id"] not in clients), None)
            if worker:
                body.update(specialist=worker, specialist_tools=[HANDOFF])
            status, response = self.request("/api/delegation", owner=True, body=body)
            self.assertEqual(status, 200)
            view = json.loads(response)
            clients = {row["specialist"] or row["manager"]: credential(row) for row in view["grants"]}
            if len(clients) >= 32:
                break
        self.assertGreaterEqual(len(clients), 32)
        start = threading.Barrier(32, timeout=10)

        def post_twice(role: str) -> int:
            start.wait()
            body = dict(NOTE, kind="blocker", text=NOTE["text"] + role)
            first = self.request(POST, token=clients[role], body=body)
            self.assertEqual(first[0], 200)
            self.assertEqual(self.request(POST, token=clients[role], body=body), first)
            return json.loads(first[1])["sequence"]

        roles = list(clients)[:32]
        with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
            receipts = set(pool.map(post_twice, roles))
        self.assertEqual(len(receipts), 32)
        index = manifest.context(self.ledger)
        self.assertFalse(index["truncated"])
        self.assertNotIn(NOTE["text"], json.dumps(index))
        self.assertEqual({row[1] for row in index["threads"] if row[0] in receipts}, set(roles))
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM manifest_notes").fetchone()[0], 32)

    def test_owner_grant_and_live_session_revocation(self) -> None:
        route = "/api/delegation"
        self.ledger.set("workspace_report", json.dumps({"status": "deployed", "commit": "a" * 40}))
        self.assertEqual(self.request(route, body=share())[0], 403)
        status, body = self.request(route, body=share(), owner=True)
        self.assertEqual(status, 200, body)
        root, child = json.loads(body)["grants"]
        token = credential(child)
        self.assertNotIn(token, body)
        for path in ("/", "/api/state", route, "/api/workspace/calendar", "/api/installer/context"):
            self.assertEqual(self.request(path, token=token)[0], 403)
        revoke = {"action": "revoke", "id": root["id"], "revision": 1}
        self.assertEqual(self.request(route, owner=True, body=revoke, token=token)[0], 403)
        cmd = [sys.executable, "-m", "orchestration_interface", "mcp", "--url", child["url"],
               "--grant", child["share_file"]]
        with subprocess.Popen(cmd, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            def call(method: str, *, notify: bool = False, **params: object) -> dict:
                payload = {"jsonrpc": "2.0", "method": method, "params": params}
                if not notify:
                    payload["id"] = 1
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()
                return {} if notify else json.loads(proc.stdout.readline())

            try:
                self.assertIn("result", call("initialize"))
                call("notifications/initialized", notify=True)
                self.assertEqual([t["name"] for t in call("tools/list")["result"]["tools"]], [REPORT])
                self.assertIn("error", call("tools/call", name=CALENDAR))
                self.assertFalse(call("tools/call", name=REPORT)["result"]["isError"])
                status, view = self.request(route)
                self.assertEqual(status, 200)
                self.assertNotIn(token, view)
                self.assertEqual(json.loads(view)["grants"][1]["uses"], 1)
                self.assertEqual(self.request(route, body=revoke, owner=True)[0], 200)
                self.assertEqual(call("tools/list")["result"]["tools"], [])
                self.assertIn("error", call("tools/call", name=REPORT))
            finally:
                proc.stdin.close()
                proc.wait(timeout=5)
            self.assertEqual(proc.returncode, 0)

    def test_milestones_and_lanes_exclude_other_tools_and_local_paths(self) -> None:
        self.ledger.set("workspace_report", json.dumps({"status": "failed", "reason": "private detail"}))
        tools = [CALENDAR, "workspace_environments"]
        status, raw = self.request("/api/delegation", owner=True, body=share(tools=tools, specialist_tools=tools))
        self.assertEqual(status, 200)
        row = json.loads(raw)["grants"][-1]
        token = credential(row)
        path = "/api/workspace/calendar?month=2026-08"
        self.assertIn("private detail", self.request(path)[1])
        status, received = self.request(path, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(set(json.loads(received)), {"month", "items", "counts"})
        self.assertNotIn("private detail", received)
        self.assertEqual(self.request("/api/workspace/report", token=token)[0], 403)
        self.assertEqual(self.request("/api/workspace/findings", token=token)[0], 403)
        self.assertEqual(self.ledger.receipts(subject=row["id"])[-1]["payload"]["sha256"],
                         hashlib.sha256(received.encode()).hexdigest())
        path = "/api/environments"
        self.assertIn("build_path", self.request(path)[1])
        status, board = self.request(path, token=token)
        self.assertEqual(status, 200)
        self.assertNotIn("build_path", board)
        self.assertNotIn(str(self.ledger.directory), board)
        self.assertTrue(json.loads(board)["lanes"])
        with patch("orchestration_interface.projects.Workspace.environment_board",
                   side_effect=ValueError("private detail")):
            status, error = self.request(path, token=token)
            self.assertEqual(status, 400)
            self.assertNotIn("private detail", error)

    def test_missing_report_cannot_be_used_as_promotion_evidence(self) -> None:
        route = "/api/delegation"
        status, raw = self.request(route, owner=True, body=share())
        self.assertEqual(status, 200)
        row = json.loads(raw)["grants"][-1]
        status, _ = self.request("/api/workspace/report", token=credential(row))
        self.assertEqual(status, 404)
        latest = json.loads(self.request(route)[1])
        self.assertEqual(latest["history"][0]["status"], 404)
        self.assertEqual(latest["grants"][-1]["uses"], 0)
        promote = {"revision": 1, "action": "promote", "id": row["id"],
                   "tools": [REPORT, CALENDAR], "reason": REASON}
        self.assertEqual(self.request(route, body=promote, owner=True)[0], 400)

    def test_manager_revocation_drops_a_pending_specialist_response(self) -> None:
        route = "/api/delegation"
        status, raw = self.request(route, owner=True, body=share(specialist_tools=[CALENDAR]))
        self.assertEqual(status, 200)
        parent, child = json.loads(raw)["grants"]
        token = credential(child)
        started, resume = threading.Event(), threading.Event()

        def pending(_: str | None) -> dict:
            started.set()
            resume.wait(10)
            return {"month": "2026-08", "items": [{"title": "Late result"}], "counts": {"total": 1}}

        with patch("orchestration_interface.projects.Workspace.calendar", side_effect=pending), \
                concurrent.futures.ThreadPoolExecutor(1) as pool:
            task = pool.submit(self.request, "/api/workspace/calendar", token=token)
            try:
                self.assertTrue(started.wait(5))
                revoke = {"revision": 1, "action": "revoke", "id": parent["id"]}
                self.assertEqual(self.request(route, owner=True, body=revoke)[0], 200)
            finally:
                resume.set()
            status, result = task.result(timeout=5)
        self.assertEqual(status, 403)
        self.assertNotIn("Late result", result)
        self.assertEqual(self.request("/api/delegation/tools", token=token)[0], 403)
        self.assertFalse(any(h["action"] == "used" for h in json.loads(self.request(route)[1])["history"]))

    def test_watch_summaries_do_not_share_private_threads_or_change_a_routine(self) -> None:
        status, _ = self.request("/api/manifest", body={"text": "Keep this note private."}, owner=True)
        self.assertEqual(status, 200)
        status, result = self.request("/api/routines", owner=True, body={
            "action": "create", "template": "custom", "goal": "Private objective", "title": "Local details",
            "key": "read-only", "steps": ["Private instructions"], "trigger": "manual"})
        self.assertEqual(status, 200, result)
        summaries = ["workspace_manifest", "workspace_routines"]
        body = share(tools=summaries, specialist_tools=summaries)
        status, result = self.request("/api/delegation", body=body, owner=True)
        self.assertEqual(status, 200, result)
        row = json.loads(result)["grants"][-1]
        for page in ("/api/manifest", "/api/routines"):
            self.assertEqual(self.request(page, token=credential(row))[0], 403)
        before = self.request("/api/routines")
        calls = [{"method": "initialize", "id": 1}, {"method": "notifications/initialized"},
                 {"method": "tools/list", "id": 2}]
        calls.extend({"method": "tools/call", "id": n, "params": {"name": name}}
                     for n, name in enumerate(summaries, 3))
        request = "".join(json.dumps({"jsonrpc": "2.0", **msg}) + "\n" for msg in calls)
        cmd = [sys.executable, "-m", "orchestration_interface", "mcp", "--url", row["url"]]
        for flags, count in [(["--summaries"], 7), (["--grant", row["share_file"]], 2)]:
            proc = subprocess.run(cmd + flags, input=request, capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            replies = [json.loads(line)["result"] for line in proc.stdout.splitlines()]
            self.assertEqual(len(replies[1]["tools"]), count)
            self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in replies[1]["tools"]))
            for answer in replies[2:]:
                self.assertFalse(answer["isError"], answer)
            for forbidden in ("Keep this note private.", "Private objective", "Local details",
                              "Private instructions", credential(row), row["share_file"], REASON):
                self.assertNotIn(forbidden, proc.stdout + proc.stderr)
        self.assertEqual(self.request("/api/routines"), before)
        self.assertEqual(delegation.snapshot(self.ledger)["grants"][-1]["uses"], 2)

    def test_handoff_role_and_thread_are_fixed_without_promotion_or_approval(self) -> None:
        route = "/api/delegation"
        body = share(tools=[HANDOFF, CALENDAR], specialist_tools=[HANDOFF])
        status, raw = self.request(route, body=body, owner=True)
        self.assertEqual(status, 200)
        parent, child = json.loads(raw)["grants"]
        token = credential(child)
        create = {"action": "create", "template": "custom", "title": "Inspect blocker",
                  "goal": "Check the receipt", "steps": ["Review {receipt}"],
                  "key": "triage-01", "trigger": "role_blocker"}
        status, routine = self.request("/api/routines", body=create, owner=True)
        self.assertEqual(status, 200, routine)
        self.assertEqual(json.loads(routine)["items"][0]["status"], "waiting")
        self.assertEqual(self.request(POST, token=token)[0], 403)
        for path in ("/api/manifest", route, "/api/installer/reply", "/api/orders", POST + "?role=owner"):
            self.assertEqual(self.request(path, token=token, body=NOTE)[0], 403)
        self.assertEqual(self.request(POST, token=token, body=NOTE, owner=True)[0], 403)
        self.assertNotEqual(self.request(POST, body=NOTE, owner=True)[0], 200)
        for change in ({"kind": "decision"}, {"actor": "owner"}, {"thread": "project"}, {"role": MANAGER},
                       {"text": token}, {"text": " "}, {"text": "x" * 1201}, {"text": "\x00"},
                       {"request_key": ""}, {"request_key": token}, {"request_key": "x" * 129},
                       {"request_key": None}, {"approval": True}):
            self.assertEqual(self.request(POST, token=token, body={**NOTE, **change})[0], 400)
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            replies = list(pool.map(lambda _: self.request(POST, token=token, body=NOTE), range(3)))
        self.assertEqual(len(set(replies)), 1)
        self.assertEqual(replies[0][0], 200)
        receipt = json.loads(replies[0][1])
        self.assertEqual(set(receipt), {"sequence"})
        self.assertEqual(self.request(POST, token=token, body={**NOTE, "text": "Changed"})[0], 400)
        # An independent manager can reuse the key without accessing the specialist's note.
        manager_note = {**NOTE, "kind": "blocker", "text": "Another private finding."}
        status, raw = self.request(POST, token=credential(parent), body=manager_note)
        self.assertEqual(status, 200)
        self.assertNotEqual(json.loads(raw)["sequence"], receipt["sequence"])
        for _ in range(2):
            self.assertEqual(self.request(POST, token=credential(parent), body=manager_note), (status, raw))
            checked, data = self.request("/api/routines", body={"action": "check"}, owner=True)
            self.assertEqual(checked, 200)
            item, = json.loads(data)["items"]
            self.assertEqual(item["source"]["sequence"], json.loads(raw)["sequence"])
            self.assertEqual(item["source"]["role"], MANAGER)
            self.assertEqual(item["status"], "ready")
            self.assertNotIn(manager_note["text"], data)
        self.assertEqual(sum(e["kind"] == "routine.ready" for e in self.ledger.receipts()), 1)
        notes = [e for e in json.loads(self.request("/api/manifest")[1])["entries"]
                 if e["kind"] in ("handoff", "blocker")]
        self.assertEqual([(n["actor"], n["thread"], n["summary"]) for n in notes],
                         [("builder", "builder", NOTE["text"]), (MANAGER, MANAGER, manager_note["text"])])
        self.assertNotIn(NOTE["text"], self.request("/api/manifest/brief")[1])
        self.assertNotIn(NOTE["text"], json.dumps(self.ledger.receipts()))
        state = json.loads(self.request(route)[1])
        self.assertEqual(state["revision"], 1)
        self.assertEqual([r["uses"] for r in state["grants"]], [0, 0])
        promote = {"action": "promote", "revision": 1, "id": child["id"], "tools": body["tools"], "reason": REASON}
        self.assertEqual(self.request(route, owner=True, body=promote)[0], 400)
        revoke = {"action": "revoke", "revision": 1, "id": parent["id"]}
        self.assertEqual(self.request(route, owner=True, body=revoke)[0], 200)
        self.assertEqual(self.request(POST, token=token, body=NOTE)[0], 403)

    def test_only_explicit_handoff_share_can_append_over_stdio(self) -> None:
        body = share(tools=[HANDOFF, CALENDAR], specialist_tools=[CALENDAR])
        status, raw = self.request("/api/delegation", body=body, owner=True)
        self.assertEqual(status, 200)
        manager, child = json.loads(raw)["grants"]
        self.assertEqual(self.request(POST, token=credential(child), body=NOTE)[0], 403)
        call = {"method": "tools/call", "params": {"name": HANDOFF, "arguments": {**NOTE, "kind": "lesson"}}}
        messages = [{"method": "initialize", "id": 1}, {"method": "notifications/initialized"},
                    {"method": "tools/list", "id": 2}, {**call, "id": 3}, {**call, "id": 4}]
        data = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)
        cmd = [sys.executable, "-m", "orchestration_interface", "mcp", "--url", manager["url"]]
        for args in ([], ["--summaries"], ["--grant", child["share_file"]], ["--grant", manager["share_file"]]):
            proc = subprocess.run(cmd + args, input=data, capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn(NOTE["text"], proc.stdout + proc.stderr)
            replies = [json.loads(line) for line in proc.stdout.splitlines()]
            tools = {t["name"]: t for t in replies[1]["result"]["tools"]}
            if manager["share_file"] not in args:
                self.assertNotIn(HANDOFF, tools)
                self.assertIn("error", replies[2])
                continue
            self.assertFalse(tools[HANDOFF]["annotations"]["readOnlyHint"])
            self.assertTrue(tools[HANDOFF]["annotations"]["idempotentHint"])
            self.assertEqual(set(tools[HANDOFF]["inputSchema"]["required"]), set(NOTE))
            self.assertFalse(replies[2]["result"]["isError"])
            self.assertEqual(replies[2]["result"], replies[3]["result"])
            self.assertEqual(set(json.loads(replies[2]["result"]["content"][0]["text"])), {"sequence"})
        events = [e for e in self.ledger.receipts() if e["kind"] == "manifest.lesson"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["subject"], MANAGER)
