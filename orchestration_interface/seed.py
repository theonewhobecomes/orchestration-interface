"""Build two editable installations from a finite, reviewed public source recipe."""

import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .roster import instruction

PACKAGE = Path(__file__).resolve().parent
PUBLIC_FILES = (
    "manifest.py", "routines.py", "delegation.py", "watch.py", "static/manifest.js", "static/manifest.css",
    "workshop.py", "access.py", "memory_lab.py", "restore.sql", "static/workshop.js", "static/workshop.css",
    "pipeline.py", "performance.py", "capacity_probe.py", "static/pipeline.css", "static/performance.js", "static/performance.css",
    "activity.py", "knowledge.py", "operations.py", "runbooks.py",
    "static/operating.js", "static/operating.css",
    "missions.py", "organization.py", "provider_workers.py", "assessment.py", "capacity.py", "contract_review.py", "provenance.py",
    "live_frontend.py", "browser_checks.py", "workflows.json",
    "static/missions.js", "static/missions.css", "static/theme.css",
    "__init__.py", "__main__.py", "onboarding.py", "providers.py", "installer.py", "static/onboarding.js", "static/onboarding.css", "assembly.py", "assembly.json", "cli.py",
    "sprint.py", "desktop.py", "desktop_session.py",
    "coordination.py", "coordination_native.py", "mentions.py",
    "codex.py", "contracts.py", "fleet.json", "ledger.py", "runtime.py",
    "projects.py", "environments.py", "environment_host.py", "planning.py", "readiness.py", "workspace_mcp.py", "memory.py", "roster.py", "rollcall.py", "usage.py", "replica.py", "delivery.py", "deploy.py", "change.py", "seed.py", "seed_probe.py", "server.py", "workflow.py", "static/app.js", "static/assembly.js",
    "static/projects.js", "static/index.html", "static/style.css", "static/panels.css",
)
DEVELOPMENT_FILES = (
    "docs/manifest.md", "docs/routines.md", "docs/delegation.md",
    "tests/test_manifest.py", "tests/test_routines.py", "tests/test_delegation.py",
    "tests/test_watch.py", "tests/manifest_browser_check.cjs", "tests/routine_review_browser_check.cjs",
    "docs/workshop.md", "docs/access.md", "docs/growth.md", "docs/memory_lab.md",
    "tests/test_memory_lab.py", "tests/test_workshop.py", "tests/workshop_browser_check.cjs",
    'docs/concurrency_operations.md', 'tests/test_capacity.py', 'tests/test_provider_capacity.py',
    'tests/test_dispatch_integration.py', 'tests/test_pipeline.py', 'tests/test_performance_ui.py', 'tests/test_capacity_probe.py',
    'docs/operating_platform.md',
    'tests/test_activity.py', 'tests/test_activity_ui.py', 'tests/test_knowledge.py', 'tests/test_runbooks.py',
    'tests/test_operating_api.py', 'tests/test_operating_memory.py', 'tests/test_operating_ui.py',
    'LICENSE',
    'INSTALL.md',
    'docs/onboarding.md',
    'docs/first_mission.md',
    'tests/test_provider_workers.py',
    'tests/test_assessment.py',
    'tests/test_browser_checks.py',
    'tests/test_live_frontend.py',
    'tests/test_mission_delivery.py',
    'tests/test_missions_ui.py',
    'tests/test_missions.py',
    'tests/test_mission_memory.py',
    'tests/test_qualify_installation.py',
    'tests/test_contract_review.py',
    'tests/test_provenance.py',
    'tests/test_on_screen_qualification.py',
    'tests/test_mission_repairs.py',
    'tests/test_director_proposals.py',
    'tests/test_onboarding.py',
    'tests/test_providers.py',
    'tests/onboarding_browser_check.cjs',
    'AGENTS.md',
    'README.md',
    'pyproject.toml',
    '.gitignore',
    '.gitlab-ci.yml',
    'docs/project_delivery.md',
    'docs/architecture.md',
    'docs/assembly.md',
    'docs/chatgpt_project.md',
    'docs/operating_model.md',
    'docs/release.md',
    'tests/test_sprint.py',
    'tests/test_desktop.py',
    'tests/test_desktop_session.py',
    'tests/test_coordination.py',
    'tests/test_mentions.py',
    'tests/test_assembly.py',
    'tests/test_project_delivery.py',
    'tests/test_rollcall.py',
    'tests/test_usage.py',
    'tests/test_planning.py',
    'tests/test_workspace.py',
    'tests/test_environment_host.py',
    'tests/test_environments.py',
    'tests/environment_browser_check.cjs',
    'tests/ui_browser_check.cjs',
    'tests/fleet_browser_check.cjs',
    'tests/test_fleet.py',
    'tests/project_browser_check.cjs',
    'tests/test_ledger.py',
    'tests/test_runtime.py',
    'tests/test_server.py',
    'tests/test_workflow.py',
    'tests/test_workflow_ledger.py',
    'tests/browser_check.cjs',
    'tests/workflow_browser_check.cjs',
    'tools/README.md',
    'tools/concurrency_probe.py',
    'tools/qualify_installation.py',
    'tools/on_screen_qualification.py',
)
LAUNCH = '''"""Start this installation with its own local ledger."""
import sys
from pathlib import Path
from orchestration_interface.cli import main

root = Path(__file__).resolve().parent
state = root.parent / "state" / root.name
sys.argv = [sys.argv[0], "--state-dir", str(state), "serve", "--project", str(root), *sys.argv[1:]]
raise SystemExit(main())
'''


