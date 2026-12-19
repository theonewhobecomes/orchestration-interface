"""Render the portable roster and inspect the exact folders shown on the fleet board."""

import json
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .contracts import fleet_manifest
from .ledger import Ledger


def instruction(role: dict) -> str:
    """Render a single role contract from the versioned company definition."""
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,100}", role["id"]):
        raise ValueError("Invalid role identifier")
    lines = ["# " + role["name"], "", role["purpose"], "", "Team: " + (role["team_id"] or "Shared"),
             "Role: " + role["id"], "Independent check: " + role["independent_check_role_id"]]
    for label, key in (("Inputs", "inputs"), ("Permitted capabilities", "allowed_capabilities"),
                       ("Limits", "limits"), ("Outputs", "outputs")):
        lines.extend(["", "## " + label, ""] + ["- " + entry for entry in role[key]])
    if role["id"] == "decomposition.calendar_specialist":
        lines.extend(["", "## Calendar analysis", "",
                      "Run after the selected specialists. Consume only the supplied evidence and validated findings. "
                      "Group existing milestone references, assign priorities and return proposed calendar instructions. "
                      "The controller validates references and planning stores proposals; no external event, host action, "
                      "deployment, permission or provider call is authorized."])
    else:
        lines.extend(["", "## Full send check", "", "Read the assigned receipt and the three supplied machine facts. "
                      "Return the requested acknowledgement to the controller. The controller routes the handoff. "
                      "This check grants no file tools, shell, deployment credentials or delegation."])
    return "\n".join(lines) + "\n"


@contextmanager
def directory(path: Path | str, parent: int | None = None) -> Iterator[int]:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


