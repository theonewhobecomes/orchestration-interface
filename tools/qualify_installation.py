#!/usr/bin/env python3
"""Qualify a real fresh ZIP installation through chat, a workflow and local release.

Model work requires --approve. Interrupted commands reuse their saved controller;
unacknowledged mutations are held for readback rather than submitted again.
"""

from __future__ import annotations

import argparse
import ast
from contextlib import closing
import hashlib
from html.parser import HTMLParser
import json
import os
import re
import stat
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchestration_interface.capacity import MAX_CAPACITY
from orchestration_interface.installer import Client
from orchestration_interface.seed import digest, hashes, sources

TASKS = {
    "assemble_environment": "Assess this running workspace, set operating bounds, flesh out every manager and agent team, and prove the full pipeline with a recorded live release.",
    "interface_change": "Change this running chat interface to a readable cyan and magenta theme and prove it through all four environments to live.",
    "environment_check": "Check this running environment for drift using the environment_check workflow and return a dated evidence-linked report without changing services or deploying.",
    "operational_review": "Run the operational_review playbook to inspect this workspace, verify retained originals, retrieve related evidence and experiences, compare the operating baseline and record proposed next work. Keep it read-only: no model assignments, policy adoption or deployment.",
    "capacity_probe": "Run capacity_probe to check routing and concurrency with a reviewed budget of small inference canaries. Use only selected configured providers, measure actual queue and response timing, and do not load models or deploy anything.",
}
READ_ONLY_WORKFLOWS = {"environment_check", "operational_review", "capacity_probe"}


def environment_identity(board: dict, release: dict) -> dict:
    """Keep stable deployment pointers separate from changing health observations."""
    return {"lanes": sorted(({key: row[key] for key in
                             ("name", "sha", "branch", "url", "pid", "runtime_id", "instance_id") if key in row}
                            for row in board.get("lanes", [])), key=lambda row: row["name"]),
            "release": {key: release.get(key) for key in ("sha", "manifest_sha256", "published_at")}}


