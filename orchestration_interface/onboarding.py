"""A resumable, explicitly approved first run over the existing release gates."""

import json
import os
import platform
import shutil
import subprocess
import threading
import time
import uuid
from typing import Any

from . import watch
from .contracts import fleet_manifest
from .seed import digest, sources

STEPS = ("connection", "managers", "rapid-dev", "rapid-test", "stage", "live", "team-check")
TERMINAL = {"ready", "needs_attention", "stopped", "interrupted"}
INSTALL_PROMPT = (
    "Install the Orchestration Interface ZIP from my Downloads into this folder. "
    "Read INSTALL.md and guide me through setup."
)


class Onboarding:
    """Drive local setup once, keep exact evidence, and leave human sign-in to the user."""

    def __init__(self, workspace: Any):
        self.ws = workspace
        self.ledger = workspace.ledger
        self.lock = threading.RLock()
        self.worker: threading.Thread | None = None
        self.cancel = threading.Event()
        self.login_process: subprocess.Popen | None = None
        saved = self._read()
        if saved.get("status") == "running":
            saved.update(status="interrupted", error="Setup was interrupted. Resume to reconcile the saved steps.")
            self._save(saved)

    def _read(self) -> dict:
        return json.loads(self.ledger.get("onboarding") or "{}")

    def _save(self, value: dict) -> None:
        value["updated_at"] = time.time()
        self.ledger.set("onboarding", json.dumps(value))

    def busy(self) -> bool:
        return bool(self.worker and self.worker.is_alive())

    def snapshot(self) -> dict:
        saved = self._read()
        fleet = fleet_manifest()
        observer = json.loads(self.ledger.get("installer.observer") or "{}")
        if observer:
            observer.pop("id", None)
            observer["status"] = watch.lease_status(observer, time.time())
        return {"run": saved or None, "provider": self.ws.director.provider,
                "worker_routes_saved": self.ws.missions.providers.path.is_file(),
                "featherless": self.ws.director.featherless.snapshot() if self.ws.director.provider == "featherless"
                               else {"model": "", "key_available": False},
                "local": self.ws.director.local_models.snapshot(),
                "compatible": self.ws.director.compatible.snapshot(),
                "teams": len(fleet["teams"]), "roles": len(self.ws.roster.roles),
                "installer_model": "GPT-6.1 Sol", "installer_effort": "xhigh",
                "installer_prompt": INSTALL_PROMPT, "observer": observer or None,
                "login_running": bool(self.login_process and self.login_process.poll() is None),
                "identity_name": self.ledger.get("identity_name") or "",
                "identity_context_saved": bool(self.ledger.get("identity_context")),
                "preview_only": self.ws.director.executable == "/provider-disabled"}

    def review(self, name: str = "", hosting: str = "current", identity: str = "new") -> dict:
        """Freeze all four local lanes and a two-turn worker check in one proposal."""
        if not isinstance(name, str) or len(name) > 80:
            raise ValueError("Use a project name of up to 80 characters")
        if hosting not in {"current", "vm", "container", "microcluster"} or identity not in {"new", "existing"}:
            raise ValueError("Choose a hosting location and identity path")
        with self.lock:
            if self.busy():
                raise ValueError("Setup is already running")
            if self.ws.director.executable == "/provider-disabled":
                raise ValueError("Open the controller to configure providers and environments")
            if self.ws.director.provider == "unconfigured":
                raise ValueError("Choose a chat provider in Set up first")
            if identity == "new" and self.ledger.get("identity_context"):
                raise ValueError("This workspace has a saved identity. Select it or start with a separate empty workspace.")
            if self._read().get("approved"):
                raise ValueError("Resume the existing setup; it owns the recorded environment steps")
            source = self.ws.assembly.environment_source()
            source_sha = None
            if source:
                result = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"],
                                        capture_output=True, text=True, timeout=10, check=True)
                source_sha = result.stdout.strip()
            state = {"id": str(uuid.uuid4()), "status": "reviewed", "approved": False,
                     "name": name.strip(), "hosting": hosting, "identity": identity,
                     "project": str(self.ws.director.project), "provider": self.ws.director.provider,
                     "model": self.ws.director.snapshot()["model"],
                     "template_digest": digest(sources()), "source_sha": source_sha,
                     "worker_revision": self.ws.missions.providers.configuration()["revision"],
                     "worker_routes": self.ws.missions.providers.configuration(),
                     "steps": {step: {"status": "pending"} for step in STEPS},
                     "limits": {"seconds": 900, "native_turns": 2, "manager_concurrency": 1,
                                "automatic_retries": 0},
                     "scope": "Create local rapid-dev, rapid-test, stage and live copies. Qualify the exact revision before stage/live. Verify selected worker routes and run two bounded provider-neutral role assessments.",
                     "error": "", "created_at": time.time()}
            self._save(state)
            self.ledger.record("onboarding.reviewed", state["id"], {"provider": state["provider"], "scope": state["scope"]})
            return state

    def start(self, id: str, origin: str, resume: bool = False) -> dict:
        """Approve once or explicitly resume the same recorded setup."""
        with self.lock:
            state = self._read()
            if state.get("id") != id:
                raise ValueError("Review setup first")
            if self.busy() or state.get("status") == "ready":
                return state
            if state.get("approved") and not resume:
                return state  # Repeated approval never retries failed work.
            if self.ws.director.provider == "unconfigured":
                raise ValueError("Choose a chat provider in Set up first")
            if state["template_digest"] != digest(sources()):
                raise ValueError("The setup source changed; keep this installation and review a separate candidate")
            if not state.get("approved") and (state["provider"] != self.ws.director.provider or state["model"] != self.ws.director.snapshot()["model"]):
                raise ValueError("Chat settings changed; review setup again")
            revision = state.get("worker_revision")
            if revision and revision != self.ws.missions.providers.configuration()["revision"]:
                raise ValueError("Worker routing changed; review setup again before spending model turns")
            if state["identity"] == "existing" and not self.ledger.get("identity_context"):
                raise ValueError("Import the identity profile before starting")
            if resume:
                # Connection leases are fresh observations, never durable running proof.
                for step in ("connection", "managers"):
                    state["steps"][step] = {"status": "pending"}
            state.update(status="running", approved=True, error="", deadline_at=time.time() + 900)
            self._save(state)
            self.cancel.clear()
            self.ledger.record("onboarding.approved" if not resume else "onboarding.resumed", id,
                               {"actor": "owner", "limits": state["limits"]})
            self.worker = threading.Thread(target=self._run, args=(origin,), daemon=True, name="guided-setup")
            self.worker.start()
            return state

    def connection_changed(self) -> None:
        """Retain completed deployments while requiring proof of the newly chosen chat."""
        with self.lock:
            state = self._read()
            if state.get("approved"):
                state.update(status="needs_attention", error="Connection changed. Resume to check it.",
                             provider=self.ws.director.provider, model=self.ws.director.snapshot()["model"])
                state["steps"]["connection"] = {"status": "pending"}
                self._save(state)

    def _step(self, name: str, operation: Any) -> Any:
        state = self._read()
        if self.cancel.is_set() or time.time() >= state["deadline_at"]:
            raise ValueError("Setup stopped or reached its fifteen-minute limit")
        if state["steps"][name]["status"] == "verified":
            return state["steps"][name].get("evidence")
        state["current_step"] = name
        state["steps"][name] = {"status": "running", "started_at": time.time()}
        self._save(state)
        result = operation()
        state = self._read()
        state["steps"][name] = {"status": "verified", "verified_at": time.time(), "evidence": result}
        self._save(state)
        self.ledger.record("onboarding.step.verified", state["id"], {"step": name})
        return result

    def _connect(self) -> dict:
        if platform.system() != "Linux" or platform.machine() != "x86_64" or not shutil.which("bwrap"):
            raise ValueError("Four isolated lanes need Linux x86-64 and Bubblewrap. Ask your installer agent to prepare a Linux VM/container, then run setup there.")
        if self.ws.director.provider != "codex":
            chat = self.ws.director.chat_adapter().check()
        else:
            chat = {"provider": "codex"}
        workers = self.ws.missions.providers.observe()
        if any(row.get("status") != "connected" for row in workers["routes"]):
            raise ValueError("A selected worker provider/model is unavailable. Fix that route before setup; no fallback was made.")
        self.ws.director.check()
        return {"chat": chat, "workers": workers}

    def _managers(self) -> dict:
        routes = self.ws.missions.providers.configuration()["routes"]
        codex_mail = all(row["provider"] == "codex" and row["model"] == "gpt-6-luna"
                         and row["effort"] == "low" for row in routes)
        if codex_mail:
            self.ws.watch_managers(True)
        bad = [key for key in self.ws.roster.roles if not self.ws.roster.validate(key)[0]]
        if bad:
            raise ValueError("Role contracts need review: " + ", ".join(bad[:3]))
        return {"registered": len(self.ws.native_managers.leases),
                "configured": len(self.ws.managers.roles),
                "provider_neutral_workflow_routes": True,
                "legacy_manager_mail": "connected" if codex_mail else "not_connected",
                "role_contracts_verified": len(self.ws.roster.roles), "idle_model_turns": 0}

    def _lane(self, name: str, origin: str) -> dict:
        board = self.ws.environment_board(origin)
        if name == "rapid-dev":
            frozen = self._read().get("source_sha")
            if frozen and board.get("candidate_sha") != frozen:
                raise ValueError("The reviewed source revision changed")
            board = self.ws.environment_action("start", {"lane": name, "branch": board.get("default_branch", "candidate")}, origin)
        else:
            sha = self._read()["steps"]["rapid-dev"]["evidence"]["sha"]
            if name == "rapid-test":
                board = self.ws.environment_action("test", {"sha": sha}, origin)
            else:
                payload = {"lane": name, "sha": sha}
                if name == "live":
                    payload["confirmation"] = "live"  # Included in the explicit reviewed setup scope.
                board = self.ws.environment_action("promote", payload, origin)
        row = next(row for row in board["lanes"] if row["name"] == name)
        if row.get("status") != "running" or not row.get("healthy"):
            raise ValueError(name + " did not report healthy running evidence")
        return {key: row.get(key) for key in ("name", "sha", "url", "healthy", "deployment_id")}

    def _team_check(self) -> dict:
        """Prove two selected routes with saved, source-linked role assessments."""
        from .organization import actors

        state = self._read()
        checks = state.setdefault("provider_team_checks", {})
        evidence = [{"id": "setup." + name, "observation": state["steps"][name].get("evidence")}
                    for name in ("rapid-dev", "rapid-test", "stage", "live")]
        schema = {"type": "object", "additionalProperties": False,
                  "required": ["role_id", "finding", "evidence", "next_check"],
                  "properties": {"role_id": {"type": "string"},
                    "finding": {"type": "string", "minLength": 20, "maxLength": 1000},
                    "evidence": {"type": "string", "enum": [row["id"] for row in evidence]},
                    "next_check": {"type": "string", "minLength": 20, "maxLength": 1000}}}
        for role_id in ("manager.execution", "manager.verification"):
            previous = checks.get(role_id)
            if previous:
                if previous.get("status") == "completed":
                    continue
                raise ValueError("A worker setup request has an unfinished or failed receipt. Inspect it before authorizing another spend.")
            role = next(row for row in actors() if row["id"] == role_id)
            checks[role_id] = {"status": "submitted"}
            self._save(state)
            local_schema = json.loads(json.dumps(schema))
            local_schema["properties"]["role_id"]["enum"] = [role_id]
            try:
                result = self.ws.missions.providers.run(role, {
                    "execution_context": {"run_id": state["id"], "task_id": state["id"] + ":" + role_id + ":setup"},
                    "objective": "Assess the supplied real setup evidence for your domain. Name one concrete limitation and one independent next check. Do not claim broader qualification.",
                    "evidence": evidence, "output_schema": local_schema}, self.cancel,
                    time.monotonic() + max(.1, min(120, state["deadline_at"] - time.time())))
                checks[role_id] = {"status": "completed", **result}
                self._save(state)
            except Exception as exc:
                checks[role_id] = {"status": "failed", "receipt": getattr(exc, "receipt", {})}
                self._save(state)
                raise
        return {"status": "completed", "turns": len(checks),
                "role_ids": list(checks), "receipts": [row["receipt"] for row in checks.values()]}

    def _run(self, origin: str) -> None:
        try:
            self._step("connection", self._connect)
            self._step("managers", self._managers)
            for lane in ("rapid-dev", "rapid-test", "stage", "live"):
                self._step(lane, lambda lane=lane: self._lane(lane, origin))
            self._step("team-check", self._team_check)
            board = self.ws.environment_board(origin)
            sha = self._read()["steps"]["rapid-dev"]["evidence"]["sha"]
            if any(row.get("sha") != sha or row.get("status") != "running" or not row.get("healthy") for row in board["lanes"]):
                raise ValueError("An environment changed before final verification")
            state = self._read()
            state.update(status="ready", current_step=None, completed_at=time.time())
            self._save(state)
        except Exception as exc:
            state = self._read()
            state.update(status="stopped" if self.cancel.is_set() else "needs_attention", error=str(exc)[:600])
            current = state.get("current_step")
            if current:
                state["steps"][current].update(status="needs_attention", error=state["error"])
            self._save(state)
            self.ledger.record("onboarding.held", state["id"], {"step": current, "error": state["error"]})

    def login(self) -> dict:
        """Start official browser login only on an explicit local request."""
        with self.lock:
            if self.ws.director.executable == "/provider-disabled":
                raise ValueError("Sign in through the controller")
            if not self.login_process or self.login_process.poll() is not None:
                with (self.ledger.directory / "codex-login.private.log").open("ab") as log:
                    self.login_process = subprocess.Popen([self.ws.director.executable, "login"],
                        stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                self.ledger.record("onboarding.login.started", "setup", {"method": "official_browser"})
        return {"started": True, "message": "Complete Codex sign-in in your browser, then resume setup."}

    def identity(self, name: str, context: str) -> dict:
        """Import owner-selected profile text into private state, preserving originals."""
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or
                not isinstance(context, str) or not 1 <= len(context.strip()) <= 24000):
            raise ValueError("Provide a name and up to 24,000 characters of identity context")
        if self.busy() or self.ws.director.snapshot()["status"] in {"busy", "connecting"}:
            raise ValueError("Wait for the current setup or chat turn")
        self.ledger.set("identity_name", name.strip())
        self.ledger.set("identity_context", context.strip())
        self.ledger.record("identity.profile.imported", "setup", {"name": name.strip(), "characters": len(context)})
        return {"name": name.strip(), "profile_imported": True, "history_migrated": False}

    def observer(self, id: str = "", seconds: int = 14400, assist: bool = False,
                 include_chat: bool = False) -> dict:
        """Start or renew a bounded installer observation lease without model execution."""
        with self.lock:
            saved = json.loads(self.ledger.get("installer.observer") or "{}")
            now = time.time()
            if id:
                if saved.get("id") != id or watch.lease_status(saved, now) != "watching":
                    raise watch.WatchEnded("Installer watch disconnected or belongs to another session")
                saved["heartbeat_at"] = now
            else:
                if type(assist) is not bool:
                    raise ValueError("Choose whether to accept addressed requests")
                if type(include_chat) is not bool:
                    raise ValueError("Choose whether to include chat")
                if type(seconds) is not int or not 1 <= seconds <= 14400:
                    raise ValueError("Watch duration must be at most four hours")
                if watch.lease_status(saved, now) == "watching":
                    raise ValueError("An installer is already watching")
                from .manifest import brief
                saved = {"id": str(uuid.uuid4()), "started_at": now, "deadline_at": now+seconds,
                         "heartbeat_at": now, "assist": assist, "include_chat": include_chat,
                         "start_sequence": brief(self.ledger)["latest"]}
            self.ledger.set("installer.observer", json.dumps(saved))
            return saved

    def stop(self) -> dict:
        self.cancel.set()
        return self.snapshot()

    def close(self) -> None:
        self.cancel.set()
        if self.worker:
            self.worker.join(timeout=5)
        if self.login_process and self.login_process.poll() is None:
            self.login_process.terminate()