def catalog() -> dict[str, Any]:
    """Return the portable assembly backlog and roster."""
    data = json.loads((PACKAGE / "assembly.json").read_text())
    roles = {role["id"] for role in data["roles"]}
    gates = {gate["id"] for gate in data["gates"]}
    if len(roles) != len(data["roles"]) or len(gates) != len(data["gates"]):
        raise ValueError("Assembly catalog contains duplicate roles or gates")
    seen = set()
    for order, task in enumerate(data["tasks"], start=1):
        if (task["order"] != order or task["id"] in seen or task["owner_role_id"] not in roles
                or not set(task["depends_on"]) <= seen or not set(task["gate_ids"]) <= gates
                or not task["acceptance"] or not task["evidence"]):
            raise ValueError("Invalid dependency, authority or acceptance contract for " + task["id"])
        seen.add(task["id"])
    return data


def defaults() -> dict[str, str]:
    """Apply only the two harmless display preferences from the generated recipe."""
    values = {"theme": "Sage", "intent": "Develop", "access": "Plan only", "folder": "rapid-dev"}
    preset = PACKAGE / "preferences.json"
    if preset.is_file():
        data = json.loads(preset.read_text())
        for key, options in (("theme", ("Sage", "Amber", "Violet")),
                             ("intent", ("Develop", "Operate", "Create media"))):
            if data.get(key) in options:
                values[key] = data[key]
    return values


