"""Real ledger/archive operations over controlled lane observations; no providers."""

import copy
import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.operations import operation_registry
from orchestration_interface.organization import actors
from orchestration_interface.provenance import check_archive, seal_archive
from orchestration_interface.runbooks import (
    DEFAULT_RUNBOOK, active_run_ids, execute_runbook, runbook_catalog, validate_runbook,
)
from test_missions import MissionFixture


def catalog_contracts():
    """Controlled contract data, not model or runtime qualification evidence."""
    return {role["id"]: {
        'responsibility': [role['purpose']], 'inputs': ['The sourced test observation.'],
        'outputs': ['A scoped attributed finding.'],
        'procedure': ['Compare the approved current revision with the supplied observation.'],
        'bounds': ['Read workspace context only; no service, inference or deployment action.'],
        'independent_check': [role['independent_check_role_id']],
        'escalation': ['Ask the owner to approve any next work.'],
        'evidence': ['fixture-observation']} for role in actors()}


class RunbookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "workspace"
        self.project.mkdir()
        self.ledger = Ledger(self.root / "state")
        self.sha = "a" * 40
        self.archive_id = str(uuid.uuid4())
        self.archive = self.ledger.directory / "archive"
        self.archive.mkdir()
        (self.archive / "report.private.json").write_text('{"observed":"real retained test record"}')
        (self.archive / "example.md").write_text("# Retained operational example\n")
        self.seal = seal_archive(self.archive)
        self.ledger.set("mission_archive:" + self.archive_id, json.dumps(self.seal))
        contracts = catalog_contracts()
        self.ledger.set("accepted_team_plan", json.dumps({"schema_version": 1, "mission_id": self.archive_id,
                                                         "contracts": contracts}))
        self.ledger.set("effective_agent_contracts", json.dumps(contracts))
        self.ledger.add_message("user", "Operational baseline security should retain original evidence.")
        self.ledger.add_message("assistant", "Operational baseline security has a candidate observation, not policy.")
        self.calls = []
        self.lanes = [{"name": name, "sha": self.sha, "status": "running", "healthy": True}
                      for name in ("rapid-dev", "rapid-test", "stage", "live")]
        owner = self
        class Workspace:
            ledger = self.ledger
            director = SimpleNamespace(project=self.project)
            origin = "http://127.0.0.1:1"
            def environment_board(self, origin):
                owner.calls.append("environments")
                return {"source": str(owner.project), "qualification_sha": owner.sha,
                        "lanes": copy.deepcopy(owner.lanes)}
        class Missions:
            def source_health(self):
                owner.calls.append("archives")
                checked = check_archive(owner.archive, owner.seal)
                return {"valid": checked["valid"], "checked_count": 1,
                        "archives": [{"mission_id": owner.archive_id, **checked}]}
        self.ws = Workspace()
        self.ws.missions = Missions()
        self.records = []

    def tearDown(self):
        self.temp.cleanup()

    def item(self, **extra):
        return {"id": str(uuid.uuid4()), "approved": True, "writes": [],
                "objective": "Operational baseline security", "base_sha": self.sha,
                "bounds": {"scope": "workspace", "max_seconds": 30, "max_agents": 1,
                           "automatic_retries": 0}, **extra}

    def run_book(self, item=None, cancel=None, callback=None, seconds=10):
        return execute_runbook(self.ws, item or self.item(), time.monotonic() + seconds,
                               cancel or threading.Event(), callback or self.records.append)

    def test_real_primary_sources_archive_baseline_and_receipts(self):
        result = self.run_book()
        self.assertEqual(result["status"], "completed")
        self.assertEqual([s["step_id"] for s in result["steps"]], [s["id"] for s in DEFAULT_RUNBOOK["steps"]])
        self.assertEqual(self.calls, ["environments", "archives"])
        self.assertEqual(result["model_calls"], 0)
        self.assertEqual(result["deployments"], 0)
        self.assertEqual(result["proposals"], [])
        self.assertEqual(len(self.records), 27)
        self.assertTrue(result["experience_candidates"])
        self.assertTrue(all(x["adopted_as_policy"] is False for x in result["experience_candidates"]))
        for record in result["steps"]:
            self.assertTrue(record["receipt"]["local_execution_confirmed"])
            self.assertFalse(record["receipt"]["provider_request_attempted"])
            self.assertFalse(record["receipt"]["model_turn"])
            self.assertTrue(record["receipt"]["resource_bindings"])
            self.assertEqual(record["receipt"]["task_id"], result["run_id"] + ":" + record["step_id"])
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operation_step_events").fetchone()[0], 27)
            with self.assertRaises(Exception):
                db.execute("DELETE FROM operation_step_events")
        self.assertFalse(active_run_ids(self.ledger))

    def test_missing_original_blocks_cached_reuse_and_only_proposes_diagnostic(self):
        held = self.root / "held-report.json"
        report = self.archive / "report.private.json"
        report.rename(held)
        try:
            result = self.run_book()
        finally:
            held.rename(report)
        self.assertEqual(result["status"], "needs_attention")
        retrieval = next(x for x in result["steps"] if x["step_id"] == "retrieval")["output"]["data"]
        self.assertEqual(retrieval["state"], "blocked_missing_original")
        self.assertEqual(result["experience_candidates"], [])
        self.assertEqual(result["proposals"][0]["kind"], "owner_diagnostic_request")
        self.assertFalse(result["proposals"][0]["execution_available"])
        self.assertIsNone(result["proposals"][0]["workflow"])
        self.assertEqual(self.run_book()["status"], "completed")

    def test_drift_has_exact_source_references_and_no_repair_execution(self):
        self.lanes[1]["sha"] = "b" * 40
        result = self.run_book()
        self.assertEqual(result["status"], "needs_attention")
        self.assertEqual(result["findings"][0]["id"], "revision_drift:rapid-test")
        self.assertTrue(result["findings"][0]["source_ids"])
        self.assertEqual(result["proposals"][0]["workflow"], "environment_check")
        self.assertFalse(result["proposals"][0]["execution_started"])
        self.assertEqual(self.calls, ["environments", "archives"])

    def test_missing_baseline_proposes_assembly_without_starting_models(self):
        self.ledger.set("accepted_team_plan", "{}")
        result = self.run_book()
        self.assertEqual(result["status"], "needs_attention")
        self.assertEqual(result["proposals"][0]["workflow"], "assemble_environment")
        self.assertTrue(result["proposals"][0]["approval_required"])
        self.assertEqual(result["model_calls"], 0)

    def test_registry_does_not_confuse_configuration_code_and_qualification(self):
        self.ledger.set("operation_configuration", json.dumps({"remote.deploy": {"enabled": True}}))
        before = {x["id"]: x for x in operation_registry(self.ws)["operations"]}
        self.assertTrue(before["workspace.inspect"]["implemented"])
        self.assertTrue(before["workspace.inspect"]["configured"])
        self.assertFalse(before["workspace.inspect"]["qualified"])
        self.assertFalse(before["remote.deploy"]["implemented"])
        self.assertTrue(before["remote.deploy"]["configured"])
        self.assertFalse(before["remote.deploy"]["qualified"])
        self.run_book()
        after = {x["id"]: x for x in operation_registry(self.ws)["operations"]}
        self.assertTrue(after["workspace.inspect"]["qualified"])
        self.assertIn("One recorded local execution", after["workspace.inspect"]["qualification"]["scope"])
        self.assertFalse(after["remote.deploy"]["qualified"])

    def test_typed_dag_rejects_unknown_cycles_missing_inputs_and_commands(self):
        for change in ["cycle", "unknown", "write", "parameters", "missing_dependency"]:
            book = copy.deepcopy(DEFAULT_RUNBOOK)
            if change == "cycle": book["steps"][0]["needs"] = ["report"]
            if change == "unknown": book["steps"][0]["operation"] = "remote.deploy"
            if change == "write": book["writes"] = ["service.restart"]
            if change == "parameters": book["steps"][0]["parameters"] = {"command": "do anything"}
            if change == "missing_dependency": book["steps"][4]["needs"] = ["workspace"]
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_runbook(book)
        self.assertEqual(self.calls, [])

    def test_topological_order_is_deterministic_and_step_ids_are_not_executors(self):
        book = copy.deepcopy(DEFAULT_RUNBOOK)
        book["steps"] = list(reversed(book["steps"]))
        names = {step["id"]: "custom_" + step["id"] for step in book["steps"]}
        for step in book["steps"]:
            step["id"] = names[step["id"]]
            step["needs"] = [names[key] for key in step["needs"]]
        checked = validate_runbook(book)
        seen = set()
        for step in checked["steps"]:
            self.assertTrue(set(step["needs"]) <= seen)
            seen.add(step["id"])
        result = self.run_book(self.item(runbook=book))
        self.assertEqual(result["status"], "completed")

    def test_completed_replay_returns_durable_report_without_adapter_calls(self):
        item = self.item()
        first = self.run_book(item)
        self.calls.clear(); self.records.clear()
        repeated = self.run_book(item)
        self.assertTrue(repeated["reused"])
        self.assertEqual(first["source_ids"], repeated["source_ids"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.records, [])
        altered = copy.deepcopy(item); altered["bounds"]["max_agents"] = 2
        with self.assertRaises(ValueError): self.run_book(altered)
        replacement = self.root / "another-workspace"; replacement.mkdir()
        self.ws.director.project = replacement
        with self.assertRaises(ValueError): self.run_book(item)

    def test_interrupted_claim_is_uncertain_and_never_replayed(self):
        item = self.item()
        original = self.ws.environment_board
        def interrupted(origin):
            original(origin)
            raise KeyboardInterrupt("Controlled process interruption")
        self.ws.environment_board = interrupted
        with self.assertRaises(KeyboardInterrupt): self.run_book(item)
        self.assertFalse(active_run_ids(self.ledger))
        self.ws.environment_board = original
        self.calls.clear()
        result = self.run_book(item)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(self.calls, [])
        self.assertEqual(next(x for x in result["steps"] if x["step_id"] == "environments")["status"], "uncertain")
        self.assertEqual(next(x for x in result["steps"] if x["step_id"] == "workspace")["status"], "completed")

    def test_failure_and_cancellation_propagate_without_later_reads(self):
        self.ws.environment_board = lambda origin: (_ for _ in ()).throw(OSError("Controlled read failure"))
        result = self.run_book()
        self.assertEqual(result["status"], "needs_attention")
        self.assertEqual(self.calls, [])
        self.assertEqual(next(x for x in result["steps"] if x["step_id"] == "archives")["status"], "blocked")
        stop = threading.Event(); stop.set()
        result = self.run_book(cancel=stop)
        self.assertEqual(result["status"], "stopped")
        self.assertTrue(all(not x["receipt"]["local_execution_confirmed"] for x in result["steps"]))

    def test_expired_operation_cannot_turn_into_a_completed_run(self):
        original = self.ws.environment_board
        clock = [100.0]
        def slow(origin):
            clock[0] = 120.0
            return original(origin)
        self.ws.environment_board = slow
        with patch('orchestration_interface.runbooks.time.monotonic', side_effect=lambda: clock[0]):
            result = self.run_book(seconds=10)
        self.assertEqual(result["status"], "stopped")
        self.assertIn("environments", self.calls)
        self.assertNotIn("archives", self.calls)

    def test_simultaneous_invocation_has_one_owner_and_one_set_of_reads(self):
        item = self.item()
        entered, release = threading.Event(), threading.Event()
        original = self.ws.environment_board
        def blocked(origin):
            entered.set(); release.wait(2)
            return original(origin)
        self.ws.environment_board = blocked
        first = []
        thread = threading.Thread(target=lambda: first.append(self.run_book(item)))
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(active_run_ids(self.ledger), {item["id"]})
            second = self.run_book(item)
            self.assertEqual(second["status"], "in_progress")
            self.assertTrue(second["reused"])
        finally:
            release.set(); thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(first[0]["status"], "completed")
        self.assertEqual(self.calls, ["environments", "archives"])
        self.assertFalse(active_run_ids(self.ledger))

    def test_plan_mutation_during_review_is_diagnostic_not_a_new_baseline(self):
        original = self.ws.environment_board
        def changed(origin):
            value = original(origin)
            self.ledger.set("accepted_team_plan", "{}")
            return value
        self.ws.environment_board = changed
        result = self.run_book()
        self.assertEqual(result["status"], "needs_attention")
        self.assertIn("baseline_changed_during_review", {x["id"] for x in result["findings"]})
        self.assertEqual(result["proposals"][0]["kind"], "owner_diagnostic_request")

    def test_lost_callback_after_claim_cannot_implicitly_replay_the_step(self):
        item = self.item()
        def unavailable(_record):
            raise RuntimeError("Controlled journal sink unavailable")
        with self.assertRaises(RuntimeError): self.run_book(item, callback=unavailable)
        self.assertEqual(self.calls, [])
        recovered = self.run_book(item)
        self.assertEqual(recovered["status"], "uncertain")
        self.assertEqual(self.calls, [])

    def test_unapproved_or_mutating_scope_never_starts_a_read(self):
        for extra in [{"approved": False}, {"writes": ["unknown"]}, {"runbook": {}}, {"runbook": None}]:
            with self.assertRaises(ValueError): self.run_book(self.item(**extra))
        self.assertEqual(self.calls, [])
        self.assertEqual(len(runbook_catalog(self.ws)["runbooks"]), 1)

    def test_operational_mission_without_frozen_graph_requires_a_new_review(self):
        with self.assertRaisesRegex(ValueError, "no frozen runbook"):
            self.run_book(self.item(handler="operational_review"))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.records, [])

    def test_nonstring_operation_is_a_schema_error_not_a_controller_crash(self):
        for operation in ([], {}, 1, None):
            book = copy.deepcopy(DEFAULT_RUNBOOK)
            book['steps'][0]['operation'] = operation
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                validate_runbook(book)


