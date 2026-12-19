import threading
import time
import unittest

from orchestration_interface.assessment import assemble_contracts, repair_contracts
from orchestration_interface.organization import CONTRACT_FIELDS, actors
from orchestration_interface.provider_workers import WorkerFailure


class AssessmentTests(unittest.TestCase):
    def setUp(self):
        self.evidence = [{'id': 'host-observed', 'data': {'python': '3.14', 'live': 'healthy'}}]
        self.calls = []
        self.records = []
        owner = self

        class Workers:
            def run(self, role, task, cancel, deadline):
                owner.calls.append((role['id'], task))
                contract = {
                    'responsibility': [role['purpose']],
                    'inputs': ['The host-observed controller observation.'],
                    'outputs': ['A bounded operating contract and source-linked finding.'],
                    'procedure': ['Compare the observed Python version and live health with the role responsibility.'],
                    'bounds': ['Use supplied observations only; host writes remain controller-owned.'],
                    'independent_check': [role['independent_check_role_id']],
                    'escalation': ['Escalate unknown capability grants to the human owner.'],
                    'evidence': ['host-observed']}
                return {'output': {'role_id': role['id'], 'contract': contract,
                                  'finding': {'summary': 'The supplied Python runtime and live health are observed but not sustained-load proof.',
                                              'evidence': ['host-observed'],
                                              'proposed_check': 'Read the controller health endpoint and compare its exact version and release hash.'}},
                        'receipt': {'role_id': role['id'], 'provider': 'unit-test', 'inference_verified': True}}
        self.workers = Workers()

    def test_every_catalog_seat_gets_a_distinct_assignment_with_no_false_human_turn(self):
        roster = actors()
        contracts = assemble_contracts(roster, self.evidence, {'concurrency': 3}, self.workers,
                                       threading.Event(), time.monotonic() + 10, self.records.append)
        self.assertEqual(set(contracts), {role['id'] for role in roster})
        self.assertEqual(len(self.calls), sum(role['execution'] == 'model' for role in roster))
        self.assertEqual(len(self.records), len(roster) + len(self.calls))
        assigned = [r for r in self.records if r['status'] == 'assigned']
        self.assertEqual(len(assigned), len(self.calls))
        self.assertTrue(all(not r['receipt']['inference_verified'] and
                            not r['receipt']['provider_request_attempted'] for r in assigned))
        self.assertEqual(len([r for r in self.records if r['status'] == 'completed']), len(roster))
        self.assertFalse(next(r for r in self.records if r['role_id'] == 'owner')['receipt']['model_turn'])
        self.assertFalse(next(r for r in self.records if r['role_id'] == 'assessor')['receipt']['model_turn'])
        owner = next(role for role in roster if role['id'] == 'owner')
        self.assertEqual(owner['execution'], 'human')
        self.assertEqual(contracts['owner']['independent_check'], [owner['independent_check_role_id']])
        self.assertIn('only audits the recorded scope/approval receipt evidence against policy',
                      contracts['owner']['procedure'][0])
        self.assertIn('cannot validate, authorize, reject, revoke or replace human approval',
                      contracts['owner']['bounds'][0])
        self.assertIn('failed controller checks may still hold release', contracts['owner']['bounds'][0])
        self.assertEqual(len({call[0] for call in self.calls}), len(self.calls))
        phases = [task['phase'] for _, task in self.calls]
        for _, task in self.calls:
            self.assertIn('1500 UTF-8 bytes', task['instructions'])
            self.assertEqual(set(task['output_schema']['properties']['contract']['required']), set(CONTRACT_FIELDS))
        manager_count = sum(role['kind'] == 'manager' for role in roster)
        self.assertEqual(phases[:manager_count], ['managers'] * manager_count)
        self.assertIn('independent_review', phases)
        reviewer_tasks = [task for _, task in self.calls if task['phase'] == 'independent_review']
        self.assertTrue(any(task['peer_contracts'] for task in reviewer_tasks))
        for task in reviewer_tasks:
            for peer in task['peer_contracts']:
                self.assertEqual(set(peer['contract']), set(CONTRACT_FIELDS))
                self.assertTrue(peer['contract']['inputs'])
                self.assertTrue(peer['contract']['outputs'])
                self.assertIn('finding_summary_complete', peer)

    def test_slow_peer_does_not_block_slot_reuse_inside_a_phase(self):
        original = self.workers.run
        gate = threading.Event()
        first_batch = threading.Barrier(12, timeout=4)
        lock = threading.Lock()
        starts = []

        def controlled(role, task, cancel, deadline):
            if task["phase"] == "managers":
                with lock:
                    starts.append(role["id"])
                    index = len(starts)
                if index <= 12:
                    first_batch.wait()
                if index == 1:
                    self.assertTrue(gate.wait(4), "An idle slot should start the thirteenth manager")
                if index == 13:
                    gate.set()
            return original(role, task, cancel, deadline)

        self.workers.run = controlled
        roster = actors()
        contracts = assemble_contracts(roster, self.evidence, {"max_agents": 12}, self.workers,
                                       threading.Event(), time.monotonic() + 10, self.records.append)
        self.assertEqual(len(contracts), len(roster))
        self.assertEqual(len(starts), len(set(starts)))

    def test_failure_preserves_receipts_and_does_not_replay_or_run_later_waves(self):
        calls = self.calls
        original = self.workers.run
        def fail(role, task, cancel, deadline):
            if role['id'] == 'manager.execution':
                calls.append((role['id'], task))
                raise RuntimeError('Unit-test provider failure')
            return original(role, task, cancel, deadline)
        self.workers.run = fail
        with self.assertRaises(RuntimeError):
            assemble_contracts(actors(), self.evidence, {'concurrency': 1}, self.workers,
                               threading.Event(), time.monotonic() + 10, self.records.append)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.records[-1]['status'], 'failed')

    def test_fabricated_evidence_never_enters_contracts(self):
        original = self.workers.run
        def fabricate(*args):
            output = original(*args)
            output['output']['contract']['evidence'] = ['invented-source']
            return output
        self.workers.run = fabricate
        with self.assertRaises(RuntimeError):
            assemble_contracts(actors(), self.evidence, {'concurrency': 1}, self.workers,
                               threading.Event(), time.monotonic() + 10, self.records.append)
        self.assertEqual(len(self.calls), 1)

    def test_invalid_catalog_is_rejected_before_any_model_turn(self):
        roster = actors()
        roster[0] = {**roster[0], 'independent_check_role_id': 'unknown'}
        with self.assertRaises(ValueError):
            assemble_contracts(roster, self.evidence, {'concurrency': 2}, self.workers,
                               threading.Event(), time.monotonic() + 5, self.records.append)
        self.assertEqual(self.calls, [])

    def initial_contracts(self):
        contracts = assemble_contracts(actors(), self.evidence, {'concurrency': 3}, self.workers,
                                       threading.Event(), time.monotonic() + 10, self.records.append)
        self.calls.clear()
        self.records.clear()
        return contracts

    def test_semantic_repairs_are_new_bounded_assignments_and_preserve_originals(self):
        contracts = self.initial_contracts()
        original_contracts = copy.deepcopy(contracts)
        original_run = self.workers.run
        def correct(role, task, cancel, deadline):
            result = original_run(role, task, cancel, deadline)
            result['output']['contract']['procedure'] = ['Resolve the current approved candidate and compare its evidence through the controller.']
            return result
        self.workers.run = correct
        selected = ['manager.environments', 'backend.implementer']
        issues = ['The selected role procedure must resolve the current approved candidate instead of hardcoding a dated baseline.']
        corrected = repair_contracts(selected, actors(), contracts, issues, self.evidence, {'max_agents': 3},
                                     self.workers, threading.Event(), time.monotonic() + 10, self.records.append,
                                     candidate={'sha': 'a' * 40, 'repository': '/private/should-not-enter-model-context'})
        self.assertEqual(contracts, original_contracts)
        self.assertEqual(set(corrected), set(contracts))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.records), 4)
        self.assertTrue(all(record['phase'] == 'repair' for record in self.records))
        for key, task in self.calls:
            self.assertEqual(task['phase'], 'repair')
            self.assertEqual(task['recorded_review_issues'], issues)
            self.assertEqual(task['prior_operating_contract'], original_contracts[key])
            expected = hashlib.sha256(json.dumps(original_contracts[key], sort_keys=True).encode()).hexdigest()
            self.assertEqual(task['prior_contract_sha256'], expected)
            self.assertNotIn('repository', task['current_candidate_context'])
        for key in set(contracts) - set(selected):
            self.assertEqual(corrected[key], contracts[key])
        self.assertTrue(all(record['changed'] for record in self.records if record['status'] == 'completed'))

    def test_repair_rejects_unknown_roles_and_budget_expansion_before_dispatch(self):
        contracts = self.initial_contracts()
        for selected in [['unknown'], ['owner'], ['backend.implementer'] * 2,
                         [role['id'] for role in actors() if role['execution'] == 'model'][:9]]:
            with self.assertRaises(ValueError):
                repair_contracts(selected, actors(), contracts, ['A recorded semantic defect.'], self.evidence,
                                 {'max_agents': 3}, self.workers, threading.Event(), time.monotonic() + 10,
                                 self.records.append)
        self.assertEqual(self.calls, [])

    def test_uncertain_repair_is_not_replayed_or_applied(self):
        contracts = self.initial_contracts()
        original = copy.deepcopy(contracts)
        def uncertain(role, task, cancel, deadline):
            self.calls.append((role['id'], task))
            raise WorkerFailure('Outcome uncertain', {'status': 'uncertain', 'provider_request_attempted': True,
                                                      'provider': 'unit-test', 'id': 'one-submission'})
        self.workers.run = uncertain
        with self.assertRaises(RuntimeError):
            repair_contracts(['backend.implementer', 'environments.implementer'], actors(), contracts,
                             ['Use the current candidate.'], self.evidence, {'max_agents': 1},
                             self.workers, threading.Event(), time.monotonic() + 10, self.records.append)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(contracts, original)
        self.assertEqual(self.records[-1]['receipt']['status'], 'uncertain')
        self.assertEqual(self.records[-1]['receipt']['id'], 'one-submission')

    def test_semantic_repair_cannot_fabricate_evidence_or_change_checker(self):
        contracts = self.initial_contracts()
        original = copy.deepcopy(contracts)
        original_run = self.workers.run
        def fabricate(role, task, cancel, deadline):
            result = original_run(role, task, cancel, deadline)
            result['output']['contract']['evidence'] = ['invented-evidence']
            return result
        self.workers.run = fabricate
        with self.assertRaises(RuntimeError):
            repair_contracts(['backend.implementer'], actors(), contracts, ['Use recorded evidence.'],
                             self.evidence, {'max_agents': 1}, self.workers, threading.Event(),
                             time.monotonic() + 10, self.records.append)
        self.assertEqual(contracts, original)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.records[-1]['status'], 'failed')

    def test_repair_findings_may_cite_supplied_controller_proof_but_contracts_keep_original_sources(self):
        contracts = self.initial_contracts()
        evidence = self.evidence + [{'id': 'controller-proof', 'data': {'coverage_verified': True}}]
        issue = {'role_ids': ['backend.implementer'], 'field': 'procedure',
                 'message': 'The procedure must resolve the currently approved candidate.',
                 'evidence': ['controller-proof']}
        original_run = self.workers.run
        def correct(role, task, cancel, deadline):
            result = original_run(role, task, cancel, deadline)
            result['output']['finding']['evidence'] = ['controller-proof']
            return result
        self.workers.run = correct
        repaired = repair_contracts(['backend.implementer'], actors(), contracts, [issue], evidence,
                                    {'max_agents': 1}, self.workers, threading.Event(),
                                    time.monotonic() + 10, self.records.append,
                                    contract_evidence_ids={'host-observed'})
        self.assertEqual(repaired['backend.implementer']['evidence'], ['host-observed'])
        task = self.calls[0][1]
        fields = task['output_schema']['properties']
        self.assertEqual(fields['contract']['properties']['evidence']['items']['enum'], ['host-observed'])
        self.assertIn('controller-proof', fields['finding']['properties']['evidence']['items']['enum'])
        self.assertEqual(task['recorded_review_issues'], [issue])
        self.assertEqual(self.records[-1]['finding']['evidence'], ['controller-proof'])

    def test_global_or_unsupported_typed_issue_cannot_become_a_role_repair(self):
        contracts = self.initial_contracts()
        issue = {'role_ids': [], 'field': 'global', 'message': 'Global authority remains unknown.',
                 'evidence': ['host-observed']}
        with self.assertRaises(ValueError):
            repair_contracts(['backend.implementer'], actors(), contracts, [issue], self.evidence,
                             {'max_agents': 1}, self.workers, threading.Event(),
                             time.monotonic() + 10, self.records.append)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
import copy
import hashlib
import json
