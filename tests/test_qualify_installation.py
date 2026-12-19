import argparse
import copy
import hashlib
import json
import tempfile
import unittest
import zipfile
import tomllib
from pathlib import Path

from orchestration_interface.seed import DEVELOPMENT_FILES, PUBLIC_FILES, sources
from tools.qualify_installation import Qualification, TASKS, environment_identity, extract_verified, read_only_proof, validate_recipe


class CapacityProofTests(unittest.TestCase):
    def fixture(self):
        route = {"id": "selected", "provider": "local", "model": "controlled-proof-echo"}
        item = {"id": "controlled-proof-fixture", "workflow": "capacity_probe", "handler": "capacity_probe",
            "writes": [], "probe": {"route_ids": ["selected"], "count": 2},
            "provider_revision": "a" * 64, "provider_routes": {"revision": "a" * 64, "routes": [route]},
            "progress": {"actual_model_calls": 2, "completed": 2},
            "capacity_report": {"run_id": "controlled-proof-fixture", "status": "completed", "deployments": 0,
                "writes": [], "models_loaded_by_controller": False, "requested": 2, "completed": 2,
                "failed": 0, "uncertain": 0, "skipped": 0, "attempted_requests": 2, "requests": []}}
        records = []
        for index, role in enumerate(("manager.inference", "inference.investigator"), 1):
            nonce = str(index) * 32
            identity = {"role_id": role, "route_id": "selected", "nonce": nonce,
                        "task_id": item["id"] + ":capacity-probe:" + str(index) + ":" + nonce}
            receipt = {"id": "controlled-receipt-" + str(index), "provider": "local", "model": route["model"],
                "role_id": role, "route_id": "selected", "status": "completed", "provider_request_attempted": True,
                "inference_verified": True, "model_response_received": True, "generation_terminal_confirmed": True}
            output = {"role_id": role, "nonce": nonce, "acknowledged": "bounded_probe_acknowledged"}
            item["capacity_report"]["requests"].append({**identity, "index": index,
                "status": "completed", "receipt": copy.deepcopy(receipt), "output": copy.deepcopy(output)})
            records.extend([{**identity, "phase": "capacity_probe", "status": "assigned",
                "receipt": {"provider_request_attempted": False, "inference_verified": False}},
                {**identity, "phase": "capacity_probe", "status": "completed", "receipt": receipt, "output": output}])
        return item, records

    def test_success_requires_original_assignments_and_terminal_receipts_and_counts_nonzero_models(self):
        item, records = self.fixture()
        records.append({"phase": "scope", "status": "observed", "receipt": {"provider": "controller", "provider_request_attempted": False}})
        proof = read_only_proof(item, records)
        self.assertEqual((proof["model_calls"], proof["deployments"], proof["writes"]), (2, 0, []))
        self.assertEqual(proof["route_ids"], ["selected"])

    def test_changed_echo_route_receipt_terminal_evidence_and_totals_never_qualify(self):
        mutations = [
            lambda i: i["capacity_report"]["requests"][0]["output"].update(nonce="wrong"),
            lambda i: i["capacity_report"]["requests"][0]["output"].update(role_id="frontend.implementer"),
            lambda i: i["capacity_report"]["requests"][0]["receipt"].update(route_id="different"),
            lambda i: i["capacity_report"]["requests"][0]["receipt"].update(model="different"),
            lambda i: i["capacity_report"]["requests"][0]["receipt"].update(status="uncertain"),
            lambda i: i["capacity_report"]["requests"][0]["receipt"].update(physical_execution_unconfirmed=True),
            lambda i: i["capacity_report"]["requests"][0]["receipt"].update(provider_request_attempted=False),
            lambda i: i["capacity_report"]["requests"][0]["receipt"].update(model_response_received=False, generation_terminal_confirmed=False),
            lambda i: i["capacity_report"]["requests"][0].update(task_id="copied-from-another-task"),
            lambda i: i["capacity_report"].update(completed=1, failed=1),
            lambda i: i["capacity_report"].update(uncertain=1),
            lambda i: i["capacity_report"].update(skipped=1),
            lambda i: i["capacity_report"].update(models_loaded_by_controller=True),
            lambda i: i["capacity_report"].update(attempted_requests=1),
            lambda i: i["progress"].update(actual_model_calls=1),
            lambda i: i["progress"].update(completed=1),
            lambda i: i["provider_routes"].update(revision="changed"),
        ]
        for index, mutate in enumerate(mutations):
            item, records = self.fixture()
            mutate(item)
            with self.subTest(mutation=index), self.assertRaises(ValueError):
                read_only_proof(item, records)

    def test_missing_duplicated_changed_or_extra_failed_records_are_not_hidden_by_report(self):
        mutations = [lambda r: r.pop(0), lambda r: r.append(copy.deepcopy(r[-1])),
            lambda r: r[0].update(nonce="different"),
            lambda r: r[1]["receipt"].update(id="different"),
            lambda r: r[1]["output"].update(acknowledged="fabricated"),
            lambda r: r.append({"phase": "capacity_probe", "status": "uncertain", "receipt": {
                "id": "extra", "provider": "local", "provider_request_attempted": True}}),
            lambda r: r.append({"phase": "different", "status": "failed", "receipt": {
                "id": "extra", "provider": "local", "provider_request_attempted": True}})]
        for index, mutate in enumerate(mutations):
            item, records = self.fixture()
            mutate(records)
            with self.subTest(mutation=index), self.assertRaises(ValueError):
                read_only_proof(item, records)


class QualificationToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.args = argparse.Namespace(artifact_dir=self.root / 'qualification', resume=False,
            mission='assemble_environment', routes=None, chat_provider='codex', chat_model='',
            chat_endpoint='', chat_key_env='OI_CHAT_API_KEY', approve=False, prepare_only=False,
            task=None, seconds=1800, concurrency=3)
        self.qualification = Qualification(self.args)

    def tearDown(self):
        self.temp.cleanup()

    def package(self, entries):
        path = self.root / 'input.zip'
        manifest = {'files': {name: hashlib.sha256(body).hexdigest() for name, body in entries.items()}}
        with zipfile.ZipFile(path, 'w') as archive:
            for name, body in entries.items():
                archive.writestr('orchestration-interface/' + name, body)
            archive.writestr('orchestration-interface/BUILD-MANIFEST.json', json.dumps(manifest))
        return path

    def test_target_install_rebuilds_the_same_recipe(self):
        from unittest.mock import patch
        from orchestration_interface import seed
        original = sources()
        location = self.root / "target"
        prefix = Path("share/orchestration-interface/blueprint")
        for name, content in original.items():
            if not (name.startswith("orchestration_interface/") or name in DEVELOPMENT_FILES):
                continue
            path = location / name if name.startswith("orchestration_interface/") else location / prefix / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(content)
        with patch.object(seed, "PACKAGE", location / "orchestration_interface"), \
                patch("importlib.metadata.distribution") as distribution:
            distribution.return_value.files = []
            self.assertEqual(sources(), original)
            readme = location / prefix / "README.md"
            readme.unlink()
            readme.symlink_to(location / prefix / "AGENTS.md")
            with self.assertRaises(ValueError):
                sources()

    def test_source_hashes_are_checked_before_extraction(self):
        path = self.package({'README.md': b'read before running'})
        manifest = extract_verified(path, self.root / 'output')
        self.assertEqual((self.root / 'output/orchestration-interface/README.md').read_bytes(), b'read before running')
        self.assertEqual(len(manifest['files']), 1)
        with self.assertRaises(ValueError):
            extract_verified(path, self.root / 'output')

    def test_relative_imports_must_be_present_in_the_public_recipe(self):
        with self.assertRaisesRegex(ValueError, 'omits imported module: capacity'):
            validate_recipe({'orchestration_interface/projects.py': b'from .capacity import ModelSlots\n'})
        validate_recipe({'orchestration_interface/projects.py': b'from .capacity import ModelSlots\n',
                         'orchestration_interface/capacity.py': b'class ModelSlots: pass\n'})

    def test_public_recipe_and_wheel_include_operating_modules_assets_and_tests(self):
        files = sources()
        validate_recipe(files)
        for name in ('activity.py', 'knowledge.py', 'operations.py', 'runbooks.py',
                     'static/operating.js', 'static/operating.css'):
            self.assertIn(name, PUBLIC_FILES)
            self.assertIn('orchestration_interface/' + name, files)
        self.assertIn('tests/test_operating_ui.py', DEVELOPMENT_FILES)
        source_root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((source_root / 'pyproject.toml').read_text())
        wheel_files = {name for group in project['tool']['setuptools']['data-files'].values() for name in group}
        self.assertEqual(set(DEVELOPMENT_FILES), wheel_files)
        del files['orchestration_interface/static/operating.js']
        with self.assertRaisesRegex(ValueError, 'omits interface asset'):
            validate_recipe(files)

    def test_operational_review_is_available_in_both_harnesses(self):
        from tools.on_screen_qualification import TASKS as GUI_TASKS
        self.assertIn('operational_review', TASKS)
        self.assertEqual(set(TASKS), set(GUI_TASKS))

    def test_traversing_duplicate_and_mismatched_members_never_extract(self):
        path = self.package({'../escape': b'unsafe'})
        with self.assertRaises(ValueError):
            extract_verified(path, self.root / 'output')
        self.assertFalse((self.root / 'output').exists())
        self.assertFalse((self.root / 'escape').exists())
        path.unlink()
        path = self.package({'README.md': b'first'})
        with zipfile.ZipFile(path, 'a') as archive:
            archive.writestr('orchestration-interface/extra.py', b'unmanifested')
        with self.assertRaises(ValueError):
            extract_verified(path, self.root / 'output')
        self.assertFalse((self.root / 'output').exists())

    def test_uncertain_mutation_is_not_replayed(self):
        calls = []
        class Client:
            def request(self, endpoint, payload):
                calls.append(endpoint)
                raise TimeoutError('Lost acknowledgement')
        self.qualification.client = Client()
        with self.assertRaises(TimeoutError):
            self.qualification.mutate('start', '/api/missions/start', {'id': 'the-saved-id'})
        with self.assertRaises(ValueError):
            self.qualification.mutate('start', '/api/missions/start', {'id': 'the-saved-id'})
        self.assertEqual(calls, ['/api/missions/start'])

    def test_missing_chat_proposal_fails_without_manually_creating_one(self):
        calls = []
        class Client:
            def request(self, endpoint, payload=None):
                calls.append(endpoint)
                if endpoint == '/api/chat':
                    return {'accepted': True}
                if endpoint == '/api/state':
                    return {'director': {'status': 'ready'}, 'messages': [{'role': 'user', 'text': TASKS['assemble_environment']}]}
                if endpoint == '/api/missions':
                    return {'latest': None}
                raise AssertionError(endpoint)
        self.qualification.client = Client()
        with self.assertRaisesRegex(ValueError, 'no manual proposal bypass'):
            self.qualification.proposal()
        self.assertEqual(calls, ['/api/chat', '/api/state', '/api/missions'])

    def test_premature_ready_state_does_not_replay_chat_or_invent_a_proposal(self):
        calls = []
        state_reads = 0
        owner = self
        class Client:
            def request(self, endpoint, payload=None):
                nonlocal state_reads
                calls.append(endpoint)
                if endpoint == '/api/chat':
                    return {'accepted': True}
                if endpoint == '/api/state':
                    state_reads += 1
                    return {'director': {'status': 'ready'}, 'messages': [] if state_reads == 1 else
                            [{'role': 'user', 'text': TASKS['assemble_environment']}]}
                if endpoint == '/api/missions':
                    return {'latest': None if state_reads == 1 else {'id': 'proposal', 'workflow': 'assemble_environment',
                        'source_message': 1, 'bounds': {'max_seconds': owner.args.seconds, 'max_agents': owner.args.concurrency, 'host_facts': False}}}
                raise AssertionError(endpoint)
        self.qualification.client = Client()
        from unittest.mock import patch
        with patch('tools.qualify_installation.time.sleep'):
            self.assertEqual(self.qualification.proposal()['id'], 'proposal')
        self.assertEqual(calls.count('/api/chat'), 1)
        self.assertEqual(state_reads, 2)

    def test_http_setup_uses_the_same_exact_provider_without_native_workers(self):
        self.args.chat_provider = 'local'
        self.args.chat_model = 'fixture-local-model'
        self.args.chat_endpoint = 'http://127.0.0.1:12456/v1'
        calls = []
        class Client:
            def request(self, endpoint, payload=None):
                calls.append((endpoint, payload))
                return {'run': {'id': 'review', 'status': 'reviewed', 'approved': False}} if endpoint == '/api/onboarding' else {}
        self.qualification.client = Client()
        self.qualification.record['url'] = 'http://127.0.0.1:8765'
        self.assertFalse(self.qualification.setup())
        routes = next(payload['routes'] for endpoint, payload in calls if endpoint == '/api/missions/providers')
        self.assertEqual([(row['provider'], row['model'], row['endpoint']) for row in routes],
                         [('local', self.args.chat_model, self.args.chat_endpoint)])
        self.assertFalse(any(endpoint.endswith('/start') for endpoint, _ in calls))

    def test_operational_proof_accepts_diagnostics_without_claiming_a_release(self):
        receipt = {'provider': 'controller', 'model_turn': False, 'provider_request_attempted': False,
                   'inference_verified': False, 'local_execution_confirmed': True}
        item = {'id': 'operational-fixture', 'workflow': 'operational_review', 'writes': [], 'release': None,
                'progress': {'actual_model_calls': 0}, 'attention_required': True,
                'runbook': {'steps': [{'id': 'read', 'operation': 'workspace.inspect'}]},
                'operation_report': {'run_id': 'operational-fixture', 'status': 'needs_attention',
                    'model_calls': 0, 'deployments': 0, 'policy_changes': [], 'source_ids': ['operation:fixture'],
                    'steps': [{'step_id': 'read', 'operation': 'workspace.inspect', 'status': 'completed', 'receipt': receipt}]}}
        proof = read_only_proof(item, [{'receipt': receipt}])
        self.assertTrue(proof['attention_required'])
        self.assertEqual(proof['completed_steps'], ['read'])
        self.assertIsNone(proof['release'])
        for change in ({'release': {'sha': 'unexpected'}}, {'progress': {'actual_model_calls': 1}},
                       {'operation_report': {**item['operation_report'], 'steps': []}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                read_only_proof({**copy.deepcopy(item), **change}, [])
        with self.assertRaisesRegex(ValueError, 'provider attempt'):
            read_only_proof(item, [{'receipt': {'provider': 'codex', 'provider_request_attempted': True}}])

    def test_environment_pointer_comparison_does_not_confuse_health_with_deployment(self):
        board = {'lanes': [{'name': 'live', 'sha': 'same', 'healthy': True}]}
        changed_health = {'lanes': [{'name': 'live', 'sha': 'same', 'healthy': False}]}
        release = {'sha': 'same', 'manifest_sha256': 'manifest', 'published_at': 1}
        self.assertEqual(environment_identity(board, release), environment_identity(changed_health, release))
        self.assertNotEqual(environment_identity(board, release),
                            environment_identity({'lanes': [{'name': 'live', 'sha': 'new'}]}, release))

    def test_without_approval_setup_does_not_submit_model_work(self):
        calls = []
        class Client:
            def request(self, endpoint, payload=None):
                calls.append(endpoint)
                return {'run': {'id': 'review', 'status': 'reviewed', 'approved': False}} if endpoint == '/api/onboarding' else {}
        self.qualification.client = Client()
        self.qualification.record['url'] = 'http://127.0.0.1:8765'
        self.assertFalse(self.qualification.setup())
        self.assertNotIn('/api/onboarding/start', calls)
        self.assertNotIn('/api/chat', calls)
        self.assertNotIn('/api/missions/start', calls)


if __name__ == '__main__':
    unittest.main()