class Roster:
    def __init__(self, ledger: Ledger, roles: list[dict], project: Path, *, managers: bool = False):
        self.ledger = ledger
        self.roles = {r["id"]: {**r, "instructions": instruction(r)} for r in roles}
        self.teams = {t["id"]: t["name"] for t in fleet_manifest()["teams"]}
        self.prefix = "manager_roster" if managers else "roster"
        self.root = ledger.directory / ("managers" if managers else "agents")
        self.native = not managers and project == Path(__file__).resolve().parent.parent and (project/"orchestration_interface/preferences.json").is_file()
        if self.native:
            self.root = project / "agents"
        else:
            self._initialize()

    def _initialize(self) -> None:
        # Create once; a missing or modified established role is an audit signal.
        initialized = bool(self.ledger.get(self.prefix + "_initialized"))
        previous = self.ledger.get(self.prefix + "_role_ids")
        if previous:
            known = set(json.loads(previous))
        elif initialized:
            # Explicit additive upgrade from the 36-role catalog. Missing old
            # folders remain audit failures; only the new calendar role is new.
            known = set(self.roles) - {"decomposition.calendar_specialist"}
        else:
            known = set()
        added = set(self.roles) - known
        if not added:
            return
        self.root.mkdir(mode=0o700, exist_ok=True)
        with directory(self.root) as root:
            for key, role in self.roles.items():
                if key not in added:
                    continue
                try:
                    os.mkdir(key, 0o700, dir_fd=root)
                except FileExistsError:
                    continue
                with directory(key, root) as agent:
                    fd = os.open("AGENTS.md", os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                                 0o600, dir_fd=agent)
                    with os.fdopen(fd, "w", encoding="utf-8") as output:
                        output.write(role["instructions"])
        self.ledger.set(self.prefix + "_initialized", "1")
        self.ledger.set(self.prefix + "_role_ids", json.dumps(sorted(known | set(self.roles))))
        self.ledger.record("fleet.roster.extended" if initialized else "fleet.roster.created", "setup",
                           {"actor": "controller", "count": len(self.roles), "added": sorted(added)})

    def validate(self, key: str) -> tuple[bool, str]:
        if key not in self.roles:
            raise ValueError("Unknown agent")
        try:
            if self.root.resolve(strict=True) != self.root:
                return False, "Agent directory moved"
            with directory(self.root) as root, directory(key, root) as agent:
                with os.scandir(agent) as members:
                    first = next(members, None)
                    if first is None or first.name != "AGENTS.md" or next(members, None) is not None:
                        return False, "Folder must contain only AGENTS.md"
                fd = os.open("AGENTS.md", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=agent)
                with os.fdopen(fd, "rb") as stream:
                    if (not stat.S_ISREG(os.fstat(fd).st_mode)
                            or stream.read(32769) != self.roles[key]["instructions"].encode()):
                        return False, "Role instructions differ from the reviewed catalog"
        except (OSError, RuntimeError):
            return False, "Role folder is unavailable"
        return True, "Role contract verified"

    def open(self, key: str) -> dict:
        """Reveal only a known, real role directory on the local desktop."""
        valid, detail = self.validate(key)
        path = self.root / key
        effective = json.loads(self.ledger.get("effective_team_files") or "{}").get(key)
        if effective:
            candidate = self.ledger.directory / "teams" / effective["path"]
            if candidate.resolve(strict=True) != candidate or candidate.is_symlink():
                raise ValueError("The accepted operating contract changed location")
            with candidate.open("rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode) or hashlib.sha256(stream.read(32769)).hexdigest() != effective["sha256"]:
                    raise ValueError("The operating contract differs from the accepted live release")
            path = candidate.parent
        if path.resolve(strict=True) != path or not path.is_dir():
            raise ValueError("Agent folder is unavailable")
        helper = shutil.which("open" if sys.platform == "darwin" else "xdg-open", path=os.defpath)
        if not helper:
            raise ValueError("Open this folder in your file manager: " + str(path))
        self.ledger.record("fleet.folder.requested", key, {"contract_valid": valid, "detail": detail})
        try:
            subprocess.run([helper, str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=6, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            self.ledger.record("fleet.folder.failed", key, {"reason": type(exc).__name__})
            raise ValueError("File manager unavailable. Folder: " + str(path)) from exc
        self.ledger.record("fleet.folder.opened", key, {"path": str(path)})
        return {"opened": True, "path": str(path)}


def manager_roles() -> list[dict]:
    """Project management seats are separate from the Full send worker roll call."""
    return [{"id": "manager." + team["id"], "name": team["name"] + " manager",
             "team_id": team["id"], "purpose": team["domain"], "independent_check_role_id": "reviewer",
             "inputs": ["Addressed project messages, scoped workflow evidence and registered worker escalations."],
             "allowed_capabilities": ["Route one handoff and participate in approved advisory workflows."],
             "limits": ["Tool grants are scoped to a separate, owner-selected session."],
             "outputs": ["Attributed replies, review findings and workflow receipts."]}
            for team in fleet_manifest()["teams"]]


def profile_data(ledger: Ledger) -> dict:
    """Read the current project-local agent configuration."""
    selected = json.loads(ledger.get("agent.profiles") or "{}")
    contracts = json.loads(ledger.get("effective_agent_contracts") or "{}")
    for key, contract in contracts.items():
        if key not in selected:
            selected[key] = {"instructions": "\n".join(
                field.replace("_", " ").title() + ": " + "; ".join(entries)
                for field, entries in contract.items()), "desktop": "off"}
        selected[key].setdefault("responsibility", "; ".join(contract.get("responsibility", [])))
    return selected


def session_profile(ledger: Ledger, role_id: str) -> dict:
    """Settings supplied as task context, never as additional tool authority."""
    saved = profile_data(ledger).get(role_id)
    return {k: saved[k] for k in ("name", "instructions") if k in saved} if saved else {}


def save_profile(ledger: Ledger, role_id: str, name: str, instructions: str, desktop: str) -> dict:
    if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or
            not isinstance(instructions, str) or len(instructions) > 800 or
            desktop not in ("off", "safe", "full-send")):
        raise ValueError("Choose a short agent name, up to 800 characters of guidance, and a desktop mode")
    value = {"name": name.strip(), "instructions": instructions.strip(), "desktop": desktop}
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT value FROM metadata WHERE key='agent.profiles'").fetchone()
        profiles = json.loads(row[0]) if row else {}
        if profiles.get(role_id) != value:
            profiles[role_id] = value
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('agent.profiles',?)", (json.dumps(profiles),))
            ledger._event(db, "agent.profile.saved", role_id, {"actor": "owner", "name": value["name"],
                          "desktop": desktop, "guidance_sha256": hashlib.sha256(value["instructions"].encode()).hexdigest()})
    return value
