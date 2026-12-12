"""Exercise real private preview origins without a provider or existing service."""

import copy
import http.client
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from orchestration_interface.environment_host import EnvironmentHost, LANES, RUNTIME_SPEC


@unittest.skipUnless(shutil.which("bwrap", path=os.defpath), "bubblewrap unavailable")
class EnvironmentHostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name).resolve()
        cls.repo = cls.root / "repository"
        cls.repo.mkdir()
        source = Path(__file__).resolve().parents[1]
        shutil.copytree(source / "orchestration_interface", cls.repo / "orchestration_interface",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        cls.git("init", "--initial-branch=candidate", ".")
        cls.git("add", "orchestration_interface")
        cls.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "Public source fixture")
        cls.sha = cls.git("rev-parse", "HEAD")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def git(cls, *args):
        return subprocess.check_output(["git", "-C", str(cls.repo), *args],
                                       text=True, stderr=subprocess.DEVNULL).strip()

    def setUp(self):
        self.storage = Path(tempfile.mkdtemp(dir=self.root))
        self.host = EnvironmentHost(self.storage, "http://127.0.0.1:45678")
        self.addCleanup(self.host.close)

    @staticmethod
    def http(row, path="/", method="GET", body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", row["port"], timeout=8)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            result = conn.getresponse()
            return result.status, result.read(), dict(result.getheaders())
        finally:
            conn.close()

    def test_real_isolated_cold_start_and_separate_preview_origin(self):
        row = self.host.start("rapid-dev", self.repo, self.sha, copy.deepcopy(RUNTIME_SPEC))
        self.assertEqual(row["status"], "running")
        self.assertTrue(row["healthy"] and row["isolated"])
        self.assertIsInstance(row["port"], int)
        self.assertNotEqual(row["port"], 45678)
        status, page, headers = self.http(row)
        self.assertEqual(status, 200)
        self.assertIn(b"<html", page.lower())
        self.assertIn("frame-ancestors http://127.0.0.1:45678 http://localhost:45678", headers["Content-Security-Policy"])
        state = json.loads(self.http(row, "/api/state")[1])
        self.assertEqual(state["director"]["provider"], "disabled")
        self.assertEqual(self.host.snapshot()["rapid-dev"]["sha"], self.sha)
        repeated = self.host.start("rapid-dev", self.repo, self.sha, RUNTIME_SPEC)
        self.assertEqual(repeated["port"], row["port"])

    def test_backend_outlives_the_short_lived_request_thread_that_requested_it(self):
        result, errors = [], []

        def request_start():
            try:
                result.append(self.host.start("rapid-dev", self.repo, self.sha, RUNTIME_SPEC))
            except Exception as exc:
                errors.append(exc)

        request = threading.Thread(target=request_start)
        request.start()
        request.join(timeout=15)
        self.assertFalse(request.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(result[0]["healthy"])
        checked = []
        observer = threading.Thread(target=lambda: checked.append(self.host.snapshot()["rapid-dev"]))
        observer.start()
        observer.join(timeout=5)
        self.assertTrue(checked[0]["healthy"], checked)
        self.assertEqual(self.http(checked[0], "/api/state")[0], 200)
        self.assertTrue(self.host.launcher.is_alive())

    def test_pinned_regressions_and_external_http_smoke_qualify_exact_commit(self):
        report = self.host.qualify(self.sha, self.repo)
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["sha"], self.sha)
        self.assertGreaterEqual(report["tests_run"], 17)
        self.assertTrue(all(check["passed"] for check in report["checks"]))
        self.assertTrue(all(row["status"] == "offline" for row in self.host.snapshot().values()))

    def test_private_lanes_share_one_recipe_and_stop_only_the_named_instance(self):
        rows = {lane: self.host.start(lane, self.repo, self.sha, RUNTIME_SPEC) for lane in LANES}
        self.assertEqual(len({row["port"] for row in rows.values()}), 4)
        self.host.stop("rapid-test")
        state = self.host.snapshot()
        self.assertEqual(state["rapid-test"]["status"], "offline")
        self.assertTrue(all(state[lane]["healthy"] for lane in ("rapid-dev", "stage", "live")))

    def test_management_requests_and_unapproved_runtime_recipes_are_denied(self):
        for lane, spec in (("other", RUNTIME_SPEC), ("rapid-dev", {**RUNTIME_SPEC, "command": "sh"})):
            with self.assertRaises(ValueError):
                self.host.start(lane, self.repo, self.sha, spec)
        row = self.host.start("rapid-dev", self.repo, self.sha, RUNTIME_SPEC)
        status, body, _ = self.http(row, "/api/environments/promote", "POST", b"{}", {
            "Content-Type": "application/json", "Origin": "http://127.0.0.1:" + str(row["port"])})
        self.assertEqual(status, 403)
        self.assertNotIn(b"45678", body)
        self.assertEqual(self.http(row, "/api/state", "DELETE")[0], 405)
        self.assertEqual(self.http(row, "http://example.invalid/")[0], 403)


if __name__ == "__main__":
    unittest.main()
