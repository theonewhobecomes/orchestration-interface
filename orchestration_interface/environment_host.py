"""Commit-only Linux preview backends behind a separate, bounded loopback origin.

The tested execution ABI is Linux x86_64 with bubblewrap and seccomp. Other
platforms fail closed. No static rendering fallback can qualify a release.
"""

import base64
import concurrent.futures
import copy
import hashlib
import http.client
import importlib.metadata
import json
import os
import queue
import re
import selectors
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

LANES = ("rapid-dev", "rapid-test", "stage", "live")
RUNTIME_SPEC = {"schema_version": 1, "recipe": "orchestration-interface"}
MAX_RESPONSE = 1024 * 1024
MAX_REQUEST = 65536
MAX_CHECKPOINT_BYTES = 128 * 1024 * 1024
MAX_CHECKPOINT_ENTRIES = 4096
_PUBLIC_SUFFIXES = {".py", ".json", ".js", ".css", ".html"}
_GET = {"/", "/api/state", "/api/release", "/api/onboarding", "/api/assembly", "/api/projects", "/api/fleet-board", "/api/coordination",
        "/api/workspace/calendar", "/api/workspace/findings", "/api/workspace/report",
        "/workspace/report", "/api/artifacts", "/api/assembly/receipts"}
_POST = {"/api/chat", "/api/stop", "/api/project/brief", "/api/projects", "/api/orders",
         "/api/orders/cancel", "/api/runs/assess", "/api/assembly/open",
         "/api/assembly/choice", "/api/assembly/review", "/api/onboard/review",
         "/api/workspace/review"}

# Fixed controller code, installed before any candidate import. clone permits
# threads sharing this process's address space, never separate child processes.
_CONFINEMENT = r'''
import ctypes, errno, os, resource, socket, sys
if sys.platform != "linux" or os.uname().machine != "x86_64":
    raise RuntimeError("The tested sandbox ABI is Linux x86_64 only")
os.umask(0o077)
resource.setrlimit(resource.RLIMIT_AS, (1073741824, 1073741824))
resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
resource.setrlimit(resource.RLIMIT_FSIZE, (33554432, 33554432))
class Filter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte),
                ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint32)]
class Program(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("filter", ctypes.POINTER(Filter))]
instructions = [
    (0x20, 0, 0, 4),                    # seccomp_data.arch
    (0x15, 1, 0, 0xc000003e),           # AUDIT_ARCH_X86_64
    (0x06, 0, 0, 0x80000000),           # kill incompatible ABI
    (0x20, 0, 0, 0),                    # syscall number
    (0x45, 0, 1, 0x40000000),           # reject x32 ABI
    (0x06, 0, 0, 0x00050000 | errno.EPERM),
]
for number in (57, 58, 59, 322, 272, 308): # fork,vfork,execve,execveat,unshare,setns
    instructions.extend([(0x15, 0, 1, number),
                         (0x06, 0, 0, 0x00050000 | errno.EPERM)])
instructions.extend([
    (0x15, 0, 1, 435),                  # clone3: enable libc pthread fallback
    (0x06, 0, 0, 0x00050000 | errno.ENOSYS),
    (0x15, 1, 0, 56),                   # clone
    (0x06, 0, 0, 0x7fff0000),           # allow other syscalls in isolated namespace
    (0x20, 0, 0, 16),                   # clone flags
    (0x54, 0, 0, 0x10900),              # CLONE_THREAD | CLONE_SIGHAND | CLONE_VM
    (0x15, 0, 1, 0x10900),
    (0x06, 0, 0, 0x7fff0000),
    (0x06, 0, 0, 0x00050000 | errno.EPERM),
])
filters = (Filter * len(instructions))(*(Filter(*row) for row in instructions))
program = Program(len(instructions), filters)
libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(38, 1, 0, 0, 0) or libc.prctl(22, 2, ctypes.byref(program), 0, 0):
    raise OSError(ctypes.get_errno(), "Unable to install the preview syscall boundary")
'''

_BRIDGE = _CONFINEMENT + r'''
import base64, http.client, json, threading
from pathlib import Path
wire = sys.stdout
sys.stdout = sys.stderr
sys.path.insert(0, "/app")
from orchestration_interface.ledger import Ledger
from orchestration_interface.runtime import Director
from orchestration_interface.server import make_server
class OfflineDirector(Director):
    def check(self):
        raise ValueError("Model providers are disabled in this isolated preview")
    def chat(self, text):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 20000:
            raise ValueError("Enter a bounded local message")
        self.ledger.add_message("user", text.strip())
        self.ledger.add_message("system", "Stored locally in this preview. Model providers are disabled; no model reply was generated.")
    def snapshot(self):
        return {**super().snapshot(), "provider": "disabled", "mode": "isolated_preview"}
ledger = Ledger(Path("/state/runtime"))
director = OfflineDirector(ledger, Path("/workspace"), "/provider-disabled")
server = make_server(ledger, director, port=0)
worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
worker.start()
port = server.server_address[1]
print(json.dumps({"ready": True, "port": port, "providers": "disabled"}), file=wire, flush=True)
try:
    while True:
        line = sys.stdin.buffer.readline(131073)
        if not line:
            break
        if len(line) > 131072 or not line.endswith(b"\n"):
            break
        request = json.loads(line)
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            body = base64.b64decode(request["body"], validate=True)
            headers = {"Content-Type": "application/json"}
            if request.get("token"):
                headers["X-OI-Token"] = request["token"]
            if request["method"] == "POST":
                headers["Origin"] = "http://127.0.0.1:" + str(port)
            connection.request(request["method"], request["path"], body=body or None, headers=headers)
            response = connection.getresponse()
            content = response.read(1048577)
            if len(content) > 1048576:
                raise ValueError("Candidate response exceeded the preview limit")
            result = {"id": request["id"], "status": response.status,
                      "content_type": response.getheader("Content-Type", "application/octet-stream")[:128],
                      "body": base64.b64encode(content).decode("ascii")}
        except Exception:
            result = {"id": request["id"], "error": "Candidate HTTP request failed"}
        finally:
            connection.close()
        print(json.dumps(result), file=wire, flush=True)
finally:
    server.shutdown()
    worker.join(timeout=2)
    server.workflow.close()
    director.close()
    server.server_close()
'''

