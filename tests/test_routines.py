"""Exercise durable prompts, receipt matching, privacy and the real mission boundary."""

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from orchestration_interface import manifest, routines, workshop
from orchestration_interface.ledger import Ledger
from test_missions import MissionFixture


def action(item, name, **fields):
    return {"id": item["id"], "revision": item["revision"], "action": name, **fields}


def create(**fields):
    return {"action": "create", "key": "replay", "template": "handoff",
            "goal": "Check the disposable restore in private.", **fields}


class RoutineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "private"
        self.ws = SimpleNamespace(ledger=Ledger(self.path))

    def one(self, body):
        return routines.command(self.ws, body)["items"][0]

    def test_no_setup_or_contact_for_discovery(self):
        self.assertEqual(routines.brief(self.ws), {"waiting": 0, "ready": 0, "items": []})
        self.assertEqual(routines.tick(self.ws), 0)
        state = routines.snapshot(self.ws)
        self.assertEqual(len(state["templates"]), 4)
        self.assertEqual({t["id"] for t in state["triggers"]},
                         {"manual", "timer", "rehearsal", "role_blocker", "role_handoff", "completed", "attention"})
        self.assertEqual(self.ws.ledger.receipts(), [])
        with self.ws.ledger.connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='routines'").fetchone())

    def test_event_replay_once_and_continue_with_evidence(self):
        example = workshop.rehearsal()
        event = {"decision": example["decision"], **example["result"]["observation"]}
        record = self.ws.ledger.record
        record("workshop.rehearsed", workshop.SCOPE, event)
        item = self.one(create(template="custom", trigger="rehearsal", title="Compare restores",
                               steps=["Check {goal} against {receipt}", "Review {previous} and explain the gap."]))
        self.assertEqual(item["status"], "waiting")
        self.assertEqual(item["prompt"], "")
        self.assertEqual(item["instruction"], "")
        record("workshop.rehearsed", "other", event)
        record("workshop.rehearsed", workshop.SCOPE, {**event, "decision": "pass"})
        self.assertEqual(routines.tick(self.ws), 0)
        record("workshop.rehearsed", workshop.SCOPE, {**event, "private": "must not be echoed"})
        first = self.ws.ledger.receipts()[-1]["sequence"]
        record("workshop.rehearsed", workshop.SCOPE, event)
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(routines.tick, [self.ws] * 16)), 1)
        item = self.one({"action": "check"})
        self.assertEqual(item["status"], "ready")
        self.assertEqual(item["source"]["sequence"], first)
        self.assertIn(f"Receipt #{first}", item["prompt"])
        self.assertIn("98/100", item["prompt"])
        self.assertNotIn("must not be echoed", json.dumps(item))
        item = self.one(action(item, "advance", note="Missing rows 99 and 100"))
        self.assertEqual(item["step"], 2)
        self.assertIn("Review Missing rows 99 and 100", item["prompt"])
        self.assertIn("98/100", item["summary"])
        done = self.one(action(item, "advance", note="Verify the source count before promotion."))
        self.assertEqual(done["lesson_status"], "candidate")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["prompt"], "")
        repeat = self.one(action(done, "repeat"))
        self.assertEqual(repeat["previous_lesson"], done["notes"][-1])
        self.assertEqual(repeat["cycle"], 2)
        self.assertEqual(repeat["status"], "waiting")
        self.assertEqual(routines.tick(self.ws), 0)
        self.assertIsNone(repeat["source"])
        self.assertEqual(self.ws.ledger.run_snapshot()["lessons"], [])
        with self.ws.ledger.connect() as db:
            old = json.loads(db.execute("SELECT data FROM routine_history").fetchone()[0])
            self.assertEqual(old["notes"], done["notes"])

    def test_only_matching_new_role_notes_trigger_and_only_receipts_transfer(self):
        ledger = self.ws.ledger

        def post(kind, key, role="builder", project=ledger):
            with project.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                return manifest.post_role(db, role, "Private role note", kind, key)

        post("blocker", "earlier")
        for kind in ("blocker", "handoff"):
            self.one(create(template="custom", key=kind, trigger="role_" + kind, steps=["Inspect {receipt}"]))
        manifest.post(ledger, "Owner question", thread="builder", kind="blocker")
        manifest.post(ledger, "Owner reminder", thread="owner", kind="blocker", request_key="private-owner")
        manifest.post_from_watch(ledger, "Installer update", thread="installer", kind="handoff",
                                 request_key="private-installer")
        ledger.record("manifest.handoff", "builder", {"actor": "builder"})
        post("lesson", "wrong-kind")
        post("blocker", "different-project", project=Ledger(self.path.parent / "elsewhere"))
        self.assertEqual(routines.tick(self.ws), 0)
        for kind, role in (("blocker", "builder"), ("handoff", "manager.implementation")):
            event = post(kind, "first-" + kind, role)
            self.assertEqual(post(kind, "first-" + kind, role), event)
            post(kind, "next-" + kind, role)
            self.assertEqual(routines.tick(self.ws), 1)
            self.assertEqual(routines.tick(self.ws), 0)
            ready, = [r for r in routines.snapshot(self.ws)["items"] if r["status"] == "ready"]
            self.assertEqual(ready["trigger"], "role_" + kind)
            self.assertEqual(ready["source"]["sequence"], event["sequence"])
            self.assertIn(f"Receipt #{event['sequence']}", ready["instruction"])
            self.assertIn(role, ready["instruction"])
            self.assertNotIn("Private role note", json.dumps([ready, routines.brief(self.ws)]))
            self.one(action(ready, "stop"))

    def test_timer_survives_restart_and_needs_explicit_rearm(self):
        with patch("orchestration_interface.routines.time.time", return_value=20):
            item = self.one(create(trigger="timer", minutes=2))
        self.assertEqual(item["due"], 140)
        restarted = SimpleNamespace(ledger=Ledger(self.path))
        with patch("orchestration_interface.routines.time.time", return_value=139):
            self.assertEqual(routines.tick(restarted), 0)
        with patch("orchestration_interface.routines.time.time", return_value=140):
            self.assertEqual(routines.brief(restarted)["waiting"], 1)
            self.assertEqual(routines.tick(restarted), 1)
            self.assertEqual(routines.tick(restarted), 0)
            self.assertEqual(routines.brief(restarted)["ready"], 1)
            stopped = self.one(action(routines.snapshot(restarted)["items"][0], "stop"))
            self.assertEqual(routines.tick(restarted), 0)
            replay = self.one(action(stopped, "repeat"))
            self.assertEqual(replay["due"], 260)
            self.assertEqual(replay["notes"], [])
            with self.assertRaises(ValueError):
                self.one(action(replay, "advance", note="Not ready"))
            self.one(action(replay, "stop"))
        self.assertEqual(routines.tick(restarted), 0)

    def test_only_one_create_and_one_advance_across_races(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(self.one, [create()] * 12))
        self.assertEqual(len({r["id"] for r in results}), 1)
        with self.assertRaises(ValueError):
            self.one(create(goal="Changed objective"))
        request = action(results[0], "advance", note="Reviewed")
        with ThreadPoolExecutor(max_workers=8) as pool:
            attempts = [pool.submit(self.one, request) for _ in range(12)]
        self.assertEqual(sum(a.exception() is None for a in attempts), 1)
        self.assertEqual(self.one(create())["notes"], ["Reviewed"])
        self.assertEqual([e["kind"] for e in self.ws.ledger.receipts()],
                         ["routine.created", "routine.advanced"])

    def test_private_fields_do_not_enter_watch_or_receipts(self):
        body = create(template="custom", steps=["Open {goal}", "Test {previous}"], title="Secret title",
                      goal="Secret goal with {previous}")
        item = self.one(body)
        self.assertEqual(item["instruction"], "Open Secret goal with {previous}")
        self.assertIn("Open Secret goal with {previous}", item["prompt"])
        item = self.one(action(item, "advance", note="Secret note with {goal}"))
        self.assertEqual(item["instruction"], "Test Secret note with {goal}")
        self.assertIn("Test Secret note with {goal}", item["prompt"])
        self.one(action(item, "advance", note="Secret lesson"))
        self.assertNotIn("Secret", json.dumps(routines.brief(self.ws)))
        self.assertNotIn("Secret", json.dumps(self.ws.ledger.receipts()))
        self.assertTrue(all(self.ws.ledger.receipts()[i]["subject"] == item["id"] for i in range(3)))
        other = SimpleNamespace(ledger=Ledger(self.path.parent / "second"))
        self.assertEqual(routines.snapshot(other)["items"], [])

    def test_repeated_fields_and_prior_lessons_fit_the_browser_chat_limit(self):
        goal = "🗃" * 300
        note = "🔎" * 250
        with self.assertRaises(ValueError):
            self.one(create(template="custom", goal=goal, steps=["{goal}" * 11]))
        item = self.one(create(template="custom", goal=goal, steps=["{previous}" * 12 + "!" * 350] * 8))
        for cycle in range(2):
            if cycle:
                item = self.one(action(item, "repeat"))
            for _ in range(8):
                self.assertLess(len(item["prompt"].encode("utf-16-le")) // 2, 12000)
                self.assertIn(item["instruction"], item["prompt"])
                item = self.one(action(item, "advance", note=note))
            self.assertEqual(item["instruction"], "")

    def test_invalid_shapes_and_no_injected_authority(self):
        cases = [None, {}, create(key=None), create(key=""), create(goal=" "), create(goal="\0"),
                 create(template=[]), create(trigger="shell"), create(template="custom", steps=[]),
                 create(template="custom", steps=["x"] * 9), create(template="custom", steps=[True]),
                 create(template="custom", steps=["{previous}" * 50]),
                 create(workflow="interface_change"), create(approved=True), create(steps=["ignored"]),
                 create(trigger="timer", minutes=True), create(trigger="timer", minutes=0),
                 create(trigger="timer", minutes=43201), create(trigger="completed", condition=[]),
                 create(trigger="attention", condition="custom_sql"), {"action": "check", "now": 999},
                 {"action": "start"}, {"action": ["repeat"]}]
        for body in cases:
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.one(body)
        item = self.one(create())
        for request in [action(item, "advance"), action(item, "advance", note=" "),
                        action(item, "advance", note="x" * 501), action(item, "repeat"),
                        action(item, "stop", revision=True), action(item, "stop", grants=["all"])]:
            with self.subTest(body=request), self.assertRaises(ValueError):
                self.one(request)
        self.assertEqual(len(self.ws.ledger.receipts()), 1)


class MissionRoutineTests(MissionFixture):
    def test_conditions_hold_until_a_matching_approved_outcome(self):
        def listen(trigger, key, condition="any"):
            routines.command(self.ws, create(key=key, condition=condition, trigger=trigger))

        listen("completed", "clean")
        listen("attention", "attention", "environment_check")
        listen("attention", "other", "operational_review")
        item = self.proposal()
        self.ledger.record("mission.completed", item["id"], {})
        self.assertEqual(routines.tick(self.ws), 0)
        item.update(approved=True, status="completed", attention_required=True)
        self.missions._save(item)
        self.ledger.record("mission.completed", item["id"], {})
        self.assertEqual(routines.tick(self.ws), 1)
        ready, = [r for r in routines.snapshot(self.ws)["items"] if r["status"] == "ready"]
        self.assertEqual(ready["source"]["mission_id"], item["id"])
        self.assertEqual(ready["trigger"], "attention")
        clean = self.approved_fixture()
        clean.update(status="completed")
        self.missions._save(clean)
        self.ledger.record("mission.completed", clean["id"], {})
        self.assertEqual(routines.tick(self.ws), 1)
        self.assertEqual(routines.brief(self.ws)["waiting"], 1)
        self.assertEqual(routines.tick(self.ws), 0)

    def test_held_mission_opens_only_the_requested_followup(self):
        routines.command(self.ws, create(key="flag", trigger="attention"))
        routines.command(self.ws, create(key="clean", trigger="completed"))
        held = self.approved_fixture()
        held.update(status="needs_attention")
        self.missions._save(held)
        self.ledger.record("mission.held", held["id"], {"error": "private detail"})
        self.assertEqual(routines.tick(self.ws), 1)
        open_item, = [r for r in routines.snapshot(self.ws)["items"] if r["status"] == "ready"]
        self.assertEqual(open_item["trigger"], "attention")
        self.assertNotIn("private detail", json.dumps(open_item))
        self.assertEqual(routines.brief(self.ws)["waiting"], 1)

    def test_reopen_follows_the_reviewed_limits_and_reports_a_missing_source(self):
        item = routines.command(self.ws, create(template="inspect"))["items"][0]
        response = routines.command(self.ws, action(item, "prepare"))
        item = response["items"][0]
        revised = self.missions.refine(response["proposal"]["id"], {"max_seconds": 79})
        reopened = routines.command(self.ws, action(item, "prepare"))
        self.assertEqual(reopened["proposal"]["id"], revised["id"])
        self.assertEqual(reopened["proposal"]["bounds"]["max_seconds"], 79)
        self.assertIn(revised["id"], reopened["items"][0]["summary"])
        with self.ledger.connect() as db:
            # Simulate a broken link without changing the sealed mission record.
            db.execute("UPDATE routines SET data=json_set(data,'$.proposal_id','missing') WHERE id=?",
                       (item["id"],))
        self.assertIn("unavailable", routines.snapshot(self.ws)["items"][0]["summary"])
        with self.assertRaises(ValueError):
            routines.command(self.ws, action(item, "prepare"))

    def test_review_prepares_the_real_nine_step_read_only_book(self):
        item = routines.command(self.ws, create(template="review"))["items"][0]
        with patch.object(self.missions.providers, "run", side_effect=AssertionError("No inference")), \
                patch.object(self.missions, "start", side_effect=AssertionError("Approval required")):
            response = routines.command(self.ws, action(item, "prepare"))
            proposal = response["proposal"]
            self.assertEqual(proposal["workflow"], "operational_review")
            self.assertFalse(proposal["approved"])
            self.assertEqual(proposal["status"], "reviewed")
            self.assertEqual(proposal["writes"], [])
            self.assertEqual(len(proposal["runbook"]["steps"]), 9)
            linked = response["items"][0]
            self.assertEqual(linked["proposal_id"], proposal["id"])
            self.assertEqual(routines.command(self.ws, action(linked, "prepare"))["proposal"], proposal)
            self.assertEqual(routines.tick(self.ws), 0)
            stopped = routines.command(self.ws, action(linked, "stop"))["items"][0]
            self.assertEqual(stopped["status"], "stopped")
            with self.assertRaises(ValueError):
                routines.command(self.ws, action(stopped, "prepare"))
        self.assertEqual(self.missions.get(proposal["id"])["status"], "reviewed")
        self.assertFalse(self.missions.busy())


class RoutineApiTests(unittest.TestCase):
    def test_approved_controller_review_opens_the_matching_followup_once(self):
        from test_runbooks import MissionRunbookIntegrationTests

        fixture = MissionRunbookIntegrationTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.baseline()
        missions = fixture.missions
        ws = fixture.ws
        with patch.object(missions.providers, "run", side_effect=AssertionError("No inference")) as model, \
                patch.object(missions, "_deploy", side_effect=AssertionError("No deployment")) as deploy:
            for outcome in ("completed", "attention"):
                if outcome == "attention":
                    fixture.board["lanes"][1]["sha"] = "b" * 40
                job = routines.command(ws, create(template="review", key="review-" + outcome))["items"][0]
                listener = routines.command(ws, create(key="follow-" + outcome, trigger=outcome,
                                                       condition="operational_review"))["items"][0]
                proposal = routines.command(ws, action(job, "prepare"))["proposal"]
                self.assertFalse(proposal["approved"])
                self.assertEqual(routines.tick(ws), 0)
                missions.start(proposal["id"])
                missions.worker.join(10)
                result = missions.get(proposal["id"])
                self.assertEqual(result["status"], "completed", result["error"])
                self.assertEqual(result["attention_required"], outcome == "attention")
                self.assertTrue(result["archive"]["manifest_sha256"])
                self.assertEqual(routines.tick(ws), 1)
                self.assertEqual(routines.tick(ws), 0)
                items = {item["id"]: item for item in routines.snapshot(ws)["items"]}
                event = items[listener["id"]]["source"]
                self.assertEqual(event["mission_id"], proposal["id"])
                self.assertEqual(event["outcome"], outcome)
                self.assertEqual(items[job["id"]]["step"], 1)
            model.assert_not_called()
            deploy.assert_not_called()
            self.assertEqual(fixture.git("rev-parse", "HEAD").strip(), fixture.sha)

    def test_owner_rehearsal_check_and_handoff_in_manifest(self):
        from test_server import ServerTests

        server = ServerTests()
        server.setUp()
        self.addCleanup(server.tearDown)

        def request(path, payload=None):
            method = "GET" if payload is None else "POST"
            code, data = server.request(method, "/api/" + path, payload, server.headers())
            self.assertEqual(code, 200, data)
            return json.loads(data)

        job = create(trigger="rehearsal", template="custom", title="Private walkthrough",
                     steps=["Look at {receipt}", "Challenge {previous} against the source."])
        self.assertEqual(server.request("POST", "/api/routines", job)[0], 403)
        self.assertEqual(request("routines", job)["items"][0]["status"], "waiting")
        self.assertEqual(request("workshop/rehearse", {})["decision"], "hold")
        self.assertEqual(request("routines/brief")["ready"], 1)
        item = request("routines", {"action": "check"})["items"][0]
        self.assertIn("Look at Receipt #", item["prompt"])
        self.assertIn("98/100", item["prompt"])
        item = request("routines", action(item, "advance", note="Private finding"))["items"][0]
        self.assertIn("Challenge Private finding", item["prompt"])
        item = request("routines", action(item, "advance", note="Private lesson"))["items"][0]
        self.assertEqual(item["lesson_status"], "candidate")
        view = request("manifest")
        activity = [(r["kind"], r["actor"]) for r in view["entries"] if r["thread"] == "routines"]
        self.assertEqual(activity, [("routine.created", "owner"), ("routine.ready", "controller"),
                                    ("routine.advanced", "owner"), ("routine.completed", "owner")])
        self.assertNotIn("Private", json.dumps([view, request("routines/brief")]))
        self.assertIsNone(server.director.rpc)
        self.assertFalse(server.ledger.run_snapshot()["active"])
