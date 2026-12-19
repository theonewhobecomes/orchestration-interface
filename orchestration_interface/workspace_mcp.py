"""Local workspace reads and a grant-only Manifest handoff over MCP stdio."""

import http.client
import json
import os
import re
import stat
import sys
from pathlib import Path
from urllib.parse import urlencode, urlsplit

VERSION = "2025-11-25"
TOOLS = {
    "workspace_coordination": ("Read manager availability, queue counts and advisory decisions.", "/api/workspace/coordination", None, None),
    "workspace_environments": ("Read the local environment lanes and qualification commit.", "/api/environments", None, None),
    "workspace_calendar": ("Read dated milestones and their evidence.", "/api/workspace/calendar", "month",
                           r"(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])"),
    "workspace_findings": ("Read indexed role findings, optionally filtered to a run.", "/api/workspace/findings",
                           "run_id", r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"),
    "workspace_report": ("Read the deployed local readiness report.", "/api/workspace/report", None, None),
}
_BASE = frozenset(TOOLS)
TOOLS.update({
    "workspace_manifest": ("Read the project coordination summary.", "/api/manifest/brief", None, None),
    "workspace_routines": ("Read the repeatable workflow summary.", "/api/routines/brief", None, None),
})
_READS = frozenset(TOOLS)
HANDOFF = "workspace_handoff"
HANDOFF_PATH = "/api/delegation/handoff"
_KINDS = ("handoff", "blocker", "lesson")
_KEY = r"[A-Za-z0-9._:-]{1,128}"
TOOLS[HANDOFF] = ("Post a handoff, blocker or lesson to this role's Manifest thread. "
                  "Reuse the request key only for an identical retry.", HANDOFF_PATH, None, None)


def validate_handoff(args: dict) -> None:
    """Require one plain, idempotent note without actor, recipient or authority inputs."""
    if not isinstance(args, dict) or set(args) != {"kind", "text", "request_key"}:
        raise ValueError("Provide only kind, text and request_key")
    text, key = args["text"], args["request_key"]
    if (args["kind"] not in _KINDS or not isinstance(key, str) or not re.fullmatch(_KEY, key)
            or not isinstance(text, str) or not text.strip() or len(text) > 1200
            or any(not c.isprintable() and c not in "\n\r\t" for c in text)
            or re.search(r"[0-9a-f]{32}\.[0-9a-f]{64}", text + "\n" + key)):
        raise ValueError("Use a plain handoff, blocker or lesson and a unique non-secret request key")


def _descriptor(name: str) -> dict:
    description, _, arg, pattern = TOOLS[name]
    schema = {"type": "object", "additionalProperties": False, "properties": {}}
    hints = {"readOnlyHint": True}
    if name == HANDOFF:
        schema["properties"] = {"kind": {"type": "string", "enum": list(_KINDS)},
                                "text": {"type": "string", "minLength": 1, "maxLength": 1200},
                                "request_key": {"type": "string", "pattern": "^" + _KEY + "$"}}
        schema["required"] = list(schema["properties"])
        hints = {"readOnlyHint": False, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False}
    elif arg:
        schema["properties"] = {arg: {"type": "string", "pattern": "^" + pattern + "$"}}
    return {"name": name, "description": description, "inputSchema": schema, "annotations": hints}


def normalize_url(url: str) -> str:
    """Bind the adapter and its share to one exact loopback port and project."""
    if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?(?:/p/[a-f0-9]{32})?/?", url):
        raise ValueError("Choose the loopback URL of an existing project")
    target = urlsplit(url)
    if target.port == 0:
        raise ValueError("Choose the port printed by the running controller")
    return f"http://127.0.0.1:{target.port or 80}" + target.path.rstrip("/")


def _read_share(path: Path, url: str) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 512):
            raise ValueError("Use an owner-only share file")
        data = json.loads(source.read(513))
    if (not isinstance(data, dict) or data.get("url") != url
            or not isinstance(data.get("token"), str)
            or not re.fullmatch(r"[a-f0-9]{32}\.[a-f0-9]{64}", data["token"])):
        raise ValueError("Use a matching project share file")
    return data["token"]


