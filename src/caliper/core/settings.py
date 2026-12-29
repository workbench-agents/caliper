"""The repo's settings for caliper, in .workbench.toml at its root (caliper's contract setup, E10).

The workbench's tools (caliper, Blueprint, level) share the file, which has the shape pyproject.toml has: each reads
the section under its own name and ignores the rest. caliper's is [caliper]. It holds the version the repo runs on, and
a table for each thing the tooling needs: [caliper.repo] the facts several pieces read, and one for each piece that
needs settings of its own, which that piece checks. The core finds the file, reads it, and refuses a table or a key in
[caliper] it does not know.

    [caliper]
    version = "0.1.0"      # caliper repo setup writes it

    [caliper.repo]
    owner = "octocat"      # the account, a user or an organization, the GitHub Project belongs to
    project = 3            # the number of that Project

The table of a piece is handed over as it is read, and the piece checks it (`[caliper.release]`: commits.py). caliper's
.workbench.example.toml (EXAMPLE) lists every table and key.
"""

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from caliper.core.reply import RefusalError

FILE = ".workbench.toml"
SECTION = "caliper"
EXAMPLE = "https://github.com/workbench-agents/caliper/blob/main/.workbench.example.toml"  # every table and key
ERROR = "bad_settings"
TABLES = ("repo", "release")
REPO = f"{SECTION}.repo"
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")  # a GitHub account name
INT_MAX = 2**31 - 1  # GraphQL's Int
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")

# The [caliper] header, the start of the next table, and the version line, in the one form the plugin's shell reads.
HEADER = re.compile(r"^[ \t]*\[caliper\](?:[ \t][^\r\n]*)?(?=\r?$)", re.MULTILINE)
TABLE = re.compile(r"^[ \t]*\[", re.MULTILINE)
VERSION_LINE = re.compile(r'^version = "([0-9]+\.[0-9]+\.[0-9]+)"', re.MULTILINE)


def find_pin(text: str) -> tuple[re.Match[str] | None, re.Match[str] | None]:
    """The [caliper] header and its version line, where the plugin's pin.sh reads them. Neither knows TOML, so a header
    inside a string misleads both; what is read here is only trusted when tomllib reads the same."""
    if (header := HEADER.search(text)) is None:
        return None, None
    after = TABLE.search(text, header.end())
    return header, VERSION_LINE.search(text, header.end(), after.start() if after else len(text))


class SettingsError(RefusalError):
    def __init__(self, *, message: str, hint: str, field: str | None = None) -> None:
        super().__init__(ERROR, message, hint, field)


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
                message=f"{FILE} has no [{SECTION}.{name}] table.",
                hint=f"Add [{SECTION}.{name}]; {EXAMPLE} shows its keys.",
                field=f"{SECTION}.{name}",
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
    check_keys(REPO, values, {"owner", "project"})
    owner, project = values["owner"], values["project"]
    if not isinstance(owner, str) or not LOGIN.fullmatch(owner):
        raise SettingsError(
            message=f"{REPO}.owner in {FILE} must be a GitHub account name: letters, digits and inner dashes.",
            hint='Write the user or organization the GitHub Project belongs to, for example owner = "octocat".',
            field=f"{REPO}.owner",
        )
    # A TOML boolean is a Python bool, which is an int too.
    if not isinstance(project, int) or isinstance(project, bool) or not 1 <= project <= INT_MAX:
        raise SettingsError(
            message=f"{REPO}.project in {FILE} must be a whole number from 1 to {INT_MAX}.",
            hint="Write the number of the GitHub Project, as its URL shows it, for example project = 3.",
            field=f"{REPO}.project",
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
    if SECTION not in data:
        raise SettingsError(
            message=f"{path} has no [{SECTION}] section.",
            hint=f"Add [{REPO}] with owner and project; {EXAMPLE} shows every table.",
            field=SECTION,
        )
    section = table_of(path, SECTION, data[SECTION])
    for name, value in section.items():
        if name in TABLES:
            table_of(path, f"{SECTION}.{name}", value)
        elif name != "version":
            raise SettingsError(
                message=f"{path} has {name!r} in [{SECTION}], which caliper does not know.",
                hint=f"Remove it, or correct its name: [{SECTION}] takes version and the tables "
                f"{', '.join(f'[{SECTION}.{t}]' for t in TABLES)}.",
                field=f"{SECTION}.{name}",
            )
    if "repo" not in section:
        raise SettingsError(
            message=f"{path} has no [{REPO}] table.", hint=f"Add [{REPO}] with owner and project.", field=REPO
        )
    tables = {name: value for name, value in section.items() if name not in {"repo", "version"}}
    pin = parse_version(section["version"]) if "version" in section else None
    _, line = find_pin(text)
    if pin is None and line is not None:
        raise SettingsError(
            message=f"{path} pins no version, but the plugin takes a line inside a string for [{SECTION}] version.",
            hint=f"Change that string, so that no line of it is [{SECTION}].",
            field=f"{SECTION}.version",
        )
    if pin is not None and (line is None or line[1] != pin):
        raise SettingsError(
            message=f"{path} sets [{SECTION}] version in a form the plugin cannot read.",
            hint=f'Write [{SECTION}] on a line of its own, and below it a line that starts version = "{pin}", just so.',
            field=f"{SECTION}.version",
        )
    return Settings(repo=parse_repo(section["repo"]), pin=pin, tables=tables)


def table_of(path: Path, name: str, value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SettingsError(
            message=f"{path} sets {name!r} to a value, where it must be the table [{name}].",
            hint=f"Write [{name}] on a line of its own, with its keys below it.",
            field=name,
        )
    return value


def parse_version(pin: object) -> str:
    if not isinstance(pin, str) or not VERSION.fullmatch(pin):
        raise SettingsError(
            message=f"{SECTION}.version in {FILE} must be a version of caliper, such as 0.1.0.",
            hint="Write the release the repo runs on; caliper repo setup writes it.",
            field=f"{SECTION}.version",
        )
    return pin
