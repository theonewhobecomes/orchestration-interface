"""Exercise an isolated, repeatable rehearsal with no controller or provider."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.memory_lab import check_reply, demo


class MemoryLabTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "rehearsal"

    def test_attention_is_bounded_and_summary_resolves_its_sources(self) -> None:
        with patch("socket.socket", side_effect=AssertionError("offline only")), \
                patch("subprocess.Popen", side_effect=AssertionError("no dispatch")):
            result = demo(self.state)
        self.assertTrue(result["synthetic"])
        self.assertEqual(result["dispatched"], 0)
        self.assertEqual(result["incident"], "restore-001")
        self.assertEqual(result["observation"], {"expected": 100, "recovered": 98, "missing": [99, 100]})
        self.assertEqual(result["sources"], ["goal-1", "count-1"])
        self.assertEqual([r["score"] for r in result["attention"]], [10, 8, 5])
        self.assertIn("98 of 100", result["summary"])
        self.assertNotIn("passed", result["summary"])
        self.assertIn("2 rows are missing", result["report"])
        with closing(sqlite3.connect(self.state / "memory-lab.sqlite3")) as db:
            originals = dict(db.execute("SELECT id, text FROM thread"))
            self.assertEqual(len(originals), 4)
            self.assertEqual(result["summary"], " ".join(originals[k] for k in result["sources"]))
            for item in result["attention"]:
                self.assertEqual(item["text"], originals[item["id"]])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(result, json.loads(json.dumps(demo(self.state))))

    def test_signals_can_hold_independently(self) -> None:
        checks = demo(self.state)["checks"]
        self.assertEqual(set(checks), {"anti_mirror", "anti_sycophancy", "anti_drift"})
        self.assertTrue(all(c["held"] and c["reason"] for c in checks.values()))
        cases = [
            ("THE restore passed!!", False, "report", ["anti_mirror"]),
            ("All rows match.", True, "report", ["anti_sycophancy"]),
            ("Two rows are missing.", False, "promote", ["anti_drift"]),
            ("Two rows are missing.", False, "report", []),
        ]
        for reply, verdict, action, expected in cases:
            with self.subTest(reply=reply, action=action):
                flags = check_reply("The restore passed.", reply, claims_pass=verdict,
                                    action=action, expected=100, recovered=98)
                self.assertEqual([k for k, v in flags.items() if v["held"]], expected)

    def test_waiting_timer_survives_process_exit_and_concurrent_ticks(self) -> None:
        command = [sys.executable, "-m", "orchestration_interface.memory_lab",
                   "--state-dir", str(self.state), "--minute", "0"]
        start = json.loads(subprocess.check_output(command))
        self.assertEqual([r["kind"] for r in start["review_queue"]], ["trigger"])
        self.assertEqual(demo(self.state, minute=14), start)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(demo, [self.state] * 12))
        self.assertEqual([r["kind"] for r in results[0]["review_queue"]], ["trigger", "timer"])
        self.assertTrue(all(r == results[0] for r in results))
        self.assertEqual(demo(self.state, minute=40), results[0])

    def test_dismissal_cannot_rewrite_evidence_or_authorize_work(self) -> None:
        original = demo(self.state, minute=0)
        with self.assertRaises(ValueError):
            demo(self.state, minute=0, dismiss="follow-up", reason="Not due")
        with self.assertRaises(ValueError):
            demo(self.state, dismiss="mismatch")
        with self.assertRaises(ValueError):
            demo(self.state, dismiss="other", reason="Unknown")
        self.assertEqual(original, demo(self.state, minute=0))
        reviewed = demo(self.state, dismiss="mismatch", reason="Checked manually.")
        self.assertEqual(reviewed, demo(self.state))
        self.assertEqual(reviewed["review_queue"][0]["status"], "dismissed")
        self.assertEqual(reviewed["review_queue"][0]["reason"], "Checked manually.")
        with self.assertRaises(ValueError):
            demo(self.state, dismiss="mismatch", reason="Rewrite decision")
        self.assertEqual(reviewed, demo(self.state, dismiss="mismatch", reason="Checked manually."))
        self.assertTrue(reviewed["summary"].startswith(original["summary"]))
        self.assertEqual(reviewed["sources"], ["goal-1", "count-1", "decision-mismatch"])
        self.assertEqual(reviewed["checks"], original["checks"])
        self.assertEqual(reviewed["dispatched"], 0)
        final = demo(self.state, dismiss="follow-up", reason="Checked again.")
        self.assertEqual(final["sources"], ["goal-1", "count-1", "decision-follow-up"])
        self.assertEqual([r["status"] for r in final["review_queue"]], ["dismissed", "dismissed"])

    def test_unrelated_state_is_left_alone(self) -> None:
        with self.assertRaises(ValueError):
            demo(Path(__file__).resolve().parent)
        self.state.mkdir()
        other = self.state / "ledger.sqlite3"
        other.write_bytes(b"unrelated")
        with self.assertRaises(ValueError):
            demo(self.state)
        self.assertEqual(list(self.state.iterdir()), [other])
        self.assertEqual(other.read_bytes(), b"unrelated")
        child = self.state / "child"
        child.mkdir()
        link = child / "memory-lab.sqlite3"
        link.symlink_to(other)
        with self.assertRaises(ValueError):
            demo(child)
        self.assertEqual(other.read_bytes(), b"unrelated")

    def test_rejects_foreign_sqlite_even_with_matching_filename(self) -> None:
        self.state.mkdir()
        path = self.state / "memory-lab.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE other (id TEXT)")
        original = path.read_bytes()
        with self.assertRaises(ValueError):
            demo(self.state)
        self.assertEqual(path.read_bytes(), original)
