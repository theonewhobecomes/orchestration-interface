import io
import json
import os
from contextlib import redirect_stdout
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from orchestration_interface import installer
from orchestration_interface.ledger import Ledger
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server
from orchestration_interface.contracts import fleet_manifest
from orchestration_interface.seed import catalog, sources
import test_server


class OnboardingHTTPTests(unittest.TestCase):
    setUp = test_server.ServerTests.setUp
    tearDown = test_server.ServerTests.tearDown
    request = test_server.ServerTests.request
    headers = test_server.ServerTests.headers

    def test_read_only_first_visit_and_explicit_approval(self):
        status, body = self.request('GET', '/api/onboarding')
        self.assertEqual(status, 200)
        self.assertIsNone(json.loads(body)['run'])
        self.assertEqual(json.loads(body)['provider'], 'unconfigured')
        self.assertFalse(json.loads(body)['worker_routes_saved'])
        for route in ('/api/connect', '/api/onboarding/review', '/api/chat'):
            data = {'text': 'private text'} if route == '/api/chat' else {}
            status, body = self.request('POST', route, data, self.headers())
            self.assertEqual(status, 400, body)
            self.assertIn(b'Choose a chat provider', body)
        self.assertFalse(self.ledger.snapshot()['messages'])
        self.assertEqual(self.request('POST', '/api/onboarding/provider',
                                      {'provider': 'codex'}, self.headers())[0], 200)
        status, _ = self.request('POST', '/api/onboarding/review', {}, {'Content-Type': 'application/json'})
        self.assertEqual(status, 403)
        status, body = self.request('POST', '/api/onboarding/review', {}, self.headers())
        self.assertEqual(status, 200)
        plan = json.loads(body)
        self.assertFalse(plan['approved'])
        self.assertEqual(plan['limits']['native_turns'], 2)
        self.assertEqual(list(plan['steps']), ['connection','managers','rapid-dev','rapid-test','stage','live','team-check'])
        self.assertFalse((self.ledger.directory/'environment-source').exists())

    def test_local_setup_reviews_local_workers_and_keeps_custom_routes(self):
        url = f"http://127.0.0.1:{self.port}"
        args = ["setup", "--url", url, "--provider", "local", "--model", "chosen",
                "--endpoint", "http://127.0.0.1:11110/v1", "--key-env", "OI_TEST_PRIVATE"]
        output = io.StringIO()
        with redirect_stdout(output), patch.dict(os.environ, OI_TEST_PRIVATE="private-cli-canary"):
            self.assertEqual(installer.main(args), 0)
        self.assertNotIn("private-cli-canary", output.getvalue())
        plan = json.loads(output.getvalue().splitlines()[0])["setup_review"]
        self.assertFalse(plan["approved"])
        self.assertEqual(plan["provider"], "local")
        self.assertEqual([r["provider"] for r in plan["worker_routes"]["routes"]], ["local"])
        self.assertTrue(plan["worker_routes"]["routes"][0]["key_available"])
        second = io.StringIO()
        with redirect_stdout(second):
            self.assertEqual(installer.main(["setup", "--url", url, "--provider", "codex"]), 0)
        plan = json.loads(second.getvalue().splitlines()[0])["setup_review"]
        self.assertEqual(plan["provider"], "codex")
        self.assertEqual([r["provider"] for r in plan["worker_routes"]["routes"]], ["local"])

    def test_unselected_environment_model_stays_out_of_public_snapshot(self):
        with patch.dict(os.environ, FEATHERLESS_API_KEY="ambient-canary", FEATHERLESS_MODEL="ambient-model"):
            for route in ("/api/state", "/api/onboarding"):
                status, body = self.request("GET", route)
                self.assertEqual(status, 200)
                self.assertNotIn(b"ambient-", body)

    def test_provider_secret_and_import_never_exported_to_blueprint(self):
        status, body = self.request('POST', '/api/onboarding/provider',
            {'provider': 'featherless', 'model': 'example/model', 'key': 'credential-canary'}, self.headers())
        self.assertEqual(status, 200)
        canary = 'private-identity-' + str(uuid.uuid4())
        status, body = self.request('POST', '/api/onboarding/identity',
            {'name': 'Existing identity', 'context': canary}, self.headers())
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)['history_migrated'])
        _, public = self.request('GET', '/api/onboarding')
        self.assertNotIn(b'credential-canary', public)
        self.assertNotIn(canary.encode(), public)
        self.assertNotIn(canary.encode(), b''.join(sources().values()))


