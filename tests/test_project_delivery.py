import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError

from orchestration_interface.change import prepare
from orchestration_interface.delivery import Delivery, bind
from orchestration_interface.deploy import deploy
from orchestration_interface.ledger import Ledger
from orchestration_interface.memory import recall
from orchestration_interface.projects import Projects
from orchestration_interface.runtime import Director
from orchestration_interface.workflow import Workflow


class ProjectTests(unittest.TestCase):
    def test_isolation_reopen_and_graph_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, second = root / 'one', root / 'two'
            project.mkdir()
            second.mkdir()
            ledger = Ledger(root / 'state')
            director = Director(ledger, project)
            projects = Projects(ledger, director, Workflow(ledger, project, 'codex'))
            self.assertEqual(projects.register(str(project))['id'], 'home')
            other = projects.register(str(second))['id']
            self.assertEqual(projects.register(str(second))['id'], other)
            ledger.add_message('user', 'Keep the copper badge.')
            ledger.add_message('assistant', 'The copper badge will stay.')
            ledger.set('director_thread', 'first-provider-thread')
            child = projects.workspace(other)
            self.assertIsNone(child.director.thread_id)
            child.ledger.add_message('user', 'Keep the mint badge.')
            self.assertFalse(recall(child.ledger, 'copper')['matches'])
            proof = recall(ledger, 'copper')
            self.assertEqual(len(proof['matches']), 2)
            self.assertTrue(any(link['rel'] == 'answered_by' for m in proof['matches'] for link in m['links']))
            (ledger.directory / 'memory.sqlite3').unlink()
            self.assertEqual(recall(ledger, 'copper'), proof)
            self.assertFalse(projects.listing('home', ledger)['first_visit'])
            projects.close()
            reopened = Projects(ledger, Director(ledger, project), Workflow(ledger, project, 'codex'))
            self.assertEqual(reopened.home.director.thread_id, 'first-provider-thread')
            self.assertEqual(reopened.workspace(other).ledger.snapshot()['messages'][0]['text'], 'Keep the mint badge.')
            reopened.close()


class Service:
    def __init__(self):
        self.actor = 22
        self.sha = 'c' * 40
        self.approved = set()
        self.merged = False
        self.deployed = False
        self.status = 'success'
        self.writes = []
        self.rules = [{'name': 'main', 'push_access_levels': [{'access_level': 0}], 'allow_force_push': False}]

    def call(self, method, path, data=None):
        path = path.removeprefix('/projects/42')
        if method != 'GET':
            self.writes.append((method, path, data))
        if path == '/user':
            return {'id': self.actor}
        if not path:
            return {'id': 42, 'default_branch': 'main', 'only_allow_merge_if_pipeline_succeeds': True,
                    'allow_merge_on_skipped_pipeline': False}
        if path.startswith('/protected_branches?'):
            return self.rules
        if path == '/approvals':
            return {'reset_approvals_on_push': True, 'merge_requests_author_approval': False,
                    'disable_overriding_approvers_per_merge_request': True, 'merge_requests_disable_committers_approval': True}
        if path.endswith('/approval_state'):
            return {'rules': [{'approvals_required': 1}]}
        if path.endswith('/approvals'):
            return {'approvals_left': int(not self.approved), 'approved_by': [{'user': {'id': i}} for i in self.approved]}
        if path.endswith('/approve') and data['sha'] == self.sha:
            self.approved.add(self.actor)
            return {}
        if path.endswith('/merge') and data['sha'] == self.sha:
            self.merged = True
            return {}
        if path == '/merge_requests/7':
            return {'sha': self.sha, 'state': 'merged' if self.merged else 'opened', 'author': {'id': 11},
                    'draft': False, 'has_conflicts': False, 'target_project_id': 42, 'source_project_id': 42,
                    'target_branch': 'main', 'detailed_merge_status': 'mergeable', 'merge_commit_sha': 'd' * 40,
                    'head_pipeline': {'status': self.status, 'sha': self.sha, 'source': 'merge_request_event'}}
        if path.startswith('/deployments?'):
            return ([{'id': 4, 'ref': 'main', 'sha': 'd' * 40, 'environment': {'name': 'production'}}]
                    if self.deployed else [])
        raise AssertionError(path)


