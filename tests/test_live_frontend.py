"""Exact accepted frontend publication never replaces controller data or source."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import test_server
from orchestration_interface.ledger import Ledger
from orchestration_interface.live_frontend import LiveFrontend, prepare_html


class LiveFrontendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "source"
        self.static = self.repo / "orchestration_interface" / "static"
        self.static.mkdir(parents=True)
        self.git("init", "-q")
        self.git("config", "user.name", "Test release")
        self.git("config", "user.email", "release@example.invalid")
        (self.static / "index.html").write_text('<html><head><meta name="oi-token" content="__OI_CSRF__"><meta name="oi-revision" content="__OI_REVISION__"><link href="/style.css"><script src="/app.js"></script></head><body></body></html>')
        (self.static / "app.js").write_text("window.ready=true;")
        (self.static / "style.css").write_text("body { color: cyan; }")
        self.sha = self.commit()
        self.ledger = Ledger(self.root / "private")
        self.frontend = LiveFrontend(self.ledger)

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], stderr=subprocess.DEVNULL).decode().strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "Presentation change")
        return self.git("rev-parse", "HEAD")

    def proof(self, sha=None):
        sha = sha or self.sha
        return {"qualification_sha": sha, "last_test": {"sha": sha, "passed": True},
                "lanes": [{"name": name, "sha": sha, "healthy": True, "status": "running"}
                          for name in ["rapid-test", "stage", "live"]]}

    def test_unqualified_or_changed_stage_cannot_publish(self):
        for alter in [lambda p: p["last_test"].update(passed=False),
                      lambda p: p["lanes"][1].update(sha="f" * 40),
                      lambda p: p["lanes"][2].update(healthy=False)]:
            proof = self.proof()
            alter(proof)
            with self.assertRaises(ValueError):
                self.frontend.publish(self.repo, self.sha, proof)
            self.assertFalse(self.frontend.snapshot()["ready"])

    def test_release_uses_committed_assets_keeps_history_and_pins_old_revision(self):
        self.ledger.add_message("user", "Keep this conversation")
        self.frontend.publish(self.repo, self.sha, self.proof())
        (self.static / "style.css").write_text("body { color: magenta; }")
        self.assertEqual(self.frontend.content("style.css"), b"body { color: cyan; }")
        second = self.commit()
        self.frontend.publish(self.repo, second, self.proof(second))
        self.assertEqual(self.frontend.snapshot()["previous_sha"], self.sha)
        self.assertEqual(self.frontend.content("style.css"), b"body { color: magenta; }")
        self.assertEqual(self.frontend.content("style.css", self.sha), b"body { color: cyan; }")
        self.assertEqual(self.ledger.snapshot()["messages"][0]["text"], "Keep this conversation")
        with self.assertRaises(ValueError):
            self.frontend.content("style.css", "a" * 40)

    def test_symlink_source_and_tampered_cache_are_refused(self):
        (self.static / "style.css").unlink()
        (self.static / "style.css").symlink_to("app.js")
        bad = self.commit()
        with self.assertRaises(ValueError):
            self.frontend.publish(self.repo, bad, self.proof(bad))
        self.frontend.publish(self.repo, self.sha, self.proof())
        asset = self.frontend.root / self.sha / "style.css"
        asset.chmod(0o600)
        asset.write_bytes(b"changed after approval")
        with self.assertRaises(ValueError):
            self.frontend.content("style.css")

    def test_html_keeps_controller_token_and_asset_revision_consistent(self):
        html = prepare_html((self.static / "index.html").read_bytes(), "current-token", self.sha)
        self.assertEqual(html.count(b'name="oi-revision"'), 1)
        self.assertIn(b'content="current-token"', html)
        self.assertIn(b'/app.js?v=' + self.sha.encode(), html)
        self.assertIn(b'/style.css?v=' + self.sha.encode(), html)
        boot = prepare_html((self.static / "index.html").read_bytes(), "preview-token", None, preview=True)
        self.assertIn(b'name="oi-preview" content="true"', boot)
        self.assertNotIn(b"__OI_REVISION__", boot)

    def test_guarded_rollback_can_restore_an_older_accepted_frontend(self):
        self.frontend.publish(self.repo, self.sha, self.proof())
        (self.static / "style.css").write_text("body{color:magenta}")
        newer = self.commit()
        self.frontend.publish(self.repo, newer, self.proof(newer))
        evidence = self.proof(newer)
        evidence["lanes"][-1].update(sha=self.sha, qualified=True)
        self.frontend.restore(self.sha, evidence)
        self.assertEqual(self.frontend.snapshot()["sha"], self.sha)
        self.assertEqual(self.frontend.content("style.css"), b"body { color: cyan; }")
        evidence["lanes"][-1]["qualified"] = False
        with self.assertRaises(ValueError):
            self.frontend.restore(self.sha, evidence)

    def test_application_manifest_does_not_collide_with_private_cache_manifest(self):
        (self.static / "manifest.json").write_text('{"name":"My application"}')
        sha = self.commit()
        self.frontend.publish(self.repo, sha, self.proof(sha))
        self.assertEqual(self.frontend.read_json("manifest.json"), {"name": "My application"})

    def test_project_assets_remain_in_their_selected_presentation_origin_path(self):
        prefix = "/p/" + "a" * 32 + "/"
        html = prepare_html((self.static / "index.html").read_bytes(), "token", self.sha, asset_prefix=prefix)
        self.assertIn((prefix + "app.js?v=" + self.sha).encode(), html)
        boot = prepare_html((self.static / "index.html").read_bytes(), "token", None, asset_prefix=prefix)
        self.assertIn((prefix + "style.css").encode(), boot)
        with self.assertRaises(ValueError):
            prepare_html(b"<html></html>", "token", None, asset_prefix="https://elsewhere.invalid/")


class LiveFrontendHTTPTests(unittest.TestCase):
    setUp = test_server.ServerTests.setUp
    tearDown = test_server.ServerTests.tearDown
    request = test_server.ServerTests.request
    headers = test_server.ServerTests.headers

    def test_same_origin_refresh_changes_only_accepted_presentation(self):
        root = Path(self.temp.name) / "accepted-source"
        static = root / "orchestration_interface" / "static"
        static.mkdir(parents=True)
        def git(*args):
            return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL).decode().strip()
        git("init", "-q")
        git("config", "user.name", "Test release")
        git("config", "user.email", "release@example.invalid")
        (static / "index.html").write_text('<html><head><meta name="oi-token" content="__OI_CSRF__"><link href="/style.css"><script src="/app.js"></script></head><body>Accepted interface</body></html>')
        (static / "app.js").write_text("window.releaseReady=true;")
        (static / "style.css").write_text("body{color:cyan}")
        (root / "private.env").write_text("NEVER_EXPORTED=private-canary")
        git("add", ".")
        git("commit", "-qm", "Accepted presentation")
        sha = git("rev-parse", "HEAD")
        frontend = LiveFrontend(self.ledger)
        self.ledger.add_message("user", "Keep my real conversation")
        proof = {"qualification_sha": sha, "last_test": {"passed": True, "sha": sha},
                 "lanes": [{"name": lane, "healthy": True, "status": "running", "sha": sha}
                           for lane in ["rapid-test", "stage", "live"]]}
        frontend.publish(root, sha, proof)
        status, page = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Accepted interface", page)
        self.assertIn(self.token.encode(), page)
        self.assertIn(b"/style.css?v=" + sha.encode(), page)
        self.assertNotIn(b"private-canary", page)
        self.assertEqual(self.request("GET", "/style.css?v=" + sha)[1], b"body{color:cyan}")
        self.assertEqual(self.request("GET", "/private.env")[0], 404)
        status, body = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertIn(b"Keep my real conversation", body)
        self.assertIsNone(self.director.thread_id)
        # A second project has a different accepted SHA under the same origin.
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        status, body = self.request("POST", "/api/projects", {"path": project.name}, self.headers())
        self.assertEqual(status, 200, body)
        selected = json.loads(body)
        prefix = selected["url"]
        status, boot = self.request("GET", prefix)
        self.assertEqual(status, 200)
        self.assertIn((prefix + "app.js").encode(), boot)
        child = LiveFrontend(Ledger(self.ledger.directory / "projects" / selected["id"]))
        (static / "style.css").write_text("body{color:magenta}")
        git("add", ".")
        git("commit", "-qm", "Second project presentation")
        child_sha = git("rev-parse", "HEAD")
        child_proof = {"qualification_sha": child_sha, "last_test": {"passed": True, "sha": child_sha},
                       "lanes": [{"name": lane, "healthy": True, "status": "running", "sha": child_sha}
                                 for lane in ["rapid-test", "stage", "live"]]}
        child.publish(root, child_sha, child_proof)
        status, html = self.request("GET", prefix)
        self.assertEqual(status, 200)
        self.assertIn((prefix + "app.js?v=" + child_sha).encode(), html)
        self.assertEqual(self.request("GET", prefix + "style.css?v=" + child_sha)[1], b"body{color:magenta}")
        self.assertEqual(self.request("GET", "/style.css")[1], b"body{color:cyan}")


if __name__ == "__main__":
    unittest.main()
