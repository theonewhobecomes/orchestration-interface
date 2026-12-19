#!/usr/bin/env python3
"""Show an owned installation browser and follow a bounded setup through its GUI.

The default opens a fresh visible Chromium profile without approving model work.
--approve or an explicit approved run command drives the real form controls.
Only the owned browser closes at the deadline; the application remains available.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchestration_interface.browser_checks import Browser
from orchestration_interface.capacity import MAX_CAPACITY
from orchestration_interface.installer import Client

TASKS = {
    "assemble_environment": "Assess this running workspace, set operating bounds, flesh out every manager and agent team, and prove the full pipeline with a recorded live release.",
    "interface_change": "Change this running chat interface to a readable cyan and magenta theme and prove it through all four environments to live.",
    "environment_check": "Check this running environment for drift using the environment_check workflow and return a dated evidence-linked report without changing services or deploying.",
    "operational_review": "Run the operational_review playbook to inspect this workspace, verify retained originals, retrieve related evidence and experiences, compare the operating baseline and record proposed next work. Keep it read-only: no model assignments, policy adoption or deployment.",
    "capacity_probe": "Run capacity_probe to check routing and concurrency with a reviewed budget of small inference canaries. Use only selected configured providers, measure actual queue and response timing, and do not load models or deploy anything.",
}


class VisibleQualification:
    """Use trusted DOM control scripts; model text never becomes browser code."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.root = args.artifact_dir.resolve()
        if self.root.exists() and any(self.root.iterdir()):
            raise ValueError("Choose a new empty private visible-browser directory")
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.until = min(time.time() + args.seconds,
                         datetime.datetime.fromisoformat(args.until.replace("Z", "+00:00")).timestamp()
                         if args.until else float("inf"))
        remaining = self.until - time.time()
        if remaining <= 0:
            raise ValueError("The authorized observation window has already ended")
        self.browser = Browser(self.root, seconds=remaining, headless=args.headless)
        self.commands = self.root / "commands.jsonl"
        self.commands.touch(mode=0o600, exist_ok=False)
        self.cursor = 0
        self.sequence = 0
        self.client = None
        self.url = None
        self.stopped = False
        self.record = {"schema_version": 1, "tool_pid": os.getpid(),
                       "browser_pid": self.browser.process.pid,
                       "profile": str(self.browser.profile), "headless": args.headless,
                       "deadline_at": self.until, "commands": str(self.commands),
                       "status": "opening", "model_work_approved": False,
                       "existing_user_browser_attached": False, "operations": []}
        try:
            self.navigate(args.url)
        except BaseException:
            self.browser.close()
            raise

    def event(self, action: str, **data) -> None:
        entry = {"at": time.time(), "action": action, **data}
        self.record["operations"].append(entry)
        self.record["updated_at"] = entry["at"]
        temporary = self.root / "visible-browser.pending.json"
        temporary.write_text(json.dumps(self.record, indent=2) + "\n")
        os.replace(temporary, self.root / "visible-browser.json")
        print(json.dumps(entry), flush=True)

    def navigate(self, url: str) -> None:
        client = Client(url)  # validates the explicit local installation URL
        self.browser.call("Page.navigate", {"url": url})
        self.client, self.url = client, url
        self.record.update(url=url, status="observing")
        self.wait("document.readyState === 'complete' && Boolean(document.querySelector('#prompt'))", 20)
        self.browser.call("Page.bringToFront")
        self.event("interface_visible", url=url)
        self.capture("opened")

    def wait(self, expression: str, seconds: float = 20) -> None:
        deadline = min(time.time() + seconds, self.until)
        while time.time() < deadline:
            if self.browser.evaluate(expression):
                return
            time.sleep(.2)
        raise ValueError("The visible interface did not reach its expected control state")

    def click(self, identity: str) -> None:
        selector = json.dumps("#" + identity)
        self.wait("(() => { const e=document.querySelector(" + selector + "); return !!e && !e.disabled && !!e.getClientRects().length; })()")
        self.browser.evaluate("document.querySelector(" + selector + ").click()")
        self.event("gui_click", control=identity)

    def fill(self, identity: str, value, *, secret: bool = False) -> None:
        self.browser.evaluate("(() => { const e=document.getElementById(" + json.dumps(identity) +
                              "); if(!e) throw Error('Missing form control'); e.value=" + json.dumps(value) +
                              "; e.dispatchEvent(new Event('input',{bubbles:true})); e.dispatchEvent(new Event('change',{bubbles:true})); })()")
        detail = {} if secret else {"value_sha256": hashlib.sha256(str(value).encode()).hexdigest()}
        self.event("gui_fill", control=identity, secret=secret, **detail)

    def capture(self, name: str) -> None:
        self.sequence += 1
        filename = f"{self.sequence:03d}-{name}.png"
        image = self.browser.call("Page.captureScreenshot", {"format": "png"})["data"]
        (self.root / filename).write_bytes(base64.b64decode(image, validate=True))
        self.event("owned_page_screenshot", file=filename)

    def setup(self, command: dict) -> None:
        setup = self.client.request("/api/onboarding")
        run = setup.get("run") or {}
        if run.get("status") == "ready":
            if command.get("chat_provider") and setup.get("provider") != command["chat_provider"]:
                raise ValueError("The ready workspace uses a different chat provider; review that connection explicitly")
            return
        if self.until - time.time() < 960:
            raise ValueError("The remaining authorized window cannot contain the setup's bounded connection checks")
        if run.get("approved"):
            raise ValueError("An existing unfinished setup requires inspection; it was not resumed automatically")
        self.click("setup-open")
        self.wait("document.querySelector('#setup-dialog')?.open")
        self.fill("setup-provider", command.get("chat_provider", "codex"))
        if command.get("chat_provider", "codex") != "codex":
            self.fill("setup-model", command.get("chat_model", ""))
            if command.get("chat_provider") in {"local", "compatible"}:
                self.fill("setup-endpoint", command.get("chat_endpoint", ""))
            key = os.environ.get(command.get("chat_key_env", "OI_CHAT_API_KEY"), "")
            if key:
                self.fill("setup-key", key, secret=True)
        self.fill("setup-hosting", "current")
        self.fill("setup-identity", "new")
        if command.get("keep_worker_routes") is True:
            self.fill("setup-worker-provider", "keep")
            self.event("worker_routes_selection", control="setup-worker-provider", selection="keep")
        self.click("setup-review-button")
        self.wait("!document.querySelector('#setup-review').hidden")
        self.capture("setup-review")
        self.click("setup-launch")
        submitted_at = time.time()
        previous = None
        while time.time() < self.until:
            setup = self.client.request("/api/onboarding")
            run = setup.get("run") or {}
            marker = (run.get("status"), run.get("current_step"))
            if marker != previous:
                self.event("setup_observed", status=marker[0], step=marker[1])
                previous = marker
            if run.get("status") == "ready":
                self.capture("setup-ready")
                return
            if run.get("status") not in {"running", "reviewed"}:
                raise ValueError("Visible setup needs attention: " + run.get("error", str(run.get("status"))))
            if run.get("status") == "reviewed" and time.time() - submitted_at > 15:
                raise ValueError("The setup approval outcome is unconfirmed; inspect the visible error without submitting it again")
            time.sleep(1)
        raise ValueError("Authorized visible setup window ended; no step was replayed")

    def run_workflow(self, command: dict) -> None:
        if command.get("approved") is not True:
            raise ValueError("A visible run needs an explicit approved local-workflow command")
        workflow = command.get("mission", "assemble_environment")
        if workflow not in TASKS:
            raise ValueError("Choose a registered visible qualification workflow")
        seconds, agents = command.get("max_seconds", 1800), command.get("max_agents", 3)
        if (type(seconds) is not int or not 60 <= seconds <= 3600
                or type(agents) is not int or not 1 <= agents <= MAX_CAPACITY
                or seconds + 30 > self.until - time.time()):
            raise ValueError("The requested workflow exceeds its bounds or the remaining authorized window")
        self.record.update(status="setting_up", model_work_approved=True)
        self.event("local_workflow_approval", workflow=workflow, max_seconds=seconds,
                   max_agents=agents, scope="current isolated workspace only")
        self.setup(command)
        if seconds + 240 > self.until - time.time():
            raise ValueError("The remaining authorized window cannot contain a chat turn and this workflow; no new turn was started")
        self.browser.evaluate("if(document.querySelector('#setup-dialog')?.open) document.querySelector('#setup-close').click()")
        if self.browser.evaluate("document.querySelector('#prompt').value.trim()"):
            raise ValueError("The visible conversation already contains an unsent draft; it was preserved")
        prompt = command.get("task") or TASKS[workflow]
        if not isinstance(prompt, str) or not 1 <= len(prompt) <= 12000:
            raise ValueError("Use a bounded main-chat request")
        self.fill("prompt", prompt)
        self.click("send")
        self.record["status"] = "awaiting_chat_proposal"
        self.event("main_chat_submitted", workflow=workflow)
        deadline = min(time.time() + 220, self.until)
        while time.time() < deadline:
            state = self.client.request("/api/state")
            item = self.client.request("/api/missions").get("latest")
            submitted = any(row["role"] == "user" and row["text"] == prompt for row in state["messages"])
            if submitted and state["director"]["status"] not in {"busy", "connecting"}:
                break
            time.sleep(1)
        else:
            raise ValueError("Main chat did not finish; its prompt was not replayed")
        if not item or item["workflow"] != workflow or not item.get("source_message"):
            raise ValueError("The real conversation did not prepare the requested workflow; no proposal bypass was used")
        self.click("mission-open")
        self.wait("document.querySelector('#mission-dialog')?.open")
        desired = {"max_seconds": seconds, "max_agents": agents, "host_facts": False}
        if "priority" in command:
            if command["priority"] not in {"high", "normal", "background"}:
                raise ValueError("Choose a workflow priority")
            desired["priority"] = command["priority"]
        if "adaptive" in command:
            if type(command["adaptive"]) is not bool:
                raise ValueError("Adaptive capacity must be a boolean")
            desired["adaptive"] = command["adaptive"]
        if "route_ids" in command:
            routes = command["route_ids"]
            if (workflow != "capacity_probe" or not isinstance(routes, list) or not 1 <= len(routes) <= 8
                    or not all(isinstance(route, str) and route for route in routes)
                    or len(set(routes)) != len(routes)):
                raise ValueError("Select one to eight distinct configured capacity-check routes")
            desired["route_ids"] = routes
        if any(item["bounds"].get(k) != v for k, v in desired.items()):
            self.click("mission-edit")
            self.fill("mission-workflow", workflow)
            self.fill("mission-seconds", seconds / 60)
            self.fill("mission-agents", agents)
            self.fill("mission-priority", desired.get("priority", item["bounds"].get("priority", "normal")))
            adaptive = desired.get("adaptive", item["bounds"].get("adaptive", True))
            self.browser.evaluate("document.querySelector('#mission-adaptive').checked=" + json.dumps(adaptive))
            if "route_ids" in desired:
                self.fill("mission-probe-routes", ", ".join(desired["route_ids"]))
            self.browser.evaluate("document.querySelector('#mission-host-facts').checked=false")
            self.click("mission-review")
            self.wait("!document.querySelector('#mission-review-panel').hidden")
            item = self.client.request("/api/missions")["latest"]
        if any(item["bounds"].get(k) != v for k, v in desired.items()):
            raise ValueError("The GUI proposal bounds differ from the approved visible workflow")
        self.record["mission_id"] = item["id"]
        self.capture("mission-review")
        read_only_before = None
        if workflow in {"environment_check", "operational_review", "capacity_probe"}:
            from tools.qualify_installation import environment_identity
            read_only_before = environment_identity(self.client.request("/api/environments"),
                                                   self.client.request("/api/release"))
        if seconds + 30 > self.until - time.time():
            raise ValueError("The workflow no longer fits the authorized window; its unapproved proposal remains available")
        self.click("mission-start")
        self.wait("!document.querySelector('#mission-dialog').open")
        self.record["status"] = "workflow_running"
        previous = None
        while time.time() < self.until:
            current = self.client.request("/api/missions").get("latest")
            if not current or current["id"] != item["id"]:
                raise ValueError("The observed visible workflow changed identity")
            marker = (current["status"], current.get("phase"), current.get("progress", {}).get("completed"))
            if marker != previous:
                self.event("workflow_observed", mission_id=item["id"], status=marker[0],
                           phase=marker[1], progress=current.get("progress"))
                previous = marker
            if current["status"] != "running":
                if current["status"] == "completed" and read_only_before is not None:
                    from tools.qualify_installation import environment_identity, read_only_proof
                    records = self.client.request("/api/missions/records?id=" + current["id"])["records"]
                    proof = read_only_proof(current, records)
                    after = environment_identity(self.client.request("/api/environments"),
                                                 self.client.request("/api/release"))
                    if after != read_only_before:
                        raise ValueError("The read-only GUI workflow changed a deployment pointer")
                    proof["deployment_pointers_unchanged"] = True
                    (self.root / "read-only-proof.json").write_text(json.dumps(proof, indent=2) + "\n")
                self.record["status"] = current["status"]
                self.capture("workflow-" + current["status"])
                if self.browser.evaluate("!document.querySelector('#mission-evidence-open').hidden"):
                    self.click("mission-evidence-open")
                    self.capture("workflow-evidence")
                return
            time.sleep(1)
        raise ValueError("The visible observation deadline ended; the application stays available")

    def read_commands(self) -> list[dict]:
        fd = os.open(self.commands, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("Visible control commands must stay in an owner-private regular file")
            text = stream.read(65537)
        if len(text) > 65536:
            raise ValueError("The visible command queue exceeded its bound")
        lines = text.splitlines(keepends=True)
        ready = [line for line in lines[self.cursor:] if line.endswith("\n")]
        self.cursor += len(ready)
        return [json.loads(line) for line in ready]

    def run(self) -> None:
        try:
            if self.args.show_setup:
                self.click("setup-open")
            if self.args.approve:
                try:
                    self.run_workflow({"action": "run", "approved": True,
                                       "mission": self.args.mission, "max_seconds": self.args.mission_seconds,
                                       "max_agents": self.args.concurrency,
                                       "keep_worker_routes": getattr(self.args, "keep_worker_routes", False)})
                except (ValueError, RuntimeError, OSError) as exc:
                    self.record["status"] = "held"
                    self.event("visible_action_held", error=str(exc)[:800], replayed=False)
            while time.time() < self.until and not self.stopped:
                for command in self.read_commands():
                    action = command.get("action")
                    try:
                        if action == "navigate":
                            self.navigate(command["url"])
                        elif action == "run":
                            self.run_workflow(command)
                        elif action == "show_evidence":
                            self.click("mission-evidence-open")
                            self.capture("workflow-evidence")
                        elif action == "capture":
                            self.capture("visible-page")
                        elif action == "close":
                            self.stopped = True
                        else:
                            raise ValueError("Unknown visible-browser command")
                    except (ValueError, RuntimeError, OSError) as exc:
                        self.record["status"] = "held"
                        self.event("visible_action_held", error=str(exc)[:800], replayed=False)
                time.sleep(.5)
        finally:
            self.browser.close(preserve_profile=not self.args.headless)
            self.record["status"] = "browser_closed"
            self.event("owned_browser_closed", application_stopped=False,
                       owned_profile_retained=not self.args.headless)


def main() -> int:
    """Run a visible private qualification browser within an explicit deadline."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--artifact-dir", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=7200)
    parser.add_argument("--until", help="Absolute authorized UTC deadline, for example 2026-12-16T23:49:13Z")
    parser.add_argument("--approve", action="store_true", help="Drive the real GUI through local setup and the bounded mission")
    parser.add_argument("--show-setup", action="store_true", help="Open the setup form without approving any model work")
    parser.add_argument("--mission", choices=list(TASKS), default="assemble_environment")
    parser.add_argument("--mission-seconds", type=int, default=1800)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--keep-worker-routes", action="store_true", help="Select the GUI option that preserves routes preconfigured by the installer")
    parser.add_argument("--headless", action="store_true", help="Use the same controls without a visible window for isolated tests")
    args = parser.parse_args()
    if not 1 <= args.seconds <= 7200:
        parser.error("Visible observation is bounded to at most two hours")
    os.umask(0o077)
    try:
        VisibleQualification(args).run()
        return 0
    except (ValueError, RuntimeError, OSError, TimeoutError) as exc:
        print(json.dumps({"visible_qualification": False, "error": str(exc)[:800], "replayed": False}), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
