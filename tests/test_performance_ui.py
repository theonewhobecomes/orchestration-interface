"""Operations display over real local HTTP/Chromium and controlled capacity data."""

import base64
import copy
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import urlopen

from orchestration_interface.browser_checks import Browser
from orchestration_interface.ledger import Ledger
from orchestration_interface.capacity import ModelSlots
from orchestration_interface.projects import Projects
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server


@unittest.skipUnless(os.environ.get("OI_BROWSER_TESTS") == "1" and shutil.which("chromium"),
                     "Set OI_BROWSER_TESTS=1 for real Chromium Operations checks")
class PerformanceBrowserTests(unittest.TestCase):
    def setUp(self):
        base = Path(os.environ.get("OI_TEST_ARTIFACT_DIR") or os.environ.get("RAIS_ARTIFACT_DIR") or tempfile.gettempdir())
        self.output = base / "concurrency-operations-20261217" / "performance-ui"
        self.output.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="performance-ui-", dir=self.output)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        project = self.root / "workspace"
        project.mkdir()
        self.ledger = Ledger(self.root / "state")
        self.ledger.set("onboarding", json.dumps({"status": "ready", "approved": True}))
        self.director = Director(self.ledger, project)
        self.addCleanup(self.director.close)
        stamp = 1797552000
        self.value = {
            "observed_at": stamp,
            "global": {"active": 2, "queued": 3, "hard_limit": 8, "effective_limit": 4,
                       "admitted": 1, "provider_inflight": 0, "quarantined": 1},
            "workspace": {"active": 2, "queued": 2, "hard_limit": 3, "effective_limit": 3,
                          "admitted": 1, "provider_inflight": 0, "quarantined": 1},
            "routes": [{"route_id": "local-review", "provider": "local", "model": "fixture/model",
                        "active": 2, "queued": 2, "admitted": 1, "provider_inflight": 0,
                        "quarantined": 1, "resource_hard_limit": 3, "effective_limit": 2,
                        "wait_p50_seconds": 1.25, "wait_p95_seconds": 4.5,
                        "duration_p50_seconds": 7.5, "duration_p95_seconds": 12.75,
                        "failures": 2, "rate_limited": 1, "backoff_until": stamp + 60,
                        "alias_route_ids": ["local-review", "local-general"],
                        "scaling": {"reason": "Effective admission reduced after a rate limit", "changed_at": stamp - 10},
                        "endpoint": "http://private-endpoint-canary.invalid/v1", "key": "private-route-key-canary"}],
            "requests": [{"id": "req-background", "priority": "background", "status": "queued", "wait_seconds": 2,
                          "request": {"role_id": "builder", "workflow": "assemble_environment", "route_id": "local-review"}},
                         {"id": "req-high", "priority": "high", "status": "waiting_global",
                          "request": {"role_id": "reviewer", "workflow": "interface_change", "route_id": "local-review"}},
                         {"id": "req-admitted", "priority": "normal", "status": "admitted",
                          "request": {"role_id": "director", "route_id": "local-review"}},
                         {"id": "req-uncertain", "priority": "normal", "status": "quarantined",
                          "request": {"role_id": "reviewer", "route_id": "local-review"},
                          "prompt": "private-request-transcript-canary"}],
            "queued_intents": [{"id": "intent-separate", "workflow": "environment_check", "approved": False,
                               "status": "queued", "created_at": stamp - 20, "objective": "private-follow-up-transcript-canary"}],
            "policy": {"strategy": "priority_fifo_with_aging", "priority_classes": ["high", "normal", "background"],
                       "priority_weights": {"high": 3, "normal": 2, "background": 1}, "aging_seconds": 20,
                       "adaptive_enabled": True, "requires_review": True, "key": "private-policy-key-canary"},
        }
        self.performance_calls = 0
        self.performance_error = False
        self.actual_performance = False
        self.methods = []
        def capture(*args):
            projects = Projects(*args)
            self.ws = projects.home
            return projects
        with patch('orchestration_interface.server.Projects', side_effect=capture):
            self.server = make_server(self.ledger, self.director, port=0)
        base_handler = self.server.RequestHandlerClass
        owner = self

        class ControlledPerformanceHandler(base_handler):
            def do_GET(handler):
                if urlsplit(handler.path).path.endswith("/api/performance") and not owner.actual_performance:
                    owner.performance_calls += 1
                    owner.methods.append("GET")
                    if owner.performance_error:
                        handler._json(503, {"error": "private-error-canary http://private-error-endpoint.invalid"})
                    else:
                        handler._json(200, copy.deepcopy(owner.value))
                else:
                    super().do_GET()

            def do_POST(handler):
                owner.methods.append('POST')
                super().do_POST()

        self.server.RequestHandlerClass = ControlledPerformanceHandler
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.browser = Browser(self.root / "browser", seconds=90)
        self.addCleanup(self.browser.close)
        self.browser.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
                          "deviceScaleFactor": 1, "mobile": False})
        self.browser.call("Page.navigate", {"url": self.url})
        self.wait("window.oiPerformance && document.querySelectorAll('#teams .agent-tile').length > 0")

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def wait(self, expression):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if self.browser.evaluate("Boolean(" + expression + ")"):
                return
            time.sleep(.05)
        self.fail("Operations browser condition did not become true: " + expression + "; errors=" + json.dumps(self.browser.errors))

    def click(self, selector):
        self.browser.evaluate("document.querySelector(" + json.dumps(selector) + ").click()")

    def open(self):
        self.click("#performance-open")
        self.wait("document.querySelector('#performance-dialog').open && document.querySelectorAll('.performance-route').length > 0")

    def screenshot(self, filename):
        body = self.browser.call("Page.captureScreenshot", {"format": "png"})["data"]
        (self.output / filename).write_bytes(base64.b64decode(body, validate=True))

    def configure_private_route(self, maximum=2):
        self.actual_performance = True
        self.ws.missions.providers.configure([{"id": "local-review", "provider": "local", "model": "fixture/model",
                                             "endpoint": "http://127.0.0.1:12459/v1", "key": "synthetic-capacity-private-key",
                                             "max_concurrency": maximum}])
        return self.ws.missions.providers

    def post(self, path, payload, *, authorized=True):
        expression = """(async () => {
          const headers={'Content-Type':'application/json'};
          if (%s) headers['X-OI-Token']=document.querySelector('meta[name="oi-token"]').content;
          const response=await fetch(%s,{method:'POST',headers,body:JSON.stringify(%s)});
          return {status:response.status,body:await response.json()};
        })()""" % (json.dumps(authorized), json.dumps(path), json.dumps(payload))
        return self.browser.evaluate(expression)

    def assert_no_provider(self, *, read_only=True):
        self.assertIsNone(self.director.rpc)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind IN ('worker.turn.started','worker.turn.submitted','director.turn_finished')").fetchone()[0], 0)
        self.assertEqual(self.browser.errors, [])
        if read_only:
            self.assertTrue(all(method == "GET" for method in self.methods))

    def test_read_only_operations_distinguish_capacity_states_priorities_and_unapproved_followups(self):
        self.assertEqual(self.performance_calls, 0)
        draft = "Keep the owner's exact unsent conversation draft"
        self.browser.evaluate("document.querySelector('#prompt').value=" + json.dumps(draft))
        self.open()
        text = self.browser.evaluate("document.querySelector('#performance-dialog').textContent")
        for phrase in ("request slots in use", "Admitted requests", "Provider requests in flight", "Uncertain holds",
                       "background", "high", "normal", "Waiting for shared capacity", "Admitted · provider not confirmed",
                       "Held · outcome uncertain", "Unapproved workflow follow-ups", "intent-separate"):
            self.assertIn(phrase, text)
        self.assertIn("2 in use · 3 waiting", self.browser.evaluate("document.querySelector('#performance-open').textContent"))
        self.assertTrue(self.browser.evaluate("Array.from(document.querySelectorAll('[data-management-action=capacity]')).every(button=>button.disabled)"))
        self.assertEqual(self.browser.evaluate("document.querySelectorAll('.performance-reconcile').length"), 0)
        self.assertEqual(self.browser.evaluate("document.querySelector('#prompt').value"), draft)
        for canary in ("private-endpoint-canary", "private-route-key-canary", "private-request-transcript-canary",
                       "private-follow-up-transcript-canary", "private-policy-key-canary"):
            self.assertNotIn(canary, text)
        self.assert_no_provider()

    def test_route_timing_adaptive_reason_and_read_only_policy_are_legible_desktop_and_phone(self):
        self.open()
        self.browser.evaluate("document.querySelector('.performance-route details').open=true;document.querySelector('#performance-policy').open=true")
        text = self.browser.evaluate("document.querySelector('#performance-routes').textContent")
        for phrase in ("1.25 s", "4.50 s", "7.50 s", "12.8 s", "Recorded failures", "Rate limits", "Backoff until",
                       "Effective admission reduced", "Changed at", "share a resource limit"):
            self.assertIn(phrase, text)
        self.assertIn("priority_fifo_with_aging", self.browser.evaluate("document.querySelector('#performance-policy-data').textContent"))
        self.screenshot("operations-desktop.png")
        self.browser.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844,
                          "deviceScaleFactor": 1, "mobile": True})
        self.assertFalse(self.browser.evaluate("document.documentElement.scrollWidth > innerWidth"))
        self.assertFalse(self.browser.evaluate("document.querySelector('#performance-dialog').scrollWidth > document.querySelector('#performance-dialog').clientWidth"))
        self.screenshot("operations-phone.png")
        self.assert_no_provider()

    def test_failure_marks_previous_observation_stale_and_recovery_never_invents_unknown_metrics(self):
        self.open()
        self.performance_error = True
        self.click("#performance-refresh")
        self.wait("document.querySelector('#performance-dialog').dataset.stale === 'true'")
        self.assertIn("refresh failed", self.browser.evaluate("document.querySelector('#performance-observed').textContent"))
        self.assertIn("HTTP 503", self.browser.evaluate("document.querySelector('#performance-error').textContent"))
        self.assertNotIn("private-error", self.browser.evaluate("document.querySelector('#performance-dialog').textContent"))
        self.performance_error = False
        self.value.update({"observed_at": self.value["observed_at"] + 2, "global": {"active": 0, "queued": 0},
                           "workspace": {}, "routes": [{"route_id": "unmeasured", "provider": "compatible", "model": "unmeasured/model"}],
                           "requests": [], "queued_intents": [], "policy": {}})
        self.click("#performance-refresh")
        self.wait("document.querySelector('#performance-dialog').dataset.stale === 'false' && document.querySelector('[data-route=unmeasured]')")
        self.assertIn("Not observed", self.browser.evaluate("document.querySelector('#performance-routes').textContent"))
        self.assertIn("0 in use · 0 waiting", self.browser.evaluate("document.querySelector('#performance-open').textContent"))
        self.assertEqual(self.browser.evaluate("document.querySelectorAll('.performance-request').length"), 0)
        self.assert_no_provider()

    def test_closing_operations_stops_its_polling_and_preserves_chat_and_grid(self):
        self.open()
        self.click("#performance-close")
        self.wait("!document.querySelector('#performance-dialog').open")
        self.assertEqual(self.browser.evaluate("document.querySelector('#performance-open').textContent"), "Operations")
        calls = self.performance_calls
        time.sleep(3.2)
        self.assertEqual(self.performance_calls, calls)
        self.assertTrue(self.browser.evaluate("!document.querySelector('#prompt').disabled"))
        self.assertGreater(self.browser.evaluate("document.querySelectorAll('#teams .agent-tile').length"), 100)
        self.assert_no_provider()

    def test_actual_empty_controller_snapshot_reaches_operations_without_provider_calls(self):
        self.actual_performance = True
        with urlopen(self.url + "/api/performance", timeout=5) as response:
            actual = json.load(response)
        self.assertEqual(actual["global"]["active"], 0)
        self.assertEqual(actual["workspace"]["active"], 0)
        self.assertEqual(actual["requests"], [])
        self.open()
        self.assertIn("0 in use", self.browser.evaluate("document.querySelector('#performance-open').textContent"))
        self.assertIn("this controller installation", self.browser.evaluate("document.querySelector('#performance-policy-data').textContent.toLowerCase()"))
        self.assertEqual(self.browser.evaluate("document.querySelectorAll('.performance-route').length"), len(actual["routes"]))
        self.assertEqual(self.browser.evaluate("document.querySelector('#performance-error').textContent"), "")
        (self.output / "actual-idle-snapshot.json").write_text(json.dumps(actual, indent=2) + "\n")
        self.assert_no_provider()

    def test_review_controller_cap_on_phone_and_keep_route_separate(self):
        workers = self.configure_private_route()
        self.browser.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844,
                          "deviceScaleFactor": 1, "mobile": True})
        self.open()
        self.browser.evaluate("""(() => {
            const section = document.querySelector('#performance-capacity .performance-management');
            section.open = true;
            const input = section.querySelector('input');
            input.value = '16';
            input.dispatchEvent(new Event('input'));
            section.querySelector('form').requestSubmit();
        })()""")
        self.wait("!document.querySelector('#performance-capacity .performance-capacity-review').hidden")
        self.assertIn('8 → 16', self.browser.evaluate("document.querySelector('#performance-capacity').textContent"))
        self.assertTrue(self.browser.evaluate("document.querySelector('#performance-dialog').scrollWidth <= document.querySelector('#performance-dialog').clientWidth"))
        self.assertEqual(self.ws.shared_model_slots.limit, 8)
        self.screenshot('controller-capacity-phone.png')
        self.click('#performance-capacity .performance-capacity-review button')
        self.wait("document.querySelector('#performance-action-status').textContent.includes('Controller capacity saved')")
        self.assertEqual(self.ws.shared_model_slots.limit, 16)
        self.assertEqual(workers.configuration()['routes'][0]['max_concurrency'], 2)
        self.assert_no_provider(read_only=False)

    def test_real_future_capacity_needs_valid_review_and_csrf_preserves_private_route_and_starts_no_work(self):
        workers = self.configure_private_route()
        original = json.loads(workers.path.read_text())[0]
        revision = workers.configuration()["revision"]
        self.open()
        self.browser.evaluate("document.querySelector('.performance-route .performance-management').open=true")
        posts = self.methods.count('POST')
        self.browser.evaluate("document.querySelector('.performance-route .performance-capacity-form input').value='33';document.querySelector('.performance-route .performance-capacity-form').requestSubmit()")
        self.assertEqual(self.methods.count('POST'), posts)
        self.assertTrue(self.browser.evaluate("document.querySelector('.performance-route .performance-capacity-review').hidden"))
        missing_csrf = self.post('/api/performance/route-capacity', {'route_id': 'local-review', 'max_concurrency': 3}, authorized=False)
        self.assertEqual(missing_csrf['status'], 403)
        for invalid in (0, 33, '3', True):
            self.assertEqual(self.post('/api/performance/route-capacity', {'route_id': 'local-review', 'max_concurrency': invalid})['status'], 400)
        self.assertEqual(self.post('/api/performance/route-capacity', {'route_id': 'local-review', 'max_concurrency': 3, 'model': 'unrequested-model'})['status'], 400)
        self.assertEqual(json.loads(workers.path.read_text())[0], original)
        self.browser.evaluate("const input=document.querySelector('.performance-route .performance-capacity-form input');input.value='3';input.dispatchEvent(new Event('input'));document.querySelector('.performance-route .performance-capacity-form').requestSubmit()")
        self.wait("!document.querySelector('.performance-route .performance-capacity-review').hidden")
        self.assertIn('2 → 3', self.browser.evaluate("document.querySelector('.performance-route .performance-capacity-review').textContent"))
        self.assertEqual(json.loads(workers.path.read_text())[0]['max_concurrency'], 2)
        self.screenshot('future-capacity-review-desktop.png')
        self.click('.performance-route .performance-capacity-review button')
        self.wait("document.querySelector('#performance-action-status').textContent.includes('Future route capacity saved')")
        updated = json.loads(workers.path.read_text())[0]
        self.assertEqual(updated['max_concurrency'], 3)
        for field in ('provider', 'model', 'endpoint', 'key', 'role_ids', 'team_ids'):
            self.assertEqual(updated[field], original[field])
        self.assertNotEqual(workers.configuration()['revision'], revision)
        self.assertNotIn(original['key'], self.browser.evaluate("document.querySelector('#performance-dialog').textContent"))
        self.assertEqual(self.ledger.snapshot()['messages'], [])
        self.screenshot('future-capacity-saved-desktop.png')
        self.assert_no_provider(read_only=False)

    def test_real_held_capacity_requires_note_and_owner_checkbox_even_with_other_work_queued(self):
        workers = self.configure_private_route(maximum=1)
        route = workers._routes()[0]
        receipt_id = 'controlled-owner-held-request'
        record = {'receipt_id': receipt_id, 'route_id': route['id'], 'resource_id': workers._resource_id(route),
                  'provider': 'local', 'model': route['model'], 'state': 'quarantined', 'created_at': time.time(),
                  'reason': 'Controlled unknown-execution fixture, no provider call',
                  'request': {'role_id': 'reviewer', 'route_id': route['id'], 'kind': 'workflow'}}
        self.ledger.set(workers._execution_key(receipt_id), json.dumps(record))
        workers.recover_capacity()
        held = workers.held_groups[receipt_id]
        release = threading.Event()
        cancel = threading.Event()
        entered = threading.Event()
        failures = []

        def wait_for_capacity():
            try:
                with ModelSlots.admit_many([workers._pool_for(route), *workers._pools()], time.monotonic() + 25, cancel,
                                           request={'role_id': 'builder', 'route_id': route['id']}, priority='background'):
                    entered.set()
                    release.wait(20)
            except RuntimeError as error:
                if not cancel.is_set():
                    failures.append(str(error))

        thread = threading.Thread(target=wait_for_capacity, daemon=True)
        thread.start()

        def cleanup():
            cancel.set(); release.set(); held.release({'kind': 'controlled_fixture_cleanup'}); thread.join(3)

        self.addCleanup(cleanup)
        self.open()
        self.wait("document.querySelector('.performance-reconcile') && document.querySelector('#performance-open').textContent.includes('waiting')")
        self.assertTrue(self.browser.evaluate("Array.from(document.querySelectorAll('[data-management-action=capacity]')).every(button=>button.disabled)"))
        self.assertEqual(self.post('/api/performance/route-capacity', {'route_id': 'local-review', 'max_concurrency': 3})['status'], 400)
        self.assertEqual(workers._routes()[0]['max_concurrency'], 1)
        self.assertFalse(entered.is_set())
        submit = '.performance-reconcile button'
        self.assertTrue(self.browser.evaluate("document.querySelector('.performance-reconcile button').disabled"))
        self.assertEqual(self.post('/api/performance/reconcile', {'receipt_id': receipt_id, 'evidence': {'note': 'Checked receipt'}, 'owner_confirmed': True}, authorized=False)['status'], 403)
        self.assertEqual(self.post('/api/performance/reconcile', {'receipt_id': receipt_id, 'evidence': {'note': 'ok'}, 'owner_confirmed': True})['status'], 400)
        self.assertFalse(self.browser.evaluate("document.querySelector('.performance-confirm input').checked"))
        self.browser.evaluate("const note=document.querySelector('.performance-reconcile textarea');note.value='Checked the controlled provider receipt and confirmed this request ended.';note.dispatchEvent(new Event('input'))")
        self.assertTrue(self.browser.evaluate("document.querySelector('.performance-reconcile button').disabled"))
        self.assertEqual(self.post('/api/performance/reconcile', {'receipt_id': receipt_id, 'evidence': {'note': 'Checked the receipt'}, 'owner_confirmed': False})['status'], 400)
        self.click('.performance-confirm input')
        self.assertFalse(self.browser.evaluate("document.querySelector('.performance-reconcile button').disabled"))
        self.browser.evaluate("document.querySelector('.performance-reconcile textarea').focus();window.oiPerformance.refresh()")
        self.wait("!document.querySelector('#performance-refresh').disabled")
        self.assertTrue(self.browser.evaluate("document.querySelector('.performance-confirm input').checked"))
        self.assertIn('confirmed this request ended', self.browser.evaluate("document.querySelector('.performance-reconcile textarea').value"))
        self.assertTrue(self.browser.evaluate("document.activeElement === document.querySelector('.performance-reconcile textarea')"))
        self.browser.call('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
        self.browser.evaluate("document.querySelector('.performance-reconcile').scrollIntoView({block:'center'})")
        self.assertFalse(self.browser.evaluate("document.querySelector('#performance-dialog').scrollWidth > document.querySelector('#performance-dialog').clientWidth"))
        self.screenshot('owner-reconciliation-phone.png')
        self.click(submit)
        self.wait("document.querySelector('#performance-action-status').textContent.includes('Owner assertion recorded')")
        self.assertTrue(entered.wait(2))
        self.assertEqual(failures, [])
        resolved = json.loads(self.ledger.get(workers._execution_key(receipt_id)))
        self.assertEqual(resolved['state'], 'owner_reconciled')
        self.assertIs(resolved['owner_assertion']['physical_terminal_verified'], False)
        self.assertEqual(self.browser.evaluate("document.querySelectorAll('.performance-reconcile').length"), 0)
        with self.ledger.connect() as db:
            records = db.execute("SELECT payload FROM events WHERE kind='workers.capacity.owner_reconciled'").fetchall()
            self.assertEqual(len(records), 1)
            self.assertFalse(json.loads(records[0][0])['owner_assertion']['physical_terminal_verified'])
            self.assertEqual(db.execute("SELECT count(*) FROM missions").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM mission_records").fetchone()[0], 0)
        self.assert_no_provider(read_only=False)

    def test_normal_provider_inflight_is_not_offered_as_an_uncertain_hold_to_reconcile(self):
        self.value['holds'] = [{'receipt_id': 'still-running-provider', 'state': 'inflight', 'provider': 'local', 'model': 'fixture/model'}]
        self.value['requests'] = [{'id': 'admission-one', 'receipt_id': 'still-running-provider', 'status': 'provider_inflight',
                                   'priority': 'normal', 'request': {'role_id': 'builder', 'route_id': 'local-review'}}]
        self.open()
        self.assertEqual(self.browser.evaluate("document.querySelectorAll('.performance-reconcile').length"), 0)
        self.assertIn('provider request in flight', self.browser.evaluate("document.querySelector('#performance-requests').textContent"))
        self.value['holds'][0]['state'] = 'quarantined'
        self.value['requests'][0]['status'] = 'quarantined'
        self.click('#performance-refresh')
        self.wait("document.querySelector('.performance-reconcile')")
        self.assertFalse(self.browser.evaluate("document.querySelector('.performance-confirm input').checked"))
        self.assertTrue(self.browser.evaluate("document.querySelector('.performance-reconcile button').disabled"))
        self.assert_no_provider()
