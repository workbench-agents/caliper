"""Check that commit messages and PR titles are Conventional Commits (caliper's contract releases, E7).

    caliper commit check <file>
    caliper pr check <number>

`message` judges a commit message (the hook .githooks/commit-msg). `pr` judges a pull request
through the GitHub API (the check .github/workflows/commit-format.yml): its title, its commits,
that a `feat` or `fix` PR changes the project, the paths `[caliper.release] paths` in .workbench.toml names, and
that only a release PR, titled `chore(release): <version>`, changes the version in `[caliper.release] version`,
and only to that version (E8).

This module also owns the table `[caliper.release]`, which release.py reads too:

    [caliper.release]
    name = "blueprint"   # tags are <name>--v<version>, releases are titled "<name> <version>"
    paths = ["plugin"]   # the project: what a feat or fix changes, and what a release needs a change in
    version = { file = "plugin/.claude-plugin/plugin.json", key = "version" }  # JSON or TOML; a dotted key

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"}. A PR
refused for several reasons gives the first in that envelope and all of them under `problems`.
"""

import json
import re
import subprocess
import tomllib
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from caliper.core import settings


class Type(StrEnum):
    FEAT = "feat"
    FIX = "fix"
    REFACTOR = "refactor"
    DOCS = "docs"
    TEST = "test"
    CI = "ci"
    CHORE = "chore"


class ErrorCode(StrEnum):
    USAGE = "usage"
    NO_FILE = "no_file"
    NO_MESSAGE = "no_message"
    NOT_CONVENTIONAL = "not_conventional"
    UNKNOWN_TYPE = "unknown_type"
    BAD_SCOPE = "bad_scope"
    NO_PROJECT_CHANGE = "no_project_change"
    VERSION_CHANGE = "version_change"
    VERSION_UNREADABLE = "version_unreadable"
    COMMAND_FAILED = "command_failed"
    INTERNAL = "internal"


TYPES = ", ".join(Type)
FORM = "<type>(<scope>)!: <subject>"
EXAMPLE = "for example `fix(cli): refuse an empty name`"
# The parts are matched loosely, so a wrong type or scope gets its own refusal.
SUBJECT = re.compile(r"(?P<type>[^\s():!]+)(\((?P<scope>[^()]*)\))?(?P<breaking>!)?: (?P<subject>\S.*)")
SCOPE = re.compile(r"[a-z0-9._/-]+")
# The openings git gives a merge commit's message; any other subject is judged, `Merge the parsers` too.
MERGE = re.compile(r"Merge (branch|branches|tag|tags|commit|commits|remote-tracking branch|remote-tracking branches) ")
# A commit is judged only if its own tree has the hook: commits made before the rule cannot be reworded without a
# force-push.
HOOK = ".githooks/commit-msg"
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
RELEASE_SCOPE = "release"
USAGE = "Run `caliper commit check <file>` or `caliper pr check <number>`."
TABLE = "release"
PATH = f"{settings.SECTION}.{TABLE}"
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")  # safe in a tag and a file name
VERSION_FORMATS = (".json", ".toml")


@dataclass(frozen=True)
class VersionSpec:
    file: str  # a path from the repo's root
    key: str  # dotted, for a key inside tables: project.version


@dataclass(frozen=True)
class ReleaseSettings:
    name: str
    paths: tuple[str, ...]
    version: VersionSpec

    @property
    def tag_prefix(self) -> str:
        return f"{self.name}--v"

    def title(self, version: str) -> str:
        return f"{self.name} {version}"

    def covers(self, name: str) -> bool:
        return any(name == p or name.startswith(f"{p}/") for p in self.paths)


def bad(key: str, message: str, hint: str) -> settings.SettingsError:
    return settings.SettingsError(
        message=f"{PATH}.{key} in {settings.FILE} {message}",
        hint=f"{hint} {settings.EXAMPLE} shows an example.",
        field=f"{PATH}.{key}",
    )


