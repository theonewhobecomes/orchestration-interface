"""Local agent handoff: launch early, approve setup once, observe for a fixed time."""

import argparse
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path

from .watch import WatchEnded, follow


class Client:
    def __init__(self, url: str):
        target = urllib.parse.urlsplit(url)
        if (target.scheme != "http" or target.hostname not in {"127.0.0.1", "localhost"}
                or target.username or target.password or target.query or target.fragment
                or not re.fullmatch(r"(?:/p/[a-f0-9]{32})?/?", target.path)):
            raise ValueError("Use the local controller URL")
        self.host, self.port, self.prefix = target.hostname, target.port or 80, target.path.rstrip("/")
        self.url = url.rstrip("/")
        page = self.request("/", raw=True)
        token = re.search(r'name="oi-token" content="([^"]+)"', page)
        if not token:
            raise ValueError("Controller did not supply its local request token")
        self.token = token[1]

    def request(self, path: str, payload: dict | None = None, raw: bool = False):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=15)
        headers = {"Content-Type": "application/json"}
        if payload is not None:
            headers["X-OI-Token"] = self.token
        try:
            conn.request("POST" if payload is not None else "GET", self.prefix + path,
                         json.dumps(payload) if payload is not None else None, headers)
            response = conn.getresponse()
            body = response.read(2_000_001)
            if len(body) > 2_000_000:
                raise ValueError("Controller response exceeds the installer limit")
            result = body.decode() if raw else json.loads(body)
            if response.status >= 400:
                if response.status == 400 and isinstance(result, dict) and result.get("code") == "watch_ended":
                    raise WatchEnded("This watch is no longer connected")
                raise ValueError(result.get("error", "Controller refused the request") if isinstance(result, dict) else "Controller unavailable")
            return result
        finally:
            conn.close()


