"""Real HTTP/Chromium operating-memory controls with no provider execution."""

import base64
import json
import os
import shutil
import threading
import time
import unittest
from pathlib import Path

from orchestration_interface import knowledge
from orchestration_interface.browser_checks import Browser
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server
import test_knowledge


@unittest.skipUnless(os.environ.get("OI_BROWSER_TESTS") == "1" and shutil.which("chromium"),
                     "Set OI_BROWSER_TESTS=1 for real Chromium operating-panel checks")
class OperatingBrowserTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_knowledge.KnowledgeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ledger = self.fixture.ledger
        self.ledger.set("project_directory", str(self.fixture.source))
        self.ledger.set("onboarding", json.dumps({"status": "ready", "approved": True}))
        self.mission, self.check, self.archive = self.fixture.terminal()
        with self.ledger.connect() as db:
            record = {"role_id": "builder", "phase": "build", "status": "completed",
                      "output": {"finding": {"summary": "A controlled source-binding fixture, not real inference"}},
                      "receipt": {"provider": "fixture", "provider_request_attempted": False}}
            db.execute("INSERT INTO mission_records(mission_id,role_id,phase,data,created) VALUES (?,?,?,?,?)",
                       (self.mission["id"], "builder", "build", json.dumps(record), time.time()))
        self.experience = knowledge.record_experience(self.ledger, self.mission)
        self.lesson = knowledge.propose_lesson(
            self.ledger, self.experience["id"], "Use recorded browser evidence <img src=x onerror=alert(1)> within its bounds",
            limits=["This fixture establishes source binding, not browser visual quality"],
            counterexamples=["An unchecked paragraph can keep its older typography"])
        self.director = Director(self.ledger, self.fixture.source)
        self.addCleanup(self.director.close)
        self.server = make_server(self.ledger, self.director, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        output = Path(os.environ.get("OI_TEST_ARTIFACT_DIR") or os.environ.get("RAIS_ARTIFACT_DIR") or self.fixture.root)
        self.output = output / "operating-workflows-20261217" / "operating-ui"
        self.output.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.browser = Browser(self.fixture.root / "operating-browser", seconds=90)
        self.addCleanup(self.browser.close)
        self.browser.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
                          "deviceScaleFactor": 1, "mobile": False})
        self.browser.call("Page.navigate", {"url": self.url})
        self.wait("Boolean(window.oiMissions) && document.querySelectorAll('#teams .agent-tile').length > 0")

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def wait(self, expression):
        until = time.monotonic() + 12
        while time.monotonic() < until:
            if self.browser.evaluate("Boolean(" + expression + ")"):
                return
            time.sleep(.05)
        state = self.browser.evaluate("({status:document.querySelector('#operating-status')?.textContent,content:document.querySelector('#operating-content')?.textContent?.slice(0,1400),tab:document.querySelector('[data-operating-tab][aria-selected=true]')?.dataset.operatingTab})")
        self.screenshot("failure-" + self._testMethodName + ".png")
        self.fail("Browser condition did not become true: " + expression + "; " + json.dumps(state) + "; errors=" + json.dumps(self.browser.errors))

    def click(self, selector):
        self.browser.evaluate("document.querySelector(" + json.dumps(selector) + ").click()")

    def open(self, tab="experiences"):
        self.click("#operating-open")
        self.wait("document.querySelector('#operating-dialog').open && document.querySelectorAll('.operating-card').length > 0")
        self.tab(tab)

    def tab(self, tab):
        self.click('[data-operating-tab="' + tab + '"]')
        self.wait("document.querySelector('[data-operating-tab=\"" + tab + "\"]').getAttribute('aria-selected') === 'true'")

    def review(self):
        self.tab("lessons")
        self.wait("document.querySelector('[data-lesson=" + json.dumps(self.lesson["id"]) + "] button')")
        self.click('[data-lesson="' + self.lesson["id"] + '"] button')
        self.wait("document.querySelector('#operating-selected')")

    def button(self, text):
        self.browser.evaluate("Array.from(document.querySelectorAll('#operating-dialog button')).find(b=>b.textContent===" + json.dumps(text) + ").click()")

    def screenshot(self, name):
        content = self.browser.call("Page.captureScreenshot", {"format": "png"})["data"]
        (self.output / name).write_bytes(base64.b64decode(content, validate=True))

    def assert_no_inference(self):
        self.assertIsNone(self.director.rpc)
        with self.ledger.connect() as db:
            count = db.execute("SELECT count(*) FROM events WHERE kind IN ('worker.turn.submitted','worker.turn.started','director.turn_finished')").fetchone()[0]
        self.assertEqual(count, 0)
        self.assertEqual(self.browser.errors, [])

    def test_all_tabs_use_retained_records_and_runbook_action_preserves_existing_chat_draft(self):
        self.open()
        self.assertIn(self.experience["objective"], self.browser.evaluate("document.querySelector('#operating-content').textContent"))
        self.screenshot("experiences-desktop.png")
        self.review()
        self.assertIn("<img", self.browser.evaluate("document.querySelector('#operating-selected h3').textContent"))
        self.assertEqual(self.browser.evaluate("document.querySelectorAll('#operating-content img').length"), 0)
        self.tab("relations")
        self.wait("document.querySelectorAll('.operating-graph svg g').length > 0")
        self.browser.evaluate("document.querySelector('.operating-graph svg g').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
        self.wait("document.querySelector('.operating-node-detail code')")
        self.assertTrue(self.browser.evaluate("document.querySelector('.operating-node-detail code').textContent.length > 0"))
        self.tab("runbooks")
        self.wait("document.querySelector('#operating-content').textContent.includes('remote.deploy')")
        self.assertIn("Requires an executor", self.browser.evaluate("document.querySelector('#operating-content').textContent"))
        draft = "Keep this exact unsent owner question"
        self.browser.evaluate("document.querySelector('#prompt').value=" + json.dumps(draft))
        self.button("Ask in chat")
        self.assertEqual(self.browser.evaluate("document.querySelector('#prompt').value"), draft)
        self.assertTrue(self.browser.evaluate("document.querySelector('#operating-dialog').open"))
        self.assertIn("draft is preserved", self.browser.evaluate("document.querySelector('#operating-status').textContent"))
        self.browser.evaluate("document.querySelector('#prompt').value=''")
        self.button("Ask in chat")
        self.assertFalse(self.browser.evaluate("document.querySelector('#operating-dialog').open"))
        self.assertIn("operational_review", self.browser.evaluate("document.querySelector('#prompt').value"))
        self.assertEqual(self.ledger.snapshot()["messages"], [])
        self.assert_no_inference()

    def test_real_candidate_source_check_and_explicit_owner_adoption_are_distinct(self):
        self.open()
        self.button("Draft a lesson")
        self.wait("document.querySelector('#lesson-statement')")
        self.browser.evaluate("document.querySelector('#lesson-statement').value='Record the bounded original source before reuse';document.querySelector('#lesson-counterexamples').value='A missing original blocks reuse';document.querySelector('.operating-lesson-form').requestSubmit()")
        self.wait("document.querySelector('#operating-selected')?.textContent.includes('Record the bounded original source')")
        self.assertFalse(self.browser.evaluate("Boolean(Array.from(document.querySelectorAll('#operating-selected button')).find(b=>b.textContent==='Adopt scoped guidance'))"))
        self.button("Check original evidence")
        self.wait("document.querySelector('#operating-selected')?.textContent.includes('Proof checked')")
        self.assertIn("not establish", self.browser.evaluate("document.querySelector('#operating-selected').textContent"))
        self.assertTrue(self.browser.evaluate("Array.from(document.querySelectorAll('#operating-selected button')).find(b=>b.textContent==='Adopt scoped guidance').disabled"))
        self.browser.evaluate("document.querySelector('.operating-consent input').click()")
        self.button("Adopt scoped guidance")
        self.wait("document.querySelector('#operating-selected')?.textContent.includes('Adopted guidance')")
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='knowledge.owner_decision'").fetchone()[0], 1)
        adopted = knowledge.list_lessons(self.ledger, ["adopted"])
        self.assertEqual(len(adopted), 1)
        self.assertEqual(adopted[0]["claim_support"], "not_independently_assessed")
        self.screenshot("adopted-guidance-desktop.png")
        self.assert_no_inference()

    def test_refresh_replaces_selected_cached_adoption_when_original_source_disappears(self):
        knowledge.verify_lesson(self.ledger, self.lesson["id"], self.check)
        knowledge.adopt_lesson(self.ledger, self.lesson["id"], self.fixture.decision(self.lesson))
        self.open("lessons")
        self.review()
        self.wait("document.querySelector('#operating-selected')?.textContent.includes('adopted') || document.querySelector('#operating-selected')?.textContent.includes('Adopted')")
        original = self.archive / "report.private.json"
        original.rename(self.fixture.root / "held-original-report.private.json")
        self.click("#operating-refresh")
        self.wait("document.querySelector('#operating-selected')?.textContent.includes('Original evidence is unavailable or changed')")
        self.assertNotIn("Adopted guidance", self.browser.evaluate("document.querySelector('#operating-selected').textContent"))
        self.assertEqual(knowledge.lesson_review(self.ledger, self.lesson["id"])["state"], "invalidated")
        self.assert_no_inference()

    def test_grid_actor_focus_and_every_tab_fit_phone_without_document_or_dialog_overflow(self):
        self.browser.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844,
                          "deviceScaleFactor": 1, "mobile": True})
        self.click("#fleet-toggle")
        self.wait("!document.querySelector('#fleet-panel').hidden")
        self.click('[data-agent="builder"]')
        self.open("relations")
        self.wait("document.querySelector('.operating-graph-form input').value === 'actor:builder'")
        self.wait("document.querySelectorAll('.operating-graph svg g').length > 0")
        self.assertTrue(self.browser.evaluate("Boolean(document.querySelector('g[aria-label$=\"actor:builder\"]'))"))
        self.assertEqual(self.browser.evaluate("document.querySelector('[aria-label=\"Inspect a recorded node\"]').value"), "actor:builder")
        self.browser.evaluate("(() => { const s=document.querySelector('[aria-label=\"Inspect a recorded node\"]'); s.selectedIndex=1; s.dispatchEvent(new Event('change')); })()")
        self.assertTrue(self.browser.evaluate("document.querySelector('.operating-node-detail').textContent.includes(document.querySelector('[aria-label=\"Inspect a recorded node\"]').value)"))
        for tab in ("experiences", "lessons", "relations", "runbooks"):
            self.tab(tab)
            if tab == "runbooks":
                self.wait("document.querySelector('#operating-content').textContent.includes('remote.deploy')")
            self.assertFalse(self.browser.evaluate("document.documentElement.scrollWidth > innerWidth"), tab)
            self.assertFalse(self.browser.evaluate("document.querySelector('#operating-dialog').scrollWidth > document.querySelector('#operating-dialog').clientWidth"), tab)
            self.assertTrue(self.browser.evaluate("(() => {const b=document.querySelector('[data-operating-tab][aria-selected=true]'); const s=getComputedStyle(b);return s.color!==s.backgroundColor;})()"), tab)
        self.tab("relations")
        self.screenshot("actor-relations-phone.png")
        self.assert_no_inference()