def read_only_proof(item: dict, records: list[dict]) -> dict:
    """Verify a read-only result without implying a release or model execution."""
    if item.get("writes") != [] or item.get("candidate") or item.get("release"):
        raise ValueError("The read-only workflow acquired writes or a release")
    if item.get("handler", item.get("workflow")) == "capacity_probe":
        from orchestration_interface.organization import actors

        report, grant = item.get("capacity_report") or {}, item.get("probe") or {}
        requests = report.get("requests", [])
        limit = grant.get("count")
        route_ids = grant.get("route_ids")
        configuration = item.get("provider_routes") or {}
        routes = {row.get("id"): row for row in configuration.get("routes", []) if isinstance(row, dict)}
        roles = {row["id"] for row in actors() if row.get("team_id") == "inference" and row.get("execution") == "model"}
        if (type(limit) is not int or not 1 <= limit <= MAX_CAPACITY or not isinstance(requests, list)
                or not isinstance(route_ids, list) or not 1 <= len(route_ids) <= limit
                or any(not isinstance(key, str) or key not in routes for key in route_ids)
                or len(set(route_ids)) != len(route_ids)
                or not item.get("provider_revision") or configuration.get("revision") != item["provider_revision"]
                or len(requests) != limit or report.get("run_id") != item["id"] or report.get("status") != "completed"
                or report.get("deployments") != 0 or report.get("writes") != []
                or report.get("models_loaded_by_controller") is not False
                or report.get("requested") != limit or report.get("completed") != limit
                or any(report.get(key) != 0 for key in ("failed", "uncertain", "skipped"))
                or len({row.get("task_id") for row in requests}) != limit
                or len({row.get("nonce") for row in requests}) != limit):
            raise ValueError("The capacity check lacks its bounded unique-request report")
        probe_records = [row for row in records if row.get("phase") == "capacity_probe"]
        if (len(probe_records) != 2 * limit or any(row.get("status") not in {"assigned", "completed"} for row in probe_records)
                or any((row.get("receipt") or {}).get("provider_request_attempted") is True
                       and row.get("phase") != "capacity_probe" for row in records)):
            raise ValueError("The capacity check contains extra, failed or uncertain execution records")
        attempts = set()
        for index, row in enumerate(requests, 1):
            receipt = row.get("receipt") or {}
            role_id, route_id, nonce = row.get("role_id"), row.get("route_id"), row.get("nonce")
            if (not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{32}", nonce)
                    or row.get("index") != index or role_id not in roles
                    or route_id != route_ids[(index - 1) % len(route_ids)]
                    or row.get("task_id") != item["id"] + ":capacity-probe:" + str(index) + ":" + nonce):
                raise ValueError("The capacity request differs from its frozen route and issued task identity")
            expected_output = {"role_id": role_id, "nonce": nonce, "acknowledged": "bounded_probe_acknowledged"}
            if (row.get("status") != "completed" or row.get("output") != expected_output
                    or receipt.get("status") != "completed" or receipt.get("role_id") != role_id
                    or receipt.get("route_id") != route_id
                    or receipt.get("provider") != routes[route_id].get("provider")
                    or receipt.get("model") != routes[route_id].get("model")
                    or receipt.get("provider") in {None, "controller", "human"}
                    or receipt.get("provider_request_attempted") is not True
                    or receipt.get("inference_verified") is not True
                    or receipt.get("physical_execution_unconfirmed") is True
                    or not (receipt.get("generation_terminal_confirmed") is True or receipt.get("model_response_received") is True)):
                raise ValueError("The capacity check lacks its actual successful inference receipts")
            assigned = [record for record in probe_records if record.get("task_id") == row["task_id"] and record.get("status") == "assigned"]
            completed = [record for record in probe_records if record.get("task_id") == row["task_id"] and record.get("status") == "completed"]
            if (len(assigned) != 1 or len(completed) != 1
                    or any(record.get(key) != row[key] for record in (*assigned, *completed)
                           for key in ("role_id", "route_id", "nonce"))
                    or completed[0].get("receipt") != receipt or completed[0].get("output") != expected_output
                    or (assigned[0].get("receipt") or {}).get("provider_request_attempted") is not False
                    or not isinstance(receipt.get("id"), str) or not receipt["id"] or receipt["id"] in attempts):
                raise ValueError("The capacity report differs from its original assignment and terminal records")
            attempts.add(receipt["id"])
        if (len(attempts) != limit or report.get("attempted_requests") != limit
                or item.get("progress", {}).get("actual_model_calls") != limit
                or item.get("progress", {}).get("completed") != limit):
            raise ValueError("Capacity-check attempts do not match retained model records")
        return {"writes": [], "release": None, "deployments": 0, "model_calls": limit,
                "report_status": report["status"], "route_ids": grant["route_ids"],
                "peak": report.get("peak"), "elapsed_seconds": report.get("elapsed_seconds"),
                "scope": "Bounded inference canaries and controller admission; not general model quality or universal throughput."}
    if item.get("progress", {}).get("actual_model_calls") != 0:
        raise ValueError("The read-only workflow reports model assignments")
    for row in records:
        receipt = row.get("receipt") or {}
        if (receipt.get("provider") not in {None, "controller", "human"}
                or receipt.get("model_turn") is True or receipt.get("provider_request_attempted") is True
                or receipt.get("inference_verified") is True):
            raise ValueError("The read-only workflow contains a provider attempt")
    proof = {"writes": [], "release": None, "model_calls": 0, "deployments": 0}
    if item["workflow"] == "operational_review":
        report = item.get("operation_report") or {}
        expected = {row["id"]: row["operation"] for row in (item.get("runbook") or {}).get("steps", [])}
        steps = report.get("steps", [])
        if (not expected or not isinstance(steps, list) or len(steps) != len(expected)
                or {row.get("step_id"): row.get("operation") for row in steps} != expected
                or report.get("run_id") != item["id"] or report.get("status") not in {"completed", "needs_attention"}
                or report.get("model_calls") != 0 or report.get("deployments") != 0
                or report.get("policy_changes") != []):
            raise ValueError("The operational review does not prove its frozen read-only step graph")
        for row in steps:
            receipt = row.get("receipt") or {}
            if (receipt.get("provider") != "controller" or receipt.get("model_turn") is not False
                    or receipt.get("provider_request_attempted") is not False
                    or receipt.get("inference_verified") is not False
                    or (row.get("status") == "completed" and receipt.get("local_execution_confirmed") is not True)):
                raise ValueError("The operational review lacks its actual controller execution receipts")
        proof.update(report_status=report["status"], attention_required=item.get("attention_required", False),
                     step_count=len(steps), completed_steps=[row["step_id"] for row in steps if row.get("status") == "completed"],
                     source_ids=report.get("source_ids", []))
    return proof