def bootstrap(state: Path, project: Path, codex: str, open_browser: bool) -> str:
    """Start one owned local controller, or reuse its independently checked receipt."""
    state, project = state.resolve(), project.resolve()
    if not project.is_dir() or state == project or state.is_relative_to(project):
        raise ValueError("Choose an existing project and a separate private state directory")
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    receipt = state / "bootstrap.json"
    if receipt.exists():
        saved = json.loads(receipt.read_text())
        if saved.get("project") != str(project):
            raise ValueError("This launch receipt belongs to a different project")
        try:
            client = Client(saved["url"])
            current = client.request("/api/assembly")
            if current.get("project") != str(project):
                raise ValueError("Controller project differs from its launch receipt")
            return saved["url"]
        except (OSError, ValueError):
            raise ValueError("Existing launch is unavailable. Inspect its process and state before restarting; no duplicate was launched") from None
    log = state / "bootstrap.log"
    with log.open("xb") as stream:
        proc = subprocess.Popen([sys.executable, "-m", "orchestration_interface", "--state-dir", str(state),
            "serve", "--project", str(project), "--port", "0", "--codex", codex],
            cwd=Path(__file__).resolve().parent.parent, stdin=subprocess.DEVNULL,
            stdout=stream, stderr=stream, start_new_session=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        content = log.read_text()
        match = re.search(r"Orchestration Interface: (http://127\.0\.0\.1:\d+)", content)
        if match:
            url = match[1]
            if Client(url).request("/api/assembly").get("project") != str(project):
                raise ValueError("Launched controller has the wrong project")
            receipt.write_text(json.dumps({"url": url, "project": str(project), "pid": proc.pid}))
            if open_browser:
                webbrowser.open(url)
            return url
        if proc.poll() is not None:
            raise ValueError("Controller failed to start; inspect its private bootstrap.log")
        time.sleep(.1)
    raise ValueError("Controller launch is uncertain; inspect bootstrap.log before retrying")


def main(argv: list[str]) -> int:
    """Provide a single local setup command and a bounded observation stream."""
    parser = argparse.ArgumentParser(description="Agent-guided setup and observation")
    sub = parser.add_subparsers(dest="action", required=True)
    launch = sub.add_parser("bootstrap")
    launch.add_argument("--project", type=Path, required=True)
    launch.add_argument("--state", type=Path, required=True)
    launch.add_argument("--codex", default="codex")
    launch.add_argument("--no-browser", action="store_true")
    setup = sub.add_parser("setup")
    setup.add_argument("--url", required=True)
    for target in (launch, setup):
        target.add_argument("--approve", action="store_true")
        target.add_argument("--provider", choices=["featherless", "codex", "local", "compatible"])
        target.add_argument("--model", default="")
        target.add_argument("--key-env")
        target.add_argument("--endpoint", default="")
        target.add_argument("--identity-file", type=Path)
        target.add_argument("--identity-name", default="")
        target.add_argument("--hosting", choices=["current", "vm", "container", "microcluster"], default="current")
    watch = sub.add_parser("watch")
    watch.add_argument("--url", required=True)
    watch.add_argument("--seconds", type=int, default=14400)
    watch.add_argument("--assist", action="store_true", help="Accept new installer handoffs and JSON replies on stdin")
    watch.add_argument("--include-chat", action="store_true", help="Also share the latest 40 chat messages")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.action == "bootstrap":
            args.url = bootstrap(args.state, args.project, args.codex, not args.no_browser)
            print(json.dumps({"interface": args.url}), flush=True)
        client = Client(args.url)
        if args.action == "watch":
            return follow(client, args.seconds, args.assist, args.include_chat)
        state = client.request("/api/onboarding")
        if not args.provider and state["provider"] == "unconfigured":
            if args.action == "bootstrap" and not args.approve and not args.identity_file:
                print("Ready for offline use. Choose a provider in Set up when ready.", flush=True)
                return 0
            raise ValueError("Choose a chat provider with --provider or in Set up first")
        if args.provider:
            data = {"provider": args.provider}
            if args.provider != "codex":
                # Only a fixed service has a predictable key destination. Other endpoints
                # require an explicit key variable to avoid reusing a different host's key.
                key_env = args.key_env or ("FEATHERLESS_API_KEY" if args.provider == "featherless" else None)
                data.update(model=args.model, key=os.environ.get(key_env, "") if key_env else "")
                if args.provider in {"local", "compatible"}:
                    data["endpoint"] = args.endpoint
            client.request("/api/onboarding/provider", data)
            if args.provider != "codex" and not state["worker_routes_saved"]:
                route = {"id": "default", "effort": "low", **data}
                client.request("/api/missions/providers", {"routes": [route]})
        if args.identity_file:
            body = args.identity_file.read_text()
            client.request("/api/onboarding/identity", {"name": args.identity_name, "context": body})
        state = client.request("/api/onboarding")
        run = state.get("run")
        if not run or not run.get("approved"):
            run = client.request("/api/onboarding/review", {"hosting": args.hosting,
                "identity": "existing" if args.identity_file or state["identity_context_saved"] else "new"})
        print(json.dumps({"setup_review": run}), flush=True)
        if not args.approve:
            print("Review in the interface or rerun with --approve to authorize these exact local steps.", flush=True)
            return 0
        action = "resume" if run.get("approved") else "start"
        run = client.request("/api/onboarding/" + action, {"id": run["id"]})
        previous = None
        while run["status"] == "running":
            marker = (run.get("current_step"), run["status"])
            if marker != previous:
                print(json.dumps({"setup": marker}), flush=True)
                previous = marker
            time.sleep(1)
            run = client.request("/api/onboarding")["run"]
        print(json.dumps({"setup_result": run, "interface": args.url}), flush=True)
        return 0 if run["status"] == "ready" else 2
    except (OSError, ValueError, http.client.HTTPException) as exc:
        print(str(exc), file=sys.stderr)
        return 2
