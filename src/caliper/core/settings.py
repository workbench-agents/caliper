"""The repo's settings, in .caliper.toml at its root (caliper's contract core, E2).

The file has the shape pyproject.toml has: [repo] holds the facts several pieces of the tooling read. A piece that
needs settings of its own gets a table of its own, which it checks. The core finds the file, reads it, and refuses
a table it does not know and a key a table does not know.

    [repo]
    owner = "octocat"      # the account, a user or an organization, the GitHub Project belongs to
    project = 3            # the number of that Project

The tables of the pieces are handed over as they are read; each piece checks its own (`[release]`: commits.py;
`[gate]`: gate.py). caliper's .caliper.example.toml (EXAMPLE) lists every table and key.
"""

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FILE = ".caliper.toml"
EXAMPLE = "https://github.com/workbench-agents/caliper/blob/main/.caliper.example.toml"  # every table and key
ERROR = "bad_settings"
TABLES = ("caliper", "repo", "release", "gate")
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")  # a GitHub account name
INT_MAX = 2**31 - 1  # GraphQL's Int
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


class SettingsError(Exception):
    def __init__(self, *, message: str, hint: str, field: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.field = field

    def envelope(self) -> dict[str, Any]:
        reply: dict[str, Any] = {"ok": False, "error": ERROR, "message": self.message, "hint": self.hint}
        if self.field is not None:
            reply["field"] = self.field
        return reply


@dataclass(frozen=True)
class RepoSettings:
    owner: str
    project: int


@dataclass(frozen=True)
class Settings:
    repo: RepoSettings
    pin: str | None = None  # `[caliper] version`: the release of caliper the repo runs on, when it pins one
    tables: dict[str, dict[str, Any]] = field(default_factory=dict)  # the pieces' tables, unchecked

    def table(self, name: str) -> dict[str, Any]:
        if name not in self.tables:
            raise SettingsError(
                message=f"{FILE} has no [{name}] table.",
                hint=f"Add [{name}]; {EXAMPLE} shows its keys.",
                field=name,
            )
        return self.tables[name]


def check_keys(table: str, values: dict[str, Any], known: set[str]) -> None:
    for key in values:
        if key not in known:
            raise SettingsError(
                message=f"{FILE} has the key {key!r} in [{table}], which caliper does not know.",
                hint=f"Remove it, or correct its name: [{table}] takes {', '.join(sorted(known))}.",
                field=f"{table}.{key}",
            )
    if missing := sorted(known - values.keys()):
        raise SettingsError(
            message=f"{FILE} has no {missing[0]!r} in [{table}].",
            hint=f"Add it to [{table}].",
            field=f"{table}.{missing[0]}",
        )


def parse_repo(values: dict[str, Any]) -> RepoSettings:
    check_keys("repo", values, {"owner", "project"})
    owner, project = values["owner"], values["project"]
    if not isinstance(owner, str) or not LOGIN.fullmatch(owner):
        raise SettingsError(
            message=f"repo.owner in {FILE} must be a GitHub account name: letters, digits and inner dashes.",
            hint='Write the user or organization the GitHub Project belongs to, for example owner = "octocat".',
            field="repo.owner",
        )
    # A TOML boolean is a Python bool, which is an int too.
    if not isinstance(project, int) or isinstance(project, bool) or not 1 <= project <= INT_MAX:
        raise SettingsError(
            message=f"repo.project in {FILE} must be a whole number from 1 to {INT_MAX}.",
            hint="Write the number of the GitHub Project, as its URL shows it, for example project = 3.",
            field="repo.project",
        )
    return RepoSettings(owner, project)


def find(cwd: Path) -> Path:
    for folder in [cwd, *cwd.parents]:
        if (folder / FILE).is_file():
            return folder / FILE
    raise SettingsError(
        message=f"No {FILE} in {cwd} or any folder above it.",
        hint=f"Run the command inside a repo that has {FILE} at its root.",
    )


def load(cwd: Path) -> Settings:
    path = find(cwd.resolve())
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise SettingsError(
            message=f"{path} cannot be read: {e}.", hint="Make it a readable UTF-8 file, then run the command again."
        ) from e
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(
            message=f"{path} is not valid TOML: {e}.", hint="Correct the file, then run the command again."
        ) from e
    for name, value in data.items():
        if name not in TABLES:
            raise SettingsError(
                message=f"{path} has {name!r} at the top, which is not a table caliper knows.",
                hint=f"Put the settings in its tables: {', '.join(f'[{t}]' for t in TABLES)}.",
                field=name,
            )
        if not isinstance(value, dict):
            raise SettingsError(
                message=f"{path} sets {name!r} to a value, where it must be the table [{name}].",
                hint=f"Write [{name}] on a line of its own, with its keys below it.",
                field=name,
            )
    if "repo" not in data:
        raise SettingsError(
            message=f"{path} has no [repo] table.", hint="Add [repo] with owner and project.", field="repo"
        )
    tables = {name: value for name, value in data.items() if name not in {"repo", "caliper"}}
    pin = parse_caliper(data["caliper"]) if "caliper" in data else None
    return Settings(repo=parse_repo(data["repo"]), pin=pin, tables=tables)


def parse_caliper(values: dict[str, Any]) -> str:
    check_keys("caliper", values, {"version"})
    pin = values["version"]
    if not isinstance(pin, str) or not VERSION.fullmatch(pin):
        raise SettingsError(
            message=f"caliper.version in {FILE} must be a version of caliper, such as 0.1.0.",
            hint="Write the release the repo runs on; caliper repo setup writes it.",
            field="caliper.version",
        )
    return pin
