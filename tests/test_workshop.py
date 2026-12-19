"""Workshop acceptance, failure and isolation checks."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orchestration_interface import access, workshop
from orchestration_interface.seed import sources


def database_fixture() -> dict:
    return {"incident": "restore-001", "expected": 100, "recovered": 98, "missing": [99, 100],
            "graph_source": "count-1", "nearest": "count-1",
            "age": "1.8.0", "vector": "0.8.7", "server": "180006"}


class WorkshopTests(unittest.TestCase):
    def test_no_network_or_dispatch_and_replay_survives_new_process(self):
        with mock.patch("socket.socket", side_effect=AssertionError()), mock.patch(
                "subprocess.Popen", side_effect=AssertionError()):
            self.assertEqual([v["id"] for v in workshop.plan()["roles"]], ["app", "db", "infra"])
            a = workshop.rehearsal()
            self.assertEqual(a["decision"], "hold")
            self.assertEqual(len(a["initial_queue"]), 1)
            self.assertEqual(len(a["result"]["review_queue"]), 2)
            self.assertEqual(a["result"]["dispatched"], 0)
            checked = workshop.verify(a, database_fixture())
            self.assertEqual(checked["exercise"], "verified")
            self.assertFalse(checked["promotion"])
        with tempfile.TemporaryDirectory() as tmp:
            raw = subprocess.check_output([sys.executable, "-B", "-m",
                                           "orchestration_interface.workshop", "rehearse"],
                                          env={**os.environ, "HOME": tmp, "FEATHERLESS_API_KEY": "unusable"})
            self.assertEqual(a, json.loads(raw))
            self.assertNotIn(b"unusable", raw)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_disagreement_does_not_promote(self):
        app, db = workshop.rehearsal(), database_fixture()
        for key, bad in (("missing", []), ("nearest", "request-1"), ("recovered", 100),
                         ("expected", True), ("graph_source", ""), ("age", None),
                         ("incident", "other"), ("injected", "approve")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                workshop.verify(app, {**db, key: bad})
        for key, bad in (("decision", "allow"), ("source_digest", "other"), ("version", "different")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                workshop.verify({**app, key: bad}, db)
        clone = copy.deepcopy(app)
        clone["result"]["dispatched"] = 1
        with self.assertRaises(ValueError):
            workshop.verify(clone, db)

    def test_read_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input"
            for bad in ('[]', '{"key":1,"key":2}', '{' + ' '*65536 + '}'):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    workshop._read(path)
            path.write_text("{}")
            link = Path(tmp) / "indirect"
            link.symlink_to(path)
            with self.assertRaises(ValueError):
                workshop._read(link)

    def test_public_seed_carries_the_complete_example(self):
        names = sources()
        for f in ("orchestration_interface/restore.sql", "orchestration_interface/workshop.py",
                  "orchestration_interface/access.py", "orchestration_interface/memory_lab.py",
                  "docs/workshop.md", "docs/growth.md", "docs/access.md",
                  "tests/test_workshop.py", "tests/workshop_browser_check.cjs"):
            self.assertIn(f, names)
        self.assertFalse(any(name.endswith((".sqlite3", ".env", ".key")) for name in names))
        self.assertTrue(names["orchestration_interface/restore.sql"].rstrip().endswith(b"ROLLBACK;"))


class AccessTests(unittest.TestCase):
    def test_exact_public_callback(self):
        url = "https://access.example.invalid/oidc/callback"
        proposed = access.client(url)
        self.assertEqual(proposed["redirectUris"], [url])
        self.assertEqual(proposed["attributes"]["pkce.code.challenge.method"], "S256")
        self.assertTrue(proposed["publicClient"])
        self.assertNotIn("secret", proposed)
        for off in ("implicitFlowEnabled", "directAccessGrantsEnabled",
                    "serviceAccountsEnabled", "fullScopeAllowed"):
            self.assertFalse(proposed[off])
        for bad in ("http://example.invalid/test", "https://user@access.example.invalid/test",
                    url+"?a", url+"#abc", url+"/*", url+"/../exit", url+"%2f", url+"\n", url+"\\"):
            with self.subTest(url=bad), self.assertRaises(ValueError):
                access.client(bad)

    def test_metadata_does_not_grant_access(self):
        issuer = "https://access.example.invalid/realms/training"
        metadata = {"issuer": issuer, "response_types_supported": ["code"],
                    "code_challenge_methods_supported": ["S256"]}
        for item in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            metadata[item] = issuer + "/" + item
        check = access.check(issuer, metadata)
        self.assertFalse(check["access_granted"] or check["login_tested"])
        for key, bad in (("issuer", issuer+"2"), ("jwks_uri", issuer+"2/keys"),
                         ("token_endpoint", "https://elsewhere.invalid/token"),
                         ("code_challenge_methods_supported", ["plain"]),
                         ("response_types_supported", "code")):
            with self.subTest(field=key), self.assertRaises(ValueError):
                access.check(issuer, {**metadata, key: bad})