def serve_stdio(url: str, *, grant: Path | None = None, summaries: bool = False) -> int:
    """Negotiate a newline-delimited JSON-RPC session without access to approval routes."""
    try:
        url = normalize_url(url)
        target = urlsplit(url)
        headers = {"X-OI-Share": _read_share(grant, url)} if grant is not None else {}
    except (ValueError, OSError):
        print("Choose a valid local project address and matching private share file if required.", file=sys.stderr)
        return 2

    def fetch(route: str, note: dict | None = None) -> tuple[int, str]:
        conn = http.client.HTTPConnection(target.hostname, target.port, timeout=6)
        try:
            if note is not None:
                if grant is None or route != HANDOFF_PATH:
                    raise ValueError("A role share with Handoff is required")
                validate_handoff(note)
                conn.request("POST", target.path + route, json.dumps(note).encode(),
                             {**headers, "Content-Type": "application/json"})
            else:
                conn.request("GET", target.path + route, headers=headers)
            reply = conn.getresponse()
            data = reply.read(2_000_001)
            if len(data) > 2_000_000:
                raise ValueError("Workspace response too large")
            return reply.status, data.decode()
        except (OSError, http.client.HTTPException):
            return 503, "Workspace unavailable"
        finally:
            conn.close()

    def allowed() -> set[str]:
        if grant is None:
            return set(_READS if summaries else _BASE)
        status, data = fetch("/api/delegation/tools")
        if status != 200:
            return set()
        entries = json.loads(data)
        tools = entries.get("tools") if isinstance(entries, dict) else None
        if not isinstance(tools, list) or any(not isinstance(name, str) for name in tools):
            return set()
        return set(tools) & TOOLS.keys()

    phase = "new"
    for raw in iter(lambda: sys.stdin.buffer.readline(65537), b""):
        if len(raw) > 65536:
            return 2
        request_id = None
        try:
            msg = json.loads(raw)
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
                raise ValueError("Invalid request")
            method, request_id, params = msg["method"], msg.get("id"), msg.get("params", {})
            if request_id is None:
                if method == "notifications/initialized" and phase == "negotiated":
                    phase = "ready"
                continue
            if method == "initialize" and phase == "new":
                phase = "negotiated"
                result = {"protocolVersion": VERSION, "capabilities": {"tools": {}},
                          "serverInfo": {"name":"orchestration-workspace","version":"1"}}
            elif method == "ping":
                result = {}
            elif phase != "ready":
                raise ValueError("Initialize this session first")
            elif method == "tools/list":
                visible = allowed()
                result = {"tools": [_descriptor(name) for name in TOOLS if name in visible]}
            elif method == "tools/call":
                name, args = params.get("name"), params.get("arguments", {})
                if not isinstance(name, str) or name not in allowed() or not isinstance(args,dict):
                    raise ValueError("Unknown tool or arguments")
                _, route, arg, pattern = TOOLS[name]
                if name == HANDOFF:
                    status, data = fetch(route, args)
                else:
                    if args and (not arg or set(args) != {arg} or not isinstance(args[arg], str)
                                 or not re.fullmatch(pattern, args[arg])):
                        raise ValueError("Invalid tool arguments")
                    status, data = fetch(route + ("?" + urlencode(args) if args else ""))
                result = {"content": [{"type": "text", "text": data}], "isError": status != 200}
            else:
                raise KeyError("Unknown method")
            response = {"result":result}
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            code = -32700 if isinstance(exc,json.JSONDecodeError) else -32601 if isinstance(exc,KeyError) else -32602
            response = {"error":{"code":code,"message":str(exc)[:200]}}
        print(json.dumps({"jsonrpc":"2.0","id":request_id,**response}), flush=True)
    return 0