# A path from the repo's root, read the same way by a plain comparison and by git: no `.`, no `..`, and none of
# the characters git reads as a pattern or as pathspec magic (a leading `:`).
def relative_path(text: object) -> str | None:
    if not isinstance(text, str) or not text or any(c in text for c in "\\*?[") or text.startswith(":"):
        return None
    path = PurePosixPath(text)
    if not path.parts or path.is_absolute() or {"..", "."} & set(text.split("/")) or str(path) != text.rstrip("/"):
        return None
    return str(path)


def parse_release(values: dict[str, Any]) -> ReleaseSettings:
    settings.check_keys(PATH, values, {"name", "paths", "version"})
    name, paths, version = values["name"], values["paths"], values["version"]
    if not isinstance(name, str) or not NAME.fullmatch(name) or ".." in name:  # git refuses `..` in a tag
        raise bad(
            "name",
            "must be letters, digits and inner `.`, `_` or `-`, with no `..`.",
            'Write the project\'s name, for example name = "blueprint".',
        )
    found = [relative_path(p) for p in paths] if isinstance(paths, list) else [None]
    if not found or None in found:
        raise bad(
            "paths",
            "must be a list of one or more folders or files, each a relative path with no `.`, `..`, `*`, `?`, "
            "`[` or leading `:`.",
            'Write the paths of what the repo ships, for example paths = ["plugin"].',
        )
    if not isinstance(version, dict):
        raise bad("version", "must be a table with a file and a key.", 'Write version = { file = "...", key = "..." }.')
    settings.check_keys(f"{PATH}.version", version, {"file", "key"})
    file, key = relative_path(version["file"]), version["key"]
    if file is None or PurePosixPath(file).suffix not in VERSION_FORMATS:
        raise bad(
            "version.file", "must be a relative path to a .json or .toml file.", "Name the file that holds the version."
        )
    if not isinstance(key, str) or not all(key.split(".")):
        raise bad(
            "version.key",
            "must be a key, or keys joined by dots.",
            'Write the key that holds the version, for example key = "project.version".',
        )
    return ReleaseSettings(name, tuple(p for p in found if p is not None), VersionSpec(file, key))


def load_release(cwd: Path) -> ReleaseSettings:
    return parse_release(settings.load(cwd).table(TABLE))


class UnreadableVersionError(Exception):
    pass


def parse_file(text: str, spec: VersionSpec) -> Any:
    try:
        return json.loads(text) if spec.file.endswith(".json") else tomllib.loads(text)
    except (json.JSONDecodeError, tomllib.TOMLDecodeError) as e:
        raise UnreadableVersionError(str(e)) from e


def read_version(text: str, spec: VersionSpec) -> str | None:
    """The version in the file's text, None when it is empty; UnreadableVersionError when it cannot be read."""
    value = parse_file(text, spec)
    for part in spec.key.split("."):
        if not isinstance(value, dict):
            raise UnreadableVersionError("the key runs through a value that is not a table")
        value = value.get(part, "")
    if not isinstance(value, str):
        raise UnreadableVersionError("the version is not a string")
    return value or None


