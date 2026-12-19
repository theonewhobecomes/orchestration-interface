"""Portable CLI; credentials and runtime data remain outside the repository."""

import argparse
import hashlib
import json
import os
import sys
import threading
import webbrowser
from pathlib import Path

from . import __version__
from .contracts import fleet_manifest
from .ledger import Ledger
from .runtime import Director, selected_provider
from .server import make_server


def main() -> int:
    """Run the interface or inspect its durable local state."""
    if len(sys.argv) > 1 and sys.argv[1] in {"bootstrap", "setup", "watch"}:
        from .installer import main as installer_main
        return installer_main(sys.argv[1:])
    parser = argparse.ArgumentParser(description="A local conversation and work-order ledger")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--state-dir", type=Path, default=os.environ.get("OI_STATE_DIR"),
                        help="Private runtime directory, outside the source checkout")
    quick = len(sys.argv) == 1
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="Open the local chat and bounded workflow interface")
    serve.add_argument("--project", type=Path)
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--host", choices=["127.0.0.1"], default="127.0.0.1")
    serve.add_argument("--codex", default="codex")
    sub.add_parser("status", help="Inspect durable state without starting Codex")
    sub.add_parser("fleet", help="Show the configured teams without starting them")
    receipts = sub.add_parser("receipts", help="Read a page of chronological, source-linked events")
    receipts.add_argument("--subject", help="Filter by build, request, run or setup")
    receipts.add_argument("--after", type=int, default=0, help="Last sequence already read")
    submit = sub.add_parser("submit", help="Queue a JSON contract without executing it")
    submit.add_argument("contract", type=Path)
    submit.add_argument("--request-key", required=True)
    mcp = sub.add_parser("mcp", help="Expose local MCP tools over stdio (read-only by default)")
    mcp.add_argument("--url", required=True, help="Loopback controller URL including the selected project prefix")
    mode = mcp.add_mutually_exclusive_group()
    mode.add_argument("--grant", type=Path, help="Use a private role share for selected reads or Manifest handoffs")
    mode.add_argument("--summaries", action="store_true", help="Also expose Manifest and workflow summaries")
    args = parser.parse_args(["serve", "--port", os.environ.get("OI_PORT", "0")] if quick else None)
    if args.command == "mcp":
        from .workspace_mcp import serve_stdio
        return serve_stdio(args.url, grant=args.grant, summaries=args.summaries)
    if args.command == "fleet":
        print(json.dumps(fleet_manifest(), indent=2))
        return 0
    default_state = args.state_dir is None
    if default_state:
        origin = hashlib.sha256(os.fsencode(Path.cwd().resolve())).hexdigest()[:16]
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home()/".local"/"state")
        args.state_dir = base/"orchestration-interface"/origin/"state"
    os.umask(0o077)
    try:
        ledger = Ledger(Path(args.state_dir))
        if args.command == "status":
            print(json.dumps({**ledger.snapshot(), "chat_provider": selected_provider(ledger),
                              "workflow": ledger.run_snapshot()}, indent=2))
        elif args.command == "receipts":
            print(json.dumps(ledger.receipts(args.after, args.subject), indent=2))
        elif args.command == "submit":
            print(json.dumps(ledger.submit(json.loads(args.contract.read_text()), args.request_key), indent=2))
        else:
            if args.project is None:
                bound = ledger.get("project_directory")
                if bound:
                    args.project = Path(bound)
                elif default_state or quick:
                    args.project = ledger.directory.parent / "workspace"
                    args.project.mkdir(mode=0o700, exist_ok=True)
                else:
                    args.project = Path.cwd()
            if not args.project.is_dir():
                raise ValueError("Project directory does not exist")
            # Prevent two frontends from driving the same persisted conversation.
            import fcntl
            with (ledger.directory / "server.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise ValueError("Another interface owns this state directory") from exc
                ledger.record("controller.launch.requested", "setup", {
                    "actor": "owner", "project": str(args.project.resolve()),
                    "requested_executable": args.codex, "provider_started": False, "luna_active": False})
                director = Director(ledger, args.project, args.codex)
                server = make_server(ledger, director, args.port, args.host)
                url = f"http://127.0.0.1:{server.server_address[1]}"
                print(f"Orchestration Interface: {url}", flush=True)
                if (quick and not os.environ.get("OI_NO_BROWSER")
                        and (sys.platform == "darwin" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))):
                    threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
                print("Chat + bounded artifact workflows · private local state", flush=True)
                try:
                    server.serve_forever(poll_interval=0.2)
                except KeyboardInterrupt:
                    pass
                finally:
                    server.workflow.close()
                    director.close()
                    server.server_close()
        return 0
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
