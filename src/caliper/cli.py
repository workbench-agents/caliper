"""caliper, a repo's own tooling (caliper's contract core, E2): `caliper <noun> <verb>`, each noun sent to its piece.

    caliper                               lists the commands; --help after a noun, or a noun and a verb, only those,
                                          with the JSON that they read on standard input
    caliper issue <verb> ...              caliper.issues.issue (E4, E5)
    caliper issue place ...               caliper.issues.place (I3)
    caliper letter <verb> ...             caliper.issues.letter (E11)
    caliper project sync                  caliper.issues.project (E3)
    caliper phase new|move                caliper.issues.phase (I3)
    caliper commit check <file>           caliper.releases.commits: a commit message (E7), for .githooks/commit-msg
    caliper pr check <n>                  caliper.releases.commits: a PR's title, files and version (E7, E8), for CI
    caliper release prepare|publish       caliper.releases.release (E8)
    caliper gate uncovered <report>       caliper.gate (C4), for .githooks/pytest
    caliper contract show|part            caliper.core.contract (E2): the contracts, for the plugin's hooks and to read
    caliper repo setup                    caliper.core.setup: writes the files a repo holds itself
    caliper repo check                    caliper.core.setup: those files are as the pinned version writes them

caliper acts on the repo it is run in: the first folder from here up that holds .workbench.toml, which must be the
root of the git repo it is run in. `contract show` acts on no repo, so it also runs where there is none. When
.workbench.toml pins `[caliper] version`, every command but `repo setup` refuses to run as another version.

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
from caliper.core.reply import internal, refusal
from caliper.gate import uncovered
from caliper.issues import issue, letter, phase, place, project
from caliper.releases import commits, release

COMMANDS = {
    "issue": [
        "start <n> <slug> [--blocked]",
        "status <n>",
        "claim <n> [--force]",
        "next",
        "list",
        "ready <n>",
        "draft <n>",
        "finish <n> [--not-planned]",
        "place <n> --phase <phase> [--before <issue>]",
    ],
    "letter": [
        "send <issue>",
        "reply <letter>",
        "close <letter> --as done|moved|not-acted-on [--to <issue>]",
        "list <issue>",
        "list --sent",
    ],
    "project": ["sync [--dry-run]"],
    "phase": ["new [--before <phase>]", "move <phase> [--before <phase>]"],
    "commit": ["check <file>"],
    "pr": ["check <n>"],
    "release": ["prepare [--level patch|minor|major] [--upgrading <file>]", "publish <commit> --before <sha>"],
    "gate": ["uncovered <coverage.json>"],
    "contract": ["show <name>", "part <number>"],
    "repo": ["setup", "check"],
}

# The form of the JSON a command reads on standard input.
STDIN = {
    "phase new": phase.INPUT,
    "letter send": letter.SEND_INPUT,
    "letter reply": letter.TEXT_INPUT,
    "letter close": letter.TEXT_INPUT,
}


def version() -> str:
    return installed_version("caliper")


def listing(*words: str) -> list[str]:
    """Every command, or those whose first words, the noun and the verb, are these."""
    commands = [f"{noun} {verb}" for noun, verbs in COMMANDS.items() for verb in verbs]
    return [f"caliper {command}" for command in commands if command.split()[: len(words)] == list(words)]


def described(*words: str) -> dict[str, Any]:
    """The commands `listing` gives, and the JSON on standard input that those of them that read any take."""
    commands = listing(*words)
    forms = {f"caliper {name}": form for name, form in STDIN.items() if name.split()[: len(words)] == list(words)}
    return {"ok": True, "version": version(), "commands": commands, **({"stdin": forms} if forms else {})}


def usage(message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error": "usage",
        "message": message,
        "hint": "run caliper with no arguments to list the commands",
        "commands": listing(),
    }


def release_argv(verb: str, rest: list[str]) -> list[str] | None:
    if verb == "publish":
        return ["publish", *rest]
    return rest if rest[:1] in ([], ["--level"], ["--upgrading"]) else None  # prepare: release with no mode


ROUTES: dict[str, Callable[[str, list[str], Path], dict[str, Any]]] = {
    "issue": lambda verb, rest, cwd: (place if verb == "place" else issue).execute([verb, *rest], cwd),
    "letter": lambda verb, rest, cwd: letter.execute([verb, *rest], cwd),
    "project": lambda verb, rest, cwd: project.execute([verb, *rest], cwd),
    "phase": lambda verb, rest, cwd: phase.execute([verb, *rest], cwd),
    "commit": lambda _verb, rest, cwd: commits.execute(["message", *rest], cwd),
    "pr": lambda _verb, rest, cwd: commits.execute(["pr", *rest], cwd),
    "release": lambda verb, rest, cwd: (
        release.execute(argv, cwd) if (argv := release_argv(verb, rest)) is not None else usage("unknown arguments")
    ),
    "gate": lambda _verb, rest, _cwd: uncovered.execute(rest),
    "contract": lambda verb, rest, _cwd: contract.execute([verb, *rest], version()),
    "repo": lambda verb, rest, cwd: setup.execute(rest, cwd, version(), check=verb == "check"),
}


def git_top(cwd: Path) -> Path | None:
    command = ["git", "rev-parse", "--show-toplevel"]
    try:
        result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    except FileNotFoundError:  # no git on the PATH
        return None
    return Path(result.stdout.strip()).resolve() if result.returncode == 0 else None


def find_root(cwd: Path, *, needed: bool = True) -> Path | dict[str, Any] | None:
    """The root of the repo caliper acts on, or a refusal; None when there is none and it is not needed."""
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
        os.environ.pop(name, None)  # a git hook's: every git and gh run would take the repo they name
    here = cwd.resolve()
    root = next((d for d in [here, *here.parents] if (d / settings.FILE).is_file()), None)
    if root is None and not needed:
        return None
    top = git_top(here)
    if root is None:
        hint = f"Run caliper from inside a repo that has {settings.FILE} at its root."
        if top is not None:
            hint = (
                f"If the PR that added {settings.FILE} to this repo has merged, main may not be pulled yet: in "
                f"the main checkout, on main, run git pull --ff-only, then rerun there. Otherwise: {hint}"
            )
        return refusal(
            "no_repo",
            f"{here} is not in a repo caliper acts on: no {settings.FILE} in it or any folder above.",
            hint,
        )
    if top is not None and top != root:
        return refusal(
            "nested_repo",
            f"The {settings.FILE} is in {root}, but the root of the git repo here is {top}; repos do not nest.",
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
            return described()
        case [*words, "--help"] if listing(*words[:2]):
            return described(*words[:2])
        case [noun, verb, *rest] if verb in {v.split()[0] for v in COMMANDS.get(noun, [])}:
            root = find_root(cwd, needed=[noun, verb] != ["contract", "show"])
            if isinstance(root, dict):
                return root
            if root is not None and [noun, verb] != ["repo", "setup"] and (refused := pinned(root)):
                return refused
            return ROUTES[noun](verb, rest, cwd)
        case [noun, *_] if noun in COMMANDS:
            return usage(f"caliper {noun} has no such verb")
        case _:
            return usage(f"no such command: caliper {' '.join(argv)}")


def main() -> int:
    try:
        result = execute(sys.argv[1:], Path.cwd())
    except KeyboardInterrupt:  # in a piece that does not answer it itself
        result = refusal("interrupted", "interrupted", "Running the same command again is harmless.")
    except Exception as e:  # the caller gets an envelope, never a traceback
        result = internal(e)
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0 if result["ok"] else 1
