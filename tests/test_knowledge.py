"""Knowledge lifecycle over real SQLite/files and explicit controlled check reports.

The check reports are fixtures, not claims of browser or provider qualification.
"""

import json
import sqlite3
import time

from orchestration_interface import knowledge
from orchestration_interface.ledger import Ledger
from orchestration_interface.provenance import seal_archive
from test_missions import MissionFixture


class KnowledgeTests(MissionFixture):
    def receipt(self, kind, subject, payload):
        self.ledger.record(kind, subject, payload)
        with self.ledger.connect() as db:
            return db.execute("SELECT max(sequence) FROM events").fetchone()[0]

    def terminal(self, status="completed", *, seal=True, browser=False):
        mission = self.proposal(workflow="interface_change", objective="Observe bounded browser checks and record their limits")
        mission.update(approved=True, approved_at=time.time(), deadline_at=time.time() + 120,
                       status="running", candidate={"sha": self.sha}, release={"sha": self.sha} if status == "completed" else None)
        self.missions._save(mission)
        if browser:
            report = {"passed": True, "checks": [{"id": "explicit controlled fixture check", "passed": True}],
                      "viewports": [{"width": 1440, "revision": self.sha}], "errors": [],
                      "note": "Controlled source-binding fixture; not an actual browser run"}
            folder = self.ledger.directory / "missions" / mission["id"] / "live-browser"
            folder.mkdir(parents=True)
            (folder / "browser-check.json").write_text(json.dumps(report))
            step, evidence = "live", {"sha": self.sha, "browser": report}
        else:
            step, evidence = "rapid-test", {"sha": self.sha, "passed": True,
                                           "checks": [{"id": "controlled file check", "passed": True}]}
        for row in mission["steps"]:
            if row["name"] == step:
                row.update(status="verified", evidence=evidence)
        independent = self.receipt("mission.step.verified", mission["id"], {"step": step, "evidence": evidence})
        mission.update(status=status, error="An actual retained controlled hold" if status != "completed" else "")
        self.missions._save(mission)
        archive = self.ledger.directory / "missions" / mission["id"] / "archive"
        archive.mkdir(parents=True)
        (archive / "report.private.json").write_text(json.dumps({"mission": mission, "records": [], "release": mission["release"]}))
        (archive / "example.md").write_text("# Controlled knowledge example\n\nOriginal bounded browser source and limits.\n")
        if seal:
            self.ledger.set("mission_archive:" + mission["id"], json.dumps(seal_archive(archive)))
        self.receipt("mission.completed" if status == "completed" else "mission.held", mission["id"], {"status": status})
        return mission, independent, archive

    def candidate(self, mission=None, *, browser=False, statement="Use browser source evidence within its recorded bounds", **kwargs):
        if mission is None:
            mission, independent, archive = self.terminal(browser=browser)
        else:
            independent = archive = None
        experience = knowledge.record_experience(self.ledger, mission)
        lesson = knowledge.propose_lesson(self.ledger, experience["id"], statement,
                                          limits=["Only this exact workflow, workspace and provider/recipe version"], **kwargs)
        return experience, lesson, independent, archive

    def decision(self, lesson, **changes):
        payload = {"actor": "owner", "decision": "adopt", "lesson_id": lesson["id"], "lesson_sha256": lesson["sha256"]}
        payload.update(changes)
        return self.receipt("knowledge.owner_decision", lesson["id"], payload)

    def adopted(self, **kwargs):
        experience, lesson, independent, archive = self.candidate(**kwargs)
        knowledge.verify_lesson(self.ledger, lesson["id"], independent)
        decision = self.decision(lesson)
        adopted = knowledge.adopt_lesson(self.ledger, lesson["id"], decision)
        return experience, adopted, independent, archive, decision

    def test_candidates_are_not_policy_and_owner_approval_does_not_verify_sources_or_advice(self):
        experience, lesson, independent, _ = self.candidate()
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", experience["scope"]), [])
        with self.assertRaises(ValueError):
            knowledge.adopt_lesson(self.ledger, lesson["id"], self.decision(lesson))
        checked = knowledge.verify_lesson(self.ledger, lesson["id"], independent)
        self.assertEqual(checked["state"], "evidence_verified")
        self.assertEqual(checked["claim_support"], "not_independently_assessed")
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", experience["scope"]), [])
        adopted = knowledge.adopt_lesson(self.ledger, lesson["id"], self.decision(lesson))
        self.assertEqual(adopted["state"], "adopted")
        self.assertEqual(adopted["claim_support"], "not_independently_assessed")
        self.assertIn("cannot grant", adopted["authority"])

    def test_experience_is_from_stored_terminal_outcome_and_immutable_with_idempotent_reload(self):
        mission, _, _ = self.terminal("needs_attention")
        fabricated = {**mission, "status": "completed"}
        with self.assertRaises(ValueError):
            knowledge.record_experience(self.ledger, fabricated)
        experience = knowledge.record_experience(self.ledger, mission)
        self.assertEqual(experience["outcome"], "needs_attention")
        self.assertEqual(knowledge.record_experience(self.ledger, mission), experience)
        reloaded = Ledger(self.ledger.directory)
        self.assertEqual(knowledge.record_experience(reloaded, mission), experience)
        self.assertTrue(experience["receipts"])
        self.assertTrue(experience["archive_seals"])
        self.assertEqual(experience["provider_routes"], mission["provider_routes"])
        with self.ledger.connect() as db:
            for statement in ("UPDATE knowledge_experiences SET sha256='rewritten'", "DELETE FROM knowledge_experiences"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement)

    def test_running_and_unapproved_missions_cannot_create_an_experience(self):
        draft = self.proposal()
        with self.assertRaises(ValueError):
            knowledge.record_experience(self.ledger, draft)
        running = self.approved_fixture()
        with self.assertRaises(ValueError):
            knowledge.record_experience(self.ledger, running)

    def test_model_review_human_approval_unknown_and_unbound_checks_cannot_verify(self):
        experience, lesson, _, _ = self.candidate()
        identity = experience["mission_id"]
        receipts = [
            self.decision(lesson),
            self.receipt("mission.model.reviewed", identity, {"passed": True}),
            self.receipt("mission.step.verified", identity, {"step": "scope", "evidence": {"actor": "owner"}}),
            self.receipt("mission.step.verified", identity, {"step": "live", "evidence": {"passed": True}}),
            999999,
        ]
        for receipt in receipts:
            with self.subTest(receipt=receipt), self.assertRaises(ValueError):
                knowledge.verify_lesson(self.ledger, lesson["id"], receipt)
        self.assertEqual(knowledge.lesson_review(self.ledger, lesson["id"])["state"], "candidate")

    def test_adopted_guidance_reloads_with_exact_citations_and_duplicate_requests_do_not_duplicate_history(self):
        experience, lesson, independent, _, decision = self.adopted()
        loaded = Ledger(self.ledger.directory)
        again = knowledge.adopt_lesson(loaded, lesson["id"], decision)
        self.assertEqual(len(again["history"]), 3)
        found = knowledge.applicable_lessons(loaded, "browser evidence", experience["scope"])
        self.assertEqual([row["id"] for row in found], [lesson["id"]])
        self.assertEqual(found[0]["citations"]["independent_check_receipt"], independent)
        self.assertEqual(found[0]["citations"]["mission"], experience["mission_id"])
        for table in ("knowledge_lessons", "knowledge_transitions"):
            with self.ledger.connect() as db:
                for sql in (f"UPDATE {table} SET data='{{}}'", f"DELETE FROM {table}"):
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute(sql)

    def test_source_disappearance_invalidates_current_use_and_restoring_it_never_silently_readopts(self):
        experience, lesson, _, archive, _ = self.adopted()
        report = archive / "report.private.json"
        original = report.stat().st_ino
        held = report.with_name("held-source")
        report.rename(held)
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", experience["scope"]), [])
        invalidated = knowledge.lesson_review(self.ledger, lesson["id"])
        self.assertEqual(invalidated["state"], "invalidated")
        self.assertEqual(invalidated["history"][-1]["previous"], "adopted")
        held.rename(report)
        self.assertEqual(report.stat().st_ino, original)
        restored = knowledge.lesson_review(self.ledger, lesson["id"])
        self.assertTrue(restored["source_health"]["valid"])
        self.assertEqual(restored["state"], "invalidated")
        self.assertEqual(len(restored["history"]), 4)
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", experience["scope"]), [])

    def test_browser_artifact_is_re_resolved_even_when_sealed_report_stays_valid(self):
        experience, lesson, _, _, _ = self.adopted(browser=True)
        artifact = self.ledger.directory / "missions" / experience["mission_id"] / "live-browser" / "browser-check.json"
        body = artifact.read_text()
        artifact.write_text(body.replace('"passed": true', '"passed": false', 1))
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", experience["scope"]), [])
        view = knowledge.lesson_review(self.ledger, lesson["id"])
        self.assertEqual(view["state"], "invalidated")
        self.assertIn("independent check artifact changed", view["source_health"]["problems"])

    def test_missing_retained_receipt_is_not_replaced_by_its_cached_verified_view(self):
        experience, lesson, independent, _, _ = self.adopted()
        with self.ledger.connect() as db:
            db.execute("DROP TRIGGER events_no_delete")
            db.execute("DELETE FROM events WHERE sequence=?", (independent,))
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", experience["scope"]), [])
        self.assertEqual(knowledge.lesson_review(self.ledger, lesson["id"])["state"], "invalidated")

    def test_owner_decision_is_bound_to_exact_lesson_id_hash_actor_and_action(self):
        _, lesson, independent, _ = self.candidate()
        knowledge.verify_lesson(self.ledger, lesson["id"], independent)
        for changes in ({"actor": "model"}, {"lesson_sha256": "0" * 64}, {"decision": "review"}, {"approved": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                knowledge.adopt_lesson(self.ledger, lesson["id"], self.decision(lesson, **changes))
        self.assertEqual(knowledge.lesson_review(self.ledger, lesson["id"])["state"], "evidence_verified")

    def test_missing_owner_receipt_revokes_current_application_without_rewriting_adoption(self):
        experience, lesson, _, _, decision = self.adopted()
        with self.ledger.connect() as db:
            db.execute("DROP TRIGGER events_no_delete")
            db.execute("DELETE FROM events WHERE sequence=?", (decision,))
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", experience["scope"]), [])
        review = knowledge.lesson_review(self.ledger, lesson["id"])
        self.assertEqual(review["state"], "invalidated")
        self.assertIn("adopted", [row["state"] for row in review["history"]])
        self.assertIn("original owner decision missing", review["source_health"]["problems"])

    def test_scope_route_recipe_and_version_mismatch_cannot_apply_adopted_guidance(self):
        experience, _, _, _, _ = self.adopted()
        for field in knowledge.SCOPE_FIELDS:
            scope = {**experience["scope"], field: "different"}
            if field == "workflow":
                scope["workflow"] = "environment_check"
            with self.subTest(field=field):
                self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", scope), [])
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "unrelatedzygomorph", experience["scope"]), [])
        with self.assertRaises(ValueError):
            knowledge.propose_lesson(self.ledger, experience["id"], "Broaden to another workflow",
                                     limits=["Some limit"], applies_to={**experience["scope"], "workflow": "environment_check"})

    def test_old_scope_cannot_hide_a_changed_real_provider_configuration(self):
        experience, _, _, _, _ = self.adopted()
        self.missions.providers.configure([{"id": "default", "provider": "codex", "model": "gpt-6-astra", "effort": "low"}])
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", experience["scope"]), [])

    def test_counterexamples_contradictions_and_superseded_history_are_preserved(self):
        experience, old, independent, _, _ = self.adopted()
        contrary = knowledge.propose_lesson(self.ledger, experience["id"], "Browser checks can miss paragraph typography",
                                           limits=["The recorded DOM scope only"],
                                           counterexamples=["A parent selector passed while a paragraph retained its old style"],
                                           contradicts=[old["id"]], supersedes=old["id"])
        knowledge.verify_lesson(self.ledger, contrary["id"], independent)
        knowledge.adopt_lesson(self.ledger, contrary["id"], self.decision(contrary))
        previous = knowledge.lesson_review(self.ledger, old["id"])
        self.assertEqual(previous["state"], "superseded")
        self.assertEqual(previous["statement"], old["statement"])
        found = knowledge.applicable_lessons(self.ledger, "browser", experience["scope"])
        self.assertEqual([row["id"] for row in found], [contrary["id"]])
        self.assertEqual(found[0]["contradicts"], [old["id"]])
        self.assertEqual(found[0]["counterexamples"], contrary["counterexamples"])

    def test_held_experience_without_archive_retains_outcome_but_cannot_supply_policy(self):
        mission, independent, _ = self.terminal("needs_attention", seal=False)
        experience, lesson, _, _ = self.candidate(mission)
        self.assertEqual(experience["outcome"], "needs_attention")
        with self.assertRaises(ValueError):
            knowledge.verify_lesson(self.ledger, lesson["id"], independent)
        view = knowledge.lesson_review(self.ledger, lesson["id"])
        self.assertFalse(view["source_health"]["valid"])
        self.assertEqual(view["state"], "invalidated")
        self.assertEqual(knowledge.snapshot(self.ledger)["counts"]["adopted"], 0)

    def test_typed_release_fact_has_a_canonical_statement_and_needs_actual_live_check(self):
        mission, independent, _ = self.terminal(browser=True)
        experience = knowledge.record_experience(self.ledger, mission)
        fact = {"kind": "release_passed", "sha": self.sha}
        lesson = knowledge.propose_lesson(self.ledger, experience["id"], "Any invented general statement",
                                          limits=["This observed historical revision only"], fact=fact)
        self.assertNotIn("invented", lesson["statement"])
        checked = knowledge.verify_lesson(self.ledger, lesson["id"], independent)
        self.assertEqual(checked["claim_support"], "source_verified_fact")
        with self.assertRaises(ValueError):
            knowledge.propose_lesson(self.ledger, experience["id"], "Invented release",
                                     limits=["This revision only"], fact={"kind": "release_passed", "sha": "f" * 40})

    def test_changed_same_size_source_cannot_keep_an_adopted_interpretation_valid(self):
        experience, lesson, _, archive, _ = self.adopted()
        source = archive / "example.md"
        source.write_text(source.read_text().replace("bounded", "changed"))
        self.assertEqual(knowledge.applicable_lessons(self.ledger, "browser", experience["scope"]), [])
        self.assertFalse(knowledge.lesson_review(self.ledger, lesson["id"])["source_health"]["valid"])
