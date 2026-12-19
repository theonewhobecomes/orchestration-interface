"""Real browser interaction checks against isolated UI fixtures; no model turns."""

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

from orchestration_interface.browser_checks import Browser
from orchestration_interface.ledger import Ledger
from orchestration_interface.missions import Missions, recipes
from orchestration_interface.organization import actors, team_index
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server


@unittest.skipUnless(os.environ.get("OI_BROWSER_TESTS") == "1" and shutil.which("chromium"),
                     "Set OI_BROWSER_TESTS=1 to run real Chromium interaction checks")
class MissionBrowserTests(unittest.TestCase):
    def setUp(self):
        self.output = Path(os.environ.get("OI_TEST_ARTIFACT_DIR") or os.environ.get("RAIS_ARTIFACT_DIR") or tempfile.gettempdir())
        self.output.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="mission-ui-", dir=self.output)
        self.root = Path(self.temp.name)
        self.project = self.root / "workspace"
        self.project.mkdir()
        self.ledger = Ledger(self.root / "state")
        self.ledger.set("onboarding", json.dumps({"status": "ready", "approved": True}))
        self.director = Director(self.ledger, self.project)
        self.fixture = {"latest": None, "starts": [], "reviews": [], "refines": [], "queued_intents": []}
        owner = self

        def snapshot(_self):
            mission = owner.fixture["latest"]
            return {"recipes": recipes(), "organization": team_index(), "latest": mission,
                    "active": mission if mission and mission["status"] == "running" else None,
                    "provider_routes": _self.providers.configuration(), "setup_ready": True,
                    "queued_intents": owner.fixture["queued_intents"]}

        def review(_self, **payload):
            owner.fixture["reviews"].append(copy.deepcopy(payload))
            selected = next(item for item in recipes() if item["id"] == payload["workflow"])
            mission = {"id": "11111111-1111-4111-8111-111111111111", "workflow": selected["id"],
                       "objective": "Review <img src=x onerror=alert(1)> as text", "acceptance": selected["acceptance"],
                       "status": "reviewed", "approved": False, "bounds": {**payload["bounds"], "max_turns": sum(role['execution'] == 'model' for role in actors()) + 10, "repair_budget": 8, "review_rounds": 2},
                       "provider_routes": _self.providers.configuration(),
                       "steps": [{"name": value, "status": "pending"} for value in selected["operations"]],
                       "progress": {"completed": 0, "total": 103, "actual_model_calls": 0}}
            owner.fixture["latest"] = mission
            return mission

        def start(_self, mission_id):
            owner.fixture["starts"].append(mission_id)
            owner.fixture["latest"].update(status="running", approved=True, phase="managers")
            return owner.fixture["latest"]

        def refine(_self, mission_id, bounds):
            owner.fixture["refines"].append({"id": mission_id, "bounds": copy.deepcopy(bounds)})
            mission = copy.deepcopy(owner.fixture["latest"])
            mission["id"] = "22222222-2222-4222-8222-222222222222"
            mission["bounds"].update(bounds)
            if mission["workflow"] == "capacity_probe" and "route_ids" in bounds:
                mission["probe"]["route_ids"] = list(bounds["route_ids"])
            owner.fixture["latest"] = mission
            return mission

        self.patches = [patch.object(Missions, "snapshot", snapshot),
                        patch.object(Missions, "review", review),
                        patch.object(Missions, "refine", refine),
                        patch.object(Missions, "start", start),
                        patch.object(Missions, "get", lambda _self, _id: owner.fixture["latest"])]
        for item in self.patches:
            item.start()
        self.server = make_server(self.ledger, self.director, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:" + str(self.server.server_address[1])
        self.browser = Browser(self.root / "browser", seconds=80)
        self.browser.call("Page.navigate", {"url": self.url})
        self.wait("Boolean(window.oiMissions) && !document.getElementById('mission-hub').hidden")

    def tearDown(self):
        self.browser.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.director.close()
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def wait(self, expression):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if self.browser.evaluate(expression):
                return
            time.sleep(.05)
        self.fail("Browser condition did not complete: " + expression)

    def screenshot(self, name):
        image = self.browser.call("Page.captureScreenshot", {"format": "png"})
        (self.output / name).write_bytes(base64.b64decode(image["data"]))

    def test_core_team_view_and_explicit_exact_mission_approval(self):
        for width, height in [(1440, 900), (390, 844)]:
            self.browser.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                              "deviceScaleFactor": 1, "mobile": False})
            self.screenshot(f"mission-workspace-{width}.png")
            self.browser.evaluate("document.getElementById('fleet-toggle').click()")
            self.assertEqual(self.browser.evaluate("document.querySelectorAll('#team-defaults .team-default').length"), 3)
            self.assertNotEqual(self.browser.evaluate("getComputedStyle(document.querySelector('.fleet-board-wrap')).display"), "none")
            self.browser.evaluate("document.getElementById('full-catalog-toggle').click()")
            self.assertEqual(self.browser.evaluate("getComputedStyle(document.querySelector('.fleet-board-wrap')).display"), "none")
            self.browser.evaluate("document.getElementById('full-catalog-toggle').click(); document.getElementById('fleet-close').click(); document.getElementById('mission-open').click()")
            self.wait("document.getElementById('mission-dialog').open")
            self.assertFalse(self.browser.evaluate("document.documentElement.scrollWidth > innerWidth"))
            self.assertFalse(self.browser.evaluate("document.getElementById('mission-dialog').scrollWidth > document.getElementById('mission-dialog').clientWidth"))
            self.screenshot(f"mission-first-review-{width}.png")
            self.browser.evaluate("document.getElementById('mission-close').click()")
        self.browser.evaluate("document.getElementById('mission-open').click()")
        self.wait("document.getElementById('mission-dialog').open")
        self.browser.evaluate("document.getElementById('mission-form').requestSubmit()")
        self.wait("!document.getElementById('mission-review-panel').hidden")
        self.assertEqual(self.fixture["starts"], [])
        self.assertEqual(len(self.fixture["reviews"]), 1)
        limits = self.browser.evaluate("document.getElementById('mission-review-bounds').textContent")
        self.assertIn(str(sum(role['execution'] == 'model' for role in actors()) + 10) + " mission model turns", limits)
        self.assertIn("8 targeted contract repairs", limits)
        self.assertIn("2 independent review rounds", limits)
        self.assertFalse(self.browser.evaluate("document.getElementById('mission-review-repair-note').hidden"))
        self.assertFalse(self.browser.evaluate("Boolean(document.querySelector('#mission-review-panel img'))"))
        self.assertIn("<img", self.browser.evaluate("document.getElementById('mission-review-objective').textContent"))
        self.browser.evaluate("document.getElementById('mission-start').click(); document.getElementById('mission-start').click()")
        self.wait("!document.getElementById('mission-stop').hidden")
        self.assertEqual(self.fixture["starts"], ["11111111-1111-4111-8111-111111111111"])
        self.fixture["queued_intents"] = [{"id": "fixture-follow-up", "status": "queued"}]
        self.browser.evaluate("window.oiMissions.refresh()")
        self.wait("!document.getElementById('mission-queued').hidden")
        self.assertIn("approved scope stays fixed", self.browser.evaluate("document.getElementById('mission-queued').textContent"))
        self.assertFalse(self.browser.evaluate("document.getElementById('prompt').disabled"))
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.browser.errors, [])

    def test_http_only_setup_configures_worker_route_without_native_login(self):
        self.ledger.set("onboarding", "{}")
        self.browser.evaluate("document.getElementById('setup-open').click()")
        self.wait("document.getElementById('setup-dialog').open")
        self.browser.evaluate("""(() => {
          const provider=document.getElementById('setup-provider');
          provider.value='compatible'; provider.dispatchEvent(new Event('change'));
          document.getElementById('setup-model').value='ui-fixture-model';
          document.getElementById('setup-endpoint').value='http://127.0.0.1:12456/v1';
          document.getElementById('setup-key').value='synthetic-ui-fixture-key';
          document.getElementById('setup-form').requestSubmit();
        })()""")
        self.wait("!document.getElementById('setup-review').hidden")
        private = json.loads((self.ledger.directory / "worker-routes.private.json").read_text())
        self.assertEqual(private[0]["provider"], "compatible")
        self.assertEqual(private[0]["model"], "ui-fixture-model")
        self.assertEqual(private[0]["key"], "synthetic-ui-fixture-key")
        self.assertEqual(self.browser.evaluate("document.getElementById('setup-key').value"), "")
        self.assertNotIn("synthetic-ui-fixture-key", self.browser.evaluate("document.body.innerText"))
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.browser.errors, [])

    def test_change_bounds_refines_the_chat_proposal_without_replacing_its_origin(self):
        self.fixture["latest"] = {
            "id": "11111111-1111-4111-8111-111111111111", "workflow": "interface_change",
            "objective": "Use cyan and magenta in this chat", "acceptance": ["Show both requested accents"],
            "source_message": 42, "status": "reviewed", "approved": False,
            "bounds": {"max_seconds": 300, "max_agents": 2, "host_facts": False, "priority": "normal", "adaptive": True},
            "progress": {"completed": 0, "total": 0, "actual_model_calls": 0}, "steps": []}
        self.browser.evaluate("window.oiMissions.refresh()")
        self.wait("document.getElementById('mission-open').textContent === 'Review proposal'")
        self.browser.evaluate("document.getElementById('mission-open').click()")
        self.wait("document.getElementById('mission-dialog').open")
        self.browser.evaluate("document.getElementById('mission-edit').click()")
        self.assertEqual(self.browser.evaluate("document.getElementById('mission-objective').value"), "Use cyan and magenta in this chat")
        self.assertEqual(self.browser.evaluate("document.getElementById('mission-seconds').value"), "5")
        self.assertFalse(self.browser.evaluate("document.getElementById('mission-host-facts').checked"))
        self.assertEqual(self.browser.evaluate("document.getElementById('mission-priority').value"), "normal")
        self.assertTrue(self.browser.evaluate("document.getElementById('mission-adaptive').checked"))
        self.browser.evaluate("document.getElementById('mission-seconds').value='2'; document.getElementById('mission-agents').value='1';document.getElementById('mission-priority').value='background';document.getElementById('mission-adaptive').checked=false; document.getElementById('mission-form').requestSubmit()")
        self.wait("!document.getElementById('mission-review-panel').hidden && document.getElementById('mission-review-bounds').textContent.includes('2 minutes')")
        self.assertEqual(self.fixture["reviews"], [])
        self.assertEqual(self.fixture["refines"], [{"id": "11111111-1111-4111-8111-111111111111", "bounds": {"max_seconds": 120, "max_agents": 1, "host_facts": False, "priority": "background", "adaptive": False}}])
        self.assertEqual(self.fixture["latest"]["source_message"], 42)
        self.assertEqual(self.fixture["latest"]["bounds"]["priority"], "background")
        self.assertIs(self.fixture["latest"]["bounds"]["adaptive"], False)
        self.assertFalse(self.fixture["latest"]["approved"])
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.browser.errors, [])

    def probe_fixture(self):
        return {"id": "11111111-1111-4111-8111-111111111111", "workflow": "capacity_probe", "handler": "capacity_probe",
                "objective": "Measure selected existing routes without deployment", "acceptance": ["Retain bounded request receipts"],
                "source_message": 42, "status": "reviewed", "approved": False, "writes": [],
                "bounds": {"max_seconds": 180, "max_agents": 1, "max_turns": 2, "host_facts": False,
                           "priority": "normal", "adaptive": True, "route_ids": ["default"]},
                "probe": {"count": 2, "route_ids": ["default"]},
                "provider_routes": {"routes": [
                    {"id": "default", "provider": "compatible", "model": "frozen/alpha", "effort": "low", "max_concurrency": 1,
                     "endpoint": "http://private-probe-endpoint-canary.invalid/v1", "key": "private-probe-key-canary"},
                    {"id": "independent-review", "provider": "codex", "model": "frozen/beta", "effort": "high", "max_concurrency": 2},
                    {"id": "unused", "provider": "codex", "model": "excluded-frozen-model", "effort": "high", "max_concurrency": 8}]},
                "progress": {"completed": 0, "total": 2, "actual_model_calls": 0}, "steps": []}

    def test_probe_review_shows_only_selected_frozen_models_and_blank_reset_keeps_chat_origin(self):
        self.fixture["latest"] = self.probe_fixture()
        draft = 'Keep this unsent routing question'
        self.browser.evaluate("document.getElementById('prompt').value=" + json.dumps(draft) + ";document.getElementById('prompt').dispatchEvent(new Event('input'));window.oiMissions.refresh()")
        self.wait("document.getElementById('mission-open').textContent === 'Review proposal'")
        self.browser.evaluate("document.getElementById('mission-open').click()")
        self.wait("document.getElementById('mission-dialog').open && !document.getElementById('mission-review-panel').hidden")
        routes = self.browser.evaluate("document.getElementById('mission-review-routes').textContent")
        self.assertIn('default', routes)
        self.assertIn('frozen/alpha', routes)
        self.assertIn('route cap 1', routes)
        self.assertIn('up to 2 checks', routes)
        for hidden in ('frozen/beta', 'excluded-frozen-model', 'private-probe-endpoint-canary', 'private-probe-key-canary'):
            self.assertNotIn(hidden, routes)
        self.assertTrue(self.browser.evaluate("document.getElementById('mission-form').hidden"))
        self.assertNotIn('no model calls', self.browser.evaluate("document.getElementById('mission-review-scope').textContent"))
        self.assertIn('at most 2 small inference checks', self.browser.evaluate("document.getElementById('mission-review-scope').textContent"))
        self.assertEqual(self.fixture['starts'], [])
        self.browser.evaluate("document.getElementById('mission-edit').click();document.getElementById('mission-probe-routes').value='';document.getElementById('mission-form').requestSubmit()")
        self.wait("!document.getElementById('mission-review-panel').hidden && document.getElementById('mission-review-routes').textContent.includes('frozen/beta')")
        self.assertEqual(self.fixture['reviews'], [])
        self.assertEqual(self.fixture['refines'][0]['bounds']['route_ids'], ['default', 'independent-review'])
        self.assertEqual(self.fixture['latest']['source_message'], 42)
        self.assertFalse(self.fixture['latest']['approved'])
        self.assertNotIn('excluded-frozen-model', self.browser.evaluate("document.getElementById('mission-review-routes').textContent"))
        self.assertEqual(self.browser.evaluate("document.getElementById('prompt').value"), draft)
        self.browser.call('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
        self.assertFalse(self.browser.evaluate('document.documentElement.scrollWidth > innerWidth'))
        self.assertFalse(self.browser.evaluate("document.getElementById('mission-dialog').scrollWidth > document.getElementById('mission-dialog').clientWidth"))
        self.screenshot('capacity-probe-frozen-review-phone.png')
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.browser.errors, [])

    def test_probe_missing_frozen_route_blocks_approval_and_capacity_is_not_labeled_running_inference(self):
        mission = self.probe_fixture()
        mission['provider_routes'] = {'routes': []}
        mission['progress']['active'] = 1  # Occupied/possibly quarantined admission, not known physical execution.
        self.fixture['latest'] = mission
        self.browser.evaluate('window.oiMissions.refresh()')
        self.wait("document.getElementById('mission-counts').textContent.includes('1 occupied request slot')")
        self.assertNotIn('running', self.browser.evaluate("document.getElementById('mission-counts').textContent"))
        self.browser.evaluate("document.getElementById('mission-open').click()")
        self.wait("document.getElementById('mission-dialog').open")
        self.assertTrue(self.browser.evaluate("document.getElementById('mission-start').disabled"))
        self.assertIn('Frozen route details are unavailable', self.browser.evaluate("document.getElementById('mission-review-routes').textContent"))
        self.browser.evaluate("document.getElementById('mission-start').click()")
        self.assertEqual(self.fixture['starts'], [])
        self.assertIsNone(self.director.rpc)
        self.assertEqual(self.browser.errors, [])

    def test_unsent_draft_survives_refresh_and_release_notice_uses_receipt(self):
        draft = "Keep this exact unsent question while I inspect the new live revision."
        self.browser.evaluate("document.getElementById('prompt').value=" + json.dumps(draft) +
                              "; document.getElementById('prompt').dispatchEvent(new Event('input'))")
        self.browser.evaluate("window.__oldMissionDocument=true")
        self.browser.call("Page.reload")
        self.wait("window.__oldMissionDocument === undefined && Boolean(window.oiMissions)")
        self.assertEqual(self.browser.evaluate("document.getElementById('prompt').value"), draft)
        self.browser.evaluate("""(() => {
          const actual=window.fetch;
          window.fetch=(url,...rest)=>String(url).includes('/api/release')
            ? Promise.resolve(new Response(JSON.stringify({ready:true,sha:'1111111111111111111111111111111111111111'}),{headers:{'Content-Type':'application/json'}}))
            : actual(url,...rest);
        })()""")
        self.wait("!document.getElementById('release-notice').hidden")
        self.assertIn("11111111", self.browser.evaluate("document.getElementById('release-description').textContent"))
        self.assertEqual(self.ledger.snapshot()["messages"], [])
        self.assertEqual(self.browser.errors, [])