def sources() -> dict[str, bytes]:
    """Select shipped project files individually; never walk an install or checkout."""
    from .organization import team_index
    from .roster import manager_roles

    result = {}
    for name in PUBLIC_FILES:
        path = PACKAGE / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("Public template unavailable: " + name)
        result["orchestration_interface/" + name] = path.read_bytes()
    source_root = PACKAGE.parent
    installed_files = {}
    if not (source_root / "pyproject.toml").is_file():
        prefix = "share/orchestration-interface/blueprint/"
        # A pip --target install moves the share tree beside the package.
        # Recent importlib versions omit moved data files from dist.files.
        if (source_root / prefix).is_dir():
            for name in DEVELOPMENT_FILES:
                path = source_root / prefix / name
                if path.resolve() != path:
                    raise ValueError("Public development input changed location: " + name)
                installed_files[name] = path
        else:
            dist = importlib.metadata.distribution("orchestration-interface")
            for item in dist.files or ():
                location = str(item)
                if prefix in location:
                    installed_files[location.split(prefix, 1)[1]] = Path(dist.locate_file(item))
    for name in DEVELOPMENT_FILES:
        path = installed_files.get(name) if installed_files else source_root / name
        if path is None or path.is_symlink() or not path.is_file():
            raise ValueError("Missing public development input: " + name)
        if not installed_files and path.resolve() != path:
            raise ValueError("Public development input changed location: " + name)
        result[name] = path.read_bytes()
    for role in catalog()["roles"]:
        result[f"agents/{role['id']}/AGENTS.md"] = instruction(role).encode()
    for role in manager_roles():
        result[f"managers/{role['id']}/AGENTS.md"] = instruction(role).encode()
    index = team_index()
    result["teams/index.json"] = (json.dumps(index, indent=2) + "\n").encode()
    result["teams/SHARED_POLICY.md"] = ("# Shared operating policy\n\n" +
        "\n\n".join(key.replace("_", " ").title() + ": " + value
                     for key, value in index["common_policy"].items()) + "\n").encode()
    lines = ["# Your team", "", "Start with Build, Check and Release in the interface.",
             "Open a domain below for its manager and roles. The IDs match the GUI.",
             "Configured folders do not establish that a model ran or a task passed.", "",
             "Read [the shared operating policy](SHARED_POLICY.md), then follow ../docs/first_mission.md to assemble and prove this installation.", ""]
    for team in index["teams"]:
        lines.append(f"- [{team['name']}]({team['id']}/AGENTS.md): {team['responsibility']}")
        members = ["# " + team["name"], "", team["responsibility"], "",
                   "[Shared operating policy](../SHARED_POLICY.md)", "",
                   f"Manager: [{team['manager']}](../../managers/{team['manager']}/AGENTS.md)", "", "## Roles", ""]
        for role in team["roles"]:
            if role["id"] == team["manager"]:
                continue
            members.append(f"- [{role['name']}](../../agents/{role['id']}/AGENTS.md): {role['responsibility']}")
        result[f"teams/{team['id']}/AGENTS.md"] = ("\n".join(members) + "\n").encode()
    lines.append("- [Shared responsibilities](shared/AGENTS.md): owner, conversation, scope assessment and archive.")
    shared = ["# Shared responsibilities", "", "These seats serve every domain. Human and deterministic seats are labelled explicitly.", "", "[Shared operating policy](../SHARED_POLICY.md)", ""]
    for role in index["shared"]:
        shared.append(f"- [{role['name']}](../../agents/{role['id']}/AGENTS.md) · {role['execution']}")
    result["teams/shared/AGENTS.md"] = ("\n".join(shared) + "\n").encode()
    result["teams/README.md"] = ("\n".join(lines) + "\n").encode()
    result["start.py"] = LAUNCH.encode()
    return result


def hashes(files: dict[str, bytes]) -> dict[str, str]:
    """Return content fingerprints by public relative name."""
    return {name: hashlib.sha256(body).hexdigest() for name, body in sorted(files.items())}


def digest(files: dict[str, bytes]) -> str:
    """Identify one entire source recipe, including generated launch instructions."""
    return hashlib.sha256(json.dumps(hashes(files), sort_keys=True).encode()).hexdigest()


