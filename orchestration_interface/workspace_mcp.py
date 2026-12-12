"""Read-only MCP tools over stdio for one explicitly selected local workspace."""

import http.client
import json
import re
import sys
from urllib.parse import urlencode, urlsplit

VERSION = "2025-11-25"
TOOLS = {
    "workspace_coordination": ("Read manager availability, queue counts and advisory decisions.", "/api/workspace/coordination", None, None),
    "workspace_environments": ("Read the local environment lanes and qualification commit.", "/api/environments", None, None),
    "workspace_calendar": ("Read dated milestones and their evidence.", "/api/workspace/calendar", "month", r"[0-9]{4}-(?:0[1-9]|1[0-2])"),
    "workspace_findings": ("Read indexed role findings for a run.", "/api/workspace/findings", "run_id", r"[0-9a-f-]{36}"),
    "workspace_report": ("Read the deployed local readiness report.", "/api/workspace/report", None, None),
}


def serve_stdio(url: str) -> int:
    """Negotiate a newline-delimited JSON-RPC session without access to approval routes."""
    target = urlsplit(url)
    if (target.scheme != "http" or target.hostname not in {"127.0.0.1","localhost"}
            or target.username or target.password or target.query or target.fragment
            or not re.fullmatch(r"(?:/p/[a-f0-9]{32})?/?", target.path)):
        print("Choose the loopback URL of an existing project", file=sys.stderr)
        return 2
    try:
        port = target.port or 80
    except ValueError:
        return 2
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
                result = {"tools":[{"name":name,"description":description,
                    "inputSchema":{"type":"object","properties":{arg:{"type":"string","pattern":"^"+pattern+"$"}} if arg else {},
                                   "additionalProperties":False}, "annotations":{"readOnlyHint":True}}
                    for name,(description,_,arg,pattern) in TOOLS.items()]}
            elif method == "tools/call":
                name, args = params.get("name"), params.get("arguments", {})
                if name not in TOOLS or not isinstance(args,dict):
                    raise ValueError("Unknown tool or arguments")
                _, route, arg, pattern = TOOLS[name]
                if args and (not arg or set(args) != {arg} or not isinstance(args[arg], str) or not re.fullmatch(pattern,args[arg])):
                    raise ValueError("Invalid tool arguments")
                path = target.path.rstrip("/") + route + ("?" + urlencode(args) if args else "")
                conn = http.client.HTTPConnection(target.hostname, port, timeout=6)
                try:
                    conn.request("GET",path)
                    reply = conn.getresponse()
                    data = reply.read(2_000_001)
                    if len(data)>2_000_000:
                        raise ValueError("Workspace response too large")
                    result = {"content":[{"type":"text","text":data.decode()}],"isError":reply.status != 200}
                except (OSError,http.client.HTTPException):
                    result = {"content":[{"type":"text","text":"Workspace unavailable"}],"isError":True}
                finally:
                    conn.close()
            else:
                raise KeyError("Unknown method")
            response = {"result":result}
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            code = -32700 if isinstance(exc,json.JSONDecodeError) else -32601 if isinstance(exc,KeyError) else -32602
            response = {"error":{"code":code,"message":str(exc)[:200]}}
        print(json.dumps({"jsonrpc":"2.0","id":request_id,**response}), flush=True)
    return 0