class DeliveryTests(unittest.TestCase):
    def test_publish_exact_files_and_recover_without_duplicate_writes(self):
        class BranchService(Service):
            base = 'a' * 40
            feature = None

            def call(self, method, path, data=None):
                route = path.removeprefix('/projects/42')
                if method == 'GET' and route.startswith('/repository/branches/'):
                    if route.endswith('/main'):
                        return {'commit': {'id': self.base}}
                    if self.feature is None:
                        raise HTTPError('fixture', 404, 'Missing', {}, None)
                    return {'commit': {'id': self.feature}}
                if method == 'GET' and route.startswith('/merge_requests?'):
                    return []
                if method == 'POST' and route in {'/repository/branches', '/repository/commits', '/merge_requests'}:
                    self.writes.append((method, route, data))
                    if route.endswith('/branches'):
                        self.feature = data['ref']
                        return {}
                    if route.endswith('/commits'):
                        self.feature = self.sha
                        return {'id': self.sha, 'parent_ids': [self.base]}
                    return {'iid': 7, 'web_url': 'https://gitlab.example.org/project/-/merge_requests/7'}
                return super().call(method, path, data)

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            bind(ledger, 'target', 'https://gitlab.example.org', 42, 'main')
            api = BranchService()
            worker = Delivery(ledger, 'target', api)
            file = {'path': 'src/theme.css', 'action': 'update', 'content': 'body { color: purple; }'}
            order = {'title': 'Use violet', 'base_sha': api.base, 'acceptance': ['Theme is violet'], 'files': [file]}
            with self.assertRaises(ValueError):
                prepare(ledger, 'target', {**order, 'files': [{**file, 'path': '../outside'}]})
            stale = prepare(ledger, 'target', {**order, 'base_sha': 'd' * 40})
            with self.assertRaises(ValueError):
                worker.publish(stale['id'])
            self.assertFalse(api.writes)
            saved = prepare(ledger, 'target', order)
            self.assertEqual(saved, prepare(ledger, 'target', order))
            result = worker.publish(saved['id'])
            self.assertEqual(result['observed_source_sha'], api.sha)
            self.assertEqual(worker.publish(saved['id']), result)
            self.assertEqual([w[1] for w in api.writes], ['/repository/branches','/repository/commits','/merge_requests'])
            self.assertEqual(api.writes[1][2]['actions'], [
                {'action': 'update', 'file_path': file['path'], 'content': file['content']}])

    def test_independent_release_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            bind(ledger, 'target', 'https://gitlab.example.org', 42, 'main')
            with self.assertRaises(ValueError):
                bind(ledger, 'system', 'https://gitlab.example.org', 42, 'main')
            api = Service()
            worker = Delivery(ledger, 'target', api)
            with self.assertRaises(ValueError):
                worker.decide('approve', 7, 'a' * 40)
            api.status = 'failed'
            with self.assertRaises(ValueError):
                worker.decide('approve', 7, api.sha)
            api.status = 'success'
            api.actor = 11
            with self.assertRaises(ValueError):
                Delivery(ledger, 'target', api).decide('approve', 7, api.sha)
            api.actor = 22
            worker.decide('approve', 7, api.sha)
            worker.decide('approve', 7, api.sha)
            self.assertEqual(len(api.writes), 1)
            with self.assertRaises(ValueError):
                worker.decide('merge', 7, api.sha)
            api.actor = 33
            merger = Delivery(ledger, 'target', api)
            merger.decide('merge', 7, api.sha)
            self.assertEqual(merger.status(7, api.sha)['state'], 'pending')
            api.deployed = True
            self.assertEqual(merger.status(7, api.sha)['passed'], 5)
            self.assertEqual(merger.status(7, api.sha)['state'], 'complete')
            events = ledger.receipts(subject='target:7:' + api.sha)
            self.assertEqual(sum(e['kind'] == 'delivery.complete' for e in events), 1)
            api.rules.append({'name': '*', 'push_access_levels': [{'access_level': 40}], 'allow_force_push': False})
            with self.assertRaises(ValueError):
                merger.protection()

    def test_protected_runner_activates_verifies_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / 'code'
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            def commit(label):
                (repo / 'revision').write_text(label)
                subprocess.run(['git','-C',str(repo),'add','revision'], check=True)
                subprocess.run(['git','-C',str(repo),'-c','user.name=test','-c','user.email=test@localhost',
                                'commit','-qm',label], check=True)
                return subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
            hooks = {'activate': 'printf "%s" "$OI_SHA" > current',
                     'health': 'test "$(cat current)" = "$OI_SHA" && test ! -f fail',
                     'rollback': 'printf "%s" "$OI_PREVIOUS_SHA" > current'}
            policy = {'state': str(root / 'state'), 'branch': 'main'}
            for name, body in hooks.items():
                path = root / name
                path.write_text('#!/bin/sh\nset -eu\n' + body + '\n')
                path.chmod(0o700)
                policy[name] = str(path)
            conf = root / 'binding.json'
            conf.write_text(json.dumps({'projects': {'42': policy}}))
            first = commit('one')
            env = {'CI_PROJECT_ID':'42','CI_COMMIT_SHA':first,'CI_COMMIT_REF_PROTECTED':'true',
                   'CI_PIPELINE_SOURCE':'push','CI_PROJECT_DIR':str(repo),'CI_COMMIT_BRANCH':'main'}
            self.assertEqual(deploy(conf, env)['state'], 'verified')
            with self.assertRaises(ValueError):
                deploy(conf, {**env, 'CI_COMMIT_REF_PROTECTED':'false'})
            (root / 'state/fail').touch()
            with self.assertRaises(subprocess.CalledProcessError):
                deploy(conf, {**env, 'CI_COMMIT_SHA':commit('two')})
            self.assertEqual((root / 'state/current').read_text(), first)