class MissionRunbookIntegrationTests(MissionFixture):
    """Real controller, Git and sealed files with explicitly controlled lane data."""

    def baseline(self):
        item = self.proposal(objective='Controlled retained operating baseline fixture')
        item.update(approved=True, approved_at=time.time(), deadline_at=time.time() + 120,
                    status='completed')
        self.missions._save(item)
        archive = self.missions.directory / item['id'] / 'archive'
        archive.mkdir(parents=True)
        (archive / 'report.private.json').write_text(json.dumps({
            'fixture': 'Controlled original record; not a deployment or inference claim', 'mission': item}))
        (archive / 'example.md').write_text('# Controlled original operating example\n')
        self.ledger.set('mission_archive:' + item['id'], json.dumps(seal_archive(archive)))
        self.ledger.record('fixture.baseline.retained', item['id'], {'runtime_qualified': False})
        contracts = catalog_contracts()
        self.ledger.set('accepted_team_plan', json.dumps({'schema_version': 1,
                         'mission_id': item['id'], 'contracts': contracts}))
        self.ledger.set('effective_agent_contracts', json.dumps(contracts))
        return item, archive

    def operating_review(self, objective):
        with patch.object(self.missions.providers, 'run', side_effect=AssertionError('No inference allowed')) as inference, \
             patch.object(self.missions, '_deploy', side_effect=AssertionError('No deployment allowed')) as deploy:
            item = self.proposal(workflow='operational_review', objective=objective,
                                 bounds={'max_seconds': 60, 'max_agents': 1, 'host_facts': False})
            self.missions.start(item['id'])
            self.missions.worker.join(8)
            self.assertFalse(self.missions.worker.is_alive())
            result = self.missions.get(item['id'])
            self.assertEqual(inference.call_count, 0)
            self.assertEqual(deploy.call_count, 0)
        with self.ledger.connect() as db:
            records = [json.loads(row[0]) for row in db.execute(
                'SELECT data FROM mission_records WHERE mission_id=? ORDER BY id', (item['id'],))]
        return result, records

    def test_controller_executes_nine_steps_and_seals_a_zero_inference_report(self):
        self.baseline()
        result, records = self.operating_review('Inspect the controlled current baseline')
        self.assertEqual(result['status'], 'completed', result['error'])
        self.assertFalse(result['attention_required'])
        self.assertEqual(result['operation_report']['status'], 'completed')
        complete = [r for r in records if r['status'] == 'completed']
        self.assertEqual(len(complete), 9)
        self.assertEqual({r['step_id'] for r in complete}, {s['id'] for s in DEFAULT_RUNBOOK['steps']})
        self.assertTrue(all(r['receipt']['executor'] == 'controller' and not r['receipt']['model_turn'] for r in complete))
        self.assertEqual(result['progress']['actual_model_calls'], 0)
        self.assertIsNone(result['candidate'])
        self.assertIsNone(result['release'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.sha)
        self.assertTrue(result['archive']['manifest_sha256'])

    def test_controller_drift_and_original_loss_recover_without_repair_or_replay(self):
        _, archive = self.baseline()
        self.board['lanes'][1]['sha'] = 'b' * 40
        drift, _ = self.operating_review('Observe controlled lane drift')
        self.assertEqual(drift['status'], 'completed', drift['error'])
        self.assertTrue(drift['attention_required'])
        self.assertIn('revision_drift:rapid-test', {f['id'] for f in drift['operation_report']['findings']})
        self.board['lanes'][1]['sha'] = self.sha
        report, held = archive / 'report.private.json', archive.parent / 'held-report.json'
        identity = report.stat().st_ino
        report.rename(held)
        try:
            missing, _ = self.operating_review('Diagnose unavailable original operating evidence')
            self.assertEqual(missing['status'], 'completed', missing['error'])
            self.assertTrue(missing['attention_required'])
            self.assertEqual(missing['operation_report']['proposals'][0]['kind'], 'owner_diagnostic_request')
        finally:
            held.rename(report)
        self.assertEqual(report.stat().st_ino, identity)
        recovered, _ = self.operating_review('Verify restored controlled source evidence')
        self.assertEqual(recovered['status'], 'completed', recovered['error'])
        self.assertFalse(recovered['attention_required'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.sha)

    def test_knowledge_sources_keep_their_state_scope_and_original_binding(self):
        from orchestration_interface import knowledge
        from orchestration_interface.operations import OperationContext, _primary_source

        original, archive = self.baseline()
        experience = knowledge.record_experience(self.ledger, original)
        lesson = knowledge.propose_lesson(self.ledger, experience['id'], 'Retain original operational evidence',
                                          limits=['Controlled test scope only; no inference or deployment qualification'])
        context = OperationContext(self.ws, {}, DEFAULT_RUNBOOK, {})
        for source in (experience, lesson):
            checked = _primary_source(context, source['id'])
            self.assertEqual(checked['sha256'], source['sha256'])
            self.assertEqual(checked['scope'], source['scope'])
        report, held = archive / 'report.private.json', archive.parent / 'knowledge-held-report.json'
        report.rename(held)
        try:
            self.assertIsNone(_primary_source(context, lesson['id']))
            self.assertIsNone(_primary_source(context, experience['id']))
        finally:
            held.rename(report)
        checked = _primary_source(context, lesson['id'])
        self.assertEqual(checked['state'], 'invalidated')
        self.assertEqual(checked['scope'], lesson['scope'])


if __name__ == "__main__":
    unittest.main()
