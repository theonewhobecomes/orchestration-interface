"""Run the newly verified development checkout on loopback until its owner exits."""

import http.client
import json
import os
import re
import selectors
import stat
import subprocess
import sys
from pathlib import Path

from .roster import manager_roles
from . import seed, readiness
from .ledger import Ledger

BOOT = """
import os, sys, threading
project = sys.argv.pop(1)
sys.path.append(project)
from orchestration_interface.cli import main
def watch_owner():
    sys.stdin.buffer.read(1)
    os._exit(0)
threading.Thread(target=watch_owner, daemon=True).start()
raise SystemExit(main())
"""


class Replica:
    def __init__(self, ledger: Ledger):
        self.ledger = ledger
        self.child: subprocess.Popen | None = None
        self.url: str | None = None
        self.plan_id: str | None = None

    def snapshot(self) -> dict:
        ready = self.child is not None and self.child.poll() is None and self.url is not None
        return {"status": "ready" if ready else "offline", "url": self.url if ready else None,
                "plan_id": self.plan_id}

    def start(self, plan: dict, executable: str) -> dict:
        """Launch only the clean, byte-verified candidate that this build produced."""
        if self.child and self.child.poll() is None:
            if self.plan_id == plan["id"]:
                return self.snapshot()
            raise ValueError("A development replica is already running for this project")
        if plan["status"] != "verified" or plan["choices"]["access"] != "Full send":
            raise ValueError("A verified Full send build is required")
        target = Path(plan["result"]["candidate"])
        if target.resolve(strict=True) != target or target != Path(plan["project"]) / "candidate":
            raise ValueError("Candidate location changed")
        expected = seed.sources()
        if seed.digest(expected) != plan["template_digest"]:
            raise ValueError("Blueprint changed after review")
        expected["orchestration_interface/preferences.json"] = json.dumps(
            {key: plan["choices"][key] for key in ("theme", "intent")}, sort_keys=True).encode() + b"\n"
        if seed.digest(expected) != plan["result"]["digest"]:
            raise ValueError("Candidate receipt changed")
        saved_report = self.ledger.get("workspace_report")
        if saved_report:
            saved = json.loads(saved_report)
            if saved.get("status") == "deployed" and saved.get("plan_id") == plan["id"]:
                document = readiness.current_report(target)
                if document.get("commit") != saved["commit"] or document.get("sha256") != saved["sha256"]:
                    raise ValueError("Published candidate changed before startup")
                expected[readiness.REPORT] = document["text"].encode()
        actual = set()
        for root, dirs, names in os.walk(target):
            folder = Path(root)
            if any((folder / name).is_symlink() for name in dirs + names):
                raise ValueError("Candidate contains a link")
            for name in names:
                rel = (folder / name).relative_to(target).as_posix()
                if rel == ".git":
                    continue
                item = folder / name
                info = item.lstat()
                if (rel not in expected or not stat.S_ISREG(info.st_mode)
                        or info.st_size != len(expected[rel]) or item.read_bytes() != expected[rel]):
                    raise ValueError("Candidate changed before startup")
                actual.add(rel)
        if actual != expected.keys():
            raise ValueError("Candidate is incomplete")
        state = target.parent / "state" / "candidate"
        if state.resolve() != state or (state.exists() and not state.is_dir()):
            raise ValueError("Candidate state is unavailable")
        argv = [sys.executable, "-I", "-B", "-S", "-c", BOOT, str(target),
                "--state-dir", str(state), "serve", "--project", str(target), "--codex", executable, "--port", "0"]
        env = {key: value for key, value in os.environ.items()
               if not (key.startswith(("OI_TARGET_", "OI_SYSTEM_")) and key.endswith("_TOKEN"))}
        self.plan_id = plan["id"]
        self.ledger.record("fleet.replica.starting", self.plan_id, {"candidate": str(target), "digest": plan["result"]["digest"]})
        self.child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      cwd=target, env=env)
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(self.child.stdout, selectors.EVENT_READ)
                if not ready.select(timeout=10):
                    raise ValueError("Candidate startup timed out")
                line = self.child.stdout.readline(256).decode().strip()
            port = re.fullmatch(r"Orchestration Interface: http://127\.0\.0\.1:(\d+)", line)
            if not port:
                raise ValueError("Candidate did not announce a loopback listener")
            connection = http.client.HTTPConnection("127.0.0.1", int(port[1]), timeout=4)
            try:
                connection.request("GET", "/api/fleet-board")
                reply = connection.getresponse()
                board = json.loads(reply.read(200001))
                expected_ids = {role["id"] for role in seed.catalog()["roles"]}
                expected_ids.update(role["id"] for role in manager_roles())
                if (reply.status != 200 or {agent["id"] for agent in board["agents"]} != expected_ids
                        or len(board["agents"]) != len(expected_ids)
                        or any(a["state"] != "offline" for a in board["agents"])):
                    raise ValueError("Candidate roster failed its cold-start check")
            finally:
                connection.close()
            self.url = "http://127.0.0.1:" + port[1]
            self.ledger.record("fleet.replica.ready", self.plan_id, self.snapshot())
            if saved_report and readiness.REPORT in expected:
                saved["url"] = self.url + "/workspace/report"
                self.ledger.set("workspace_report", json.dumps(saved))
            return self.snapshot()
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self.child is not None:
            self.child.stdin.close()
            try:
                self.child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait(timeout=3)
            self.child.stdout.close()
            self.child = None
            self.url = None