def assemble(project: Path, choices: dict[str, str], identity: list[int], expected: str,
             receipt: Callable[[str, dict[str, Any]], None], private_state: Path) -> dict[str, Any]:
    """Materialize one seed and independently render its candidate in a new worktree."""
    files = sources()
    if digest(files) != expected:
        raise ValueError("Public template changed. Review a fresh plan.")
    git = shutil.which("git", path=os.defpath)
    if git is None:
        raise ValueError("Install Git before building")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", choices["folder"]):
        raise ValueError("Invalid build folder")
    destination = project / choices["folder"]
    if destination.is_relative_to(PACKAGE.parent):
        raise ValueError("Choose a project outside the running controller checkout using --project")
    parent = os.open(project, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        current = os.fstat(parent)
        if [current.st_dev, current.st_ino] != identity or project.resolve() != project:
            raise ValueError("Project directory changed. Review the location again.")
        receipt("directory.requested", {"folder": choices["folder"]})
        os.mkdir(choices["folder"], mode=0o700, dir_fd=parent)
        owned = os.open(choices["folder"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        # Keep subsequent writes attached to the directory we acquired. An owner
        # renaming its parent cannot redirect a build through a replacement path.
        anchor = Path("/dev/fd") / str(owned)
        if not anchor.samefile(destination):
            raise ValueError("Unable to anchor the approved target directory")
        receipt("directory.created", {"folder": choices["folder"]})
        result = _materialize(anchor, git, files, choices, receipt, private_state)
        if not anchor.samefile(destination) or destination.resolve() != destination:
            raise ValueError("Output moved during the build. Inspect the retained tree.")
        return {**result, "seed": str(destination / "seed"), "candidate": str(destination / "candidate")}
    finally:
        os.close(owned)


def _materialize(anchor: Path, git: str, files: dict[str, bytes], choices: dict[str, str],
                 receipt: Callable[[str, dict[str, Any]], None], private_state: Path) -> dict[str, Any]:
    seed, candidate = anchor / "seed", anchor / "candidate"
    env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "GIT_AUTHOR_NAME": "Assembly", "GIT_AUTHOR_EMAIL": "assembly@localhost",
           "GIT_COMMITTER_NAME": "Assembly", "GIT_COMMITTER_EMAIL": "assembly@localhost"}

    def run(cwd: Path, *args: str) -> str:
        details = {"generation": cwd.name, "args": list(args)}
        receipt("git.requested", details)
        proc = subprocess.run([git, "-c", "core.hooksPath=" + os.devnull, *args],
                              cwd=cwd, env=env, timeout=20, capture_output=True, text=True)
        receipt("git.finished", {**details, "exit_code": proc.returncode})
        if proc.returncode:
            raise ValueError("Git failed during " + args[0] + ". The partial build is retained.")
        return proc.stdout.strip()

    files["orchestration_interface/preferences.json"] = json.dumps(
        {key: choices[key] for key in ("theme", "intent")}, sort_keys=True).encode() + b"\n"
    manifest = hashes(files)

    def render(root: Path, materials: dict[str, bytes]) -> None:
        receipt("render.requested", {"generation": root.name, "files": manifest})
        for name, body in materials.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as handle:
                handle.write(body)
        receipt("render.finished", {"generation": root.name, "file_count": len(materials)})

    def check_startup(root: Path, observed: dict[str, bytes]) -> None:
        # Probe exact readback bytes in controller-private scratch. Live edits or
        # extra files in a development repository never become verifier code.
        receipt("startup.requested", {"generation": root.name, "timeout_seconds": 12})
        with tempfile.TemporaryDirectory(dir=private_state, prefix="verify-") as work:
            copy = Path(work) / "source"
            for name, body in observed.items():
                path = copy / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
            probe = subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(PACKAGE / "seed_probe.py"), str(copy)],
                cwd=work, env={"PATH": os.defpath}, capture_output=True, text=True, timeout=12)
            if probe.returncode:
                detail = probe.stderr.strip().splitlines()
                reason = detail[-1][:200] if detail else "probe exited unsuccessfully"
                raise ValueError(f"Cold-start probe failed for {root.name}: {reason}")
            receipt("startup.passed", {"generation": root.name, **json.loads(probe.stdout)})

    def verify(root: Path) -> dict[str, bytes]:
        receipt("verify.requested", {"generation": root.name})
        observed = {name: (root / name).read_bytes() for name in manifest}
        if hashes(observed) != manifest or run(root, "status", "--porcelain", "--untracked-files=all"):
            raise ValueError("Materialized tree differs from the approved build")
        for name, body in observed.items():
            if name.endswith(".py"):
                compile(body, name, "exec")
        receipt("verify.passed", {"generation": root.name, "digest": digest(observed),
                                  "checks": ["file hashes", "clean worktree", "Python syntax"]})
        check_startup(root, observed)
        return observed

    seed.mkdir(mode=0o700)
    render(seed, files)
    run(seed, "init", "--template=", "--initial-branch=seed", ".")
    run(seed, "add", "--", *sorted(files))
    run(seed, "commit", "--no-gpg-sign", "-m", "Assemble the approved public seed")
    stable = verify(seed)
    # Build the candidate from verified seed inputs in an empty linked worktree.
    # Git owns the branch ancestry; the renderer owns the fresh application files.
    run(seed, "worktree", "add", "--no-checkout", "-b", "candidate", "../candidate", "HEAD")
    render(candidate, stable)
    run(candidate, "reset", "--mixed", "HEAD")
    verify(candidate)
    head = run(seed, "rev-parse", "HEAD")
    return {"seed_commit": head,
            "file_count": len(files), "digest": digest(stable),
            "summary": "Both builds passed file hashes, Python syntax, clean Git and six cold-start HTTP checks."}
