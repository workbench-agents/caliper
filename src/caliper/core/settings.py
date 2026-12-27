"""The repo's settings for caliper, in .workbench.toml at its root (caliper's contract core, E2).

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

The tables of the pieces are handed over as they are read; each piece checks its own (`[caliper.release]`: commits.py;
`[caliper.gate]`: gate.py). caliper's .workbench.example.toml (EXAMPLE) lists every table and key.
"""

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FILE = ".workbench.toml"
SECTION = "caliper"
SINCE = (0, 13, 0)  # the first version that reads FILE; the plugin's pin.sh has it too
OLD = ".caliper.toml"  # where the settings were before; never read, only named to a repo that has not moved
OLD_RUN = "uvx --from git+https://github.com/workbench-agents/caliper@caliper--v<that version> caliper"
EXAMPLE = "https://github.com/workbench-agents/caliper/blob/main/.workbench.example.toml"  # every table and key
ERROR = "bad_settings"
TABLES = ("repo", "release", "gate")
REPO = f"{SECTION}.repo"
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")  # a GitHub account name
INT_MAX = 2**31 - 1  # GraphQL's Int
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")

# The [caliper] header, the start of the next table, and a version line, as they are in the file's text.
HEADER = re.compile(r"""^[ \t]*\[[ \t]*["']?caliper["']?[ \t]*\][ \t]*(?:#[^\r\n]*)?(?=\r?$)""", re.MULTILINE)
TABLE = re.compile(r"^[ \t]*\[", re.MULTILINE)
VERSION_LINE = re.compile(r"""^[ \t]*version[ \t]*=[ \t]*("[^"\r\n]*"|'[^'\r\n]*')""", re.MULTILINE)
# What a header can be mistaken in: a string, a comment, or an array's brackets.
TOKEN = re.compile(
    r'''"""(?:\\.|[^\\])*?"{3,5}|\'{3}.*?\'{3,5}|"(?:\\.|[^"\\\r\n])*"|\'[^\'\r\n]*\'|#[^\r\n]*|[\[\]]''', re.DOTALL
)


def code_of(text: str) -> str:
    """The text at the same length, with multi-line strings and what is within an array blanked: a line in them that
    looks like a header is not one."""
    out, depth = [], 0
    at = 0
    for m in TOKEN.finditer(text):
        within = depth > 0
        if m[0] == "[" and (within or text[text.rfind("\n", 0, m.start()) + 1 : m.start()].strip()):
            depth += 1
        elif m[0] == "]":
            depth = max(0, depth - 1)
        blank = within or m[0].startswith(('"""', "'''"))
        out += [text[at : m.start()], re.sub(r"[^\r\n]", " ", m[0]) if blank else m[0]]
        at = m.end()
    return "".join([*out, text[at:]])


def find_pin(text: str) -> tuple[re.Match[str] | None, re.Match[str] | None]:
    """The [caliper] header and its version line, where the plugin's shell reads them."""
    plain = code_of(text)
    if (header := HEADER.search(plain)) is None:
        return None, None
    after = TABLE.search(plain, header.end())
    return header, VERSION_LINE.search(plain, header.end(), after.start() if after else len(plain))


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
        hint=move_hint(cwd) or f"Run the command inside a repo that has {FILE} at its root.",
    )


def move_hint(cwd: Path) -> str | None:
    """What to do in a repo that still has its settings in .caliper.toml, which caliper does not read."""
    old = next((folder / OLD for folder in [cwd, *cwd.parents] if (folder / OLD).is_file()), None)
    if old is None:
        return None
    return (
        f"caliper no longer reads {old}. If the repo's main branch has {FILE} already, bring it in. If not, the repo "
        f"has to move, in a PR of its own: move the tables to {FILE} beside it, as "
        f"{', '.join(f'[{SECTION}.{t}]' for t in TABLES)}, leave the old version out, delete {OLD}, and run "
        f"`caliper repo setup`, which pins its own version in [{SECTION}]; {EXAMPLE} shows the file. Before the move, "
        f"only the version {OLD} pins runs here, for the move's own issue too: {OLD_RUN} issue start <n> <slug>."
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
            hint=move_hint(path.parent) or f"Add [{REPO}] with owner and project; {EXAMPLE} shows every table.",
            field=SECTION,
        )
    section = table_of(path, SECTION, data[SECTION])
    for name, value in section.items():
        if name in TABLES:
            table_of(path, f"{SECTION}.{name}", value)
        elif name != "version":
            raise SettingsError(
                message=f"{path} has {name!r} in [{SECTION}], which caliper does not know.",
                hint=f"[{SECTION}] takes version and the tables {', '.join(f'[{SECTION}.{t}]' for t in TABLES)}.",
                field=f"{SECTION}.{name}",
            )
    if "repo" not in section:
        raise SettingsError(
            message=f"{path} has no [{REPO}] table.", hint=f"Add [{REPO}] with owner and project.", field=REPO
        )
    tables = {name: value for name, value in section.items() if name not in {"repo", "version"}}
    pin = parse_version(section["version"]) if "version" in section else None
    _, line = find_pin(text)
    if pin is not None and (line is None or line[1][1:-1] != pin):
        raise SettingsError(
            message=f"{path} sets [{SECTION}] version in a form the plugin cannot read.",
            hint=f'Write [{SECTION}] on a line of its own, with version = "{pin}" on a line below it.',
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