_REGRESSION = _CONFINEMENT + r'''
import json, unittest
sys.path.insert(0, "/app")
suite = unittest.TestLoader().discover("/trusted-tests", pattern="test_*.py")
result = unittest.TextTestRunner(stream=sys.stderr, verbosity=1).run(suite)
print(json.dumps({"passed": result.wasSuccessful(), "tests_run": result.testsRun,
                  "failures": len(result.failures), "errors": len(result.errors)}), flush=True)
raise SystemExit(0 if result.wasSuccessful() and result.testsRun >= 17 else 1)
'''


def _directory(path: Path) -> Path:
    path = Path(path).absolute()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.resolve() != path or not path.is_dir() or path.stat().st_mode & 0o077:
        raise ValueError("Preview storage must be a real owner-private directory")
    return path


def _capture(argv: list[str], directory: Path, environment: dict, timeout: float, limit: int) -> tuple[int, bytes]:
    """Bound child stdout while reading it, with an independent wall-clock limit."""
    process = subprocess.Popen(argv, cwd=directory, env=environment, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    deadline = time.monotonic() + timeout
    body = bytearray()
    os.set_blocking(process.stdout.fileno(), False)
    try:
        with selectors.DefaultSelector() as readable:
            readable.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not readable.select(remaining):
                    raise TimeoutError("Owned preview subprocess exceeded its time limit")
                chunk = os.read(process.stdout.fileno(), min(65536, limit + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > limit:
                    raise ValueError("Owned preview subprocess exceeded its output limit")
        code = process.wait(timeout=max(.01, deadline - time.monotonic()))
        return code, bytes(body)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=2)
        process.stdout.close()


class _Transport:
    def __init__(self, process: subprocess.Popen):
        self.process = process
        self.lock = threading.Lock()
        self.buffer = bytearray()
        self.serial = 0
        os.set_blocking(process.stdout.fileno(), False)
        os.set_blocking(process.stdin.fileno(), False)

    def _line(self, deadline: float) -> dict:
        with selectors.DefaultSelector() as ready:
            ready.register(self.process.stdout, selectors.EVENT_READ)
            while b"\n" not in self.buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not ready.select(remaining):
                    raise TimeoutError("Isolated backend response timed out")
                piece = os.read(self.process.stdout.fileno(), 65536)
                if not piece:
                    raise ValueError("Isolated backend exited")
                self.buffer.extend(piece)
                if len(self.buffer) > 2 * MAX_RESPONSE:
                    raise ValueError("Isolated protocol response exceeded its limit")
        line, _, rest = self.buffer.partition(b"\n")
        self.buffer = bytearray(rest)
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError("Invalid isolated protocol response")
        return value

    def ready(self) -> None:
        response = self._line(time.monotonic() + 12)
        if response.get("ready") is not True or response.get("providers") != "disabled":
            raise ValueError("Isolated backend did not become ready")

    def request(self, method: str, path: str, body: bytes = b"", token: str = "", timeout: float = 5) -> dict:
        deadline = time.monotonic() + timeout
        if not self.lock.acquire(timeout=timeout):
            raise TimeoutError("Isolated backend is busy")
        try:
            if self.process.poll() is not None:
                raise ValueError("Isolated backend is offline")
            self.serial += 1
            value = {"id": self.serial, "method": method, "path": path,
                     "body": base64.b64encode(body).decode(), "token": token}
            data = json.dumps(value).encode() + b"\n"
            with selectors.DefaultSelector() as writable:
                writable.register(self.process.stdin, selectors.EVENT_WRITE)
                while data:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not writable.select(remaining):
                        raise TimeoutError("Isolated backend request timed out")
                    data = data[os.write(self.process.stdin.fileno(), data):]
            response = self._line(deadline)
            if response.get("id") != self.serial or "error" in response:
                raise ValueError("Isolated backend request failed")
            content = base64.b64decode(response["body"], validate=True)
            if len(content) > MAX_RESPONSE or type(response.get("status")) is not int or not 100 <= response["status"] <= 599:
                raise ValueError("Invalid isolated HTTP response")
            return {"status": response["status"], "body": content,
                    "content_type": str(response.get("content_type", "application/octet-stream"))[:128]}
        finally:
            self.lock.release()

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        for stream in (self.process.stdin, self.process.stdout):
            if stream:
                stream.close()


class EnvironmentHost:
    """Own four isolated backends, each served through its own local proxy origin."""

    def __init__(self, directory: Path, controller_origin: str):
        self.directory = _directory(getattr(directory, "directory", directory))
        url = urlsplit(controller_origin)
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost"} or not url.port
                or url.username or url.password or url.query or url.fragment or url.path not in {"", "/"}):
            raise ValueError("Use the exact loopback controller origin")
        self.controller_port = url.port
        self.lock = threading.RLock()
        self.lane_locks = {lane: threading.Lock() for lane in LANES}
        self.instances: dict[str, dict] = {}
        self.closing = False
        self.launch_jobs: queue.Queue = queue.Queue()
        self.launcher = threading.Thread(target=self._launch_loop, daemon=True)
        self.launcher.start()
        self.receipts = {lane: {"status": "offline", "url": None, "port": None, "sha": None,
                                "healthy": False, "mode": "bwrap"} for lane in LANES}
        record = self.directory / "environment-host.json"
        if record.is_file() and not record.is_symlink():
            saved = json.loads(record.read_text())
            for lane in LANES:
                if lane in saved:
                    self.receipts[lane] = {**saved[lane], "status": "uncertain" if saved[lane].get("status") == "running" else saved[lane].get("status", "offline"),
                                           "url": None, "port": None, "healthy": False}
        self.trusted_tests = {}
        for name in ("test_ledger.py", "test_workflow_ledger.py"):
            path = Path(__file__).resolve().parent.parent / "tests" / name
            if not path.is_file():
                try:
                    distribution = importlib.metadata.distribution("orchestration-interface")
                    suffix = "share/orchestration-interface/blueprint/tests/" + name
                    matches = [item for item in distribution.files or ()
                               if str(item).replace("\\", "/").endswith(suffix)]
                    if len(matches) == 1:
                        path = Path(distribution.locate_file(matches[0]))
                except importlib.metadata.PackageNotFoundError:
                    pass
            if path.is_file() and not path.is_symlink() and path.stat().st_size <= 65536:
                self.trusted_tests[name] = path.read_bytes()

    def _launch_loop(self) -> None:
        # Linux parent-death signals follow the creating thread, not merely its
        # process. This thread outlives short-lived controller HTTP handlers.
        while True:
            job = self.launch_jobs.get()
            if job is None:
                return
            argv, result = job
            if not result.set_running_or_notify_cancel():
                continue
            try:
                result.set_result(subprocess.Popen(argv, env={"PATH": os.defpath},
                    cwd=self.directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=0))
            except Exception as exc:
                result.set_exception(exc)

    def _spawn(self, argv: list[str]) -> subprocess.Popen:
        result: concurrent.futures.Future = concurrent.futures.Future()
        with self.lock:
            if self.closing:
                raise ValueError("Environment host is closing")
            self.launch_jobs.put((argv, result))
        try:
            return result.result(timeout=10)
        except concurrent.futures.TimeoutError:
            if not result.cancel():
                def discard(done: Any) -> None:
                    try:
                        _Transport(done.result()).close()
                    except Exception:
                        pass
                result.add_done_callback(discard)
            raise TimeoutError("Preview launcher did not respond") from None

    def _persist(self) -> None:
        temporary = self.directory / ("receipt-" + uuid.uuid4().hex + ".json")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(self.receipts, stream, sort_keys=True)
        os.replace(temporary, self.directory / "environment-host.json")

    def _write_record(self, path: Path, value: dict) -> None:
        _directory(path.parent)
        temporary = path.parent / ("record-" + uuid.uuid4().hex + ".json")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(value, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)

    @staticmethod
    def _read_record(path: Path) -> dict:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "r") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode) or os.fstat(stream.fileno()).st_size > 4 * MAX_RESPONSE:
                raise ValueError("Invalid private lifecycle record")
            value = json.load(stream)
        if not isinstance(value, dict):
            raise ValueError("Invalid private lifecycle record")
        return value

    def _register_deployment(self, lane: str, sha: str, state: Path, deployment_id: str) -> dict:
        current = state.stat()
        record = {"id": deployment_id, "lane": lane, "sha": sha,
                  "state_relative": state.relative_to(self.directory).as_posix(),
                  "state_identity": [current.st_dev, current.st_ino],
                  "runtime_spec": copy.deepcopy(RUNTIME_SPEC), "created_at": time.time()}
        self._write_record(self.directory / "deployments" / (deployment_id + ".json"), record)
        return record

    def _deployment(self, lane: str, sha: str) -> dict:
        observed = self.instances.get(lane)
        identifier = observed.get("deployment_id") if observed else self.receipts[lane].get("deployment_id")
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
            raise ValueError("Deployment ownership is unavailable; start this lane once before removing its state")
        record = self._read_record(self.directory / "deployments" / (identifier + ".json"))
        if (record.get("id") != identifier or record.get("lane") != lane or record.get("sha") != sha
                or record.get("runtime_spec") != RUNTIME_SPEC):
            raise ValueError("Observed deployment differs from the selected lane and revision")
        return record

    def _owned_state(self, record: dict) -> Path:
        relative = Path(record.get("state_relative", ""))
        if (relative.is_absolute() or ".." in relative.parts or len(relative.parts) != 3
                or relative.parts[:2] != ("instances", record["lane"])):
            raise ValueError("Deployment state is outside its owned lane")
        source = self.directory / relative
        if source.resolve(strict=True) != source or not source.is_dir():
            raise ValueError("Deployment state moved or contains a link")
        info = source.stat()
        if ([info.st_dev, info.st_ino] != record["state_identity"] or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise ValueError("Deployment state ownership changed")
        return source

    @staticmethod
    def _state_files(source: Path, destination: Path | None = None) -> dict:
        """Read only stable ordinary files, through anchored non-following descriptors."""
        manifest: dict[str, dict] = {}
        total = 0

        def visit(fd: int, relative: Path, target: Path | None, depth: int) -> None:
            nonlocal total
            if depth > 32:
                raise ValueError("Runtime state exceeds the checkpoint depth limit")
            names = sorted(item.name for item in os.scandir(fd))
            for name in names:
                if len(manifest) >= MAX_CHECKPOINT_ENTRIES:
                    raise ValueError("Runtime state exceeds the checkpoint file limit")
                before = os.stat(name, dir_fd=fd, follow_symlinks=False)
                key = (relative / name).as_posix()
                mode = stat.S_IMODE(before.st_mode)
                if stat.S_ISDIR(before.st_mode):
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        if target is not None:
                            (target / name).mkdir(mode=0o700)
                        manifest[key] = {"kind": "directory", "mode": mode}
                        visit(child, relative / name, target / name if target is not None else None, depth + 1)
                        if target is not None:
                            (target / name).chmod(mode)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:
                    total += before.st_size
                    if total > MAX_CHECKPOINT_BYTES or before.st_size > 32 * MAX_RESPONSE:
                        raise ValueError("Runtime state exceeds the checkpoint byte limit")
                    opened = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
                    digest = hashlib.sha256()
                    size = 0
                    output = (target / name).open("xb") if target is not None else None
                    try:
                        with os.fdopen(opened, "rb") as stream:
                            actual = os.fstat(stream.fileno())
                            if (actual.st_dev, actual.st_ino) != (before.st_dev, before.st_ino):
                                raise ValueError("Runtime state changed during checkpoint")
                            while chunk := stream.read(65536):
                                size += len(chunk)
                                if size > before.st_size:
                                    raise ValueError("Runtime state grew during checkpoint")
                                digest.update(chunk)
                                if output:
                                    output.write(chunk)
                            after = os.fstat(stream.fileno())
                        linked = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        identity = lambda row: (row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns, row.st_ctime_ns)
                        if identity(before) != identity(after) or identity(after) != identity(linked) or size != before.st_size:
                            raise ValueError("Runtime state changed during checkpoint")
                    finally:
                        if output:
                            output.close()
                    if target is not None:
                        (target / name).chmod(mode)
                    manifest[key] = {"kind": "file", "mode": mode, "bytes": size, "sha256": digest.hexdigest()}
                else:
                    raise ValueError("Runtime checkpoints refuse links and special files")
            if names != sorted(item.name for item in os.scandir(fd)):
                raise ValueError("Runtime state directory changed during checkpoint")

        root = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            visit(root, Path(), destination, 0)
        finally:
            os.close(root)
        return manifest

    def _checkpoint_closed(self, record: dict, identifier: str | None = None, *, move: bool = False) -> dict:
        identifier = identifier or uuid.uuid4().hex
        if not re.fullmatch(r"[0-9a-f]{32}", identifier):
            raise ValueError("Invalid checkpoint identity")
        root = self.directory / "checkpoints" / identifier
        receipt = root / "checkpoint.json"
        if receipt.exists():
            saved = self._read_record(receipt)
            if saved.get("deployment") != record:
                raise ValueError("Checkpoint request identity was reused for a different deployment")
            if saved.get("complete"):
                return copy.deepcopy(saved["summary"])
        else:
            _directory(root)
            self._write_record(receipt, {"complete": False, "deployment": record, "move": move})
        target = root / "state"
        if move:
            if not target.exists():
                source = self._owned_state(record)
                self._state_files(source)
                os.rename(source, target)
            info = target.stat()
            if target.resolve() != target or [info.st_dev, info.st_ino] != record["state_identity"]:
                raise ValueError("Quarantined runtime state differs from the owned deployment")
            manifest = self._state_files(target)
        else:
            source = self._owned_state(record)
            if target.exists():
                raise ValueError("An incomplete checkpoint requires inspection")
            _directory(target)
            manifest = self._state_files(source, target)
            if self._state_files(target) != manifest:
                raise ValueError("Runtime checkpoint readback differs")
        summary = {"id": identifier, "lane": record["lane"], "sha": record["sha"],
                   "deployment_id": record["id"], "created_at": time.time(),
                   "mode": "state_and_revision", "consistency": "stopped_owned_process_state",
                   "file_count": len(manifest), "state_bytes": sum(row.get("bytes", 0) for row in manifest.values())}
        self._write_record(self.directory / "deployment-checkpoints" / (record["id"] + ".json"),
                           {"lane": record["lane"], "checkpoint_id": identifier})
        self._write_record(receipt, {"complete": True, "deployment": record, "summary": summary,
                                     "manifest": manifest, "move": move})
        return copy.deepcopy(summary)

    def checkpoint_info(self, identifier: str) -> dict:
        """Return only a known immutable checkpoint descriptor, never arbitrary paths."""
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
            raise ValueError("Invalid checkpoint identity")
        record = self._read_record(self.directory / "checkpoints" / identifier / "checkpoint.json")
        if not record.get("complete") or record.get("summary", {}).get("id") != identifier:
            raise ValueError("Runtime checkpoint is incomplete")
        return copy.deepcopy(record["summary"])

    def previous_checkpoint(self, lane: str, deployment_id: str) -> dict | None:
        if lane not in LANES or not isinstance(deployment_id, str) or not re.fullmatch(r"[0-9a-f]{32}", deployment_id):
            return None
        index = self.directory / "deployment-checkpoints" / (deployment_id + ".json")
        if not index.exists():
            return None
        record = self._read_record(index)
        checkpoint = self.checkpoint_info(record["checkpoint_id"])
        if checkpoint["lane"] != lane or checkpoint["deployment_id"] != deployment_id:
            raise ValueError("Checkpoint index ownership differs")
        return checkpoint

    @staticmethod
    def _git(repo: Path, *args: str) -> bytes:
        git = shutil.which("git", path=os.defpath)
        if not git:
            raise ValueError("Git is required for committed preview exports")
        code, body = _capture([git, "--no-replace-objects", "-C", str(repo), "-c", "core.hooksPath=" + os.devnull,
            "-c", "core.fsmonitor=false", *args], repo, {"PATH": os.defpath, "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0"}, 5, MAX_RESPONSE)
        if code:
            raise ValueError("Committed source is unavailable")
        return body

    def _export(self, repo: Path, sha: str) -> Path:
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha):
            raise ValueError("Select an exact commit SHA")
        repo = Path(repo).resolve(strict=True)
        if self._git(repo, "rev-parse", "--verify", sha + "^{commit}").decode().strip() != sha:
            raise ValueError("Preview commit identity differs")
        tree = self._git(repo, "ls-tree", "-r", "-z", sha, "--", "orchestration_interface")
        if len(tree) > 1024 * 1024:
            raise ValueError("Committed source listing exceeded its limit")
        files, total = {}, 0
        for row in tree.split(b"\0"):
            if not row:
                continue
            info, encoded_name = row.split(b"\t", 1)
            mode, kind, object_id = info.decode().split()
            name = encoded_name.decode("utf-8")
            relative = Path(name)
            if (relative.is_absolute() or ".." in relative.parts or any(part.startswith(".") for part in relative.parts)
                    or relative.parts[0] != "orchestration_interface"):
                raise ValueError("Invalid committed public source path")
            if relative.suffix not in _PUBLIC_SUFFIXES:
                continue
            if mode not in {"100644", "100755"} or kind != "blob" or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", object_id):
                raise ValueError("Preview exports accept regular committed source only")
            size = int(self._git(repo, "cat-file", "-s", object_id))
            total += size
            if size > MAX_RESPONSE or total > 8 * MAX_RESPONSE or len(files) >= 512:
                raise ValueError("Committed preview source exceeds its fixed budget")
            files[name] = self._git(repo, "cat-file", "blob", object_id)
            if len(files[name]) != size:
                raise ValueError("Committed source readback differs")
        required = {"orchestration_interface/__init__.py", "orchestration_interface/server.py",
                    "orchestration_interface/ledger.py", "orchestration_interface/runtime.py",
                    "orchestration_interface/static/index.html"}
        if not required <= files.keys():
            raise ValueError("Commit is missing the application entrypoints")
        source = _directory(self.directory / ("export-" + uuid.uuid4().hex))
        for name, body in files.items():
            target = source / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            target.write_bytes(body)
            target.chmod(0o444)
        return source

    @staticmethod
    def _sandbox(source: Path, state: Path, code: str, tests: Path | None = None) -> list[str]:
        bwrap = shutil.which("bwrap", path=os.defpath)
        if sys.platform != "linux" or not bwrap:
            raise ValueError("Isolated candidate backends require Linux x86_64 and bubblewrap")
        command = [bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
                   "--hostname", "oi-preview", "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
                   "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64",
                   "--ro-bind", str(source), "/app", "--bind", str(state), "/state",
                   "--symlink", "/state/workspace", "/workspace", "--proc", "/proc", "--dev", "/dev",
                   "--tmpfs", "/tmp", "--clearenv", "--setenv", "PATH", "/usr/bin",
                   "--setenv", "TMPDIR", "/tmp", "--chdir", "/app"]
        if tests:
            command.extend(["--ro-bind", str(tests), "/trusted-tests"])
        command.extend(["/usr/bin/python3", "-I", "-S", "-B", "-c", code])
        return command

    def _launch(self, lane: str, repository: Path, sha: str, spec: dict,
                state_override: Path | None = None) -> dict:
        source = self._export(repository, sha)
        state = _directory(state_override or self.directory / "instances" / lane / sha)
        _directory(state / "workspace")
        deployment_id = uuid.uuid4().hex
        ownership = self._register_deployment(lane, sha, state, deployment_id)
        process = None
        instance = None
        transport = None
        try:
            process = self._spawn(self._sandbox(source, state, _BRIDGE))
            transport = _Transport(process)
            transport.ready()
            instance = {"source": source, "state": state, "transport": transport, "process": process,
                        "sha": sha, "runtime_spec": copy.deepcopy(spec), "mode": "bwrap", "isolated": True,
                        "deployment_id": deployment_id, "ownership": ownership}
            server = self._proxy(instance)
            instance["server"] = server
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
            instance["worker"] = worker
            worker.start()
            self._smoke(instance, persistence=False)
            return instance
        except Exception:
            if instance and instance.get("server"):
                self._dispose(instance)
            else:
                if transport:
                    transport.close()
                elif process:
                    _Transport(process).close()
                self._remove_export(source)
            raise

    def _proxy(self, instance: dict) -> HTTPServer:
        owner = self

        class Proxy(HTTPServer):
            request_queue_size = 4

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def setup(self) -> None:
                super().setup()
                self.connection.settimeout(3)

            def reply(self, status: int, body: bytes, content_type: str) -> None:
                if "\r" in content_type or "\n" in content_type:
                    content_type = "application/octet-stream"
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors http://127.0.0.1:" + str(owner.controller_port) + " http://localhost:" + str(owner.controller_port))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def handle_request(self) -> None:
                parsed = urlsplit(self.path)
                plain = unquote(parsed.path)
                current = {"127.0.0.1:" + str(self.server.server_port), "localhost:" + str(self.server.server_port)}
                origins = {"http://" + host for host in current}
                if (self.headers.get("Host") not in current or parsed.scheme or parsed.netloc or parsed.fragment
                        or len(self.path) > 2048 or not plain.startswith("/") or "\\" in plain
                        or "\0" in plain or ".." in plain.split("/") or plain.startswith("//")):
                    self.reply(403, b'{"error":"Invalid preview request"}', "application/json")
                    return
                if self.command == "POST" and (self.headers.get("Origin") not in origins
                        or self.headers.get("Sec-Fetch-Site") == "cross-site"):
                    self.reply(403, b'{"error":"Preview writes require the preview origin"}', "application/json")
                    return
                local = re.sub(r"^/p/[a-f0-9]{32}(?=/)", "", plain)
                allowed = local in (_GET if self.command == "GET" else _POST)
                if self.command == "GET" and re.fullmatch(r"/[A-Za-z0-9_.-]+\.(?:js|css|json|png|webp|svg|ico)", local):
                    allowed = True
                if not allowed:
                    self.reply(403, b'{"error":"Provider and environment management actions are disabled in this preview"}', "application/json")
                    return
                body = b""
                if self.command == "POST":
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        if not 0 < length <= MAX_REQUEST or self.headers.get_content_type() != "application/json":
                            raise ValueError()
                        body = self.rfile.read(length)
                        if len(body) != length or not isinstance(json.loads(body), dict):
                            raise ValueError()
                    except (ValueError, TimeoutError):
                        self.reply(400, b'{"error":"Use a bounded JSON object"}', "application/json")
                        return
                try:
                    result = instance["transport"].request(self.command, self.path, body,
                        self.headers.get("X-OI-Token", "")[:256])
                    self.reply(result["status"], result["body"], result["content_type"])
                except (OSError, ValueError, TimeoutError):
                    self.reply(502, b'{"error":"Isolated backend unavailable"}', "application/json")

            do_GET = handle_request
            do_POST = handle_request

            def do_DELETE(self) -> None:
                self.reply(405, b"Method unavailable", "text/plain")

            do_PUT = do_DELETE
            do_PATCH = do_DELETE
            do_OPTIONS = do_DELETE

        return Proxy(("127.0.0.1", 0), Handler)

    @staticmethod
    def _http(instance: dict, method: str, path: str, payload: dict | None = None, token: str = "") -> dict:
        port = instance["server"].server_port
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
        try:
            headers = {"Origin": "http://127.0.0.1:" + str(port), "Content-Type": "application/json", "X-OI-Token": token}
            connection.request(method, path, body=json.dumps(payload).encode() if payload is not None else None, headers=headers)
            response = connection.getresponse()
            body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise ValueError("Preview smoke response exceeded its limit")
            return {"status": response.status, "body": body, "headers": dict(response.getheaders())}
        finally:
            connection.close()

    def _smoke(self, instance: dict, persistence: bool) -> list[dict]:
        checks = []
        page = self._http(instance, "GET", "/")
        if page["status"] != 200 or b"<html" not in page["body"].lower():
            raise ValueError("Committed candidate HTML did not render")
        token = re.search(rb'<meta\s+name="oi-token"\s+content="([^"]+)"', page["body"])
        if not token or token[1] == b"__OI_CSRF__":
            raise ValueError("Candidate did not supply its own preview token")
        checks.append({"id": "candidate_html", "passed": True})
        state = self._http(instance, "GET", "/api/state")
        value = json.loads(state["body"])
        if state["status"] != 200 or value.get("director", {}).get("provider") != "disabled":
            raise ValueError("Candidate providers are not disabled")
        checks.append({"id": "candidate_http_state", "passed": True})
        calendar = self._http(instance, "GET", "/api/workspace/calendar")
        if calendar["status"] != 200 or not isinstance(json.loads(calendar["body"]).get("items"), list):
            raise ValueError("Candidate calendar HTTP failed")
        checks.append({"id": "candidate_calendar", "passed": True})
        if persistence:
            text = "Isolated preview qualification " + uuid.uuid4().hex
            posted = self._http(instance, "POST", "/api/chat", {"text": text}, token[1].decode())
            saved = self._http(instance, "GET", "/api/state")
            if posted["status"] != 202 or not any(row.get("role") == "user" and row.get("text") == text
                    for row in json.loads(saved["body"]).get("messages", [])):
                raise ValueError("Candidate local conversation persistence failed")
            checks.append({"id": "local_sqlite_chat_without_inference", "passed": True})
            blocked = self._http(instance, "POST", "/api/runs/start", {}, token[1].decode())
            if blocked["status"] != 403:
                raise ValueError("Preview provider actions were not denied")
            checks.append({"id": "provider_actions_denied", "passed": True})
        return checks

    def start(self, lane: str, repository_path: Path, sha: str, runtime_spec: dict) -> dict:
        """Health a new exact-commit instance before replacing the prior lane."""
        if lane not in LANES or runtime_spec != RUNTIME_SPEC:
            raise ValueError("Use a fixed environment lane and the controller runtime recipe")
        with self.lane_locks[lane]:
            with self.lock:
                if self.closing:
                    raise ValueError("Environment host is closing")
                old = self.instances.get(lane)
                if old and old["sha"] == sha and old["process"].poll() is None:
                    row = self._row(old)
                    if not row["healthy"]:
                        raise ValueError("Same-commit preview is unhealthy; stop it explicitly before restarting")
                    return row
                previous = copy.deepcopy(self.receipts[lane])
            previous_checkpoint = None
            checkpoint_error = ""
            if not old and previous.get("deployment_id") and previous.get("sha"):
                try:
                    previous_checkpoint = self._checkpoint_closed(self._deployment(lane, previous["sha"]))
                except (OSError, ValueError) as exc:
                    checkpoint_error = str(exc)[:250]
            instance = self._launch(lane, repository_path, sha, runtime_spec)
            result = self._row(instance)
            if not result["healthy"]:
                self._dispose(instance)
                raise ValueError("Replacement preview lost health before acceptance")
            error = None
            with self.lock:
                if self.closing:
                    self._dispose(instance)
                    raise ValueError("Environment host is closing")
                previous_receipt = self.receipts[lane]
                self.instances[lane] = instance
                self.receipts[lane] = result
                try:
                    self._persist()
                except Exception as exc:
                    if old:
                        self.instances[lane] = old
                    else:
                        self.instances.pop(lane, None)
                    self.receipts[lane] = previous_receipt
                    error = exc
            if error:
                self._dispose(instance)
                raise error
            if old:
                self._dispose(old)
                try:
                    previous_checkpoint = self._checkpoint_closed(old["ownership"])
                except (OSError, ValueError) as exc:
                    checkpoint_error = str(exc)[:250]
            result = copy.deepcopy(result)
            result["previous_checkpoint"] = previous_checkpoint
            if checkpoint_error:
                result["checkpoint_error"] = checkpoint_error
            return result

    def _row(self, instance: dict) -> dict:
        alive = instance["process"].poll() is None
        healthy = False
        if alive:
            try:
                response = instance["transport"].request("GET", "/api/state", timeout=1)
                healthy = response["status"] == 200 and json.loads(response["body"]).get("director", {}).get("provider") == "disabled"
            except (OSError, ValueError, TimeoutError):
                pass
        port = instance["server"].server_port if alive else None
        return {"status": "running" if alive else "failed", "healthy": healthy,
                "health_checked_at": time.time(), "url": "http://127.0.0.1:" + str(port) if port else None,
                "port": port, "sha": instance["sha"], "runtime_spec": copy.deepcopy(instance["runtime_spec"]),
                "mode": "bwrap", "isolated": True, "candidate_backend": True,
                "deployment_id": instance["deployment_id"],
                "state_relative": instance["ownership"]["state_relative"],
                "state_identity": instance["ownership"]["state_identity"],
                "providers": "disabled", "supported_platform": "Linux x86_64",
                "limits": {"address_space_bytes": 1073741824, "tasks": 64, "cpu_seconds": 120,
                           "file_bytes": 33554432, "file_descriptors": 128}}

    def snapshot(self) -> dict[str, dict]:
        """Observe owned process/HTTP health; never restart or inspect other services."""
        with self.lock:
            for lane, instance in self.instances.items():
                self.receipts[lane] = self._row(instance)
            return copy.deepcopy(self.receipts)

    def delete_deployment(self, lane: str, expected_sha: str, operation_id: str) -> dict:
        """Stop one owned deployment and atomically quarantine its exact state."""
        if lane not in LANES or not re.fullmatch(r"[0-9a-f]{32}", operation_id):
            raise ValueError("Invalid lane deletion identity")
        request = self.directory / "lifecycle" / (operation_id + ".json")
        with self.lane_locks[lane]:
            if request.exists():
                intent = self._read_record(request)
                if intent.get("kind") != "delete" or intent.get("lane") != lane or intent.get("sha") != expected_sha:
                    raise ValueError("Lifecycle request identity changed")
                if intent.get("complete"):
                    return copy.deepcopy(intent["result"])
                record = intent["deployment"]
            else:
                record = self._deployment(lane, expected_sha)
                self._owned_state(record)
                intent = {"kind": "delete", "lane": lane, "sha": expected_sha,
                          "deployment": record, "complete": False}
                self._write_record(request, intent)
            with self.lock:
                instance = self.instances.get(lane)
                if instance and instance["deployment_id"] != record["id"]:
                    raise ValueError("A newer deployment owns this lane")
            if instance:
                self._dispose(instance)
                with self.lock:
                    self.instances.pop(lane, None)
            checkpoint = self._checkpoint_closed(record, operation_id, move=True)
            result = {"status": "deleted", "sha": expected_sha, "healthy": False,
                      "url": None, "port": None, "deployment_id": record["id"],
                      "runtime_spec": copy.deepcopy(RUNTIME_SPEC), "checkpoint": checkpoint,
                      "data_quarantined": True, "mode": "state_and_revision"}
            with self.lock:
                self.receipts[lane] = copy.deepcopy(result)
                self._persist()
            self._write_record(request, {**intent, "complete": True, "result": result})
            return result

    def restore_checkpoint(self, lane: str, repository_path: Path, sha: str, runtime_spec: dict,
                           checkpoint_id: str, operation_id: str,
                           *, expected_deployment_id: str | None = None) -> dict:
        """Start a fresh state incarnation from one verified private checkpoint."""
        if (lane not in LANES or runtime_spec != RUNTIME_SPEC
                or not re.fullmatch(r"[0-9a-f]{32}", operation_id)):
            raise ValueError("Invalid restore request")
        checkpoint = self.checkpoint_info(checkpoint_id)
        if checkpoint["lane"] != lane or checkpoint["sha"] != sha:
            raise ValueError("Checkpoint is not this lane's recorded deployment")
        request = self.directory / "lifecycle" / (operation_id + ".json")
        with self.lane_locks[lane]:
            if request.exists():
                prior = self._read_record(request)
                if (prior.get("kind"), prior.get("lane"), prior.get("sha"), prior.get("checkpoint_id")) != (
                        "restore", lane, sha, checkpoint_id):
                    raise ValueError("Restore operation identity changed")
                if prior.get("complete"):
                    return copy.deepcopy(prior["result"])
            current = self.instances.get(lane)
            attached = current.get("deployment_id") if current else self.receipts[lane].get("deployment_id")
            if expected_deployment_id is not None and attached != expected_deployment_id:
                raise ValueError("The attached deployment changed after the restore review")
            intent = {"kind": "restore", "lane": lane, "sha": sha,
                      "checkpoint_id": checkpoint_id, "complete": False}
            self._write_record(request, intent)
            sealed = self._read_record(self.directory / "checkpoints" / checkpoint_id / "checkpoint.json")
            data = self.directory / "checkpoints" / checkpoint_id / "state"
            if data.resolve(strict=True) != data or self._state_files(data) != sealed["manifest"]:
                raise ValueError("Saved runtime state changed after its checkpoint")
            state = self.directory / "instances" / lane / ("restore-" + operation_id)
            if state.exists():
                raise ValueError("An interrupted restore state requires inspection")
            _directory(state)
            if self._state_files(data, state) != sealed["manifest"] or self._state_files(state) != sealed["manifest"]:
                raise ValueError("Restored runtime state differs from its checkpoint")
            old = self.instances.get(lane)
            old_receipt = copy.deepcopy(self.receipts[lane])
            old_record = None
            try:
                if old_receipt.get("deployment_id") and old_receipt.get("sha") and old_receipt.get("status") != "deleted":
                    old_record = self._deployment(lane, old_receipt["sha"])
            except (OSError, ValueError):
                pass
            instance = self._launch(lane, repository_path, sha, runtime_spec, state_override=state)
            result = self._row(instance)
            if not result["healthy"]:
                self._dispose(instance)
                raise ValueError("Restored deployment failed its health check")
            try:
                with self.lock:
                    self.instances[lane] = instance
                    self.receipts[lane] = result
                    self._persist()
            except Exception:
                with self.lock:
                    if old:
                        self.instances[lane] = old
                    else:
                        self.instances.pop(lane, None)
                    self.receipts[lane] = old_receipt
                self._dispose(instance)
                raise
            previous_checkpoint = None
            if old:
                self._dispose(old)
            if old_record is not None:
                try:
                    previous_checkpoint = self._checkpoint_closed(old_record)
                except (OSError, ValueError):
                    pass
            result = {**result, "restored_checkpoint_id": checkpoint_id,
                      "restore_mode": "state_and_revision", "previous_checkpoint": previous_checkpoint}
            self._write_record(request, {**intent, "complete": True, "result": result})
            return copy.deepcopy(result)

    def qualify(self, sha: str, repo_path: Path) -> dict:
        """Run the pinned controller regression suite and independent candidate HTTP smoke."""
        instance = None
        checks = []
        report = {"passed": False, "sha": sha, "checks": checks, "mode": "unavailable",
                  "isolated": False, "candidate_backend": False, "tests_run": 0,
                  "scope": "Controller-pinned ledger/workflow regressions and offline candidate HTTP smoke"}
        try:
            if len(self.trusted_tests) != 2:
                raise ValueError("Controller-pinned regression sources are unavailable")
            instance = self._launch("qualification-" + uuid.uuid4().hex, repo_path, sha, RUNTIME_SPEC)
            report.update(mode="bwrap", isolated=True, candidate_backend=True)
            checks.extend(self._smoke(instance, persistence=True))
            trusted = _directory(self.directory / ("trusted-tests-" + uuid.uuid4().hex))
            for name, body in self.trusted_tests.items():
                (trusted / name).write_bytes(body)
                (trusted / name).chmod(0o444)
            try:
                code, output = _capture(self._sandbox(instance["source"], instance["state"], _REGRESSION, trusted),
                                        self.directory, {"PATH": os.defpath}, 20, 8192)
                summary = json.loads(output)
                report["tests_run"] = summary.get("tests_run", 0)
                passed = code == 0 and summary.get("passed") is True and summary.get("tests_run", 0) >= 17
                checks.append({"id": "controller_pinned_regressions", "passed": passed,
                    "tests_run": report["tests_run"], "sources": {name: hashlib.sha256(body).hexdigest()
                    for name, body in self.trusted_tests.items()}})
                report["passed"] = passed
            finally:
                self._remove_export(trusted)
        except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as exc:
            report["error"] = str(exc)[:250]
        finally:
            if instance:
                self._dispose(instance)
        return report

    @staticmethod
    def _remove_export(source: Path) -> None:
        if source.is_dir() and not source.is_symlink():
            for root, directories, files in os.walk(source):
                Path(root).chmod(0o700)
            shutil.rmtree(source)

    def _dispose(self, instance: dict) -> None:
        server = instance.get("server")
        if server:
            server.shutdown()
            instance["worker"].join(timeout=2)
            server.server_close()
        instance["transport"].close()
        self._remove_export(instance["source"])

    def stop(self, lane: str) -> dict:
        """Stop only the named preview; retain its lane-private SQLite state."""
        if lane not in LANES:
            raise ValueError("Unknown environment lane")
        with self.lane_locks[lane]:
            with self.lock:
                instance = self.instances.get(lane)
            if instance:
                self._dispose(instance)
            with self.lock:
                self.instances.pop(lane, None)
                self.receipts[lane] = {**self.receipts[lane], "status": "offline", "healthy": False,
                                       "url": None, "port": None}
                self._persist()
                return copy.deepcopy(self.receipts[lane])

    def close(self) -> None:
        """Close these four preview instances without changing any existing service."""
        with self.lock:
            self.closing = True
        for lane in LANES:
            self.stop(lane)
        self.launch_jobs.put(None)
        if self.launcher is not threading.current_thread():
            self.launcher.join(timeout=3)
