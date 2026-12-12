"""Start this installation with its own local ledger."""
import sys
from pathlib import Path
from orchestration_interface.cli import main

root = Path(__file__).resolve().parent
state = root.parent / "state" / root.name
sys.argv = [sys.argv[0], "--state-dir", str(state), "serve", "--project", str(root), *sys.argv[1:]]
raise SystemExit(main())