class RefusalError(Exception):
    def __init__(self, code: ErrorCode, message: str, hint: str, problems: list["RefusalError"] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.problems = problems or []

    def envelope(self) -> dict[str, Any]:
        return {"ok": False, "error": self.code, "message": self.message, "hint": self.hint}


class CommandFailedError(Exception):
    def __init__(self, argv: list[str], stderr: str) -> None:
        super().__init__(f"{' '.join(argv)}: {stderr.strip()}")


@dataclass(frozen=True)
class Subject:
    merge: bool
    type: Type | None = None
    scope: str | None = None
    breaking: bool = False
    subject: str | None = None


def first_line(message: str) -> str:
    """The subject: the first line with text. git keeps a `#` line unless the editor ran, so it is not skipped."""
    lines = [line.rstrip() for line in message.splitlines() if line.strip()]
    if all(line.startswith("#") for line in lines):  # nothing, or only what git may strip as comments
        raise RefusalError(
            ErrorCode.NO_MESSAGE,
            "The commit message has no subject: it is empty, or every line starts with `#`.",
            f"Write a subject as {FORM}, {EXAMPLE}.",
        )
    return lines[0]


def parse(line: str) -> Subject:
    if MERGE.match(line):
        return Subject(merge=True)
    found = SUBJECT.fullmatch(line)
    if found is None:
        raise RefusalError(
            ErrorCode.NOT_CONVENTIONAL,
            f"`{line}` is not a Conventional Commit.",
            f"Write it as {FORM}, {EXAMPLE}. The type is one of: {TYPES}. The scope and the `!` are optional.",
        )
    if found["type"] not in Type:
        raise RefusalError(
            ErrorCode.UNKNOWN_TYPE,
            f"`{found['type']}` is not a commit type.",
            f"Use one of: {TYPES}. `feat` and `fix` are for a change to the project; repo tooling is `chore`.",
        )
    scope = found["scope"]
    if scope is not None and not SCOPE.fullmatch(scope):
        raise RefusalError(
            ErrorCode.BAD_SCOPE,
            f"`{scope}` is not a scope.",
            "A scope is lowercase letters, digits and `.`, `_`, `/` or `-`, for example `(cli)`; or leave it out.",
        )
    return Subject(False, Type(found["type"]), scope, found["breaking"] is not None, found["subject"])


def check_message(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise RefusalError(ErrorCode.NO_FILE, f"{path} is not a file.", "Pass the file that holds the commit message.")
    return asdict(parse(first_line(path.read_text(encoding="utf-8", errors="replace"))))


@dataclass(frozen=True)
class Commit:
    sha: str
    message: str
    parents: int


# The pull requests of the current repository: gh takes it from GH_REPO, or else from the git remote.
class GitHub:
    def _gh(self, *args: str) -> str:
        argv = ["gh", *args]
        proc = subprocess.run(argv, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise CommandFailedError(argv, proc.stderr or proc.stdout)
        return proc.stdout

    def _each(self, endpoint: str, jq: str) -> list[dict[str, Any]]:
        out = self._gh("api", "--paginate", f"repos/{{owner}}/{{repo}}/{endpoint}?per_page=100", "--jq", f".[] | {jq}")
        # One JSON value per line. Only "\n" ends one: gh prints U+0085 raw, and splitlines would cut there.
        return [json.loads(line) for line in out.split("\n") if line]

    def title(self, n: int) -> str:
        return json.loads(self._gh("api", f"repos/{{owner}}/{{repo}}/pulls/{n}", "--jq", "{title}"))["title"]

    def commits(self, n: int) -> list[Commit]:
        found = self._each(f"pulls/{n}/commits", "{sha, message: .commit.message, parents: (.parents | length)}")
        return [Commit(c["sha"], c["message"], c["parents"]) for c in found]

    # A renamed file counts under its old name too: moving a file out of the project changes the project.
    def files(self, n: int) -> list[str]:
        found = self._each(f"pulls/{n}/files", "{filename, previous_filename}")
        return [name for f in found for name in (f["filename"], f.get("previous_filename")) if name]

    def _object(self, expression: str, fields: str) -> dict[str, Any] | None:
        query = (
            "query($owner: String!, $name: String!, $expression: String!) "
            f"{{ repository(owner: $owner, name: $name) {{ object(expression: $expression) {{ {fields} }} }} }}"
        )
        out = self._gh(
            "api", "graphql", "-F", "owner={owner}", "-F", "name={repo}",
            "-f", f"query={query}", "-f", f"expression={expression}",
        )  # fmt: skip
        return json.loads(out)["data"]["repository"]["object"]

    def has_hook(self, sha: str) -> bool:
        return self._object(f"{sha}:{HOOK}", "oid") is not None

    # The two ends of the PR's diff as GitHub shows it: the merge base with its base branch, and its head.
    def ends(self, n: int) -> tuple[str, str]:
        pr = json.loads(
            self._gh("api", f"repos/{{owner}}/{{repo}}/pulls/{n}", "--jq", "{base: .base.sha, head: .head.sha}")
        )
        compare = f"repos/{{owner}}/{{repo}}/compare/{pr['base']}...{pr['head']}?per_page=1"
        base = json.loads(self._gh("api", compare, "--jq", "{sha: .merge_base_commit.sha}"))["sha"]
        return base, pr["head"]

    # The file's text at a commit: (False, None) when there is no such file, (True, None) when it is not text.
    def blob(self, sha: str, path: str) -> tuple[bool, str | None]:
        found = self._object(f"{sha}:{path}", "... on Blob { text isTruncated }")
        if found is None:
            return False, None
        return True, None if found.get("isTruncated") else found.get("text")


def edit_title(n: int) -> str:
    return f"Edit the title with `gh pr edit {n} --title '<title>'`; no push is needed."


def judge_title(n: int, title: str) -> Subject:
    try:
        subject = parse(title)
    except RefusalError as e:
        raise RefusalError(e.code, f"The PR title: {e.message}", f"{e.hint} {edit_title(n)}") from e
    if subject.merge:  # the title becomes the commit on main, so it is never exempt as a merge
        raise RefusalError(
            ErrorCode.NOT_CONVENTIONAL,
            f"The PR title: `{title}` is not a Conventional Commit; a PR title is never exempt as a merge.",
            f"Write it as {FORM}, {EXAMPLE}. The type is one of: {TYPES}. {edit_title(n)}",
        )
    return subject


@dataclass
class Commits:
    judged: int = 0
    merges: list[str] = field(default_factory=list)
    before_rule: list[str] = field(default_factory=list)


def judge_one_parent(message: str) -> None:
    subject = first_line(message)
    if parse(subject).merge:  # one parent, so not a merge, whatever its message says
        raise RefusalError(
            ErrorCode.NOT_CONVENTIONAL,
            f"`{subject}` is not a Conventional Commit; a commit with one parent is not a merge.",
            f"Write it as {FORM}, {EXAMPLE}. The type is one of: {TYPES}.",
        )


def judge_commits(gh: GitHub, n: int, problems: list[RefusalError]) -> Commits:
    seen = Commits()
    for commit in gh.commits(n):
        if commit.parents > 1:
            seen.merges.append(commit.sha)
            continue
        try:
            judge_one_parent(commit.message)
        except RefusalError as e:
            if not gh.has_hook(commit.sha):  # only a failing commit is looked up
                seen.before_rule.append(commit.sha)
                continue
            problems.append(
                RefusalError(
                    e.code,
                    f"Commit {commit.sha[:7]}: {e.message}",
                    f"{e.hint} A pushed commit is reworded only by a force-push, which the repo's way of working "
                    "may forbid: ask the user how to go on.",
                )
            )
        seen.judged += 1
    return seen


def judge_files(n: int, subject: Subject, files: list[str], release: ReleaseSettings) -> None:
    if subject.type not in {Type.FEAT, Type.FIX} or any(release.covers(name) for name in files):
        return
    raise RefusalError(
        ErrorCode.NO_PROJECT_CHANGE,
        f"The PR is titled `{subject.type}` but changes nothing under {', '.join(release.paths)}.",
        "`feat` and `fix` are for a change to the project; use the type of what it changes "
        f"(chore, ci, docs, test or refactor). {edit_title(n)}",
    )


def release_title(version: str) -> str:
    return f"{Type.CHORE}({RELEASE_SCOPE}): {version}"


# The version a release PR's title names, or None when the title is not a release's.
def released(subject: Subject | None) -> str | None:
    if subject is None or (subject.type, subject.scope, subject.breaking) != (Type.CHORE, RELEASE_SCOPE, False):
        return None
    return subject.subject if VERSION.fullmatch(subject.subject or "") else None


def shown(version: str | None) -> str:
    return "none" if version is None else json.dumps(version)[:40]


def version_at(gh: GitHub, sha: str, spec: VersionSpec) -> str | None:
    exists, text = gh.blob(sha, spec.file)
    if not exists:
        return None
    try:
        return read_version(text or "", spec)
    except UnreadableVersionError as e:
        raise RefusalError(
            ErrorCode.VERSION_UNREADABLE,
            f"{spec.file} at {sha[:7]} cannot be read ({e}), so whether the PR changes the version cannot be told.",
            f"Make {spec.file} valid again, with `{spec.key}` a string as it is on main.",
        ) from e


# Read only when the PR touches the version file; its content is parsed here and never reaches a shell.
def judge_version(
    gh: GitHub, n: int, subject: Subject | None, files: list[str], spec: VersionSpec
) -> dict[str, str | None] | None:
    if spec.file not in files:
        return None
    base, head = gh.ends(n)
    old, new = version_at(gh, base, spec), version_at(gh, head, spec)
    if old == new:
        return None
    named = released(subject)
    if new is not None and named == new:
        return {"from": old, "to": new}
    if named is None:
        message = (
            f"The PR changes `{spec.key}` in {spec.file} from {shown(old)} to {shown(new)}; only a release PR does."
        )
    else:
        message = f"The PR is titled for release {named} but changes `{spec.key}` to {shown(new)}."
    raise RefusalError(
        ErrorCode.VERSION_CHANGE,
        message,
        f"Put `{spec.key}` back to {shown(old)} in a new commit. The version changes only in the release PR that "
        "`caliper release prepare` opens when the user asks for a release, titled `chore(release): <version>` (E8).",
    )


def check_pr(gh: GitHub, n: int, release: ReleaseSettings) -> dict[str, Any]:
    problems: list[RefusalError] = []
    subject: Subject | None = None
    try:
        subject = judge_title(n, gh.title(n))
    except RefusalError as e:
        problems.append(e)
    commits = judge_commits(gh, n, problems)
    files = gh.files(n)
    if subject is not None:
        try:
            judge_files(n, subject, files, release)
        except RefusalError as e:
            problems.append(e)
    version = None
    try:
        version = judge_version(gh, n, subject, files, release.version)
    except RefusalError as e:
        problems.append(e)
    if problems or subject is None:
        first = problems[0]
        raise RefusalError(first.code, first.message, first.hint, problems)
    return {"pr": n, "title": asdict(subject), "commits": asdict(commits), "version": version}


def dispatch(argv: list[str], cwd: Path, gh: GitHub | None) -> dict[str, Any]:
    match argv:
        case ["message", path]:
            return check_message(Path(path))
        case ["pr", n] if re.fullmatch(r"[1-9][0-9]*", n):
            return check_pr(gh or GitHub(), int(n), load_release(cwd))
        case _:
            raise RefusalError(ErrorCode.USAGE, "Unknown arguments.", USAGE)


def execute(argv: list[str], gh: GitHub | None = None, cwd: Path | None = None) -> dict[str, Any]:
    try:
        return {"ok": True, **dispatch(argv, cwd or Path.cwd(), gh)}
    except settings.SettingsError as e:
        return e.envelope()
    except RefusalError as e:
        reply = e.envelope()
        if e.problems:
            reply["problems"] = [{"error": p.code, "message": p.message, "hint": p.hint} for p in e.problems]
        return reply
    except CommandFailedError as e:
        return {
            "ok": False,
            "error": ErrorCode.COMMAND_FAILED,
            "message": str(e),
            "hint": "Reading the PR from GitHub failed. Check that gh is logged in and the PR exists, then run again.",
        }
    except Exception as e:  # the caller gets an envelope, never a traceback
        return {
            "ok": False,
            "error": ErrorCode.INTERNAL,
            "message": f"{type(e).__name__}: {e}",
            "hint": "This is a bug in caliper.",
        }
