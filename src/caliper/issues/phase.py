"""File a phase and reorder the phases (.caliper/contracts/issue-forms.md I3).

    caliper phase new [--before <phase>]            the phase as JSON on standard input:
                                                    {"name": "...", "goal": "...", "done_when": ["...", ...]}
    caliper phase move <phase> [--before <phase>]

<phase> is the phase's issue number. A phase goes last, or before the one named. The open phases are then
numbered in their order, by the <n> of their title, and each is blocked by the one before it and by no other
phase; closed phases are left as they are. Both commands change only what differs, so a move that was cut short
is finished by running it again, and a `new` that was cut short after it filed the phase by `move`.

Only phases filed by people with write access count: another's issue labelled phase is never read as one.

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"?, ...}.
"""

import json
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from caliper.core import settings
from caliper.issues import issue, project

USAGE = "caliper phase new [--before <phase>] | move <phase> [--before <phase>]"
LABEL = project.PHASE_LABEL
TITLE = re.compile(r"Phase ([0-9]+): (.+)")
INPUT = '{"name": "<a line>", "goal": "<text>", "done_when": ["<outcome>", ...]}'


class ErrorCode(StrEnum):
    USAGE = "usage"
    BAD_INPUT = "bad_input"
    NOT_A_PHASE = "not_a_phase"
    PHASE_EXISTS = "phase_exists"
    BAD_PHASE_TITLE = "bad_phase_title"
    RATE_LIMITED = "rate_limited"
    COMMAND_FAILED = "command_failed"
    INTERRUPTED = "interrupted"
    INTERNAL = "internal"