def validate_recipe(files: dict[str, bytes]) -> None:
    """Reject a source recipe missing one of its own relative Python imports."""
    for name, body in files.items():
        if not name.startswith("orchestration_interface/") or not name.endswith(".py"):
            continue
        for node in ast.walk(ast.parse(body.decode(), filename=name)):
            if not isinstance(node, ast.ImportFrom) or node.level != 1:
                continue
            modules = [node.module.split(".")[0]] if node.module else [alias.name for alias in node.names
                                                                     if not alias.name.startswith("__")]
            for module in modules:
                if ("orchestration_interface/" + module + ".py" not in files and
                        "orchestration_interface/" + module + "/__init__.py" not in files):
                    raise ValueError("Public source recipe omits imported module: " + module)
    class Assets(HTMLParser):
        def handle_starttag(self, tag, attributes):
            values = dict(attributes)
            reference = values.get("src") if tag == "script" else values.get("href") if tag == "link" else None
            if not reference:
                return
            target = urllib.parse.urlsplit(reference)
            if target.scheme or target.netloc or not target.path.endswith((".js", ".css")):
                return
            name = "orchestration_interface/static/" + target.path.lstrip("/")
            if name not in files:
                raise ValueError("Public source recipe omits interface asset: " + name)
    index = files.get("orchestration_interface/static/index.html")
    if index is not None:
        Assets().feed(index.decode())


def extract_verified(archive: Path, destination: Path) -> dict:
    """Reject unsafe ZIP members before extracting any source into an empty folder."""
    if destination.exists():
        raise ValueError("Extraction requires a new empty destination")
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        if sum(row.file_size for row in members) > 32 * 1024**2:
            raise ValueError("The public package exceeds its fixed extraction bound")
        names = set()
        for row in members:
            path = PurePosixPath(row.filename)
            mode = row.external_attr >> 16
            if (not path.parts or path.parts[0] != "orchestration-interface" or path.is_absolute()
                    or ".." in path.parts or "\\" in row.filename
                    or row.filename.casefold() in names or stat.S_ISLNK(mode)
                    or stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}):
                raise ValueError("Unsafe or duplicate package member")
            names.add(row.filename.casefold())
        if package.testzip() is not None:
            raise ValueError("Package CRC verification failed")
        manifest = json.loads(package.read("orchestration-interface/BUILD-MANIFEST.json"))
        expected = manifest["files"]
        actual = {row.filename.removeprefix("orchestration-interface/"):
                  hashlib.sha256(package.read(row.filename)).hexdigest()
                  for row in members if not row.is_dir()
                  and row.filename != "orchestration-interface/BUILD-MANIFEST.json"}
        if actual != expected:
            raise ValueError("Package files differ from the build manifest")
        destination.mkdir(mode=0o700)
        package.extractall(destination)
    return manifest


