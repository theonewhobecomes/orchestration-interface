"""Check original source artifacts rather than trusting their cached interpretation."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from pathlib import Path
from typing import Any

MANIFEST = "manifest.private.json"
REQUIRED = frozenset({"report.private.json", "example.md"})
ALLOWED = REQUIRED | {"completion.private.json", "memory-proof.private.json"}
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
HASH = re.compile(r"[0-9a-f]{64}")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def _reject_constant(_value: str) -> None:
    raise ValueError("Non-finite source data is unavailable")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate source metadata key")
        value[key] = item
    return value


def _json(body: bytes) -> dict:
    value = json.loads(body, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if not isinstance(value, dict):
        raise ValueError("A source record must be a JSON object")
    return value


def _directory(directory: Path) -> tuple[Path, int]:
    path = Path(directory).absolute()
    if path.resolve(strict=True) != path:
        raise ValueError("Archive directory has a symlink or changed location")
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _directory_unchanged(path, descriptor)
    except Exception:
        os.close(descriptor)
        raise
    return path, descriptor


def _directory_unchanged(path: Path, descriptor: int) -> None:
    current, anchored = path.stat(follow_symlinks=False), os.fstat(descriptor)
    if (path.resolve(strict=True) != path or not stat.S_ISDIR(current.st_mode)
            or (current.st_dev, current.st_ino) != (anchored.st_dev, anchored.st_ino)):
        raise ValueError("Archive directory changed identity")


def _read(descriptor: int, name: str, limit: int) -> bytes:
    def identity(item: os.stat_result) -> tuple[int, int, int, int, int]:
        return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns

    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
    with os.fdopen(handle, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 <= before.st_size <= limit:
            raise ValueError("Archive sources must be bounded regular files")
        body = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if len(body) > limit or len(body) != before.st_size or identity(before) != identity(after):
            raise ValueError("Archive source changed while being read")
    named = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
    if not stat.S_ISREG(named.st_mode) or identity(named) != identity(after):
        raise ValueError("Archive source changed identity")
    return body


def _source(descriptor: int, name: str) -> tuple[dict, bytes]:
    body = _read(descriptor, name, MAX_FILE_BYTES)
    if name.endswith(".json"):
        _json(body)
    elif not body.decode("utf-8").strip():
        raise ValueError("The workflow example is empty")
    return {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}, body


def _files(value: Any) -> dict:
    if not isinstance(value, dict) or not REQUIRED <= set(value) <= ALLOWED:
        raise ValueError("The archive manifest has an unsupported source set")
    for name, item in value.items():
        if (not isinstance(item, dict) or set(item) != {"sha256", "bytes"}
                or not isinstance(item["sha256"], str) or not HASH.fullmatch(item["sha256"])
                or type(item["bytes"]) is not int or not 0 <= item["bytes"] <= MAX_FILE_BYTES):
            raise ValueError("The archive manifest contains invalid source fingerprints")
    return value


def seal_archive(directory: Path) -> dict:
    """Seal the final bounded source set once, without replacing an existing seal."""
    path, descriptor = _directory(directory)
    try:
        names = set(os.listdir(descriptor))
        if not REQUIRED <= names or names - ALLOWED - {MANIFEST}:
            raise ValueError("The final archive source set is missing or unexpected")
        files = {name: _source(descriptor, name)[0] for name in sorted(names & ALLOWED)}
        envelope = {"schema_version": 1, "files": files}
        encoded = _canonical(envelope) + b"\n"
        result = {**envelope, "manifest_sha256": hashlib.sha256(encoded).hexdigest(),
                  "manifest_name": MANIFEST}
        _directory_unchanged(path, descriptor)
        try:
            handle = os.open(MANIFEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=descriptor)
        except FileExistsError:
            if _read(descriptor, MANIFEST, MAX_MANIFEST_BYTES) != encoded:
                raise ValueError("The archive was already sealed against different source bytes") from None
        else:
            with os.fdopen(handle, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
                os.fchmod(stream.fileno(), 0o400)
            os.fsync(descriptor)
        _directory_unchanged(path, descriptor)
    finally:
        os.close(descriptor)
    if not check_archive(path, result)["valid"]:
        raise ValueError("The archive changed before its seal could be read back")
    return result


def check_archive(directory: Path, expected_manifest: dict) -> dict:
    """Read back sources and their external expected seal; never restore or rewrite."""
    result = {"valid": False, "missing": [], "changed": [], "invalid": [], "unexpected": []}
    try:
        if (not isinstance(expected_manifest, dict) or expected_manifest.get("schema_version", 1) != 1
                or not isinstance(expected_manifest.get("manifest_sha256"), str)
                or not HASH.fullmatch(expected_manifest["manifest_sha256"])):
            raise ValueError("Missing expected archive fingerprint")
        expected_files = _files(expected_manifest.get("files"))
    except (KeyError, TypeError, ValueError):
        result["invalid"].append("expected_manifest")
        return result
    try:
        path, descriptor = _directory(directory)
    except (OSError, ValueError):
        result["missing"].append("archive_directory")
        result["invalid"].append("archive_directory")
        return result
    try:
        names = set(os.listdir(descriptor))
        result["unexpected"] = sorted(names - set(expected_files) - {MANIFEST})
        try:
            encoded = _read(descriptor, MANIFEST, MAX_MANIFEST_BYTES)
            stored = _json(encoded)
            if (hashlib.sha256(encoded).hexdigest() != expected_manifest["manifest_sha256"]
                    or set(stored) != {"schema_version", "files"} or stored.get("schema_version") != 1
                    or _files(stored.get("files")) != expected_files):
                result["changed"].append(MANIFEST)
        except FileNotFoundError:
            result["missing"].append(MANIFEST)
        except (OSError, KeyError, TypeError, ValueError, UnicodeError):
            result["invalid"].append(MANIFEST)
        for name, expected in sorted(expected_files.items()):
            try:
                actual, _ = _source(descriptor, name)
                if actual != expected:
                    result["changed"].append(name)
            except FileNotFoundError:
                result["missing"].append(name)
            except (OSError, KeyError, TypeError, ValueError, UnicodeError):
                result["invalid"].append(name)
        _directory_unchanged(path, descriptor)
    except (OSError, ValueError):
        result["invalid"].append("archive_directory")
    finally:
        os.close(descriptor)
    result["valid"] = not any(result[key] for key in ("missing", "changed", "invalid", "unexpected"))
    return result


def validate_observations(observations: list[dict]) -> None:
    """Require resolvable original observation bodies and their content-bound IDs."""
    if not isinstance(observations, list) or not 1 <= len(observations) <= 64:
        raise ValueError("Observation sources are missing or exceed their bound")
    seen = set()
    for source in observations:
        if (not isinstance(source, dict) or not {"id", "kind", "observed_at", "sha256", "data"} <= set(source)
                or not isinstance(source["kind"], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", source["kind"])
                or not isinstance(source["id"], str) or source["id"] in seen
                or not isinstance(source["sha256"], str) or not HASH.fullmatch(source["sha256"])
                or type(source["observed_at"]) not in {int, float}
                or not math.isfinite(source["observed_at"]) or source["observed_at"] <= 0
                or not isinstance(source["data"], dict) or not source["data"]):
            raise ValueError("Observation source metadata or original body is missing")
        try:
            digest = hashlib.sha256(_canonical(source["data"])).hexdigest()
        except (TypeError, ValueError, UnicodeError):
            raise ValueError("Observation source body is invalid") from None
        if (digest != source["sha256"]
                or source["id"] != "observation:" + source["kind"] + ":" + digest[:16]):
            raise ValueError("Observation source no longer matches its attributed fingerprint")
        seen.add(source["id"])
