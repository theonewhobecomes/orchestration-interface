import hashlib
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.provider_workers import (
    MAX_ASSIGNMENT_BYTES, ProviderWorkers, WorkerFailure, assignment_bytes,
)


class ProviderWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.temp.name) / 'state')
        self.workers = ProviderWorkers(self.ledger)
        self.calls = []
        self.release = threading.Event()
        self.mode = 'normal'
        self.http_lock = threading.RLock()
        self.active_by_team = {}
        self.peak_by_team = {}
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.calls.append(('GET', self.path))
                self.respond({'data': [{'id': 'tiny-model'}]})

            def respond(self, body, status=200):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except BrokenPipeError:
                    pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                owner.calls.append(('POST', body))
                team = json.loads(body['messages'][1]['content'])['role'].get('team_id', 'shared')
                with owner.http_lock:
                    owner.active_by_team[team] = owner.active_by_team.get(team, 0) + 1
                    owner.peak_by_team[team] = max(owner.peak_by_team.get(team, 0), owner.active_by_team[team])
                try:
                    if owner.mode == 'wait':
                        owner.release.wait(2)
                finally:
                    with owner.http_lock:
                        owner.active_by_team[team] -= 1
                if owner.mode == 'error':
                    self.respond({'error': self.headers.get('Authorization')}, status=402)
                elif owner.mode == 'redirect':
                    self.send_response(307)
                    self.send_header('Location', owner.url + '/leaked')
                    self.end_headers()
                else:
                    self.respond({'id': 'local-test-1', 'model': body['model'],
                                  'choices': [{'message': {'content': json.dumps({'answer': 'evidence-linked'})}}],
                                  'usage': {'prompt_tokens': 7, 'completion_tokens': 3}})

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = 'http://127.0.0.1:' + str(self.server.server_port) + '/v1'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.temp.cleanup()

    def configure(self, **kwargs):
        return self.workers.configure([{'id': 'local', 'provider': 'local', 'model': 'tiny-model',
                                       'endpoint': self.url, 'key': 'credential-canary', **kwargs}])

    def test_http_turn_and_catalog_have_distinct_evidence_and_no_secret_leak(self):
        config = self.configure()
        self.assertNotIn('credential-canary', json.dumps(config))
        self.assertNotIn(self.url, json.dumps(config))
        self.assertEqual(self.calls, [])
        self.assertFalse(self.workers.observe()['routes'][0]['inference_verified'])
        self.assertEqual(len(self.calls), 1)
        result = self.workers.run({'id': 'frontend.builder', 'team_id': 'frontend'},
            {'objective': 'Inspect supplied evidence', 'output_schema': {'type': 'object',
                'required': ['answer'], 'additionalProperties': False,
                'properties': {'answer': {'type': 'string'}}}}, threading.Event(), time.monotonic() + 5)
        self.assertEqual(result['output']['answer'], 'evidence-linked')
        self.assertTrue(result['receipt']['inference_verified'])
        self.assertTrue(result['receipt']['provider_request_attempted'])
        self.assertEqual(result['receipt']['usage']['prompt_tokens'], 7)
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn('credential-canary', json.dumps(self.ledger.receipts()))

    def test_explicit_routes_and_private_changes_are_frozen_by_revision(self):
        config = self.configure()
        revision = config['revision']
        self.configure(key='another-private-key')
        self.assertNotEqual(self.workers.configuration()['revision'], revision)
        routes = self.workers.configure([
            {'id': 'default', 'provider': 'codex', 'model': 'gpt-6-luna'},
            {'id': 'frontend', 'provider': 'local', 'model': 'tiny-model',
             'endpoint': self.url, 'team_ids': ['frontend']},
            {'id': 'checker', 'provider': 'codex', 'model': 'gpt-6.1-sol',
             'effort': 'high', 'role_ids': ['frontend.verifier']}])
        self.assertEqual(self.workers._select({'id': 'frontend.verifier', 'team_id': 'frontend'})['id'], 'checker')
        self.assertEqual(self.workers._select({'id': 'frontend.builder', 'team_id': 'frontend'})['id'], 'frontend')
        with self.assertRaises(ValueError):
            self.workers._select({'id': 'frontend.builder'}, 'missing')
        self.assertEqual(len(routes['routes']), 3)

    def test_fresh_native_defaults_use_qualified_explicit_review_route_and_keep_saved_policy(self):
        config = self.workers.configuration()
        self.assertEqual(len(config['routes']), 2)
        self.assertEqual(config['default_routes'][1]['model'], 'gpt-6.1-sol')
        reviewer = {'id': 'verification.adversarial_reviewer', 'team_id': 'verification'}
        self.assertEqual(self.workers._select(reviewer)['effort'], 'high')
        self.assertEqual(self.workers._select({'id': 'backend.implementer', 'team_id': 'backend'})['model'], 'gpt-6-luna')
        self.workers.configure([{'id': 'owner-choice', 'provider': 'codex', 'model': 'gpt-6-luna'}])
        self.assertEqual(len(self.workers.configuration()['routes']), 1)
        self.assertEqual(ProviderWorkers(self.ledger)._select(reviewer)['id'], 'owner-choice')

    def test_native_authentication_is_not_inferred_from_http_fields(self):
        config = self.workers.configuration()
        route = config['routes'][0]
        self.assertTrue(config['configuration_only'])
        self.assertEqual(route['connection_state'], 'not_checked')
        self.assertEqual(route['authentication_kind'], 'existing_local_codex_account')
        self.assertEqual(route['key_requirement'], 'not_used')
        self.assertFalse(route['requires_http_endpoint'])
        self.assertFalse(route['key_available'])
        class RPC:
            def __init__(self, *args, **kwargs):
                pass
            def request(self, method, *args, **kwargs):
                if method != 'account/read':
                    raise AssertionError('No model turn should be started')
                return {'account': {'type': 'unit-test'}}
            def models(self, **kwargs):
                return [{'model': 'gpt-6-luna', 'supportedReasoningEfforts': [{'reasoningEffort': 'low'}]}]
            def close(self, **kwargs):
                pass
        with patch('orchestration_interface.provider_workers.CodexRPC', RPC):
            health = self.workers.observe()
            observed = health['routes'][0]
        self.assertTrue(observed['authentication_verified'])
        self.assertEqual(observed['connection_state'], 'catalog_verified')
        self.assertEqual(observed['status'], 'connected')
        self.assertFalse(observed['inference_verified'])
        self.assertEqual(health['routes'][1]['model'], 'gpt-6.1-sol')
        self.assertEqual(health['routes'][1]['status'], 'unavailable')
        self.assertEqual(self.workers._select({'id': 'verification.adversarial_reviewer',
                                             'team_id': 'verification'})['model'], 'gpt-6.1-sol')
        self.assertEqual(health['model_turns'], 0)

    def test_cancellation_never_replays_http_or_uses_late_reply(self):
        self.configure()
        self.mode = 'wait'
        stop = threading.Event()
        threading.Timer(.08, stop.set).start()
        with self.assertRaises(WorkerFailure) as caught:
            self.workers.run({'id': 'builder'}, {}, stop, time.monotonic() + 4)
        self.assertEqual(caught.exception.receipt['status'], 'uncertain')
        self.assertEqual(len(self.calls), 1)
        self.release.set()
        time.sleep(.05)
        self.assertEqual(len(self.calls), 1)

    def test_error_bodies_and_redirects_never_expose_credentials_or_replay(self):
        self.configure()
        for mode in ['error', 'redirect']:
            self.mode = mode
            with self.assertRaises(WorkerFailure) as caught:
                self.workers.run({'id': 'builder'}, {}, threading.Event(), time.monotonic() + 4)
            self.assertNotIn('credential-canary', str(caught.exception))
            self.assertEqual(caught.exception.receipt['status'], 'failed' if mode == 'error' else 'uncertain')
        self.assertEqual(len(self.calls), 2)

    def test_unapproved_endpoint_and_schema_or_route_change_are_rejected(self):
        for endpoint in ['http://example.com/v1', 'file:///private/v1', 'https://key@example.com/v1',
                         self.url + '?key=secret']:
            with self.assertRaises(ValueError):
                self.workers.configure([{'id': 'bad', 'provider': 'compatible', 'model': 'x', 'endpoint': endpoint}])
        with self.assertRaises(ValueError):
            self.workers.configure([{'id': 'a', 'provider': 'codex', 'model': 'x'},
                                    {'id': 'b', 'provider': 'codex', 'model': 'x'}])
        self.configure()
        with self.assertRaises(WorkerFailure):
            self.workers.run({'id': 'builder'}, {'output_schema': {'type': 'object', 'required': ['absent']}},
                             threading.Event(), time.monotonic() + 4)
        self.assertEqual(len(self.calls), 1)

    def test_http_only_setup_observes_selected_workers_without_codex_authentication(self):
        from orchestration_interface.assembly import Assembly
        from orchestration_interface.projects import Workspace
        from orchestration_interface.runtime import Director
        from orchestration_interface.workflow import Workflow

        project = Path(self.temp.name) / 'workspace'
        project.mkdir()
        director = Director(self.ledger, project)
        workflow = Workflow(self.ledger, project)
        ws = Workspace(self.ledger, director, workflow, Assembly(self.ledger, project))
        try:
            director.configure_chat('compatible', model='tiny-model', key='credential-canary', endpoint=self.url)
            ws.missions.providers.configure([{'id': 'http', 'provider': 'local', 'model': 'tiny-model',
                                             'endpoint': self.url}])
            with patch('orchestration_interface.provider_workers.CodexRPC', side_effect=AssertionError('Unexpected Codex authentication')):
                evidence = ws.onboarding._connect()
                director.worker.join(2)
                self.assertEqual(director.snapshot()['status'], 'ready')
                self.assertEqual(evidence['workers']['routes'][0]['status'], 'connected')
                managers = ws.onboarding._managers()
            self.assertEqual(managers['registered'], 0)
            self.assertEqual(managers['configured'], 27)
            self.assertEqual(managers['legacy_manager_mail'], 'not_connected')
            self.assertTrue(managers['provider_neutral_workflow_routes'])
        finally:
            ws.close()
            workflow.close()
            director.close()

    def test_accepted_team_contract_is_used_by_subsequent_provider_turns_inside_current_grant(self):
        self.configure()
        contract = {'responsibility': ['Use source-linked evidence before advising a release.'],
                    'procedure': ['Compare the observed release with the approved candidate.']}
        self.ledger.set('accepted_team_plan', json.dumps({'mission_id': 'accepted-mission', 'schema_version': 1,
                                                       'contract_sha256': 'a' * 64}))
        self.ledger.set('effective_agent_contracts', json.dumps({'builder': contract}))
        original = {'objective': 'Inspect the supplied evidence', 'operating_boundaries': {'scope': 'workspace'}}
        self.workers.run({'id': 'builder'}, original, threading.Event(), time.monotonic() + 4)
        payload = next(item for method, item in self.calls if method == 'POST')
        task = json.loads(payload['messages'][1]['content'])['assignment']
        self.assertEqual(task['accepted_operating_contract']['mission_id'], 'accepted-mission')
        self.assertEqual(task['accepted_operating_contract']['contract'], contract)
        self.assertEqual(task['operating_boundaries'], original['operating_boundaries'])
        self.assertNotIn('owner_profile', task)
        self.assertNotIn('accepted_operating_contract', original)

    def test_explicit_owner_profile_survives_accepted_contract_deduplication(self):
        self.configure()
        contract = {'responsibility': ['Keep the accepted operating guidance.']}
        self.ledger.set('effective_agent_contracts', json.dumps({'builder': contract}))
        profile = {'name': 'Owner selected name', 'instructions': 'Preserve this explicit owner instruction.'}
        self.ledger.set('agent.profiles', json.dumps({'builder': profile}))
        self.workers.run({'id': 'builder'}, {}, threading.Event(), time.monotonic() + 4)
        payload = next(item for method, item in self.calls if method == 'POST')
        task = json.loads(payload['messages'][1]['content'])['assignment']
        self.assertEqual(task['owner_profile'], profile)
        self.assertEqual(task['accepted_operating_contract']['contract'], contract)

    def test_canonical_utf8_payload_and_receipt_hash_are_the_actual_http_assignment(self):
        self.configure()
        role = {'team_id': 'frontend', 'id': 'builder'}
        task = {'objective': 'é' * 90000, 'scope': 'workspace'}
        self.assertGreater(len(json.dumps(task).encode()), MAX_ASSIGNMENT_BYTES)
        result = self.workers.run(role, task, threading.Event(), time.monotonic() + 4)
        payload = next(item for method, item in self.calls if method == 'POST')
        text = payload['messages'][1]['content']
        actual = text.encode('utf-8')
        self.assertEqual(actual, assignment_bytes(role, task))
        self.assertEqual(json.loads(actual), {'role': role, 'assignment': task})
        self.assertEqual(assignment_bytes(role, task),
                         assignment_bytes({'id': 'builder', 'team_id': 'frontend'},
                                          {'scope': 'workspace', 'objective': task['objective']}))
        self.assertNotIn('\\u00e9', text)
        self.assertEqual(result['receipt']['task_sha256'], hashlib.sha256(actual).hexdigest())
        self.assertEqual(result['receipt']['assignment_bytes'], len(actual))
        self.assertEqual(result['receipt']['assignment_encoding'], 'canonical_json_utf8_v1')

    def test_complete_role_wrapper_is_bounded_before_any_provider_submission(self):
        self.configure()
        task = {'objective': 'x' * (MAX_ASSIGNMENT_BYTES - 100)}
        role = {'id': 'builder', 'purpose': 'z' * 500}
        self.assertLess(len(json.dumps(task).encode()), MAX_ASSIGNMENT_BYTES)
        self.assertGreater(len(assignment_bytes(role, task)), MAX_ASSIGNMENT_BYTES)
        with self.assertRaisesRegex(ValueError, 'context bound'):
            self.workers.run(role, task, threading.Event(), time.monotonic() + 4)
        self.assertEqual(self.calls, [])
        self.assertFalse(any(row['kind'].startswith('worker.turn.') for row in self.ledger.receipts()))

    def test_accepted_contract_and_explicit_profile_are_inside_the_assignment_bound(self):
        self.configure()
        role = {'id': 'builder'}
        task = {'objective': 'x' * (MAX_ASSIGNMENT_BYTES - 1600)}
        self.assertLess(len(assignment_bytes(role, task)), MAX_ASSIGNMENT_BYTES)
        self.ledger.set('effective_agent_contracts', json.dumps({
            'builder': {'responsibility': ['k' * 1200]}}))
        self.ledger.set('agent.profiles', json.dumps({
            'builder': {'name': 'Owner-selected builder', 'instructions': 'g' * 800}}))
        with self.assertRaisesRegex(ValueError, 'context bound'):
            self.workers.run(role, task, threading.Event(), time.monotonic() + 4)
        self.assertEqual(self.calls, [])

    def test_native_adapter_receives_the_same_canonical_assignment_as_its_receipt(self):
        sent = []
        class RPC:
            def __init__(self, executable, notify, **kwargs):
                self.notify = notify
            def models(self, **kwargs):
                return [{'model': 'gpt-6-luna', 'supportedReasoningEfforts': [{'reasoningEffort': 'low'}]}]
            def request(self, method, params, **kwargs):
                if method == 'account/read':
                    return {'account': {'type': 'controlled-fixture'}}
                if method == 'thread/start':
                    return {'thread': {'id': 'controlled-thread'}}
                if method == 'turn/start':
                    sent.append(params['input'][0]['text'].encode('utf-8'))
                    self.notify('item/agentMessage/delta', {'threadId': 'controlled-thread',
                                                          'delta': '{"answer":"controlled-native-reply"}'})
                    self.notify('turn/completed', {'threadId': 'controlled-thread',
                                                  'turn': {'id': 'controlled-turn', 'status': 'completed'}})
                    return {'turn': {'id': 'controlled-turn'}}
                raise AssertionError(method)
            def close(self, **kwargs):
                pass
        role, task = {'id': 'builder'}, {'objective': 'Read café evidence.', 'scope': 'workspace'}
        with patch('orchestration_interface.provider_workers.CodexRPC', RPC):
            result = self.workers.run(role, task, threading.Event(), time.monotonic() + 4)
        self.assertEqual(sent, [assignment_bytes(role, task)])
        self.assertEqual(result['receipt']['task_sha256'], hashlib.sha256(sent[0]).hexdigest())
        self.assertEqual(result['receipt']['assignment_bytes'], len(sent[0]))
        self.assertEqual(self.calls, [])

    def test_route_bounds_are_explicit_validated_and_part_of_the_review_revision(self):
        self.assertEqual(self.workers.configuration()['routes'][0]['max_concurrency'], 8)
        first = self.configure()
        self.assertEqual(first['routes'][0]['max_concurrency'], 1)
        second = self.configure(max_concurrency=2)
        self.assertEqual(second['routes'][0]['max_concurrency'], 2)
        self.assertNotEqual(first['revision'], second['revision'])
        for invalid in [0, 33, True, '2']:
            with self.assertRaises(ValueError):
                self.configure(max_concurrency=invalid)

    def test_same_http_route_serializes_without_spending_global_slots_while_waiting(self):
        from orchestration_interface.capacity import ModelSlots

        self.workers.configure([
            {'id': 'local', 'provider': 'local', 'model': 'tiny-model', 'endpoint': self.url,
             'max_concurrency': 1},
            {'id': 'other', 'provider': 'local', 'model': 'another-model', 'endpoint': self.url,
             'max_concurrency': 1, 'team_ids': ['other']}])
        slots = ModelSlots(3)
        self.workers.capacity = slots.admit
        self.mode = 'wait'
        stop = threading.Event()
        with slots.admit(time.monotonic() + 5, stop):
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(self.workers.run, {'id': 'shared' + str(i), 'team_id': 'shared'},
                                       {}, stop, time.monotonic() + 5) for i in range(3)]
                futures.append(pool.submit(self.workers.run, {'id': 'other', 'team_id': 'other'},
                                           {}, stop, time.monotonic() + 5))
                deadline = time.monotonic() + 2
                while len(self.calls) < 2 and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(slots.snapshot()['active'], 3)
                self.assertEqual(self.workers.route_slots['local'].snapshot()['active'], 1)
                self.release.set()
                for future in futures:
                    self.assertTrue(future.result()['receipt']['inference_verified'])
        self.assertEqual(self.peak_by_team['shared'], 1)
        self.assertEqual(self.peak_by_team['other'], 1)
        self.assertEqual(slots.snapshot()['peak'], 3)
        self.assertEqual(len(self.calls), 4)

    def test_cancelled_route_waiter_has_no_provider_attempt_receipt_or_replay(self):
        self.configure(max_concurrency=1)
        self.mode = 'wait'
        stop = threading.Event()
        errors = []
        def first():
            try:
                self.workers.run({'id': 'first'}, {}, threading.Event(), time.monotonic() + 4)
            except Exception as exc:
                errors.append(exc)
        thread = threading.Thread(target=first)
        thread.start()
        deadline = time.monotonic() + 2
        while not self.calls and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(len(self.calls), 1)
        with self.assertRaises(ValueError):
            self.configure(max_concurrency=2)
        threading.Timer(.05, stop.set).start()
        with self.assertRaises(RuntimeError):
            self.workers.run({'id': 'waiting'}, {}, stop, time.monotonic() + 3)
        self.assertEqual(len(self.calls), 1)
        with self.ledger.connect() as db:
            attempted = db.execute("SELECT count(*) FROM events WHERE kind='worker.turn.submitted' AND json_extract(payload,'$.role_id')='waiting'").fetchone()[0]
        self.assertEqual(attempted, 0)
        self.release.set()
        thread.join(3)
        self.assertEqual(errors, [])

    def test_main_http_chat_shares_matching_worker_route_before_global_admission(self):
        from orchestration_interface.capacity import ModelSlots

        self.configure(max_concurrency=1)
        slots = ModelSlots(3)
        self.workers.capacity = slots.admit
        self.mode = 'wait'
        errors = []
        def worker():
            try:
                self.workers.run({'id': 'worker', 'team_id': 'shared'}, {}, threading.Event(), time.monotonic() + 5)
            except Exception as exc:
                errors.append(exc)
        def chat(model, team):
            try:
                with self.workers.admit_chat('local', model, self.url + '/', time.monotonic() + 5, threading.Event()):
                    self.workers._http({'provider': 'local', 'endpoint': self.url, 'key': ''}, '/chat/completions',
                        {'model': model, 'messages': [{'role': 'system', 'content': 'Fixture'},
                         {'role': 'user', 'content': json.dumps({'role': {'id': 'chat', 'team_id': team}})}]}, 4)
            except Exception as exc:
                errors.append(exc)
        first = threading.Thread(target=worker)
        first.start()
        deadline = time.monotonic() + 2
        while not self.calls and time.monotonic() < deadline:
            time.sleep(.01)
        matching = threading.Thread(target=chat, args=('tiny-model', 'shared'))
        unrelated = threading.Thread(target=chat, args=('another-model', 'other'))
        matching.start()
        unrelated.start()
        deadline = time.monotonic() + 2
        while len(self.calls) < 2 and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(slots.snapshot()['active'], 2)
        self.release.set()
        for thread in (first, matching, unrelated):
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.peak_by_team['shared'], 1)
        self.assertLessEqual(slots.snapshot()['peak'], 3)
        self.assertEqual(len(self.calls), 3)
        with self.ledger.connect() as db:
            chat_attempts = db.execute("SELECT count(*) FROM events WHERE kind='worker.turn.submitted' AND json_extract(payload,'$.role_id')='chat'").fetchone()[0]
        self.assertEqual(chat_attempts, 0)

    def test_cancelled_main_chat_waiter_never_reaches_the_http_provider(self):
        self.configure(max_concurrency=1)
        self.mode = 'wait'
        errors = []
        def worker():
            try:
                self.workers.run({'id': 'first'}, {}, threading.Event(), time.monotonic() + 4)
            except Exception as exc:
                errors.append(exc)
        first = threading.Thread(target=worker)
        first.start()
        deadline = time.monotonic() + 2
        while not self.calls and time.monotonic() < deadline:
            time.sleep(.01)
        stop = threading.Event()
        threading.Timer(.05, stop.set).start()
        with self.assertRaises(RuntimeError):
            with self.workers.admit_chat('local', 'tiny-model', self.url, time.monotonic() + 3, stop):
                self.fail('A cancelled chat waiter must not obtain provider admission')
        self.assertEqual(len(self.calls), 1)
        self.release.set()
        first.join(3)
        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
import concurrent.futures
