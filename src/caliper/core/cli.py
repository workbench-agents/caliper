"""caliper, a repo's own tooling (caliper's contract core, E2): `caliper <noun> <verb>`, each noun sent to its piece.

    caliper                               lists the commands
    caliper issue <verb> ...              caliper.issues.issue (E4, E5)
    caliper issue place ...               caliper.issues.place (I3)
    caliper project sync                  caliper.issues.project (E3)
    caliper phase new|move                caliper.issues.phase (I3)
    caliper commit check <file>           caliper.releases.commits: a commit message (E7), for .githooks/commit-msg
    caliper pr check <n>                  caliper.releases.commits: a PR's title and commits (E7, E8), for CI
    caliper release prepare|publish       caliper.releases.release (E8)
    caliper gate unset|uncovered          caliper.gate (C4), for .githooks/pytest
    caliper contract write|show           caliper.core.contract (E2): the contracts, for the plugin's hooks and to read
    caliper repo setup                    caliper.core.setup: writes the files a repo holds itself
    caliper repo check                    caliper.core.setup: those files are as the pinned version writes them

caliper acts on the repo it is run in: the first folder from here up that holds .workbench.toml, which must be the
root of the git repo it is run in. When .workbench.toml pins `[caliper] version`, every command but `repo setup`
refuses to run as another version.

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"?, ...}.
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import Any

from caliper.core import contract, settings, setup
from caliper.gate import gate, uncovered
from caliper.issues import issue, phase, place, project
from caliper.releases import commits, release

COMMANDS = {
    "issue": [
        "start <n> <slug>",
        "status <n>",
        "claim <n> [--force]",
        "next",
        "list",
        "ready <n>",
        "draft <n>",
        "finish <n> [--not-planned]",
        "place <n> --phase <phase> [--before <issue>]",
    ],
    "project": ["sync [--dry-run]"],
    "phase": ["new [--before <phase>]", "move <phase> [--before <phase>]"],
    "commit": ["check <file>"],
    "pr": ["check <n>"],
    "release": ["prepare [--level patch|minor|major]", "publish <commit> --before <sha>"],
    "gate": ["unset", "uncovered <coverage.json>"],
    "contract": ["write <folder>", "show <name>"],
    "repo": ["setup", "check"],
}


def version() -> str:
    return installed_version("caliper")


def listing() -> list[str]:
    return [f"caliper {noun} {verb}" for noun, verbs in COMMANDS.items() for verb in verbs]


def usage(message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error": "usage",
        "message": message,
        "hint": "run caliper with no arguments to list the commands",
        "commands": listing(),
    }


def refusal(error: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "error": error, "message": message, "hint": hint}


def release_argv(verb: str, rest: list[str]) -> list[str] | None:
    if verb == "publish":
        return ["publish", *rest]
    return rest if rest[:1] in ([], ["--level"]) else None  # prepare: release with no mode


def gate_argv(verb: str, rest: list[str], cwd: Path) -> dict[str, Any]:
    if verb == "unset":
        return gate.execute(["unset", *rest], cwd)
    return uncovered.execute(rest)


ROUTES: dict[str, Callable[[str, list[str], Path], dict[str, Any]]] = {
    "issue": lambda verb, rest, cwd: (place if verb == "place" else issue).execute([verb, *rest], cwd),
    "project": lambda verb, rest, cwd: project.execute([verb, *rest], cwd),
    "phase": lambda verb, rest, cwd: phase.execute([verb, *rest], cwd),
    "commit": lambda _verb, rest, cwd: commits.execute(["message", *rest], cwd=cwd),
    "pr": lambda _verb, rest, cwd: commits.execute(["pr", *rest], cwd=cwd),
    "release": lambda verb, rest, cwd: (
        release.execute(argv, cwd) if (argv := release_argv(verb, rest)) is not None else usage("unknown arguments")
    ),
    "gate": gate_argv,
    "contract": lambda verb, rest, cwd: contract.execute([verb, *rest], cwd, version()),
    "repo": lambda verb, rest, cwd: setup.execute(rest, cwd, version(), check=verb == "check"),
}


def git_top(cwd: Path) -> Path | None:
    env = {k: v for k, v in os.environ.items() if k not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"}}
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )
    return Path(result.stdout.strip()).resolve() if result.returncode == 0 else None


def find_root(cwd: Path) -> Path | dict[str, Any]:
    here = cwd.resolve()
    root = next((d for d in [here, *here.parents] if (d / settings.FILE).is_file()), None)
    if root is None:
        return refusal(
            "no_repo",
            f"{here} is not in a repo caliper acts on: no {settings.FILE} in it or any folder above.",
            settings.move_hint(here) or f"Run caliper from inside a repo that has {settings.FILE} at its root.",
        )
    top = git_top(here)
    if top is not None and top != root:
        return refusal(
            "nested_repo",
            f"{top} is a git repo inside {root}, which holds the {settings.FILE}; caliper acts on no nested repo.",
            f"Run caliper in a repo with {settings.FILE} at its own root.",
        )
    return root


def pinned(root: Path) -> dict[str, Any] | None:
    """A refusal when .workbench.toml pins another version of caliper than this one."""
    try:
        pin = settings.load(root).pin
    except settings.SettingsError as e:
        return e.envelope()
    if pin is None or pin == version():
        return None
    if tuple(int(n) for n in pin.split(".")) < settings.SINCE:
        return refusal(
            "version_mismatch",
            f"{settings.FILE} pins caliper {pin}, which does not read that file; this is caliper {version()}.",
            "Run `caliper repo setup`, which pins this version, in a PR of its own.",
        )
    return refusal(
        "version_mismatch",
        f"{settings.FILE} pins caliper {pin}; this is caliper {version()}.",
        f"Run the pinned one: uvx --from {setup.source(pin)} caliper <command>; the Claude Code plugin's caliper runs "
        "it by itself, unless a caliper installed with uv tool install comes first on the PATH (uv tool uninstall "
        "caliper). Moving the repo to another version is a PR of its own: run that version's caliper repo setup, and "
        "commit what it writes.",
    )


def execute(argv: list[str], cwd: Path) -> dict[str, Any]:
    match argv:
        case []:
            return {"ok": True, "version": version(), "commands": listing()}
        case [noun, verb, *rest] if verb in {v.split()[0] for v in COMMANDS.get(noun, [])}:
            root = find_root(cwd)
            if isinstance(root, dict):
                return root
            if [noun, verb] != ["repo", "setup"] and (refused := pinned(root)):
                return refused
            return ROUTES[noun](verb, rest, cwd)
        case [noun, *_] if noun in COMMANDS:
            return usage(f"caliper {noun} has no such verb")
        case _:
            return usage(f"no such command: caliper {' '.join(argv)}")


def main() -> int:
    try:
        result = execute(sys.argv[1:], Path.cwd())
    except Exception as e:  # the caller gets an envelope, never a traceback
        result = refusal("internal", f"{type(e).__name__}: {e}", "This is a bug in caliper.")
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0 if result["ok"] else 1
