"""Project directory registry. Each project owns one ledger and provider conversation."""

import json
import os
import platform
import re
import sqlite3
import stat
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .assembly import Assembly
from .capacity import DEFAULT_CAPACITY, ModelSlots
from .planning import Planning, ANALYSIS_SCOPE
from . import readiness
from .memory import recall
from .ledger import Ledger
from .runtime import Director
from .workflow import Workflow
from .replica import Replica
from .rollcall import RollCall
from .roster import Roster, manager_roles, profile_data, save_profile
from .desktop_session import DesktopSessions
from .sprint import SPRINT_ROLES
from .usage import Usage
from .coordination import Coordination, MANAGERS
from .coordination_native import NativeManagers


@dataclass
class Workspace:
    ledger: Ledger
    director: Director
    workflow: Workflow
    assembly: Assembly
    capacity: Callable = lambda: nullcontext(True)
    shared_model_slots: Any = None
    recovered_provider: Any = None
    recovered_model_slots: Any = None
    project_id: str = "home"

    def __post_init__(self) -> None:
        from .live_frontend import LiveFrontend
        self.origin = "http://127.0.0.1:0"
        self.url = self.origin
        self.live_frontend = LiveFrontend(self.ledger)
        self.model_slots = self.recovered_model_slots or ModelSlots()
        self.director.model_slots = self.model_slots
        self.roster = Roster(self.ledger, self.assembly.catalog["roles"], self.director.project)
        self.managers = Roster(self.ledger, manager_roles(), self.director.project, managers=True)
        self.assignments = {row["role_id"]: row["title"] for row in SPRINT_ROLES.values()}
        self.assignments["manager.implementation"] = "Intake coordinator"
        self.rollcall = RollCall(self.ledger, self.director.executable)
        self.usage = Usage(self.ledger, self.director.executable)
        self.replica = Replica(self.ledger)
        self.native_managers = NativeManagers(self.director.executable, self.ledger)
        self.coordination = Coordination(self.ledger, self.director.project,
            dispatch=self.native_managers.dispatch, capacity=self.capacity)
        self.desktop = DesktopSessions(self)
        self.rollcall.coordination = self.coordination
        self.workflow.coordination = self.coordination
        self.workflow.worker_managers = {r["runtime_role_id"]: r.get("team_id") or "execution"
            for r in self.assembly.catalog["roles"] if r.get("runtime_role_id")}
        if self.coordination.watching() and self.director.executable != "/provider-disabled":
            self.coordination.watch(True)
            self.native_managers.monitor(self.coordination, MANAGERS, immediately=True)
        self.environments = None
        self.environment_lock = threading.RLock()
        self.planning = Planning(self.ledger, self.director.project)
        from .onboarding import Onboarding
        self.onboarding = Onboarding(self)
        from .missions import Missions
        self.missions = Missions(self)
        if self.recovered_provider is not None:
            self.missions.providers = self.recovered_provider
        self.missions.providers.project_id = self.project_id
        from .knowledge import initialize as initialize_knowledge
        initialize_knowledge(self.ledger)
        self.missions.providers.capacity = self.model_slots.admit
        self.missions.providers.capacity_pools = lambda: [self.model_slots] + (
            [self.shared_model_slots] if self.shared_model_slots is not None else [])
        self.missions.providers.recover_capacity()
        self.director.turn_capacity = lambda deadline, cancel: self.missions.providers.admit_chat(
            self.director.provider, self.director.snapshot()["model"],
            "" if self.director.provider == "codex" else self.director.chat_adapter().endpoint(), deadline, cancel,
            priority=(self.director.admission_request or {}).get("priority", "normal"),
            request=self.director.admission_request)
        self.director.capacity_terminal = self.missions.providers.record_terminal
        self.director.workflow_context = self.missions.context
        self.director.action_handler = self.missions.from_chat
        approved_root = self.ledger.get("fleet_role_root")
        if approved_root:
            self.roster.root = Path(approved_root)

    def pipeline_projection(self, board: dict) -> dict:
        """Project the latest change's gates alongside currently observed runtimes."""
        from .pipeline import project_pipeline

        with self.ledger.connect() as db:
            row = db.execute("SELECT data FROM missions WHERE json_array_length(json_extract(data,'$.writes'))>0 "
                             "AND status!='superseded' ORDER BY rowid DESC LIMIT 1").fetchone()
        mission = json.loads(row[0]) if row else None
        return project_pipeline(board, mission, self.live_frontend.snapshot())

    def role(self, key: str, profiles: dict | None = None) -> dict:
        roster = self.managers if isinstance(key, str) and key in self.managers.roles else self.roster
        if not isinstance(key, str) or key not in roster.roles:
            raise ValueError("Choose a configured agent")
        record = roster.roles[key]
        saved = (profiles if profiles is not None else profile_data(self.ledger)).get(key, {})
        return {"id": key, "role": record["name"], "name": saved.get("name", record["name"]),
                "instructions": saved.get("instructions", ""), "desktop": saved.get("desktop", "off"),
                "team_id": record["team_id"], "team": roster.teams.get(record["team_id"], "Shared"),
                "folder_available": True, "assignment": self.assignments.get(key, ""),
                "responsibility": saved.get("responsibility", record["purpose"])}

    def configure_role(self, id: str, name: str, instructions: str, desktop: str) -> dict:
        current = self.role(id)
        if id in {"owner", "assessor"} and desktop != "off":
            raise ValueError("This seat does not run a native agent")
        with self.desktop.lock:
            save_profile(self.ledger, id, name, instructions, desktop)
            grant = self.desktop.grant
            if grant and grant["profile"] == id and current["desktop"] != desktop:
                self.desktop.stop(grant["id"])
        return self.role(id)

    def watch_managers(self, enabled: bool) -> dict:
        """Verify real provider access and attach the project's manager subscriptions."""
        if type(enabled) is not bool:
            raise ValueError("Choose whether to watch manager mail")
        if enabled:
            if self.director.executable == "/provider-disabled":
                raise ValueError("Open the project controller to register managers")
            self.native_managers.refresh(self.coordination, MANAGERS)
            self.coordination.watch(True)
            self.native_managers.monitor(self.coordination, MANAGERS)
        else:
            self.coordination.watch(False)
            self.native_managers.unregister(self.coordination)
        return self.coordination.snapshot()

    def environment_board(self, origin: str, *, create: bool = False) -> dict:
        """Resolve the project source and observe the four local environments."""
        with self.environment_lock:
            source = self.assembly.environment_source(create=create)
            if source is None:
                return {"lanes": [{"name": lane, "status": "stopped", "sha": None, "url": None}
                                  for lane in ("rapid-dev", "rapid-test", "stage", "live")],
                        "source": None, "branches": [], "default_branch": "candidate",
                        "build_path": str(self.assembly.environment_root / "environment-source"),
                        "qualification_sha": None}
            if self.environments is None:
                from .environment_host import EnvironmentHost
                from .environments import Environments
                host = EnvironmentHost(self.ledger.directory / "environment-host", origin)
                self.environments = Environments(self.ledger, source, host, host.qualify)
            board = self.environments.snapshot()
            owners = self.assembly.catalog.get("environments", {}).get("roles", {})
            return {**board, "source": str(source), "lanes": [
                {**row, "owner_role": owners.get(row["name"])} for row in board["lanes"]]}

    def environment_action(self, action: str, payload: dict, origin: str, artifact: bytes | None = None) -> dict:
        """Run the named project operation under one lock and return fresh observed state."""
        from .change import local_branch
        with self.environment_lock:
            if action == "start" and payload.get("lane") == "rapid-dev" and set(payload) == {"lane", "branch"}:
                if not isinstance(payload["branch"], str) or not payload["branch"]:
                    raise ValueError("Choose a local Git branch")
                if self.assembly.environment_source() is None and payload["branch"] != "candidate":
                    raise ValueError("The first environment builds the candidate branch")
                self.environment_board(origin, create=True)
                self.environments.provision(payload["branch"])
            else:
                board = self.environment_board(origin)
                if not self.environments:
                    raise ValueError("Start rapid-dev first")
                manager = self.environments
                if action == "start" and set(payload) == {"lane", "sha"}:
                    manager.start(payload["lane"], payload["sha"])
                elif action == "stop" and set(payload) == {"lane"}:
                    manager.stop(payload["lane"])
                elif action == "delete" and set(payload) == {"lane", "sha", "confirmation", "action_version"}:
                    manager.delete(payload["lane"], payload["sha"], payload["confirmation"],
                                   action_version=payload["action_version"])
                elif (action == "restore" and {"lane", "sha", "action_version"} <= set(payload)
                        <= {"lane", "sha", "checkpoint_id", "confirmation", "action_version"}):
                    manager.restore(payload["lane"], payload["sha"], payload.get("checkpoint_id"),
                                    payload.get("confirmation"), action_version=payload["action_version"])
                elif action == "test" and set(payload) == {"sha"}:
                    manager.test(payload["sha"])
                elif action == "promote" and (set(payload) == {"lane", "sha"} or set(payload) == {"lane", "sha", "confirmation"}):
                    manager.promote(payload["lane"], payload["sha"], payload.get("confirmation"))
                elif action == "change" and set(payload) == {"run_id"} and artifact is not None:
                    run = self.ledger.get_run(payload["run_id"])
                    dev = next(row for row in board["lanes"] if row["name"] == "rapid-dev")
                    if not dev.get("sha") or (dev["sha"] != run["proposal"].get("base_sha")
                            and dev.get("branch") != "work/" + run["id"]):
                        raise ValueError("Start rapid-dev on the reviewed feature base first")
                    feature = local_branch(self.ledger, Path(board["source"]), run, artifact)
                    manager.provision(feature["branch"])
                    manager.test(feature["sha"])
                    manager.promote("stage", feature["sha"])
                    self.ledger.record("environment.feature.staged", run["id"], feature)
                else:
                    raise ValueError("Unexpected environment operation or fields")
            board = self.environment_board(origin)
            if payload.get("lane") == "live" and action in {"promote", "restore", "start"}:
                live = next(row for row in board["lanes"] if row["name"] == "live")
                if live.get("healthy") and live.get("sha"):
                    if action == "restore" or (action == "start" and self.live_frontend.snapshot()["sha"] == live["sha"]):
                        self.live_frontend.restore(live["sha"], board)
                    else:
                        self.live_frontend.publish(self.environments.authority, live["sha"], board)
                    self.accept_team_plan()
            return board

    def accept_team_plan(self) -> None:
        """Activate only the operating contracts in the accepted live application."""
        from .organization import actors, materialize, validate_contract
        plan = self.live_frontend.read_json("team_plan.json")
        if plan is None:
            return
        if (plan.get("schema_version") != 1 or not isinstance(plan.get("contracts"), dict)
                or set(plan["contracts"]) != {r["id"] for r in actors()}
                or not re.fullmatch(r"[a-f0-9-]{36}", str(plan.get("mission_id", "")))):
            raise ValueError("The accepted team plan does not match the role catalog")
        evidence_ids = {entry for contract in plan["contracts"].values()
                        for entry in contract.get("evidence", [])}
        for role in actors():
            validate_contract(plan["contracts"][role["id"]], role, evidence_ids)
        rendered = materialize(self.ledger.directory / "teams", plan)
        self.ledger.set("accepted_team_plan", json.dumps(plan))
        self.ledger.set("effective_agent_contracts", json.dumps(plan["contracts"]))
        self.ledger.set("effective_team_files", json.dumps(rendered["files"]))
        self.ledger.record("organization.activated", plan["mission_id"],
                           {"sha": self.live_frontend.snapshot()["sha"], "contracts": len(plan["contracts"])})

    def build(self, plan_id: str) -> dict:
        """Run the exact approved setup, preserving separate build and fleet outcomes."""
        def assess() -> dict:
            request = self.assembly.host_request()
            facts = self.assembly.host_read(request["id"])["observations"]
            self.usage.refresh()
            self.ledger.record("fleet.assessed", plan_id, {"mode": "read-only", "facts": facts,
                               "host_receipt": request["id"], "quota_requested": True})
            return facts

        plan = self.assembly.build(plan_id, assess)
        if plan["choices"]["access"] != "Full send" or plan["status"] != "verified":
            return plan
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT 1 FROM events WHERE kind='fleet.dispatch.requested' AND subject=?",
                                  (plan_id,)).fetchone()
            if not previous:
                self.ledger._event(db, "fleet.dispatch.requested", plan_id, {"actor": "owner", "access": "Full send"})
        if previous:
            if self.replica.snapshot()["status"] == "offline":
                with self.ledger.connect() as db:
                    ready = db.execute("SELECT 1 FROM events WHERE kind='fleet.replica.ready' AND subject=?",
                                       (plan_id,)).fetchone()
                if ready:
                    self.replica.start(plan, self.director.executable)
            return plan
        try:
            self.replica.start(plan, self.director.executable)
            role_root = Path(plan["result"]["candidate"]) / "agents"
            self.roster.root = role_root
            self.ledger.set("fleet_role_root", str(role_root))
            for key in self.roster.roles:
                valid, reason = self.roster.validate(key)
                if not valid:
                    raise ValueError(reason)
            if plan.get("full_send", {}).get("manager_watch") is True:
                def attach_managers(health: dict) -> None:
                    self.native_managers.attach(self.coordination, MANAGERS, health)
                    self.coordination.watch(True)
                    self.native_managers.monitor(self.coordination, MANAGERS)
                self.rollcall.health_callback = attach_managers
            roles = list(self.roster.roles.values())
            if plan.get("analysis_scope") == ANALYSIS_SCOPE and plan["full_send"].get("operational_analysis"):
                baseline = self.planning.approve_for_setup(plan_id)
                context = self.planning.context(baseline["id"])
                self.rollcall.start(plan_id, roles, plan["result"]["assessment"], planning_context=context,
                                    terminal_callback=lambda run: self.finish_analysis(run, plan))
            else:
                self.rollcall.start(plan_id, roles, plan["result"]["assessment"])
        except Exception as exc:
            self.ledger.record("fleet.dispatch.failed", plan_id, {"reason": str(exc)[:300]})
            raise
        return plan

    def finish_analysis(self, run: dict, plan: dict | None = None) -> None:
        """Project native findings into the private index before publishing any report."""
        self.planning.record_findings(run["id"], run["roles"])
        recall(self.ledger, "")
        if plan and plan.get("local_improvement") and run["status"] == "completed":
            try:
                readiness.publish(self.ledger, plan, run, self.replica.snapshot())
            except Exception as exc:
                result = {"status": "failed", "run_id": run["id"], "reason": str(exc)[:250]}
                self.ledger.set("workspace_report", json.dumps(result))
                self.ledger.record("workspace.report.failed", run["id"], result)

    def analyze(self, review_id: str) -> dict:
        """Dispatch the exact reviewed read-only assessment once."""
        baseline = self.planning.approve(review_id)
        facts = {"os_family": platform.system(), "cpu_architecture": platform.machine(),
                 "logical_cpus": os.cpu_count()}
        return self.rollcall.start("analysis:" + review_id, list(self.roster.roles.values()), facts,
                                   planning_context=self.planning.context(baseline["id"]),
                                   terminal_callback=self.finish_analysis)

    def calendar(self, month: str | None) -> dict:
        result = self.planning.calendar(month)
        report = self.ledger.get("workspace_report")
        run = self.rollcall.snapshot()["latest"]
        activity = {"id": run["id"], "status": run["status"]} if run else None
        added = self.coordination.intake_calendar(result["month"])["items"]
        result["items"].extend(added)
        result["items"].sort(key=lambda item: (item["date"], item.get("priority") or 4, item["id"]))
        result["counts"]["total"] += len(added)
        result["counts"]["proposed"] += len(added)
        return {**result, "sprint": self.coordination.intake_status(), "activity": activity, "report": json.loads(report) if report else None}

    def board(self) -> dict:
        """Project contract integrity, observed live presence and terminal evidence."""
        call = self.rollcall.snapshot()
        run = call["active"] or call["latest"] or {}
        checks = {r["id"]: r for r in run.get("roles", [])}
        workflow = self.workflow.snapshot()
        observed = {}
        for entry in reversed(workflow["runs"]):
            for action in entry.get("agents", []):
                observed[action["role"]] = action
        director = self.director.snapshot()["status"]
        agents = []
        profiles = profile_data(self.ledger)
        coordination = self.coordination.snapshot()
        aliases = {row["role_id"]: row for row in coordination["aliases"]}
        live_roles = {s["role_id"] for s in coordination["sessions"]
                      if s["status"] == "registered" and s["alias"] is None}
        with self.ledger.connect() as db:
            in_flight = db.execute("SELECT data FROM intake_runs WHERE status='running'").fetchone()
            mission_rows = db.execute("SELECT role_id,mission_id,data FROM mission_records WHERE id IN (SELECT max(id) FROM mission_records GROUP BY role_id)").fetchall()
            active_missions = {r[0] for r in db.execute("SELECT id FROM missions WHERE status='running'")}
        mission_roles = {r["role_id"]: {**json.loads(r["data"]), "mission_id": r["mission_id"]} for r in mission_rows}

        def mission_presence(key: str, state: str, detail: str) -> tuple[str, str, dict | None]:
            record = mission_roles.get(key)
            if not record:
                return state, detail, None
            receipt = record.get("receipt") or {}
            if record.get("status") == "assigned" and record["mission_id"] in active_missions:
                state, detail = "online", "Assigned a bounded workflow turn; its provider result is pending"
            elif record.get("status") in {"failed", "uncertain"}:
                state, detail = "failed", "The last scoped assignment failed or remains uncertain; inspect its provider receipt"
            elif record.get("status") == "completed":
                detail = "Scoped workflow analysis returned" if receipt.get("model_turn") else "Recorded human/controller workflow decision"
            return state, detail, {"mission_id": record["mission_id"], "status": record.get("status"),
                                   "provider": receipt.get("provider"), "model": receipt.get("model"),
                                   "inference_verified": receipt.get("inference_verified", False)}
        sprint_role = None
        if in_flight:
            phase = json.loads(in_flight[0])["phase"]
            sprint_role = SPRINT_ROLES[phase]["role_id"]
        for key, role in self.roster.roles.items():
            valid, detail = self.roster.validate(key)
            state = "offline" if valid else "warning"
            row = checks.get(key, {})
            if valid and row:
                status = row["status"]
                if status == "failed":
                    state, detail = "failed", row.get("error") or "Read-only check failed"
                elif status == "warning":
                    state, detail = "warning", row.get("error") or "Review the roll-call receipt"
                elif row.get("presence") == "active":
                    state, detail = "online", "Connected for this read-only check"
                elif status == "verified":
                    detail = {"native_reply": "Handoff verified", "rpc_health": "Provider connection verified",
                              "local_check": "Local check verified"}.get(row.get("check"), "Verified")
            work = observed.get(role.get("runtime_role_id"), {})
            if valid and work and (work.get("started") or 0) > (run.get("started_at") or 0):
                if work.get("status") == "running":
                    state, detail = "online", "Running an approved workflow turn"
                elif work.get("status") == "failed":
                    state, detail = "failed", "Workflow turn failed"
                elif work.get("status") == "completed":
                    state, detail = "offline", "Last workflow turn completed"
            if valid and key == "director":
                if director in {"busy", "ready"} and state not in {"failed", "warning"}:
                    state, detail = "online", "Director connected"
                elif director == "error":
                    state, detail = "failed", "Director connection failed"
            if valid and key in live_roles:
                state, detail = "online", "Registered role session"
            if valid and key == sprint_role:
                state, detail = "online", "Taking part in the active sprint review"
            profile = self.role(key, profiles)
            state, detail, mission_evidence = mission_presence(key, state, detail)
            agents.append({**profile, "profile": profile, "kind": "worker",
                           "state": state, "detail": detail, "mission_evidence": mission_evidence})
        for key in self.managers.roles:
            profile = self.role(key, profiles)
            valid, detail = self.managers.validate(key)
            registered = aliases.get(key, {}).get("registered", False)
            state = ("online" if registered else "offline") if valid else "warning"
            if valid:
                detail = "Registered manager inbox" if registered else "Configured manager inbox"
            state, detail, mission_evidence = mission_presence(key, state, detail)
            agents.append({**profile, "profile": profile, "kind": "manager", "state": state, "detail": detail,
                           "mission_evidence": mission_evidence})
        status = run.get("status", "idle")
        failure = ""
        with self.ledger.connect() as db:
            dispatch = db.execute("SELECT subject FROM events WHERE kind='fleet.dispatch.requested' ORDER BY sequence DESC LIMIT 1").fetchone()
            if dispatch and dispatch["subject"] != run.get("plan_id") and not str(run.get("plan_id", "")).startswith("analysis:"):
                error = db.execute("SELECT payload FROM events WHERE kind='fleet.dispatch.failed' AND subject=? ORDER BY sequence DESC LIMIT 1", (dispatch["subject"],)).fetchone()
                status = "failed" if error else "uncertain"
                failure = json.loads(error[0])["reason"] if error else "Dispatch awaiting a durable acknowledgement"
        checked = sum(r.get("check") in {"local_check", "rpc_health", "native_reply"} for r in checks.values())
        from .activity import project_activity
        activity = project_activity(self)
        from .knowledge import actor_summary
        knowledge = actor_summary(self.ledger)
        for agent in agents:
            agent["activity"] = activity.get(agent["id"])
            if agent["id"] in knowledge:
                agent["knowledge"] = knowledge[agent["id"]]
        return {"agents": agents, "usage": self.usage.snapshot(), "replica": self.replica.snapshot(),
                "rollcall": {"status": status, "verified": checked, "total": len(self.roster.roles),
                             "error": failure or run.get("error") or "", "id": run.get("id")}}

    def close(self) -> None:
        self.missions.close()
        self.onboarding.close()
        self.desktop.close()
        self.native_managers.close()
        self.coordination.close()
        self.rollcall.close()
        self.usage.close()
        self.replica.close()
        if self.environments is not None:
            self.environments.close()


