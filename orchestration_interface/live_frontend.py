"""Serve a qualified presentation release without replacing its controller or state."""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .ledger import Ledger

ASSET_NAME = re.compile(r"(?:index\.html|[A-Za-z0-9_-]+\.(?:js|css|json|svg|png|webp|ico))")
MAX_ASSET = 2 * 1024 * 1024
MAX_RELEASE = 8 * 1024 * 1024


def _read(path: Path, limit: int = MAX_ASSET) -> bytes:
    if path.parent.resolve() != path.parent:
        raise ValueError("Release cache directory changed identity")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Release assets must be regular files")
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise ValueError("Release asset exceeds its bound")
    return body


class LiveFrontend:
    """Read immutable accepted assets; candidate Python never becomes the controller."""

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self.root = ledger.directory / "live-frontend"
        self.lock = threading.RLock()

    def _registry(self) -> dict:
        return json.loads(self.ledger.get("live_frontend_releases") or "{}")

    def _manifest_path(self, revision: str) -> Path:
        directory = self.root / revision
        current = directory / ".manifest.json"
        # Preserve caches created before the private manifest was disambiguated
        # from an application's own public manifest.json.
        return current if current.exists() else directory / "manifest.json"

    def snapshot(self) -> dict:
        """Return the accepted release pointer, independently of candidate activity."""
        value = json.loads(self.ledger.get("live_frontend") or "{}")
        return {"sha": value.get("sha"), "previous_sha": value.get("previous_sha"),
                "manifest_sha256": value.get("manifest_sha256"), "ready": bool(value.get("sha")),
                "published_at": value.get("published_at"), "mode": "live" if value else "bootstrap"}

    @staticmethod
    def _git(repo: Path, *args: str) -> bytes:
        result = subprocess.run(["git", "--no-replace-objects", "-C", str(repo),
                                 "-c", "core.hooksPath=" + os.devnull,
                                 "-c", "core.fsmonitor=false", *args],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=8,
                                env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
                                     "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_LAZY_FETCH": "1",
                                     "GIT_TERMINAL_PROMPT": "0"})
        if result.returncode or len(result.stdout) > MAX_ASSET:
            raise ValueError("Accepted frontend source is unavailable or too large")
        return result.stdout

    def publish(self, repository: Path, sha: str, evidence: dict) -> dict:
        """Publish ordinary static blobs only after exact test, stage and live gates."""
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha):
            raise ValueError("An exact qualified frontend commit is required")
        test = evidence.get("last_test") or {}
        lanes = {row["name"]: row for row in evidence.get("lanes", [])}
        if (evidence.get("qualification_sha") != sha or test.get("sha") != sha
                or test.get("passed") is not True
                or any(lanes.get(name, {}).get("sha") != sha
                       or lanes.get(name, {}).get("healthy") is not True
                       or lanes.get(name, {}).get("status") != "running"
                       for name in ("rapid-test", "stage", "live"))):
            raise ValueError("Frontend publication requires the same healthy qualified staged/live revision")
        repository = Path(repository)
        if repository.resolve(strict=True) != repository:
            raise ValueError("The accepted source repository changed location")
        if self._git(repository, "rev-parse", "--verify", sha + "^{commit}").decode().strip() != sha:
            raise ValueError("Accepted frontend commit identity differs")
        files, total = {}, 0
        for entry in self._git(repository, "ls-tree", "-r", "-z", sha, "--", "orchestration_interface/static").split(b"\0"):
            if not entry:
                continue
            header, name_bytes = entry.split(b"\t", 1)
            mode, kind, blob = header.decode().split()
            name = name_bytes.decode().removeprefix("orchestration_interface/static/")
            if not ASSET_NAME.fullmatch(name) or kind != "blob" or mode not in {"100644", "100755"}:
                raise ValueError("Frontend releases accept only ordinary named public assets")
            size = int(self._git(repository, "cat-file", "-s", blob))
            total += size
            if size > MAX_ASSET or total > MAX_RELEASE or len(files) >= 128:
                raise ValueError("Frontend release exceeds its bounded public asset scope")
            files[name] = self._git(repository, "cat-file", "blob", blob)
            if len(files[name]) != size:
                raise ValueError("Accepted frontend readback differs")
        if not {"index.html", "app.js", "style.css"} <= files.keys() or b"__OI_CSRF__" not in files["index.html"]:
            raise ValueError("Accepted frontend is missing its conversation entrypoints")
        manifest = {name: hashlib.sha256(body).hexdigest() for name, body in sorted(files.items())}
        encoded = json.dumps(manifest, sort_keys=True).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        with self.lock:
            self.root.mkdir(mode=0o700, exist_ok=True)
            if self.root.resolve() != self.root:
                raise ValueError("Frontend cache moved")
            destination = self.root / sha
            if not destination.exists():
                scratch = Path(tempfile.mkdtemp(prefix="release-", dir=self.root))
                try:
                    for name, body in files.items():
                        (scratch / name).write_bytes(body)
                        (scratch / name).chmod(0o400)
                    (scratch / ".manifest.json").write_bytes(encoded)
                    scratch.rename(destination)
                finally:
                    if scratch.exists():
                        shutil.rmtree(scratch)
            if _read(self._manifest_path(sha)) != encoded:
                raise ValueError("Existing immutable release cache differs")
            for name, expected in manifest.items():
                if hashlib.sha256(_read(destination / name)).hexdigest() != expected:
                    raise ValueError("Frontend release cache readback differs")
            previous = self.snapshot()
            registry = self._registry()
            registry[sha] = digest
            value = {"sha": sha, "previous_sha": previous["sha"] if previous["sha"] != sha else previous["previous_sha"],
                     "manifest_sha256": digest, "published_at": time.time()}
            self.ledger.set("live_frontend_releases", json.dumps(registry))
            self.ledger.set("live_frontend", json.dumps(value))
            self.ledger.record("frontend.live.published", sha, {**value, "assets": len(files)})
            return self.snapshot()

    def content(self, name: str, revision: str | None = None) -> bytes | None:
        """Read a known accepted revision, refusing corruption and unknown candidates."""
        if not isinstance(name, str) or not ASSET_NAME.fullmatch(name):
            raise ValueError("Unknown public presentation asset")
        with self.lock:
            revision = revision or self.snapshot()["sha"]
            if not revision:
                return None
            registry = self._registry()
            if revision not in registry or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", revision):
                raise ValueError("This presentation revision has not been accepted")
            encoded = _read(self._manifest_path(revision))
            if hashlib.sha256(encoded).hexdigest() != registry[revision]:
                raise ValueError("Accepted frontend manifest changed")
            manifest = json.loads(encoded)
            if name not in manifest:
                return None
            body = _read(self.root / revision / name)
            if hashlib.sha256(body).hexdigest() != manifest[name]:
                raise ValueError("Accepted frontend asset changed")
            return body

    def restore(self, sha: str, evidence: dict) -> dict:
        """Repoint a previously accepted release after a guarded healthy live rollback."""
        with self.lock:
            registry = self._registry()
            live = next((row for row in evidence.get("lanes", []) if row.get("name") == "live"), {})
            if (sha not in registry or live.get("sha") != sha or live.get("healthy") is not True
                    or live.get("status") != "running" or live.get("qualified") is not True):
                raise ValueError("Frontend rollback requires a previously accepted healthy qualified live deployment")
            # Read all accepted files before replacing the current presentation.
            manifest = json.loads(_read(self._manifest_path(sha)))
            for name in manifest:
                self.content(name, sha)
            previous = self.snapshot()
            value = {"sha": sha, "previous_sha": previous["sha"],
                     "manifest_sha256": registry[sha], "published_at": time.time()}
            self.ledger.set("live_frontend", json.dumps(value))
            self.ledger.record("frontend.live.restored", sha, value)
            return self.snapshot()

    def read_json(self, name: str) -> dict | None:
        """Read optional accepted data; role/capability validation stays with its owner."""
        if not name.endswith(".json"):
            raise ValueError("Choose a public JSON presentation asset")
        body = self.content(name)
        value = json.loads(body) if body is not None else None
        if value is not None and not isinstance(value, dict):
            raise ValueError("Public presentation data must be an object")
        return value


def prepare_html(content: bytes, token: str, revision: str | None, *, preview: bool = False,
                 asset_prefix: str = "/") -> bytes:
    """Bind assets to one release while keeping the real controller's local token."""
    content = content.replace(b"__OI_CSRF__", token.encode())
    content = content.replace(b"__OI_REVISION__", (revision or "bootstrap").encode())
    tag = ('' if b'name="oi-revision"' in content else
           '<meta name="oi-revision" content="' + (revision or "bootstrap") + '">')
    if preview:
        tag += '<meta name="oi-preview" content="true">'
    content = content.replace(b"</head>", tag.encode() + b"\n</head>")
    if not re.fullmatch(r"/(?:p/[a-f0-9]{32}/)?", asset_prefix):
        raise ValueError("Presentation assets require the selected project's local prefix")
    content = re.sub(rb'(["\'])/([A-Za-z0-9_-]+\.(?:js|css|json|svg|png|webp|ico))\1',
                     lambda m: m[1] + asset_prefix.encode() + m[2] +
                     (b"?v=" + revision.encode() if revision else b"") + m[1], content)
    return content
