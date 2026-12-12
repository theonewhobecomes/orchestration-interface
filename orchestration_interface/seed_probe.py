"""Boot a disposable copy of verified build bytes and check its loopback interface."""

import http.client
import json
import sys
import threading
from pathlib import Path


def main() -> None:
    """Run a bounded offline probe, with no Codex executable or inherited profile."""
    package_root = Path(sys.argv[1])
    sys.path.insert(0, str(package_root))
    from orchestration_interface.ledger import Ledger
    from orchestration_interface.runtime import Director
    from orchestration_interface.server import make_server

    ledger = Ledger(package_root.parent / "state")
    director = Director(ledger, package_root, str(package_root.parent / "no-provider"))
    server = make_server(ledger, director, port=0)
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    worker.start()
    statuses = {}
    try:
        for path in ("/", "/app.js", "/assembly.js", "/style.css", "/api/state", "/api/assembly"):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            try:
                conn.request("GET", path)
                response = conn.getresponse()
                body = response.read()
                if response.status != 200 or not body:
                    raise RuntimeError("Cold-start route failed: " + path)
                statuses[path] = response.status
                if path == "/api/state":
                    state = json.loads(body)
                    if state["director"]["status"] != "disconnected" or state["workflow"]["active"]:
                        raise RuntimeError("Unexpected active session during cold start")
                if path == "/api/assembly":
                    setup = json.loads(body)
                    if setup["choices"]["access"] != "Plan only" or setup["latest"] is not None:
                        raise RuntimeError("Installation inherited execution authority")
            finally:
                conn.close()
    finally:
        server.shutdown()
        worker.join()
        server.workflow.close()
        director.close()
        server.server_close()
    print(json.dumps({"routes": statuses, "provider": "disconnected", "active_run": False}))


if __name__ == "__main__":
    main()