class Projects:
    def __init__(self, ledger: Ledger, director: Director, workflow: Workflow):
        self.ledger = ledger
        self.lock = threading.RLock()
        self.control_lock = threading.RLock()
        self.native_busy = False
        self.opened = {}
        self.recovery_owners = {}
        saved = ledger.get("controller.max_concurrency")
        self.shared_model_slots = ModelSlots(int(saved) if saved is not None else DEFAULT_CAPACITY)
        with ledger.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS projects
                          (id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, device INTEGER, inode INTEGER)""")
            st = director.project.stat()
            db.execute("INSERT OR IGNORE INTO projects VALUES ('home',?,?,?)",
                       (str(director.project), st.st_dev, st.st_ino))
            registered = [row[0] for row in db.execute("SELECT id FROM projects WHERE id != 'home'")]
        watched = []
        for project_id in registered:
            if len(project_id) != 32 or any(c not in "0123456789abcdef" for c in project_id):
                raise ValueError("Registered project identity cannot be verified; admission remains blocked")
            state_root = ledger.directory / "projects" / project_id
            state = state_root / "ledger.sqlite3"
            if not state_root.exists() and not state_root.is_symlink():
                continue  # Registered but never opened: no controller state exists.
            try:
                parent, directory, info = state_root.parent.lstat(), state_root.lstat(), state.lstat()
                if (not stat.S_ISDIR(parent.st_mode) or not stat.S_ISDIR(directory.st_mode)
                        or not stat.S_ISREG(info.st_mode) or directory.st_uid != os.getuid()
                        or info.st_uid != os.getuid() or directory.st_mode & 0o077 or info.st_mode & 0o077):
                    raise ValueError("Registered private project state is not verified")
                with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
                    watch = db.execute("SELECT value FROM metadata WHERE key='coordination.watch'").fetchone()
                    capacity = db.execute("SELECT value FROM metadata WHERE key LIKE 'provider.capacity.hold.%'").fetchall()
                unresolved = False
                for row in capacity:
                    value = json.loads(row[0])
                    if not isinstance(value, dict) or value.get("state") not in {
                            "inflight", "quarantined", "terminal", "owner_reconciled"}:
                        raise ValueError("Registered provider capacity is not readable")
                    unresolved = unresolved or value["state"] in {"inflight", "quarantined"}
                if unresolved:
                    from .provider_workers import ProviderWorkers
                    recovered_ledger = Ledger(state_root)
                    provider = ProviderWorkers(recovered_ledger, director.executable)
                    provider.project_id = project_id
                    pool = ModelSlots()
                    provider.capacity_pools = lambda pool=pool: [pool, self.shared_model_slots]
                    provider.recover_capacity()
                    self.recovery_owners[project_id] = {"provider": provider, "pool": pool}
                if watch and watch[0] == "1":
                    watched.append(project_id)
            except (ValueError, OSError, sqlite3.Error, TypeError, KeyError):
                ledger.record("capacity.recovery.unavailable", project_id,
                              {"action": "verify_registered_private_state", "admission_blocked": True})
                raise ValueError("Registered private capacity state is unreadable; admission remains blocked") from None
        # Recover home as well before Workspace can resume its legacy watcher.
        from .provider_workers import ProviderWorkers
        home_provider = ProviderWorkers(ledger, director.executable)
        home_provider.project_id = "home"
        home_pool = ModelSlots()
        home_provider.capacity_pools = lambda: [home_pool, self.shared_model_slots]
        home_provider.recover_capacity()
        self.home = Workspace(ledger, director, workflow, Assembly(ledger, director.project),
                              self.native_capacity, self.shared_model_slots,
                              recovered_provider=home_provider, recovered_model_slots=home_pool)
        self.opened = {"home": self.home}
        for project_id in watched:
            try:
                self.workspace(project_id)
            except (ValueError, OSError, sqlite3.Error):
                ledger.record("coordination.resume.unavailable", project_id, {"action": "check_registered_project"})

    @staticmethod
    def item(project_id: str, path: str) -> dict[str, str]:
        return {"id": project_id, "name": Path(path).name or path, "path": path,
                "url": "/" if project_id == "home" else f"/p/{project_id}/"}

    def register(self, path: str) -> dict[str, str]:
        if not isinstance(path, str) or not path.strip() or not Path(path).is_absolute():
            raise ValueError("Enter an existing absolute project folder")
        target = Path(path).resolve(strict=True)
        if not target.is_dir():
            raise ValueError("Choose a project directory")
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id FROM projects WHERE path=?", (str(target),)).fetchone()
            if existing:
                return self.item(existing["id"], str(target))
            if target.is_relative_to(self.ledger.directory):
                raise ValueError("Choose a project outside private controller state")
            project_id = uuid.uuid4().hex
            st = target.stat()
            db.execute("INSERT INTO projects VALUES (?,?,?,?)", (project_id, str(target), st.st_dev, st.st_ino))
            self.ledger._event(db, "project.registered", project_id, {"path": str(target), "actor": "owner"})
            return self.item(project_id, str(target))

    def workspace(self, project_id: str) -> Workspace:
        with self.lock:
            if project_id in self.opened:
                return self.opened[project_id]
            with self.ledger.connect() as db:
                row = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if row is None:
                raise KeyError("Unknown project")
            project = Path(row["path"])
            st = project.stat()
            if (st.st_dev, st.st_ino) != (row["device"], row["inode"]):
                raise ValueError("The registered project directory has changed")
            recovery = self.recovery_owners.get(project_id)
            ledger = recovery["provider"].ledger if recovery else Ledger(self.ledger.directory / "projects" / project_id)
            director = Director(ledger, project, self.home.director.executable)
            ctx = Workspace(ledger, director, Workflow(ledger, project, director.executable), Assembly(ledger, project),
                            self.native_capacity, self.shared_model_slots,
                            recovered_provider=recovery["provider"] if recovery else None,
                            recovered_model_slots=recovery["pool"] if recovery else None, project_id=project_id)
            self.opened[project_id] = ctx
            self.recovery_owners.pop(project_id, None)
            return ctx

    def set_capacity(self, max_concurrency: int, previous: int) -> dict:
        """Change the shared cap only while the controller is idle and the review is current."""
        ModelSlots._validate_limit(max_concurrency)
        ModelSlots._validate_limit(previous)
        with self.control_lock:
            pool = self.shared_model_slots
            if self.running():
                raise ValueError("Wait for all running work before changing controller capacity")
            with pool.condition:
                if previous != pool.limit:
                    raise ValueError("Controller capacity changed. Review the current ceiling first")
                if pool.active or pool.snapshot()["queued"]:
                    raise ValueError("Wait for active, held and queued requests before changing capacity")
                result = {"previous": previous, "max_concurrency": max_concurrency}
                if previous == max_concurrency:
                    return result
                with self.ledger.connect() as db:
                    db.execute("INSERT INTO metadata VALUES ('controller.max_concurrency',?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(max_concurrency),))
                    self.ledger._event(db, "controller.capacity.changed", "controller", result)
                pool.configure(max_concurrency)
                return result

    def capacity_owner(self, receipt_id: str) -> Any:
        """Find an unopened project's held execution without requiring its source path."""
        with self.lock:
            providers = [ws.missions.providers for ws in self.opened.values()]
            providers += [row["provider"] for row in self.recovery_owners.values()]
            matched = [provider for provider in providers
                       if any(row["receipt_id"] == receipt_id for row in provider._unresolved())]
            if len(matched) != 1:
                raise ValueError("Choose one uniquely owned unresolved provider receipt")
            return matched[0]

    def listing(self, current: str, ledger: Ledger) -> dict[str, Any]:
        with self.ledger.connect() as db:
            projects = [self.item(row["id"], row["path"]) for row in db.execute("SELECT * FROM projects ORDER BY path")]
        with ledger.connect() as db:
            seen = db.execute("SELECT 1 FROM events WHERE kind='assembly.setup.opened' LIMIT 1").fetchone()
            seen = seen or db.execute("SELECT 1 FROM messages LIMIT 1").fetchone()
        return {"current": current, "projects": projects, "first_visit": not bool(seen)}

    @contextmanager
    def native_capacity(self) -> Iterator[bool]:
        """Reserve a single manager turn before its durable inbox claim."""
        available = False
        if self.control_lock.acquire(blocking=False):
            try:
                occupied = self.shared_model_slots.snapshot()
                if not self.running() and not occupied["active"] and not occupied["queued"]:
                    self.native_busy = available = True
            finally:
                self.control_lock.release()
        try:
            yield available
        finally:
            if available:
                with self.control_lock:
                    self.native_busy = False

    def running(self, except_director: Director | None = None) -> bool:
        with self.lock:
            return self.native_busy or any(ws.missions.busy() or ws.rollcall.snapshot()["active"] or ws.workflow.snapshot()["active"] or
                       (ws.director is not except_director and ws.director.snapshot()["status"] in {"connecting", "busy"})
                       for ws in self.opened.values())

    def chat_available(self, selected: Workspace) -> bool:
        """Allow conversation beside its own workflow, sharing the approved model cap."""
        with self.lock:
            return not self.native_busy and not any(
                ws.rollcall.snapshot()["active"] or ws.workflow.snapshot()["active"]
                for ws in self.opened.values())

    def mission_available(self, selected: Workspace) -> bool:
        """Share bounded provider capacity across projects; retain legacy exclusive gates."""
        with self.lock:
            return not selected.missions.busy() and self.chat_available(selected)

    def close(self) -> None:
        with self.lock:
            opened = list(self.opened.items())
        for key, ws in opened:
            ws.close()
            if key != "home":
                ws.workflow.close()
                ws.director.close()
