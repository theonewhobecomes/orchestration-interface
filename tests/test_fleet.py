import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from orchestration_interface.assembly import Assembly
from orchestration_interface.ledger import Ledger
from orchestration_interface.projects import Workspace
from orchestration_interface.runtime import Director
from orchestration_interface.workflow import Workflow
from orchestration_interface.roster import Roster


class FleetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        self.ledger = Ledger(root / "state")
        self.ws = Workspace(self.ledger, Director(self.ledger, self.project),
                            Workflow(self.ledger, self.project, "codex"), Assembly(self.ledger, self.project))
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.ws.close)

    def test_contract_integrity_folder_open_and_idle_presence(self):
        with patch("orchestration_interface.rollcall.CodexRPC") as rpc:
            board = self.ws.board()
            self.assertEqual(len(board["agents"]), len(self.ws.roster.roles) + len(self.ws.managers.roles))
            self.assertTrue(all(a["state"] == "offline" for a in board["agents"]))
            with self.assertRaises(ValueError):
                self.ws.roster.open("../")
            role = self.ws.roster.root / "builder"
            self.assertEqual([p.name for p in role.iterdir()], ["AGENTS.md"])
            with patch("orchestration_interface.roster.shutil.which", return_value="/usr/bin/xdg-open"), \
                 patch("orchestration_interface.roster.subprocess.run") as launch:
                self.assertTrue(self.ws.roster.open("builder")["opened"])
                self.assertEqual(launch.call_args.args[0], ["/usr/bin/xdg-open", str(role)])
            (role / "stray").touch()
            self.assertEqual(next(a["state"] for a in self.ws.board()["agents"] if a["id"] == "builder"), "warning")
            rpc.assert_not_called()

    def test_review_then_full_send_builds_real_isolated_replica_once(self):
        assembly = self.ws.assembly
        choice = assembly.choice("access", "Full send", 0)
        plan = assembly.review(choice["revision"])
        self.assertEqual(plan["estimate"]["model_turns"], len(self.ws.roster.roles) - 3)
        with patch.object(self.ws.usage, "refresh") as usage, patch.object(self.ws.rollcall, "start") as dispatch:
            self.assertFalse(usage.called or dispatch.called)
            self.assertFalse(list(self.project.iterdir()))
            result = self.ws.build(plan["id"])
            self.assertEqual(result["status"], "verified", result)
            replica = self.ws.replica.snapshot()
            self.assertEqual(replica["status"], "ready")
            with urlopen(replica["url"] + "/api/fleet-board", timeout=4) as response:
                child = json.load(response)
            self.assertEqual(len(child["agents"]), len(self.ws.roster.roles) + len(self.ws.managers.roles))
            self.assertTrue(all(a["state"] == "offline" for a in child["agents"]))
            self.assertEqual(self.ws.build(plan["id"]), result)
            usage.assert_called_once()
            dispatch.assert_called_once()
            self.assertEqual(set(dispatch.call_args.args[2]), {"os_family", "cpu_architecture", "logical_cpus"})
            dirs = Path(result["result"]["candidate"]) / "agents"
            self.assertEqual(self.ws.roster.root, dirs)
            self.assertEqual(len(list(dirs.glob("*/AGENTS.md"))), len(self.ws.roster.roles))
            self.ws.replica.close()
            self.assertEqual(self.ws.replica.snapshot()["status"], "offline")
            role_file = dirs / "builder" / "AGENTS.md"
            role_file.write_text("unreviewed change")
            with self.assertRaisesRegex(ValueError, "Candidate changed"):
                self.ws.replica.start(result, "codex")

    def test_additive_calendar_upgrade_preserves_old_contracts_and_missing_folder_signal(self):
        root = self.ws.roster.root
        calendar = root / "decomposition.calendar_specialist"
        (calendar / "AGENTS.md").unlink()
        calendar.rmdir()
        old = {p.parent.name: p.read_bytes() for p in root.glob("*/AGENTS.md")}
        builder = root / "builder"
        (builder / "AGENTS.md").unlink()
        builder.rmdir()
        with self.ledger.connect() as db:
            db.execute("DELETE FROM metadata WHERE key='roster_role_ids'")
        upgraded = Roster(self.ledger, self.ws.assembly.catalog["roles"], self.project)
        self.assertTrue(upgraded.validate("decomposition.calendar_specialist")[0])
        self.assertFalse(upgraded.validate("builder")[0])
        self.assertFalse(builder.exists())
        for key, contents in old.items():
            if key != "builder":
                self.assertEqual((root / key / "AGENTS.md").read_bytes(), contents)
        self.assertEqual([p.name for p in calendar.iterdir()], ["AGENTS.md"])