class Qualification:
    """Keep local command progress and uncertainty separate from server evidence."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.root = args.artifact_dir.resolve()
        self.path = self.root / "qualification.json"
        if self.path.exists():
            if not args.resume:
                raise ValueError("This qualification already exists; use --resume to observe its saved processes")
            self.record = json.loads(self.path.read_text())
            if self.record["workflow"] != args.mission:
                raise ValueError("The saved qualification belongs to a different workflow")
        else:
            if args.resume:
                raise ValueError("No saved qualification exists to resume")
            if self.root.exists() and any(self.root.iterdir()):
                raise ValueError("Choose a new empty artifact directory")
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.record = {"schema_version": 1, "workflow": args.mission,
                           "created_at": time.time(), "stage": "new", "mutations": {}}
            self.save()
        self.client: Client | None = None

    def save(self) -> None:
        self.record["updated_at"] = time.time()
        pending = self.root / "qualification.pending.json"
        pending.write_text(json.dumps(self.record, indent=2) + "\n")
        os.replace(pending, self.path)

    def event(self, stage: str, **details: Any) -> None:
        self.record["stage"] = stage
        self.save()
        print(json.dumps({"stage": stage, **details}), flush=True)

    def mutate(self, name: str, endpoint: str, payload: dict) -> Any:
        """Submit each named mutation once; receipt readback reconciles interruptions."""
        previous = self.record["mutations"].get(name)
        if previous:
            if previous["status"] == "acknowledged":
                return previous.get("result")
            raise ValueError("An earlier " + name + " submission is uncertain; inspect the saved controller before authorizing another request")
        self.record["mutations"][name] = {"status": "submitting", "endpoint": endpoint}
        self.save()
        result = self.client.request(endpoint, payload)
        self.record["mutations"][name] = {"status": "acknowledged", "endpoint": endpoint,
                                           "result": result}
        self.save()
        return result

    def package(self) -> None:
        if self.record.get("source"):
            return
        files = sources()
        validate_recipe(files)
        manifest = {"schema_version": 1, "template_digest": digest(files), "files": hashes(files)}
        archive = self.root / "orchestration-interface.zip"
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as package:
            for name, body in sorted({**files, "BUILD-MANIFEST.json":
                                      (json.dumps(manifest, indent=2) + "\n").encode()}.items()):
                member = zipfile.ZipInfo("orchestration-interface/" + name, date_time=(1980, 1, 1, 0, 0, 0))
                member.external_attr = (stat.S_IFREG | 0o644) << 16
                member.compress_type = zipfile.ZIP_DEFLATED
                package.writestr(member, body)
        extract_verified(archive, self.root / "unpacked")
        source = self.root / "unpacked" / "orchestration-interface"
        workspace = self.root / "workspace"
        workspace.mkdir(mode=0o700)
        self.record.update(source=str(source), workspace=str(workspace), state=str(self.root / "state"),
                           archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                           template_digest=manifest["template_digest"])
        self.event("package_verified", files=len(files))

    def launch(self) -> None:
        bootstrap = Path(self.record["state"]) / "bootstrap.json"
        if bootstrap.exists():
            saved = json.loads(bootstrap.read_text())
            self.client = Client(saved["url"])
            if self.client.request("/api/assembly")["project"] != self.record["workspace"]:
                raise ValueError("The saved controller has a different workspace")
        else:
            if (Path(self.record["state"]) / "bootstrap.log").exists():
                raise ValueError("A previous launch has no verified receipt; inspect its process before restarting")
            env = os.environ.copy()
            for name in ("PYTHONPATH", "OI_STATE_DIR", "OI_PORT", "FEATHERLESS_API_KEY", "FEATHERLESS_MODEL"):
                env.pop(name, None)
            result = subprocess.run([sys.executable, "-m", "orchestration_interface", "bootstrap",
                "--project", self.record["workspace"], "--state", self.record["state"], "--no-browser"],
                cwd=self.record["source"], env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=40)
            (self.root / "bootstrap-command.log").write_text(result.stdout + result.stderr)
            if result.returncode or not bootstrap.exists():
                raise ValueError("Bootstrap did not return a verified launch receipt; no duplicate was started")
            saved = json.loads(bootstrap.read_text())
            self.client = Client(saved["url"])
        self.record.update(url=saved["url"], controller_pid=saved["pid"])
        if not self.record.get("fresh_state_verified"):
            state = self.client.request("/api/state")
            setup = self.client.request("/api/onboarding")
            if state["messages"] or state["workflow"]["runs"] or (setup.get("run") or {}).get("approved"):
                raise ValueError("The new ZIP was not launched into fresh unapproved state")
            self.record["fresh_state_verified"] = True
        self.event("interface_open", url=saved["url"])

    def setup(self) -> bool:
        state = self.client.request("/api/onboarding")
        if (state.get("run") or {}).get("status") == "ready":
            return True
        if not (state.get("run") or {}).get("approved"):
            if self.args.routes:
                fd = os.open(self.args.routes, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd) as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                        raise ValueError("Worker route credentials require an owner-private regular JSON file")
                    routes = json.load(stream)
                if isinstance(routes, dict):
                    routes = routes["routes"]
                self.mutate("worker_routes", "/api/missions/providers", {"routes": routes})
            if self.args.chat_provider != "codex" and not self.args.chat_model:
                raise ValueError("An HTTP chat provider needs its exact advertised model ID")
            provider = {"provider": self.args.chat_provider}
            if self.args.chat_provider != "codex":
                provider.update(model=self.args.chat_model, endpoint=self.args.chat_endpoint,
                                key=os.environ.get(self.args.chat_key_env, ""))
            self.mutate("chat_provider", "/api/onboarding/provider", provider)
            if not self.args.routes and self.args.chat_provider != "codex":
                route = {"id": "default", "provider": self.args.chat_provider, "model": self.args.chat_model,
                         "effort": "low", "role_ids": [], "team_ids": [], "max_concurrency": 1,
                         "key": os.environ.get(self.args.chat_key_env, "")}
                if self.args.chat_provider != "featherless":
                    route["endpoint"] = self.args.chat_endpoint
                self.mutate("worker_routes", "/api/missions/providers", {"routes": [route]})
            self.mutate("setup_review", "/api/onboarding/review", {"hosting": "current", "identity": "new"})
        run = self.client.request("/api/onboarding")["run"]
        if not self.args.approve:
            self.event("setup_review_ready", url=self.record["url"], model_turns_started=False)
            return False
        if not run["approved"]:
            self.mutate("setup_start", "/api/onboarding/start", {"id": run["id"]})
        deadline = time.monotonic() + 960
        previous = None
        while time.monotonic() < deadline:
            run = self.client.request("/api/onboarding")["run"]
            marker = (run["status"], run.get("current_step"))
            if marker != previous:
                self.event("setup", status=marker[0], step=marker[1])
                previous = marker
            if run["status"] != "running":
                (self.root / "setup-result.json").write_text(json.dumps(run, indent=2) + "\n")
                if run["status"] != "ready":
                    raise ValueError("Fresh setup needs attention: " + run.get("error", run["status"]))
                return True
            time.sleep(1)
        raise ValueError("Setup observation ended; inspect the saved controller without replaying its work")

    def proposal(self) -> dict:
        if self.record.get("mission_id"):
            latest = self.client.request("/api/missions")["latest"]
            if not latest or latest["id"] != self.record["mission_id"]:
                raise ValueError("A different workflow replaced this qualification's proposal")
            return latest
        prompt = self.args.task or TASKS[self.args.mission]
        if self.record["mutations"].get("main_chat", {}).get("status") == "submitting":
            state = self.client.request("/api/state")
            if not any(row["role"] == "user" and row["text"] == prompt for row in state["messages"]):
                raise ValueError("The previous chat submission is uncertain; it was not replayed")
        else:
            self.mutate("main_chat", "/api/chat", {"text": prompt})
        deadline = time.monotonic() + 210
        while time.monotonic() < deadline:
            state = self.client.request("/api/state")
            mission = self.client.request("/api/missions")["latest"]
            submitted = any(row["role"] == "user" and row["text"] == prompt for row in state["messages"])
            if submitted and state["director"]["status"] not in {"busy", "connecting"}:
                (self.root / "main-chat.json").write_text(json.dumps(state["messages"], indent=2) + "\n")
                if not mission or mission["workflow"] != self.args.mission or not mission.get("source_message"):
                    raise ValueError("The real main conversation did not prepare the requested workflow; no manual proposal bypass was used")
                desired = {"max_seconds": self.args.seconds, "max_agents": self.args.concurrency, "host_facts": False}
                if any(mission["bounds"].get(key) != value for key, value in desired.items()):
                    mission = self.mutate("mission_bounds", "/api/missions/refine", {"id": mission["id"], "bounds": desired})
                self.record["mission_id"] = mission["id"]
                self.save()
                self.event("proposal_from_chat", id=mission["id"], workflow=mission["workflow"])
                return mission
            time.sleep(1)
        raise ValueError("The main chat outcome is unfinished; its prompt was not replayed")

    def mission(self, item: dict) -> None:
        if self.args.prepare_only:
            self.event("proposal_ready", id=item["id"], approved=False, url=self.record["url"])
            return
        read_only = self.args.mission in READ_ONLY_WORKFLOWS
        if read_only and not item["approved"] and "read_only_before" not in self.record:
            self.record["read_only_before"] = environment_identity(
                self.client.request("/api/environments"), self.client.request("/api/release"))
            self.save()
        if not item["approved"]:
            self.mutate("mission_start", "/api/missions/start", {"id": item["id"]})
        deadline = time.monotonic() + self.args.seconds + 90
        previous = None
        while time.monotonic() < deadline:
            item = self.client.request("/api/missions")["latest"]
            if not item or item["id"] != self.record["mission_id"]:
                raise ValueError("The observed workflow changed identity")
            progress = item.get("progress", {})
            marker = (item["status"], item.get("phase"), progress.get("completed"))
            if marker != previous:
                self.event("mission", id=item["id"], status=marker[0], phase=marker[1], progress=progress)
                previous = marker
                (self.root / "mission-progress.json").write_text(json.dumps(item, indent=2) + "\n")
            if item["status"] != "running":
                break
            time.sleep(1)
        (self.root / "mission-result.json").write_text(json.dumps(item, indent=2) + "\n")
        records = self.client.request("/api/missions/records?id=" + item["id"])
        (self.root / "mission-records.json").write_text(json.dumps(records, indent=2) + "\n")
        board = self.client.request("/api/environments")
        (self.root / "environment-result.json").write_text(json.dumps(board, indent=2) + "\n")
        if item["status"] != "completed":
            raise ValueError("Workflow needs attention: " + item.get("error", item["status"]))
        release = item.get("release")
        read_only_result = None
        if read_only:
            read_only_result = read_only_proof(item, records["records"])
            before = self.record.get("read_only_before")
            after = environment_identity(board, self.client.request("/api/release"))
            if before is not None and before != after:
                raise ValueError("The read-only workflow changed an environment deployment pointer")
            read_only_result["deployment_pointers_unchanged"] = True if before is not None else None
            read_only_result["baseline_observed_before_approval"] = before is not None
        else:
            sha = (release or {}).get("sha")
            if not sha or any(lane.get("sha") != sha or not lane.get("healthy") for lane in board["lanes"]):
                raise ValueError("All four environments do not prove the same healthy release")
            page = self.client.request("/", raw=True)
            if sha not in page:
                raise ValueError("Refreshing the main page did not serve its accepted revision")
        example = self.client.request("/api/missions/example?id=" + item["id"], raw=True)
        (self.root / "example-workflow.md").write_text(example)
        memory = self.client.request("/api/memory?query=" + urllib.parse.quote("manager.security"))
        (self.root / "retrieval-proof.json").write_text(json.dumps(memory, indent=2) + "\n")
        archive = Path((item.get("archive") or {}).get("path", ""))
        expected_archive = Path(self.record["state"]) / "missions" / item["id"] / "archive"
        if archive != expected_archive or archive.resolve() != expected_archive:
            raise ValueError("The archive does not belong to this fresh installation")
        archival_files = {}
        for filename in ("report.private.json", "example.md"):
            location = archive / filename
            if location.is_symlink() or not location.is_file():
                raise ValueError("The workflow archive is incomplete")
            archival_files[filename] = hashlib.sha256(location.read_bytes()).hexdigest()
        graph_path = Path(self.record["state"]) / "memory.sqlite3"
        with closing(sqlite3.connect(graph_path.as_uri() + "?mode=ro", uri=True)) as graph:
            relations = dict(graph.execute("SELECT rel,count(*) FROM edges GROUP BY rel"))
        proof = {"archival_files": archival_files, "relations": relations,
                 "retrieval_sources": [row["source"] for row in memory["matches"]]}
        if read_only_result is not None:
            proof["read_only_workflow"] = read_only_result
        if self.args.mission == "assemble_environment":
            source = Path(self.record["source"]) / "orchestration_interface"
            role_catalog = json.loads((source / "assembly.json").read_text())["roles"]
            teams = json.loads((source / "fleet.json").read_text())["teams"]
            expected = {role["id"] for role in role_catalog} | {"manager." + team["id"] for team in teams}
            completed = [row for row in records["records"] if row.get("status") == "completed"]
            actual_models = {row["role_id"] for row in completed if
                             row.get("receipt", {}).get("inference_verified") is True and
                             row["receipt"].get("provider") in {"codex", "local", "compatible", "featherless"}}
            non_models = {row["role_id"] for row in completed if
                          row.get("receipt", {}).get("provider") in {"human", "controller"}}
            if actual_models != expected - {"owner", "assessor"} or non_models != {"owner", "assessor"}:
                raise ValueError("Actual provider receipts do not cover every model role and the two non-model seats")
            if not any("manager.security" in row.get("excerpt", "") and row["kind"] == "role_result"
                       for row in memory["matches"]):
                raise ValueError("Retrieval did not return the actual security manager's source-linked result")
            required_relations = {"requested", "authorized_by", "supported_by", "assigned_checker", "reviewed", "deployed_as", "archived_as"}
            if not required_relations <= {key for key, count in relations.items() if count > 0}:
                raise ValueError("The workflow relation graph lacks required operational evidence links")
            proof.update(actual_model_roles=len(actual_models), non_model_seats=sorted(non_models))
        (self.root / "operational-proof.json").write_text(json.dumps(proof, indent=2) + "\n")
        self.record.update(passed=True, release_sha=(release or {}).get("sha"))
        self.event("qualified", id=item["id"], sha=self.record["release_sha"], url=self.record["url"])

    def run(self) -> int:
        self.package()
        self.launch()
        if self.setup():
            if not self.args.approve:
                self.event("setup_ready", url=self.record["url"], new_model_work_started=False)
            else:
                self.mission(self.proposal())
        return 0


def main() -> int:
    """Provide an explicit, resumable qualification entrypoint for installer agents."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", type=Path, required=True)
    parser.add_argument("--routes", type=Path, help="Owner-private JSON worker route list")
    parser.add_argument("--chat-provider", choices=["codex", "local", "compatible", "featherless"], default="codex")
    parser.add_argument("--chat-model", default="")
    parser.add_argument("--chat-endpoint", default="")
    parser.add_argument("--chat-key-env", default="OI_CHAT_API_KEY")
    parser.add_argument("--mission", choices=list(TASKS), default="assemble_environment")
    parser.add_argument("--task", help="A real main-chat request instead of the default proving task")
    parser.add_argument("--seconds", type=int, default=1800)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--approve", action="store_true", help="Approve this isolated fresh setup and its exact local workflow")
    parser.add_argument("--prepare-only", action="store_true", help="Finish setup and stop at the unapproved main-chat proposal")
    parser.add_argument("--package-only", action="store_true",
                        help="Build and verify a fresh source ZIP offline, then stop")
    parser.add_argument("--resume", action="store_true", help="Read back the existing controller; never launch duplicate work")
    args = parser.parse_args()
    if not 60 <= args.seconds <= 3600 or not 1 <= args.concurrency <= MAX_CAPACITY:
        parser.error(f"Bounds: 60–3600 seconds and 1–{MAX_CAPACITY} concurrent roles")
    os.umask(0o077)
    try:
        if args.package_only:
            if args.resume or args.approve or args.routes:
                parser.error("Package only requires a fresh directory and no provider options")
            Qualification(args).package()
            return 0
        return Qualification(args).run()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"qualified": False, "error": str(exc), "replayed": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