class RefusalError(Exception):
    def __init__(self, code: ErrorCode, message: str, hint: str | None = None, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.field = field


@dataclass(frozen=True)
class Phase:
    number: int  # the issue's
    id: str  # the issue's node id, which the mutations take
    title: str
    is_open: bool
    association: str  # its author's association with the repo
    blockers: tuple[int, ...]  # the issues it is blocked by

    @property
    def ordinal(self) -> int:
        """The <n> of its title."""
        m = TITLE.fullmatch(self.title)
        assert m is not None  # phases() refused any other title
        return int(m.group(1))

    @property
    def name(self) -> str:
        m = TITLE.fullmatch(self.title)
        assert m is not None
        return m.group(2)


# Every issue labelled phase, open or closed: a closed phase keeps its number, and the open ones go after it.
PHASES = f"""
query($owner: String!, $name: String!, $endCursor: String) {{
  repository(owner: $owner, name: $name) {{
    issues(labels: ["{LABEL}"], first: 100, after: $endCursor) {{
      nodes {{ number id title state authorAssociation blockedBy(first: 100) {{ totalCount nodes {{ number }} }} }}
      pageInfo {{ hasNextPage endCursor }}
    }}
  }}
}}
"""

BLOCK = """
mutation($issue: ID!, $blocker: ID!) {
  addBlockedBy(input: {issueId: $issue, blockingIssueId: $blocker}) { clientMutationId }
}
"""

UNBLOCK = """
mutation($issue: ID!, $blocker: ID!) {
  removeBlockedBy(input: {issueId: $issue, blockingIssueId: $blocker}) { clientMutationId }
}
"""


class GitHub:
    def __init__(self, repo_dir: Path, repo: settings.RepoSettings) -> None:
        self.repo_dir = repo_dir
        self.owner = repo.owner
        self.project = str(repo.project)

    def _gh(self, *args: str, stdin: str | None = None) -> str:
        argv = ["gh", *args]
        proc = subprocess.run(argv, cwd=self.repo_dir, input=stdin, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise issue.CommandFailedError(argv, proc.stderr or proc.stdout)
        return proc.stdout

    def _mutate(self, query: str, **variables: str) -> None:
        self._gh("api", "graphql", "--input", "-", stdin=json.dumps({"query": query, "variables": variables}))

    def phases(self) -> list[Phase]:
        """Every issue labelled phase, open or closed, whoever filed it."""
        out = self._gh(
            "api", "graphql", "--paginate", "-F", "owner={owner}", "-F", "name={repo}", "-f", f"query={PHASES}",
            "--jq", ".data.repository.issues.nodes[]",
        )  # fmt: skip
        found = []
        for node in (json.loads(line) for line in out.splitlines() if line):
            blockers = node["blockedBy"]
            # One page is read; a longer list would be cut short without saying so.
            if blockers["totalCount"] > len(blockers["nodes"]):
                msg = f"issue #{node['number']} has {blockers['totalCount']} blockers, more than one page"
                raise RuntimeError(msg)
            found.append(
                Phase(
                    node["number"], node["id"], node["title"], node["state"] == "OPEN", node["authorAssociation"],
                    tuple(b["number"] for b in blockers["nodes"]),
                )
            )  # fmt: skip
        return found

    def create(self, title: str, body: str) -> int:
        board = json.loads(self._gh("project", "view", self.project, "--owner", self.owner, "--format", "json"))
        url = self._gh(
            "issue", "create", "--title", title, "--label", LABEL, "--project", board["title"], "--body-file", "-",
            stdin=body,
        )  # fmt: skip
        return int(url.strip().rsplit("/", 1)[-1])  # gh prints the new issue's URL, which ends in its number

    def retitle(self, number: int, title: str) -> None:
        self._gh("issue", "edit", str(number), "--title", title)

    def block(self, phase: Phase, blocker: Phase) -> None:
        self._mutate(BLOCK, issue=phase.id, blocker=blocker.id)

    def unblock(self, phase: Phase, blocker: Phase) -> None:
        self._mutate(UNBLOCK, issue=phase.id, blocker=blocker.id)


def read(gh: GitHub) -> list[Phase]:
    """The phases, open and closed, in their order: those filed by people with write access, by the <n> of
    their title. Two with one number, which a run cut short can leave, go by their issue numbers."""
    phases = [p for p in gh.phases() if p.association in issue.WRITERS]
    for p in phases:
        if TITLE.fullmatch(p.title) is None:
            raise RefusalError(
                ErrorCode.BAD_PHASE_TITLE,
                f"phase #{p.number} is titled {p.title!r}, not 'Phase <n>: <name>'",
                hint=f"rename it with gh issue edit {p.number} --title, or remove its {LABEL} label, then rerun",
            )
    return sorted(phases, key=lambda p: (p.ordinal, p.number))


def open_phase(phases: list[Phase], arg: str, field: str) -> Phase:
    if not re.fullmatch(r"[0-9]+", arg):
        raise RefusalError(ErrorCode.USAGE, f"a phase is named by its issue number, digits: {arg}", field=field)
    found = next((p for p in phases if p.number == int(arg) and p.is_open), None)
    if found is None:
        names = ", ".join(f"#{p.number} ({p.title})" for p in phases if p.is_open) or "none"
        raise RefusalError(
            ErrorCode.NOT_A_PHASE,
            f"issue #{arg} is not an open phase filed by someone with write access",
            hint=f"the open phases: {names}",
            field=field,
        )
    return found


def arrange(gh: GitHub, phases: list[Phase], order: list[Phase]) -> dict[str, Any]:
    """Number the open phases as `order` has them and chain them, changing only what differs.

    They are numbered from the first number free of the closed phases, or from the lowest an open one has
    when that is later, so phases already in order keep their numbers.
    """
    closed = [p.ordinal for p in phases if not p.is_open]
    start = max(max(closed, default=0) + 1, min(p.ordinal for p in order))
    theirs = {p.number: p for p in order}  # a link to a closed phase blocks nothing, and is kept
    renamed, linked, unlinked = [], [], []
    numbered = list(enumerate(order, start))
    # From the last, so phases that make room for one put before them never share a number meanwhile.
    for n, p in reversed(numbered):
        if p.ordinal != n:
            gh.retitle(p.number, f"Phase {n}: {p.name}")
            renamed.append({"number": p.number, "from": p.title, "to": f"Phase {n}: {p.name}"})
    for before, p in zip([None, *order], order, strict=False):
        for b in p.blockers:
            # Its links to issues that are not open phases are the user's own, and are kept.
            if b in theirs and (before is None or b != before.number):
                gh.unblock(p, theirs[b])
                unlinked.append({"phase": p.number, "blocked_by": b})
        if before is not None and before.number not in p.blockers:
            gh.block(p, before)
            linked.append({"phase": p.number, "blocked_by": before.number})
    return {
        "phases": [{"number": p.number, "title": f"Phase {n}: {p.name}"} for n, p in numbered],
        "renamed": renamed,
        "linked": linked,
        "unlinked": unlinked,
    }


def placed(order: list[Phase], phase: Phase, before: Phase | None) -> list[Phase]:
    rest = [p for p in order if p.number != phase.number]
    at = next(k for k, p in enumerate(rest) if p.number == before.number) if before is not None else len(rest)
    return [*rest[:at], phase, *rest[at:]]


def parse_input(text: str) -> tuple[str, str]:
    """The new phase's name and its body, with the Phase form's headings, from the JSON on standard input."""
    try:
        data = json.loads(text)
    except ValueError as e:
        raise RefusalError(
            ErrorCode.BAD_INPUT, f"standard input is not JSON: {e}", hint=f"pass {INPUT} on standard input"
        ) from None
    if not isinstance(data, dict) or set(data) != {"name", "goal", "done_when"}:
        raise RefusalError(
            ErrorCode.BAD_INPUT,
            "the phase is an object with exactly the keys name, goal and done_when",
            hint=f"pass {INPUT} on standard input",
        )
    name, goal, done = data["name"], data["goal"], data["done_when"]
    if not isinstance(name, str) or not name.strip() or name != name.strip() or re.search(r"[\x00-\x1f\x7f]", name):
        raise RefusalError(
            ErrorCode.BAD_INPUT,
            "name is one line of text, with no space at either end",
            hint="it follows 'Phase <n>: ' in the title, so leave the number out",
            field="name",
        )
    if TITLE.fullmatch(name):
        raise RefusalError(
            ErrorCode.BAD_INPUT,
            f"name is the phase's name alone, without its number: {name!r}",
            hint="caliper numbers the phase by its place; drop 'Phase <n>: '",
            field="name",
        )
    if not isinstance(goal, str) or not goal.strip():
        raise RefusalError(ErrorCode.BAD_INPUT, "goal is text, and not empty", field="goal")
    if not isinstance(done, list) or not done or not all(isinstance(d, str) and d.strip() for d in done):
        raise RefusalError(
            ErrorCode.BAD_INPUT, "done_when is a list of outcomes, each a text, and not empty", field="done_when"
        )
    outcomes = "\n".join(f"- {d.strip()}" for d in done)
    return name, f"### Goal\n\n{goal.strip()}\n\n### Done when\n\n{outcomes}\n"


def new(gh: GitHub, text: str, before_arg: str | None) -> dict[str, Any]:
    name, body = parse_input(text)
    phases = read(gh)
    before = open_phase(phases, before_arg, "before") if before_arg is not None else None
    if (same := next((p for p in phases if p.is_open and p.name == name), None)) is not None:
        # A rerun after a timeout must not file the phase twice.
        raise RefusalError(
            ErrorCode.PHASE_EXISTS,
            f"phase #{same.number} is already named {name!r}",
            hint=f"to put it in its place: caliper phase move {same.number} [--before <phase>]",
            field="name",
        )
    # Filed last, under a number no phase has; arrange then puts it in its place.
    number = gh.create(f"Phase {max((p.ordinal for p in phases), default=0) + 1}: {name}", body)
    phases = read(gh)
    created = next((p for p in phases if p.number == number), None)
    if created is None:
        msg = f"issue #{number} was filed, but GitHub does not list it as a phase yet"
        raise RefusalError(
            ErrorCode.COMMAND_FAILED, msg, hint=f"rerun as caliper phase move {number} [--before <phase>]"
        )
    return {"phase": number, **arrange(gh, phases, placed([p for p in phases if p.is_open], created, before))}


def move(gh: GitHub, phase_arg: str, before_arg: str | None) -> dict[str, Any]:
    phases = read(gh)
    phase = open_phase(phases, phase_arg, "phase")
    before = open_phase(phases, before_arg, "before") if before_arg is not None else None
    if before is not None and before.number == phase.number:
        raise RefusalError(ErrorCode.USAGE, f"phase #{phase.number} cannot go before itself", field="before")
    return {"phase": phase.number, **arrange(gh, phases, placed([p for p in phases if p.is_open], phase, before))}


def before_of(rest: list[str]) -> str | None:
    match rest:
        case []:
            return None
        case ["--before", arg]:
            return arg
        case _:
            raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")


Sync = Callable[[], dict[str, Any]]


def dispatch(argv: list[str], cwd: Path, gh: GitHub | None, stdin: str | None, sync: Sync | None) -> dict[str, Any]:
    def connect() -> GitHub:  # the settings are read once the arguments are checked
        return GitHub(cwd, settings.load(cwd).repo)

    match argv:
        case ["new", *rest]:
            before = before_of(rest)
            result = new(gh or connect(), sys.stdin.read() if stdin is None else stdin, before)
        case ["move", phase, *rest]:
            before = before_of(rest)
            result = move(gh or connect(), phase, before)
        case _:
            raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")
    # The board's order is the phases' (E3): it follows at once, and a failure there leaves the phases as set.
    board = (sync or (lambda: project.execute(["sync"], cwd)))()
    result["board"] = (
        {"ok": True, "moved": board["moved"]}
        if board["ok"]
        else {**{k: board[k] for k in ("ok", "error", "message")}, "hint": "rerun caliper project sync"}
    )
    return result


def execute(
    argv: list[str], cwd: Path, gh: GitHub | None = None, stdin: str | None = None, sync: Sync | None = None
) -> dict[str, Any]:
    try:
        return {"ok": True, **dispatch(argv, cwd, gh, stdin, sync)}
    except RefusalError as e:
        envelope: dict[str, Any] = {"ok": False, "error": e.code, "message": e.message}
        if e.hint:
            envelope["hint"] = e.hint
        if e.field:
            envelope["field"] = e.field
        return envelope
    except settings.SettingsError as e:
        return e.envelope()
    except issue.CommandFailedError as e:
        return issue.rate_limited(e, cwd) or {"ok": False, "error": ErrorCode.COMMAND_FAILED, "message": str(e)}
    except KeyboardInterrupt:
        return {"ok": False, "error": ErrorCode.INTERRUPTED, "message": "interrupted"}
    except Exception as e:  # the caller gets an envelope, never a traceback
        return {"ok": False, "error": ErrorCode.INTERNAL, "message": f"{type(e).__name__}: {e}"}
