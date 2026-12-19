"""Exercise an installing agent with real loopback requests and a bounded stdin channel."""

import io
import json
import select
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import test_server
from orchestration_interface import installer, watch


class WatchTests(unittest.TestCase):
    setUp = test_server.ServerTests.setUp
    tearDown = test_server.ServerTests.tearDown
    request = test_server.ServerTests.request
    headers = test_server.ServerTests.headers

    def send(self, action, status=200, **body):
        path = action if action.startswith("/") else "/api/installer/" + action
        code, data = self.request("POST", path, body, self.headers())
        self.assertEqual(code, status, data[:256])
        return json.loads(data)

    def read(self, path):
        code, data = self.request("GET", path)
        self.assertEqual(code, 200)
        return json.loads(data)

    def test_lease_disclosure_expiry_stop_and_no_replay(self):
        self.send("/api/manifest", thread="installer", text="Prior local note")
        lease = self.send("heartbeat", assist=True, seconds=60)
        key = lease["id"]
        self.assertNotIn(key, json.dumps(self.read("/api/manifest")))
        self.assertNotIn(key, json.dumps(self.read("/api/onboarding")))
        x = self.send("/api/manifest", thread="project", text="Private note")
        y = self.send("/api/manifest", thread="installer", text="Check the synthetic result")
        data = self.send("poll", id=key, after=0)
        self.assertEqual(data["requests"], [y])
        self.assertNotIn("Private note", json.dumps(data))
        self.assertEqual(self.send("poll", id=key, after=y["sequence"])["requests"], [])
        self.send("reply", 400, id=key, sequence=x["sequence"], text="wrong thread")
        self.send("reply", 400, id="different", sequence=y["sequence"], text="wrong lease")
        params = dict(id=key, sequence=y["sequence"], text="Two missing records. Hold.")
        reply = self.send("reply", **params)
        self.assertEqual(reply["actor"], "installer")
        self.assertEqual(reply["reply_to"], y["sequence"])
        self.send("/api/manifest", 400, thread="installer", text="stale draft", watch_started=None)
        self.send("/api/manifest", 400, thread="installer", text="wrong", watch_started=lease["started_at"]-1)
        self.assertEqual(reply["reply_to"], y["sequence"])
        self.assertEqual(reply, self.send("reply", **params))
        self.send("reply", 400, **{**params, "text": "changed"})
        self.send("disconnect", started_at=lease["started_at"])
        self.send("poll", 400, id=key, after=0)
        self.send("reply", 400, **params)
        new = self.send("heartbeat", seconds=60)
        self.send("disconnect", 400, started_at=lease["started_at"])
        self.assertNotIn("requests", self.send("poll", id=new["id"], after=0))
        self.send("reply", 400, **{**params, "id": new["id"]})
        with patch("orchestration_interface.watch.time.time",return_value=new["started_at"] + 46):
            self.send("poll", 400, id=new["id"], after=0)

    def test_disconnected_installer_cannot_renew_or_replay(self):
        lease = self.send("heartbeat", assist=True, seconds=90)
        key = lease["id"]
        note = self.send("/api/manifest", thread="installer", text="Check the first run")
        with patch("orchestration_interface.watch.time.time", return_value=lease["started_at"] + 45):
            self.assertEqual(self.read("/api/onboarding")["observer"]["status"], "disconnected")
            self.assertEqual(self.send("heartbeat", 400, id=key)["code"], "watch_ended")
            self.send("poll", 400, id=key, after=0)
            self.send("reply", 400, id=key, sequence=note["sequence"], text="Too late")
            new = self.send("heartbeat", assist=True, seconds=90)
            self.assertNotEqual(key, new["id"])
            self.assertEqual(self.send("poll", id=new["id"], after=0)["requests"], [])
            self.send("reply", 400, id=new["id"], sequence=note["sequence"], text="Stale")

    def test_cli_stops_cleanly_on_disconnect_and_preserves_replacement(self):
        self.ledger.add_message("user", "Local chat")
        output = io.StringIO()

        def disconnect(_delay):
            observer = self.read("/api/onboarding")["observer"]
            self.send("disconnect", started_at=observer["started_at"])
            self.ledger.add_message("user", "After disconnect")
            self.send("heartbeat", seconds=60)

        client = installer.Client(f"http://127.0.0.1:{self.port}")
        with patch("orchestration_interface.watch.time", wraps=time) as clock, redirect_stdout(output):
            clock.sleep.side_effect = disconnect
            self.assertEqual(watch.follow(client, seconds=60, assist=False, include_chat=True), 0)
        first, last = map(json.loads, output.getvalue().splitlines())
        self.assertEqual(first["observation"]["messages"][-1]["text"], "Local chat")
        self.assertEqual(last, {"watch_ended": True, "automatic_dispatch": False})
        self.assertNotIn("After disconnect", output.getvalue())
        self.assertEqual(self.read("/api/onboarding")["observer"]["status"], "watching")

    def test_chat_opt_in_is_bound_to_lease(self):
        self.ledger.add_message("user", "Private")
        self.assertEqual(self.request("GET", "/api/installer/context")[0], 404)
        self.send("heartbeat", 400, include_chat="yes")
        key = self.send("heartbeat", assist=True, seconds=60)["id"]
        self.send("heartbeat", 400, id=key, include_chat=True)
        self.send("poll", 400, id=key, after=0, include_chat=True)
        self.send("poll", 400, id=key, after=2**63)
        self.assertNotIn("messages", self.send("poll", id=key, after=0))

    def test_replies_and_drafts_cannot_follow_a_changed_recipient(self):
        old = self.send("heartbeat", assist=True, seconds=60)
        message = dict(thread="installer", text="Inspect the result", watch_started=old["started_at"])
        request = self.send("/api/manifest", **message)
        self.send("disconnect", started_at=old["started_at"])
        new = self.send("heartbeat", assist=True, seconds=60)
        self.send("/api/manifest", 400, **message)
        self.send("/api/manifest", 400, **{**message, "watch_started": None})
        client = installer.Client(f"http://127.0.0.1:{self.port}")
        response = json.dumps({"sequence": request["sequence"], "text": "Late reply"}).encode()
        with self.assertRaises(watch.WatchEnded):
            watch._reply(client, old, response)
        self.assertEqual(self.send("poll", id=new["id"], after=0)["requests"], [])
        self.assertEqual(self.read("/api/manifest?thread=installer")["entries"], [request])

    def test_cli_agent_posts_real_handoff_then_releases_watch(self):
        url = f"http://127.0.0.1:{self.port}/"
        cmd = [sys.executable, "-B", "-m", "orchestration_interface", "watch",
               "--url", url, "--seconds", "35", "--assist"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as proc:
            try:
                def read():
                    self.assertTrue(select.select([proc.stdout], [], [], 12)[0], "watch did not respond")
                    line = proc.stdout.readline()
                    self.assertTrue(line, "watch exited early")
                    return json.loads(line)
                hello = read()
                self.assertIn("manifest", hello["observation"])
                self.assertNotIn("messages", hello["observation"])
                note = self.send("/api/manifest", thread="installer", text="What evidence is missing?")
                self.assertEqual(read()["requests"], [note])
                proc.stdin.write(json.dumps({"sequence":note["sequence"],"text":"No verification yet."}).encode()+b"\n")
                result = read()
                self.assertEqual(result["reply_to"], note["sequence"])
                proc.stdin.close()
                proc.wait(timeout=6)
                self.assertEqual(proc.returncode, 0, proc.stderr.read())
                self.assertIsNone(self.read("/api/onboarding")["observer"])
                posts = self.read("/api/manifest?thread=installer")["entries"]
                self.assertEqual(posts[-1]["summary"], "No verification yet.")
                self.assertFalse(self.ledger.snapshot()["messages"])
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_requests_restricted_to_named_actions(self):
        for path in ("/api/manifest", "/api/routines", "/api/delegation", "/api/installer/poll",
                     "/api/installer/reply", "/api/installer/leave", "/api/installer/disconnect"):
            status, _ = self.request("POST", path, {}, {"Content-Type":"application/json"})
            self.assertEqual(status, 403)
        self.send("/api/manifest", 400, actor="installer", text="claim")
        self.send("heartbeat", 400, assist="yes")
        for path in ("?before=-1", "?limit=0", "?limit=3&limit=4", "?thread=no-such-role"):
            self.assertEqual(self.request("GET", "/api/manifest"+path)[0], 400)

    def test_installation_includes_workspace_and_helpers(self):
        from orchestration_interface.seed import sources
        files = sources()
        for rel in ("static/manifest.js", "static/manifest.css", "watch.py", "routines.py",
                    "manifest.py", "delegation.py"):
            self.assertIn("orchestration_interface/" + rel, files)
        for rel in ("docs/routines.md","docs/manifest.md","docs/delegation.md","tests/manifest_browser_check.cjs"):
            self.assertIn(rel, files)