class SetupStateTests(unittest.TestCase):
    def setUp(self):
        from orchestration_interface.projects import Workspace
        from orchestration_interface.workflow import Workflow
        from orchestration_interface.assembly import Assembly
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root/'project'; self.project.mkdir()
        self.ledger = Ledger(self.root/'state')
        self.director = Director(self.ledger, self.project)
        self.director.configure_chat("codex")
        self.workflow = Workflow(self.ledger, self.project, 'codex')
        self.ws = Workspace(self.ledger, self.director, self.workflow, Assembly(self.ledger, self.project))
        self.setup = self.ws.onboarding

    def tearDown(self):
        self.ws.close(); self.workflow.close(); self.director.close(); self.temp.cleanup()

    def test_duplicate_start_is_idempotent_and_failure_preserves_steps(self):
        plan = self.setup.review()
        entered, release = threading.Event(), threading.Event()
        def blocked():
            entered.set(); release.wait(3); raise ValueError('Sign in first')
        with patch.object(self.setup, '_connect', side_effect=blocked) as connect:
            self.setup.start(plan['id'], 'http://127.0.0.1:12345')
            self.assertTrue(entered.wait(2))
            self.setup.start(plan['id'], 'http://127.0.0.1:12345')
            release.set(); self.setup.worker.join(3)
            self.assertEqual(connect.call_count, 1)
        run = self.setup.snapshot()['run']
        self.assertEqual(run['status'], 'needs_attention')
        self.assertEqual(run['steps']['live']['status'], 'pending')
        with patch.object(self.setup, '_connect') as connect:
            self.setup.start(plan['id'], 'http://127.0.0.1:12345')
            connect.assert_not_called()

    def test_failed_test_never_promotes_stage_or_live(self):
        plan = self.setup.review()
        reached = []
        def lane(name, origin):
            reached.append(name)
            if name == 'rapid-test':
                raise ValueError('Independent test failed')
            return {'sha': 'a'*40}
        with patch.object(self.setup, '_connect', return_value={}), patch.object(self.setup, '_managers', return_value={}), patch.object(self.setup, '_lane', side_effect=lane):
            self.setup.start(plan['id'], 'http://127.0.0.1:12345')
            self.setup.worker.join(3)
        self.assertEqual(reached, ['rapid-dev', 'rapid-test'])
        self.assertEqual(self.setup.snapshot()['run']['steps']['rapid-dev']['status'], 'verified')

    def test_changed_source_cannot_reuse_approval(self):
        plan = self.setup.review()
        with patch('orchestration_interface.onboarding.digest', return_value='changed'):
            with self.assertRaises(ValueError): self.setup.start(plan['id'], 'http://127.0.0.1:12345')

    def test_watch_deadline_never_slides_and_only_one_observer(self):
        with patch('orchestration_interface.onboarding.time.time', return_value=100):
            lease = self.setup.observer(seconds=100)
            with self.assertRaises(ValueError): self.setup.observer(seconds=100)
        with patch('orchestration_interface.onboarding.time.time', return_value=140):
            renewed = self.setup.observer(lease['id'])
            self.assertEqual(renewed['deadline_at'], 200)
        with patch('orchestration_interface.onboarding.time.time', return_value=185):
            self.assertEqual(self.setup.snapshot()['observer']['status'], 'disconnected')
            with self.assertRaises(ValueError): self.setup.observer(lease['id'])
        with patch('orchestration_interface.onboarding.time.time', return_value=201):
            self.assertEqual(self.setup.snapshot()['observer']['status'], 'expired')
            with self.assertRaises(ValueError): self.setup.observer(lease['id'])

    def test_expanded_roster_has_real_routes_and_independent_reviews(self):
        fleet = fleet_manifest()
        self.assertEqual(len(fleet['teams']), 27)
        self.assertEqual(len(catalog()['roles']), 88)
        aliases = {t['id'] for t in fleet['teams']}
        for team in fleet['teams']:
            self.assertIn(team['escalation_to'], aliases | {'owner'})
            self.assertIn(team['independent_review'], aliases)
            self.assertEqual(len(team['environment_lanes']), 4)
        self.assertEqual(len(self.ws.managers.roles), 27)
        self.assertTrue(all(self.ws.roster.validate(key)[0] for key in self.ws.roster.roles))


if __name__ == '__main__':
    unittest.main()