class LocalQualificationTests(unittest.TestCase):
    def test_reviewed_change_isolated_from_worktree_and_replay(self):
        from orchestration_interface.change import local_branch
        from orchestration_interface.readiness import _git
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "product"
            source.mkdir()
            ledger = Ledger(root / "state")
            _git(source, "init", "--template=", "--initial-branch=candidate")
            (source / "notes.md").write_text("old\n")
            _git(source, "add", "notes.md")
            _git(source, "commit", "-m", "Initial source")
            base = _git(source, "rev-parse", "HEAD").decode().strip()
            workflow = Workflow(ledger, root, "codex")
            proposal = workflow.assess({"workflow": "feature", "base_sha": base, "paths": ["notes.md"],
                                        "objective": "Update the note", "acceptance": ["New note text"]}, source=source)
            run = ledger.create_run(proposal)
            body = json.dumps({"title": "Update note", "files": [{"action": "update", "path": "notes.md", "content": "new\n"}],
                               "base_sha": base, "acceptance": proposal["acceptance"]}).encode()
            run = ledger.update_run(run["id"], status="completed", result={"review": {"passed": True}},
                                    artifacts=[{"name": "change.json", "sha256": hashlib.sha256(body).hexdigest()}])
            first = local_branch(ledger, source, run, body)
            self.assertEqual(first, local_branch(ledger, source, run, body))
            self.assertEqual(_git(source, "rev-parse", "HEAD").decode().strip(), base)
            self.assertEqual(_git(source, "show", first["sha"] + ":notes.md"), b"new\n")
            self.assertEqual((source / "notes.md").read_text(), "old\n")
            with self.assertRaisesRegex(ValueError, "no longer matches"):
                local_branch(ledger, source, run, body + b" ")
            with self.assertRaisesRegex(ValueError, "different repository"):
                local_branch(ledger, root, run, body)
            workflow.close()
