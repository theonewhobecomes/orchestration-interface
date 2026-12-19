"""Use an actual isolated browser to prove failures are detected at both widths."""

import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.browser_checks import browser_check


@unittest.skipUnless(shutil.which("chromium"), "Chromium is required for actual browser proof")
class BrowserCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.html = '<html><head><meta name="viewport" content="width=device-width"><style>body{color:rgb(0,255,255)}</style></head><body><p>Actual cyan content</p><textarea id="prompt"></textarea><button id="send">Send</button></body></html>'
        self.team_delay = 0
        self.team_requests = 0
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                if self.path == "/team":
                    owner.team_requests += 1
                    time.sleep(owner.team_delay)
                    body = b'{"summary":"Operating contracts assembled"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except BrokenPipeError:
                        pass  # The bounded negative check may close its browser first.
                    return
                body = owner.html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_real_dom_phone_desktop_and_color_evidence(self):
        report = browser_check(self.url, Path(self.temp.name), [{"kind": "color", "value": "cyan"}])
        self.assertTrue(report["passed"], report)
        self.assertEqual([row["width"] for row in report["viewports"]], [1440, 390])
        self.assertTrue(all(Path(path).read_bytes().startswith(b"\x89PNG") for path in report["screenshots"]))

    def test_body_background_is_actual_color_evidence_without_inherited_cyan_text(self):
        self.html = self.html.replace("body{color:rgb(0,255,255)}",
                                      "body{background:rgb(0,255,255);color:rgb(17,17,17)}")
        report = browser_check(self.url, Path(self.temp.name), [{"kind": "color", "value": "cyan"}])
        self.assertTrue(report["passed"], report)
        self.assertTrue(all("rgb(0, 255, 255)" in row["colors"] for row in report["viewports"]))

    def test_actual_script_error_and_overflow_cannot_pass(self):
        self.html = self.html.replace("</body>", '<div style="width:2200px">Overflow</div><script>throw Error("actual browser failure")</script></body>')
        report = browser_check(self.url, Path(self.temp.name))
        self.assertFalse(report["passed"])
        self.assertTrue(any("actual browser failure" in error for error in report["errors"]), report)
        self.assertTrue(any(check["id"] == "no_horizontal_overflow" and not check["passed"] for check in report["checks"]))

    def test_overflow_is_retained_when_it_places_the_send_control_offscreen(self):
        self.html = self.html.replace("</style>", 'body{min-width:2300px}#send{float:right}</style>')
        report = browser_check(self.url, Path(self.temp.name), [{"kind": "color", "value": "magenta"}])
        self.assertFalse(report["passed"], report)
        self.assertTrue(any(not row["send"] for row in report["viewports"]), report)
        overflow = [row for row in report["checks"] if row["id"] == "no_horizontal_overflow"]
        self.assertEqual(len(overflow), 2, report)
        self.assertTrue(all(not row["passed"] for row in overflow), report)
        self.assertTrue(all(not row["passed"] for row in report["checks"] if row["id"] == "requested_color"))

    def test_invisible_composer_is_not_a_usable_conversation(self):
        self.html = self.html.replace("<body>", '<body style="opacity:0">')
        report = browser_check(self.url, Path(self.temp.name))
        self.assertFalse(report["passed"])
        self.assertIn("usable", report.get("error", ""))

    def asynchronous_team_page(self):
        self.html = self.html.replace("</body>", '<p id="team-summary">Checking team</p>'
            '<script>fetch("/team").then(r=>r.json()).then(team=>{'
            'document.querySelector("#team-summary").textContent=team.summary;});</script></body>')

    def test_both_new_documents_wait_for_the_actual_delayed_team_readback(self):
        self.asynchronous_team_page()
        self.team_delay = .8
        report = browser_check(self.url, Path(self.temp.name),
                               [{"kind": "text", "selector": "#team-summary", "contains": "assembled"}])
        self.assertTrue(report["passed"], report)
        self.assertEqual(self.team_requests, 2)
        self.assertNotEqual(report["viewports"][0]["documentTimeOrigin"],
                            report["viewports"][1]["documentTimeOrigin"])
        self.assertTrue(all(row["passed"] for row in report["checks"] if row["id"] == "requested_text"))

    def test_delayed_team_readback_past_the_bound_is_an_honest_failure(self):
        self.asynchronous_team_page()
        self.team_delay = .8
        with patch("orchestration_interface.browser_checks.READINESS_SECONDS", .4):
            report = browser_check(self.url, Path(self.temp.name),
                                   [{"kind": "text", "selector": "#team-summary", "contains": "assembled"}])
        self.assertFalse(report["passed"], report)
        requested = [row for row in report["checks"] if row["id"] == "requested_text"]
        self.assertEqual(len(requested), 2, report)
        self.assertTrue(all(not row["passed"] for row in requested), report)


if __name__ == "__main__":
    unittest.main()
