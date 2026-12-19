"""Workflow lifecycle tests with real private state and controlled execution."""

import copy
import hashlib
import http.client
import json
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestration_interface.ledger import Ledger
from orchestration_interface.capacity import ModelSlots
from orchestration_interface.missions import Missions, canonical, recipes
from orchestration_interface.projects import Projects
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server


class MissionFixture(unittest.TestCase):
    """Use real Git identity/state; never call an inference provider in this fixture."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        subprocess.run(["git", "init", "-q", str(self.source)], check=True)
        (self.source / "fixture.txt").write_text("A controlled lifecycle fixture, not a deployed application.\n")
        self.git("add", ".")
        self.git("-c", "user.name=Lifecycle fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Initial fixture")
        self.sha = self.git("rev-parse", "HEAD").strip()
        self.ledger = Ledger(self.root / "private")
        self.board = {"source": str(self.source), "qualification_sha": self.sha,
                      "lanes": [{"name": name, "sha": self.sha, "status": "running", "healthy": True}
                                for name in ("rapid-dev", "rapid-test", "stage", "live")]}
        self.ws = SimpleNamespace(
            ledger=self.ledger,
            director=SimpleNamespace(project=self.source, executable="unused-fixture-codex"),
            origin="http://127.0.0.1:12345", url="http://127.0.0.1:12345/",
            environment_board=lambda *_args, **_kwargs: copy.deepcopy(self.board),
            live_frontend=SimpleNamespace(snapshot=lambda: {"sha": self.sha, "ready": True}),
            model_slots=ModelSlots(2),
        )
        self.missions = Missions(self.ws)
        self.ws.missions = self.missions
        self.addCleanup(self.missions.close)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.source), *args], text=True,
                                       stderr=subprocess.DEVNULL)

    def proposal(self, **changes):
        values = {"workflow": "environment_check", "objective": "Assess the florentine workspace baseline",
                  "bounds": {"max_seconds": 120, "max_agents": 2, "host_facts": False}}
        values.update(changes)
        return self.missions.review(**values)

    def approved_fixture(self):
        """Store a controlled approval record without claiming model/deployment work."""
        mission = self.proposal()
        mission.update(approved=True, approved_at=time.time(), deadline_at=time.time() + 120,
                       status="running")
        self.missions._save(mission)
        return mission


class InterfaceSelectorContextTests(MissionFixture):
    def interface_source(self, body, *, symlink=False):
        folder = self.source / "orchestration_interface" / "static"
        folder.mkdir(parents=True)
        (folder / "theme.css").write_text("/* Committed presentation fixture. */\n")
        if symlink:
            (folder / "index.html").symlink_to("../../fixture.txt")
        else:
            (folder / "index.html").write_bytes(body)
        self.git("add", ".")
        self.git("-c", "user.name=Lifecycle fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Committed interface selector fixture")
        self.sha = self.git("rev-parse", "HEAD").strip()
        self.board["qualification_sha"] = self.sha
        for lane in self.board["lanes"]:
            lane["sha"] = self.sha
        mission = self.proposal(workflow="interface_change", objective=
                                "Make Operations, workflow priority and parallel model turns easier to read")
        self.assertEqual(mission["progress"], {"completed": 0, "total": 2, "actual_model_calls": 0})
        mission.update(approved=True, approved_at=time.time(), deadline_at=time.time() + 120, status="running")
        self.missions._save(mission)
        return mission

    def test_both_css_tasks_use_bounded_committed_selectors_despite_working_copy_mutation(self):
        body = (Path(__file__).resolve().parents[1] / "orchestration_interface/static/index.html").read_bytes()
        self.assertGreater(len(body), 32000, "Exercise HTML larger than the ordinary read_base file bound")
        mission = self.interface_source(body)
        (self.source / "orchestration_interface/static/index.html").write_text(
            '<button id="fake-working-copy-control" class="private-runtime-token">Private body and token</button>')
        tasks = []
        css = "#performance-open{color:#111111}#mission-priority,#mission-agents{border-color:#222222}"
        def model(role, task, *_args, **_kwargs):
            tasks.append(copy.deepcopy(task))
            return {"output": {"content": css} if role["id"] == "builder" else {"passed": True, "issues": []},
                    "receipt": {"provider": "fixture", "model": "controlled-css-fixture", "submitted": True}}
        with patch.object(self.missions.providers, "run", side_effect=model):
            files = self.missions._interface(mission, time.monotonic() + 60)
        self.assertEqual(files, {"orchestration_interface/static/theme.css": css})
        self.assertEqual(len(tasks), 2)
        manifest = tasks[0]["selector_manifest"]
        self.assertEqual(manifest, tasks[1]["selector_manifest"])
        self.assertEqual((manifest["path"], manifest["base_sha"], manifest["sha256"], manifest["bytes"]),
                         ("orchestration_interface/static/index.html", self.sha, hashlib.sha256(body).hexdigest(), len(body)))
        self.assertTrue({"performance-open", "mission-priority", "mission-agents"} <= set(manifest["ids"]))
        self.assertTrue({"operations", "workflow-priority", "parallel-model-turn", "fake-working-copy-control"}.isdisjoint(manifest["ids"]))
        self.assertIn("composer", manifest["classes"])
        controls = manifest["controls"]
        self.assertEqual(controls["performance-open"], {"tag": "button", "label": "Operations"})
        self.assertEqual(controls["operating-open"], {"tag": "button", "label": "Experiences, lessons and runbooks"})
        self.assertEqual(controls["mission-priority"], {"tag": "select", "label": "Priority"})
        self.assertEqual(controls["mission-agents"], {"tag": "input", "input_type": "number", "label": "Parallel model turns"})
        self.assertEqual(controls["mission-adaptive"]["tag"], "input")
        self.assertEqual(controls["mission-adaptive"]["input_type"], "checkbox")
        self.assertTrue(controls["mission-adaptive"]["label"].startswith("Adapt concurrency within this cap"))
        self.assertTrue(all(len(row["label"]) <= 160 for row in controls.values()))
        self.assertLessEqual(len(canonical(manifest).encode()), 8192)
        self.assertEqual(manifest["truncated"], len(manifest["ids"]) < manifest["total_ids"] or
                         len(manifest["classes"]) < manifest["total_classes"])
        self.assertNotIn("private-runtime-token", canonical(manifest))
        self.assertNotIn("__OI_CSRF__", canonical(manifest))
        self.assertNotIn("<html", canonical(tasks))
        self.assertTrue(all("selector_manifest" in task["request"] for task in tasks))
        self.assertEqual(self.missions.get(mission["id"])["progress"],
                         {"completed": 2, "total": 2, "actual_model_calls": 2})

    def test_control_labels_resolve_for_wrapping_and_aria_without_options_or_scripts(self):
        body = ('''<html><button id="performance-open" aria-label="Operations"><span aria-hidden="true">icon</span>Open</button>
            <button id="operating-open">Experiences, <span>lessons and runbooks</span></button>
            <label for="mission-agents">Parallel <span>model turns</span><script>not-a-label-secret</script><style>not-a-style-label</style></label>
            <input id="mission-agents" type="number">
            <label>Priority<select id="mission-priority"><option>not-an-option-label</option></select></label>
            <label><input id="mission-adaptive" type="checkbox"><span>Adapt concurrency</span></label>
            <label for="mission-workflow">''' + "Long public workflow label " * 20 + '''</label><select id="mission-workflow"></select></html>''').encode()
        mission = self.interface_source(body)
        tasks = []
        def model(role, task, *_args, **_kwargs):
            tasks.append(copy.deepcopy(task))
            return {"output": {"content": "body{color:#111111}"} if role["id"] == "builder" else {"passed": True, "issues": []},
                    "receipt": {"provider": "fixture", "submitted": True}}
        with patch.object(self.missions.providers, "run", side_effect=model):
            self.missions._interface(mission, time.monotonic() + 60)
        manifest = tasks[0]["selector_manifest"]
        self.assertEqual(manifest, tasks[1]["selector_manifest"])
        controls = manifest["controls"]
        self.assertEqual(controls["performance-open"]["label"], "Operations")
        self.assertEqual(controls["operating-open"]["label"], "Experiences, lessons and runbooks")
        self.assertEqual(controls["mission-agents"]["label"], "Parallel model turns")
        self.assertEqual(controls["mission-priority"]["label"], "Priority")
        self.assertEqual(controls["mission-adaptive"]["label"], "Adapt concurrency")
        self.assertEqual(len(controls["mission-workflow"]["label"]), 160)
        self.assertNotIn("not-a-", canonical(manifest))
        self.assertNotIn("not-an-", canonical(manifest))
        self.assertLessEqual(len(canonical(manifest).encode()), 8192)

    def test_symlink_html_is_rejected_before_any_model_assignment(self):
        mission = self.interface_source(b"", symlink=True)
        with patch.object(self.missions.providers, "run") as provider, self.assertRaisesRegex(ValueError, "ordinary tracked blob"):
            self.missions._interface(mission, time.monotonic() + 60)
        provider.assert_not_called()

    def test_oversized_committed_html_is_rejected_before_any_model_assignment(self):
        mission = self.interface_source(b"<html>" + b" " * (128 * 1024) + b"</html>")
        with patch.object(self.missions.providers, "run") as provider, self.assertRaisesRegex(ValueError, "128 KiB"):
            self.missions._interface(mission, time.monotonic() + 60)
        provider.assert_not_called()


class MissionLifecycleTests(MissionFixture):
    def test_older_running_mission_keeps_progress_and_stop_target(self):
        chosen = self.proposal()
        for index in range(14):
            self.proposal(objective=f"Assess the next baseline {index}")
        chosen.update(approved=True, status="running")
        self.missions._save(chosen)
        view = self.missions.snapshot()
        self.assertEqual(view["active"]["id"], chosen["id"])
        self.assertEqual(view["latest"]["id"], chosen["id"])
        self.assertEqual(len(view["recent"]), 12)
        self.assertIn("active", view["latest"]["progress"])

    def test_palette_acceptance_keeps_literal_hex_and_separate_named_colors(self):
        mission = self.proposal(workflow="interface_change", objective=
            "Cyan body #00FFFF, magenta header #FF00FF, dark text #111111 and white composer #FFFFFF")
        self.assertEqual({check["value"] for check in mission["visual_checks"]},
                         {"#00ffff", "#ff00ff", "#111111", "#ffffff", "cyan", "magenta"})
        with self.assertRaisesRegex(ValueError, "eight explicit palette"):
            self.proposal(workflow="interface_change", objective="Use these colors " +
                          " ".join(f"#{value:06x}" for value in range(9)))

    def test_chat_context_uses_live_progress_and_frozen_bounds(self):
        mission = self.approved_fixture()
        mission["progress"].update(completed=9, actual_model_calls=7)
        self.missions._save(mission)
        with self.ws.model_slots.admit(time.monotonic() + 5, threading.Event()):
            context = self.missions.context()
        current = context["latest"]
        self.assertAlmostEqual(context["observed_at"], time.time(), delta=2)
        self.assertEqual(current["id"], mission["id"])
        self.assertEqual(current["progress"]["actual_model_calls"], 7)
        self.assertEqual(current["progress"]["completed"], 9)
        self.assertEqual(current["progress"]["active"], 1)
        self.assertEqual(current["bounds"], mission["bounds"])
        self.assertEqual(current["approved_at"], mission["approved_at"])
        self.assertEqual(current["deadline_at"], mission["deadline_at"])
        self.assertTrue(context["follow_up_policy"]["supported"])
        self.assertTrue(context["follow_up_policy"]["approval_required"])
        self.assertTrue(context["follow_up_policy"]["running_scope_immutable"])

    def test_read_only_review_is_idempotent_and_does_not_start_models(self):
        first = self.proposal()
        second = self.proposal()
        self.assertEqual(first["id"], second["id"])
        self.assertFalse(first["approved"])
        self.assertEqual(first["bounds"]["deployment"], "none")
        self.assertEqual(first["progress"]["actual_model_calls"], 0)
        self.assertIsNone(self.missions.worker)
        self.assertFalse(any(row["kind"].startswith("mission.approved") for row in self.ledger.receipts()))

    def test_malformed_scope_or_unknown_workflow_never_creates_a_mission(self):
        invalid = [{"workflow": "unknown_handler"}, {"workflow": "environment_check", "bounds": {"max_agents": True}},
                   {"workflow": "environment_check", "bounds": {"max_seconds": 30}},
                   {"workflow": "environment_check", "bounds": {"host_facts": "yes"}},
                   {"workflow": "environment_check", "bounds": {"deployment": "public"}},
                   {"workflow": "environment_check", "acceptance": [""]},
                   {"workflow": "environment_check", "objective": {"shell": "forbidden"}}]
        for request in invalid:
            with self.subTest(request=request):
                with self.assertRaises((ValueError, TypeError)):
                    self.missions.review(**request)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM missions").fetchone()[0], 0)
        self.assertFalse(self.missions.busy())

    def test_templates_cannot_replace_controller_operations_or_write_scope(self):
        document = {"schema_version": 1, "workflows": recipes()}
        for field, value in [("handler", "shell"), ("operations", ["observe", "shell", "live"]),
                             ("writes", ["/etc/arbitrary-service"]), ("id", "../escape")]:
            modified = copy.deepcopy(document)
            modified["workflows"][0][field] = value
            path = self.root / "untrusted-template.json"
            path.write_text(json.dumps(modified))
            with self.subTest(field=field), patch("orchestration_interface.missions.RECIPES", path):
                with self.assertRaises(ValueError):
                    recipes()
        duplicate = copy.deepcopy(document)
        duplicate["workflows"].append(copy.deepcopy(duplicate["workflows"][0]))
        path.write_text(json.dumps(duplicate))
        with patch("orchestration_interface.missions.RECIPES", path), self.assertRaises(ValueError):
            recipes()

    def test_contract_fields_cannot_be_rewritten_or_deleted_in_private_state(self):
        mission = self.proposal(source_message=self.ledger.add_message("user", "Bound the florentine check"))
        changes = {"objective": "A different task", "acceptance": ["Weaken acceptance"],
                   "source_message": 9999, "base_sha": "f" * 40, "writes": ["private.env"],
                   "bounds": {**mission["bounds"], "max_seconds": 3600},
                   "provider_revision": "unreviewed-route", "contract_sha256": "0" * 64}
        for field, value in changes.items():
            candidate = copy.deepcopy(mission)
            candidate[field] = value
            with self.subTest(field=field), self.assertRaises(sqlite3.IntegrityError):
                self.missions._save(candidate)
            self.assertEqual(self.missions.get(mission["id"])[field], mission[field])
        with self.ledger.connect() as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("DELETE FROM missions WHERE id=?", (mission["id"],))

    def test_refinement_makes_a_new_contract_and_keeps_the_request_and_old_history(self):
        message = self.ledger.add_message("user", "Give the florentine check a two-minute budget")
        original = self.proposal(source_message=message)
        refined = self.missions.refine(original["id"], {"max_seconds": 180, "max_agents": 1})
        self.assertNotEqual(refined["id"], original["id"])
        self.assertNotEqual(refined["contract_sha256"], original["contract_sha256"])
        self.assertEqual(refined["source_message"], message)
        self.assertEqual(refined["objective"], original["objective"])
        old = self.missions.get(original["id"])
        self.assertEqual(old["status"], "superseded")
        self.assertEqual(old["replacement"], refined["id"])
        for field in ("contract_sha256", "source_message", "bounds", "acceptance", "observations"):
            self.assertEqual(old[field], original[field])
        with self.assertRaises(ValueError):
            self.missions.refine(original["id"], {"max_seconds": 240})

    def test_recorded_approval_cannot_be_cleared_to_allow_a_second_dispatch(self):
        mission = self.approved_fixture()
        for replacement in [False, None, "missing"]:
            changed = copy.deepcopy(mission)
            if replacement == "missing":
                changed.pop("approved")
            else:
                changed["approved"] = replacement
            with self.subTest(replacement=replacement), self.assertRaises(sqlite3.IntegrityError):
                self.missions._save(changed)
            self.assertTrue(self.missions.get(mission["id"])["approved"])

    def test_duplicate_approval_dispatches_once_and_cannot_extend_deadline(self):
        plan = self.proposal()
        entered, release = threading.Event(), threading.Event()
        def blocked(_mission_id):
            entered.set()
            release.wait(2)
        with patch.object(self.missions, "_run", side_effect=blocked) as execution:
            first = self.missions.start(plan["id"])
            self.assertTrue(entered.wait(1))
            second = self.missions.start(plan["id"])
            self.assertEqual(first["deadline_at"], second["deadline_at"])
            self.assertEqual(execution.call_count, 1)
            approvals = [r for r in self.ledger.receipts(subject=plan["id"]) if r["kind"] == "mission.approved"]
            self.assertEqual(len(approvals), 1)
            release.set()
            self.missions.worker.join(2)
        with self.assertRaises(ValueError):
            self.missions.refine(plan["id"], {"max_seconds": 240})

    def test_changed_routes_or_live_revision_require_a_new_review(self):
        plan = self.proposal(workflow="interface_change")
        changed = {**self.missions.providers.configuration(), "revision": "different-route-revision"}
        with patch.object(self.missions.providers, "configuration", return_value=changed), \
                patch.object(self.missions, "_run") as execution, self.assertRaises(ValueError):
            self.missions.start(plan["id"])
        execution.assert_not_called()
        self.board["lanes"][-1]["sha"] = "f" * 40
        with patch.object(self.missions, "_run") as execution, self.assertRaises(ValueError):
            self.missions.start(plan["id"])
        execution.assert_not_called()
        self.assertFalse(self.missions.get(plan["id"])["approved"])

    def test_restart_records_uncertainty_without_replaying_the_submitted_work(self):
        mission = self.approved_fixture()
        self.missions._record(mission["id"], {"role_id": "fixture_role", "phase": "assessment",
                                            "status": "failed", "receipt": {"submitted": True, "provider": "fixture"}})
        with patch("orchestration_interface.missions.threading.Thread") as thread:
            recovered = Missions(self.ws)
        self.addCleanup(recovered.close)
        thread.assert_not_called()
        state = recovered.get(mission["id"])
        self.assertEqual(state["status"], "uncertain")
        self.assertTrue(state["approved"])
        self.assertEqual(state["progress"]["actual_model_calls"], 1)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mission_records WHERE mission_id=?", (mission["id"],)).fetchone()[0], 1)
        with patch.object(recovered, "_run") as execution:
            recovered.start(mission["id"])
        execution.assert_not_called()

    def test_chat_followups_preserve_running_scope_and_prepare_only_the_next_proposal(self):
        owner = self.ledger.add_message("user", "Assess this workspace within the reviewed bounds")
        plan = self.proposal(source_message=owner)
        entered, release, prepared = threading.Event(), threading.Event(), threading.Event()
        def blocked(mission_id):
            entered.set()
            release.wait(3)
            complete = self.missions.get(mission_id)
            complete.update(status="completed", completed_at=time.time())
            self.missions._save(complete)
            self.missions._prepare_queued()
            prepared.set()
        with patch.object(self.missions, "_run", side_effect=blocked):
            self.missions.start(plan["id"])
            self.assertTrue(entered.wait(1))
            approved = self.missions.get(plan["id"])
            first_message = self.ledger.add_message("user", "Consider a new accent")
            first = self.missions.from_chat({"workflow": "interface_change", "objective": "Try a restrained accent"}, first_message)
            second_message = self.ledger.add_message("user", "Use cyan and magenta in the chat")
            latest = self.missions.from_chat({"workflow": "interface_change", "objective": "Use cyan and magenta in the chat"}, second_message)
            self.assertEqual(first["status"], "queued")
            self.assertEqual(latest["status"], "queued")
            self.assertFalse(latest.get("approved", False))
            self.assertEqual(self.missions.get(plan["id"]), approved)
            self.assertEqual(len(self.missions.snapshot()["queued_intents"]), 2)
            (self.source / "fixture.txt").write_text("The next controlled live base is different.\n")
            self.git("add", ".")
            self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Next fixture base")
            next_sha = self.git("rev-parse", "HEAD").strip()
            for row in self.board["lanes"]:
                row["sha"] = next_sha
            self.board["qualification_sha"] = next_sha
            release.set()
            self.assertTrue(prepared.wait(2))
            self.missions.worker.join(2)
        proposal = self.missions.snapshot()["latest"]
        self.assertNotEqual(proposal["id"], plan["id"])
        self.assertEqual(proposal["source_message"], second_message)
        self.assertEqual(proposal["base_sha"], next_sha)
        self.assertFalse(proposal["approved"])
        self.assertEqual(proposal["status"], "reviewed")
        self.assertEqual(self.missions.get(plan["id"])["contract_sha256"], plan["contract_sha256"])
        with self.ledger.connect() as db:
            statuses = dict(db.execute("SELECT id,status FROM mission_intents"))
            approvals = db.execute("SELECT count(*) FROM events WHERE kind='mission.approved'").fetchone()[0]
        self.assertEqual(statuses[first["id"]], "superseded")
        self.assertEqual(statuses[latest["id"]], "proposed")
        self.assertEqual(approvals, 1)


class MissionChatAdmissionTests(MissionFixture):
    def test_http_chat_stays_available_during_work_and_shares_its_capacity_bound(self):
        director = Director(self.ledger, self.source)
        director.configure_chat("codex")
        captured = {}
        def capture(*args):
            projects = Projects(*args)
            captured["projects"] = projects
            return projects
        with patch("orchestration_interface.server.Projects", side_effect=capture):
            server = make_server(self.ledger, director, 0)
        self.addCleanup(director.close)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        ws = captured["projects"].home
        ws.environment_board = lambda *_args, **_kwargs: copy.deepcopy(self.board)
        ws.origin = ws.url = "http://127.0.0.1:" + str(server.server_port)
        plan = ws.missions.review("environment_check", bounds={"max_seconds": 120, "max_agents": 2, "host_facts": False})
        worker_entered, worker_release = threading.Event(), threading.Event()
        chat_entered, chat_release = threading.Event(), threading.Event()
        def worker(_mission_id):
            with ws.model_slots.admit(time.monotonic() + 5, ws.missions.cancel):
                worker_entered.set()
                worker_release.wait(3)
        def chat(_prompt):
            def turn():
                chat_entered.set()
                chat_release.wait(3)
                director.state = "ready"
            director._start(turn)
        def request(method, path, body=None, token=None):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            connection.request(method, path, json.dumps(body) if body is not None else None,
                               {"Content-Type": "application/json", **({"X-OI-Token": token} if token else {})})
            response = connection.getresponse()
            result = response.status, response.read()
            connection.close()
            return result
        with patch.object(ws.missions, "_run", side_effect=worker), patch.object(director, "chat", side_effect=chat):
            try:
                ws.missions.start(plan["id"])
                self.assertTrue(worker_entered.wait(1))
                _, page = request("GET", "/")
                token = re.search(rb'name="oi-token" content="([^"]+)"', page)[1].decode()
                status, body = request("POST", "/api/chat", {"text": "How is the approved work progressing?"}, token)
                self.assertEqual(status, 202, body)
                self.assertTrue(chat_entered.wait(1))
                self.assertEqual(ws.model_slots.snapshot()["active"], 2)
                self.assertEqual(ws.model_slots.snapshot()["peak"], 2)
                self.assertEqual(ws.missions.get(plan["id"])["bounds"]["max_agents"], 2)
                self.assertIsNone(director.rpc)
            finally:
                chat_release.set()
                worker_release.set()
                if director.worker:
                    director.worker.join(2)
                ws.missions.worker.join(2)
