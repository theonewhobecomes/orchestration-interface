"""Source removal and corruption must invalidate a cached valid interpretation."""

import copy
import hashlib
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from orchestration_interface.provenance import MANIFEST, check_archive, seal_archive, validate_observations


class ArchiveProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.report = self.archive / "report.private.json"
        self.example = self.archive / "example.md"
        self.report.write_text(json.dumps({"mission": "controlled-provenance-fixture", "status": "completed"}))
        self.example.write_text("# A checked workflow\n\nThe original evidence is retained beside this example.\n")

    def test_valid_final_sources_seal_once_and_read_back_without_changes(self):
        (self.archive / "completion.private.json").write_text('{"status":"completed"}')
        (self.archive / "memory-proof.private.json").write_text('{"relation_sources":["observation:fixture"]}')
        manifest = seal_archive(self.archive)
        self.assertEqual(set(manifest["files"]), {"report.private.json", "example.md", "completion.private.json", "memory-proof.private.json"})
        self.assertNotIn(MANIFEST, manifest["files"])
        self.assertEqual(seal_archive(self.archive), manifest)
        self.assertTrue(check_archive(self.archive, manifest)["valid"])
        self.assertEqual(stat.S_IMODE((self.archive / MANIFEST).stat().st_mode), 0o400)

    def test_removing_original_source_invalidates_a_still_valid_generated_contract(self):
        cached_contract = self.root / "team_plan.json"
        cached_contract.write_text('{"contracts":{"builder":{"responsibility":["Use the checked report"]}}}')
        manifest = seal_archive(self.archive)
        self.report.unlink()
        self.assertIn("builder", json.loads(cached_contract.read_text())["contracts"])
        health = check_archive(self.archive, manifest)
        self.assertFalse(health["valid"])
        self.assertIn("report.private.json", health["missing"])
        self.assertFalse(self.report.exists(), "A health read must not reconstruct missing evidence")

    def test_same_size_readable_source_change_is_detected_by_hash(self):
        manifest = seal_archive(self.archive)
        original = self.example.read_text()
        self.example.write_text(original.replace("checked", "changed"))
        self.assertEqual(self.example.stat().st_size, manifest["files"]["example.md"]["bytes"])
        result = check_archive(self.archive, manifest)
        self.assertFalse(result["valid"])
        self.assertIn("example.md", result["changed"])

    def test_corrupt_source_is_rejected_even_before_initial_sealing(self):
        self.report.write_text("{ this is invalid JSON }")
        with self.assertRaises(ValueError):
            seal_archive(self.archive)
        self.assertFalse((self.archive / MANIFEST).exists())

    def test_missing_manifest_or_modified_manifest_cannot_be_trusted(self):
        manifest = seal_archive(self.archive)
        path = self.archive / MANIFEST
        original = path.read_bytes()
        path.unlink()
        self.assertIn(MANIFEST, check_archive(self.archive, manifest)["missing"])
        path.write_text('{"files":{},"schema_version":1}')
        health = check_archive(self.archive, manifest)
        self.assertFalse(health["valid"])
        self.assertTrue(health["invalid"] or health["changed"])
        with self.assertRaises(ValueError):
            seal_archive(self.archive)
        self.assertNotEqual(path.read_bytes(), original)

    def test_changed_source_and_rewritten_disk_manifest_do_not_override_the_external_seal(self):
        manifest = seal_archive(self.archive)
        self.example.write_text("# An unreviewed replacement\n")
        changed = {"schema_version": 1, "files": copy.deepcopy(manifest["files"])}
        body = self.example.read_bytes()
        changed["files"]["example.md"] = {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
        (self.archive / MANIFEST).chmod(0o600)
        (self.archive / MANIFEST).write_text(json.dumps(changed))
        result = check_archive(self.archive, manifest)
        self.assertFalse(result["valid"])
        self.assertIn(MANIFEST, result["changed"])
        self.assertIn("example.md", result["changed"])

    def test_post_seal_addition_requires_a_new_archive_rather_than_mutating_the_seal(self):
        manifest = seal_archive(self.archive)
        before = (self.archive / MANIFEST).read_bytes()
        (self.archive / "completion.private.json").write_text('{"status":"later"}')
        result = check_archive(self.archive, manifest)
        self.assertFalse(result["valid"])
        self.assertIn("completion.private.json", result["unexpected"])
        with self.assertRaises(ValueError):
            seal_archive(self.archive)
        self.assertEqual((self.archive / MANIFEST).read_bytes(), before)

    def test_source_symlinks_and_symlinked_directory_components_are_rejected(self):
        manifest = seal_archive(self.archive)
        outside = self.root / "outside.json"
        outside.write_bytes(self.report.read_bytes())
        self.report.unlink()
        self.report.symlink_to(outside)
        result = check_archive(self.archive, manifest)
        self.assertFalse(result["valid"])
        self.assertIn("report.private.json", result["invalid"])
        with self.assertRaises((OSError, ValueError)):
            seal_archive(self.archive)
        alias = self.root / "alias"
        alias.symlink_to(self.archive, target_is_directory=True)
        self.assertFalse(check_archive(alias, manifest)["valid"])
        with self.assertRaises(ValueError):
            seal_archive(alias)

    def test_non_regular_source_is_rejected_without_blocking(self):
        manifest = seal_archive(self.archive)
        self.report.unlink()
        os.mkfifo(self.report)
        health = check_archive(self.archive, manifest)
        self.assertFalse(health["valid"])
        self.assertIn("report.private.json", health["invalid"])

    def test_missing_directory_or_unsafe_expected_filename_fails_closed(self):
        manifest = seal_archive(self.archive)
        self.assertFalse(check_archive(self.root / "missing", manifest)["valid"])
        unsafe = copy.deepcopy(manifest)
        unsafe["files"]["../../outside"] = unsafe["files"]["example.md"]
        self.assertEqual(check_archive(self.archive, unsafe)["invalid"], ["expected_manifest"])


class ObservationProvenanceTests(unittest.TestCase):
    def observation(self):
        data = {"workspace_available": True, "source_available": True}
        digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        return {"id": "observation:installation:" + digest[:16], "kind": "installation",
                "observed_at": time.time(), "sha256": digest, "data": data}

    def test_actual_observation_shape_is_content_bound_and_unique(self):
        source = self.observation()
        validate_observations([source])
        with self.assertRaises(ValueError):
            validate_observations([source, source])
        for changed in [{**source, "data": {"workspace_available": False}},
                        {**source, "sha256": "f" * 64}, {**source, "id": "observation:installation:wrong"},
                        {**source, "observed_at": True}, {**source, "observed_at": float("nan")},
                        {**source, "data": {"invalid": float("inf")}}]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                validate_observations([changed])

    def test_missing_original_body_or_required_metadata_cannot_use_a_cached_attribution(self):
        source = self.observation()
        for field in ("id", "kind", "observed_at", "sha256", "data"):
            changed = copy.deepcopy(source)
            changed.pop(field)
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_observations([changed])
        for value in [[], None, [None], [{**source, "data": {}}]]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_observations(value)
