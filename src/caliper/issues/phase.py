"""File a phase and reorder the phases (caliper's contract issue-forms, I3).

    caliper phase new [--before <phase>]            the phase as JSON on standard input:
                                                    {"name": "...", "goal": "...", "done_when": ["...", ...]}
    caliper phase move <phase> [--before <phase>]

<phase> is the phase's issue number. A phase goes last, or before the one named. The open phases keep the
numbers they have between them, the <n> of their titles, dealt out in the new order, so a phase that is in its
place is not renamed; each is then blocked by the one before it and by no other open phase. Closed phases are
left as they are. No two open phases share a number at any moment, so `caliper issue next` reads a valid plan
even while a command runs. Both commands change only what differs: one that was cut short is finished by what
its refusal's hint names, in the order asked for, though the numbers may then skip one: they order the phases,
and count nothing.

Only phases filed by people with write access count: another's issue labelled phase is never read as one.

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"?, ...}.
"""

import json
import re
import subprocess
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from caliper.core import settings
from caliper.issues import issue, project

USAGE = "caliper phase new [--before <phase>] | move <phase> [--before <phase>]"
LABEL = project.PHASE_LABEL
TITLE = re.compile(r"Phase ([0-9]+): (.+)")
NAME_MAX = 200  # GitHub takes a title of 256 characters
INPUT = '{"name": "<a line>", "goal": "<text>", "done_when": ["<outcome>", ...]}'


class ErrorCode(StrEnum):
    USAGE = "usage"
    BAD_INPUT = "bad_input"
    NOT_A_PHASE = "not_a_phase"
    PHASE_EXISTS = "phase_exists"
    BAD_PHASE_TITLE = "bad_phase_title"
    TOO_MANY_BLOCKERS = "too_many_blockers"
    RATE_LIMITED = "rate_limited"
    COMMAND_FAILED = "command_failed"
    INTERRUPTED = "interrupted"
    INTERNAL = "internal"


class RefusalError(Exception):
    def __init__(self, code: StrEnum, message: str, hint: str | None = None, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.field = field


class CutShortError(Exception):
    """A command stopped while it put a phase in its place: part of it may be done, and the hint says how to go on."""

    def __init__(self, cause: BaseException, hint: str) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.hint = hint


@dataclass(frozen=True)
class Phase:
    number: int  # the issue's
    id: str  # the issue's node id, which the mutations take
    title: str
    is_open: bool
    author: issue.Author
    blockers: tuple[str, ...]  # the node ids of the issues it is blocked by, of whatever repo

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
      nodes {{
        number id title state authorAssociation author {{ login }}
        blockedBy(first: 100) {{ totalCount nodes {{ id }} }}
      }}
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


class GitHub(issue.Writers):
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

    def _mutate(self, query: str, **variables: str) -> Any:
        body = json.dumps({"query": query, "variables": variables})
        return json.loads(self._gh("api", "graphql", "--input", "-", stdin=body))["data"]

    def phases(self) -> list[Phase]:
        """Every issue labelled phase, open or closed, whoever filed it."""
        out = self._gh(
            "api", "graphql", "--paginate", "-F", "owner={owner}", "-F", "name={repo}", "-f", f"query={PHASES}",
            "--jq", ".data.repository.issues.nodes[]",
        )  # fmt: skip
        found = []
        for node in (json.loads(line) for line in out.split("\n") if line):
            blockers = node["blockedBy"]
            # One page is read; a longer list would be cut short without saying so.
            if blockers["totalCount"] > len(blockers["nodes"]):
                raise RefusalError(
                    ErrorCode.TOO_MANY_BLOCKERS,
                    f"issue #{node['number']} is blocked by {blockers['totalCount']} issues, more than one page "
                    f"({len(blockers['nodes'])})",
                    hint="remove the links it no longer needs, then rerun",
                )
            found.append(
                Phase(
                    node["number"], node["id"], node["title"], node["state"] == "OPEN", issue.Author.of(node),
                    tuple(b["id"] for b in blockers["nodes"] if b),  # None: an issue the token cannot read
                )
            )  # fmt: skip
        return found

    def create(self, title: str, body: str) -> tuple[int, str]:
        """File the issue; returns its number and its URL."""
        url = self._gh("issue", "create", "--title", title, "--label", LABEL, "--body-file", "-", stdin=body).strip()
        return int(url.rsplit("/", 1)[-1]), url  # gh prints the new issue's URL, which ends in its number

    def add_to_board(self, url: str) -> str:
        """Put the issue on the project; returns its item's id, which it has before the project lists the item."""
        out = self._gh("project", "item-add", self.project, "--owner", self.owner, "--url", url, "--format", "json")
        return json.loads(out)["id"]

    def retitle(self, number: int, title: str) -> None:
        self._gh("issue", "edit", str(number), "--title", title)

    def block(self, phase: Phase, blocker: Phase) -> None:
        self._mutate(BLOCK, issue=phase.id, blocker=blocker.id)

    def unblock(self, phase: Phase, blocker: Phase) -> None:
        self._mutate(UNBLOCK, issue=phase.id, blocker=blocker.id)


def read(gh: GitHub) -> list[Phase]:
    """The phases, open and closed, in their order: those filed by people with write access, by the <n> of
    their title. Open ones that `caliper issue next` would refuse are refused here too."""
    numbered: dict[int, Phase] = {}
    phases = [p for p in gh.phases() if gh.is_writer(p.author)]
    for p in phases:
        if p.is_open and TITLE.fullmatch(p.title) is None:
            raise RefusalError(
                ErrorCode.BAD_PHASE_TITLE,
                f"phase #{p.number} is titled {p.title!r}, not 'Phase <n>: <name>'",
                hint=f"rename it with gh issue edit {p.number} --title, or remove its {LABEL} label, then rerun",
            )
        if not p.is_open:
            continue
        if (other := numbered.setdefault(p.ordinal, p)) is not p:
            raise RefusalError(
                ErrorCode.BAD_PHASE_TITLE,
                f"phases #{other.number} and #{p.number} are both numbered {p.ordinal}",
                hint="renumber one of them with gh issue edit <n> --title, then rerun",
            )
    # A closed one of another title has no number to keep.
    return sorted((p for p in phases if TITLE.fullmatch(p.title)), key=lambda p: (p.ordinal, p.number))


def issue_number(arg: str, field: str) -> str:
    if not re.fullmatch(r"[0-9]+", arg):
        raise RefusalError(ErrorCode.USAGE, f"a phase is named by its issue number, digits: {arg}", field=field)
    return arg


def open_phase(phases: list[Phase], arg: str, field: str) -> Phase:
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


def renames(order: list[Phase], phase: Phase, top: int) -> list[tuple[Phase, int]]:
    """The renames that number the open phases as `order` has them, each to a number no other open phase has then.

    The phases keep the numbers they have between them, so one in its place is not renamed. When each waits for
    the number of another, `phase`, the one being placed, first steps aside to a number above `top`, the highest
    any phase has. The others keep their order among themselves, so none of them then waits for good: each moves
    into the number just left, and a run cut short leaves a plan that reads as the old one with `phase` last.
    """
    wanted = {p.number: n for p, n in zip(order, sorted(p.ordinal for p in order), strict=True)}
    held = {p.number: p.ordinal for p in order}
    pending = [p for p in order if p.title != f"Phase {wanted[p.number]}: {p.name}"]
    steps: list[tuple[Phase, int]] = []
    while pending:
        taken = set(held.values())
        free = next((p for p in pending if wanted[p.number] == held[p.number] or wanted[p.number] not in taken), None)
        p, n = (phase, top + 1) if free is None else (free, wanted[free.number])
        steps.append((p, n))
        held[p.number] = n
        if free is not None:
            pending.remove(free)
    return steps


def arrange(gh: GitHub, phases: list[Phase], order: list[Phase], phase: Phase) -> dict[str, Any]:
    """Number the open phases as `order` has them and chain them, changing only what differs."""
    steps = renames(order, phase, max(p.ordinal for p in phases))
    renamed, linked, unlinked = [], [], []
    title = {p.number: p.title for p in order}
    for p, n in steps:
        gh.retitle(p.number, f"Phase {n}: {p.name}")
        renamed.append({"number": p.number, "from": title[p.number], "to": f"Phase {n}: {p.name}"})
        title[p.number] = f"Phase {n}: {p.name}"
    theirs = {p.id: p for p in order}  # a link to a closed phase blocks nothing, and is kept
    for before, p in zip([None, *order], order, strict=False):
        for b in p.blockers:
            # Its links to issues that are not open phases are the user's own, and are kept.
            if b in theirs and (before is None or b != before.id):
                gh.unblock(p, theirs[b])
                unlinked.append({"phase": p.number, "blocked_by": theirs[b].number})
        if before is not None and before.id not in p.blockers:
            gh.block(p, before)
            linked.append({"phase": p.number, "blocked_by": before.number})
    return {
        "phases": [{"number": p.number, "title": title[p.number]} for p in order],
        "renamed": renamed,
        "linked": linked,
        "unlinked": unlinked,
    }


@contextmanager
def cut_short(hint: str) -> Generator[None]:
    """A failure of gh or an interrupt inside says how to go on from what was done."""
    try:
        yield
    except (issue.CommandFailedError, KeyboardInterrupt) as e:
        raise CutShortError(e, hint) from e


def move_command(phase: int, before: Phase | None) -> str:
    return f"caliper phase move {phase}" + (f" --before {before.number}" if before is not None else "")


def place(gh: GitHub, phases: list[Phase], phase: Phase, before: Phase | None) -> dict[str, Any]:
    with cut_short(f"finish with {move_command(phase.number, before)}"):
        order = placed([p for p in phases if p.is_open], phase, before)
        return {"phase": phase.number, **arrange(gh, phases, order, phase)}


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
    if not isinstance(name, str) or not name.strip() or name != name.strip() or not name.isprintable():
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
    if len(name) > NAME_MAX:
        raise RefusalError(ErrorCode.BAD_INPUT, f"name is at most {NAME_MAX} characters", field="name")
    if not isinstance(goal, str) or not goal.strip():
        raise RefusalError(ErrorCode.BAD_INPUT, "goal is text, and not empty", field="goal")
    if (
        not isinstance(done, list)
        or not done
        or not all(isinstance(d, str) and d.strip() and len(d.splitlines()) == 1 for d in done)
    ):
        raise RefusalError(
            ErrorCode.BAD_INPUT, "done_when is a list of outcomes, each one line of text, and not empty",
            field="done_when",
        )  # fmt: skip
    outcomes = "\n".join(f"- {d.strip()}" for d in done)
    return name, f"### Goal\n\n{goal.strip()}\n\n### Done when\n\n{outcomes}\n"


def new(gh: GitHub, text: str | None, before_arg: str | None) -> tuple[dict[str, Any], dict[int, str]]:
    """Files the phase and puts it in its place; also returns its item on the board, by its number."""
    if text is None:
        raise RefusalError(ErrorCode.BAD_INPUT, "standard input is closed", hint=f"pass {INPUT} on standard input")
    name, body = parse_input(text)
    phases = read(gh)
    before = open_phase(phases, before_arg, "before") if before_arg is not None else None
    if (same := next((p for p in phases if p.is_open and p.name == name), None)) is not None:
        # A rerun after a timeout must not file the phase twice.
        raise RefusalError(
            ErrorCode.PHASE_EXISTS,
            f"phase #{same.number} is already named {name!r}",
            hint=f"to put it in its place: {move_command(same.number, before)}",
            field="name",
        )
    # Filed last, under a number no phase has; arrange then puts it in its place.
    title = f"Phase {max((p.ordinal for p in phases), default=0) + 1}: {name}"
    with cut_short(
        "the phase may be filed: rerun the same command, which then refuses and names the move to finish with"
    ):
        number, url = gh.create(title, body)
    finish = move_command(number, before)
    add = f"gh project item-add {gh.project} --owner {gh.owner} --url {url}"
    with cut_short(f"issue #{number} was filed, but may not be on the project: run {add}, then finish with {finish}"):
        added = {number: gh.add_to_board(url)}
    with cut_short(f"issue #{number} was filed; finish with {finish}"):
        phases = read(gh)
    created = next((p for p in phases if p.number == number), None)
    if created is None:
        raise RefusalError(
            ErrorCode.COMMAND_FAILED,
            f"issue #{number} was filed, but GitHub does not list it yet as a phase filed by someone with write access",
            hint=f"once gh issue view {number} shows it, finish with {finish}",
        )
    return place(gh, phases, created, before), added


def move(gh: GitHub, phase_arg: str, before_arg: str | None) -> dict[str, Any]:
    phases = read(gh)
    phase = open_phase(phases, phase_arg, "phase")
    before = open_phase(phases, before_arg, "before") if before_arg is not None else None
    if before is not None and before.number == phase.number:
        raise RefusalError(ErrorCode.USAGE, f"phase #{phase.number} cannot go before itself", field="before")
    return place(gh, phases, phase, before)


def before_of(rest: list[str]) -> str | None:
    match rest:
        case []:
            return None
        case ["--before", arg]:
            return issue_number(arg, "before")
        case _:
            raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")


Sync = Callable[[], dict[str, Any]]


def dispatch(argv: list[str], cwd: Path, gh: GitHub | None, stdin: str | None, sync: Sync | None) -> dict[str, Any]:
    def connect() -> GitHub:  # the settings are read once the arguments are checked
        return GitHub(cwd, settings.load(cwd).repo)

    added: dict[int, str] = {}
    match argv:
        case ["new", *rest]:
            before = before_of(rest)
            # Python starts with no sys.stdin when the caller closed it.
            text = stdin if stdin is not None else sys.stdin.read() if sys.stdin is not None else None
            result, added = new(gh or connect(), text, before)
        case ["move", phase, *rest]:
            before = before_of(rest)
            result = move(gh or connect(), issue_number(phase, "phase"), before)
        case _:
            raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")
    return with_board(result, cwd, sync, added)


def with_board(
    result: dict[str, Any], cwd: Path, sync: Sync | None, added: dict[int, str] | None = None
) -> dict[str, Any]:
    """The result with what `project sync` made of it: the board's order is the phases' (E3), so it follows at
    once, and a failure there leaves the phases as set. `added` are the items just put on the board."""
    board = (sync or (lambda: project.execute(["sync"], cwd, added=added)))()
    if board["ok"]:
        # What sync could not do by itself is passed on: the caller has no other reason to run it.
        passed_on = {k: board[k] for k in ("moved", "not_on_project", "manual") if board.get(k)}
        return {**result, "board": {"ok": True, **passed_on}}
    # Its own hint, such as when a rate limit ends, does not say which command to rerun.
    hint = "; ".join(["rerun caliper project sync", *([board["hint"]] if board.get("hint") else [])])
    return {**result, "board": {**board, "hint": hint}}


def execute(
    argv: list[str], cwd: Path, gh: GitHub | None = None, stdin: str | None = None, sync: Sync | None = None
) -> dict[str, Any]:
    return reply(lambda: dispatch(argv, cwd, gh, stdin, sync), cwd)


def reply(work: Callable[[], dict[str, Any]], cwd: Path) -> dict[str, Any]:
    try:
        return {"ok": True, **work()}
    except RefusalError as e:
        envelope: dict[str, Any] = {"ok": False, "error": e.code, "message": e.message}
        if e.hint:
            envelope["hint"] = e.hint
        if e.field:
            envelope["field"] = e.field
        return envelope
    except settings.SettingsError as e:
        return e.envelope()
    except CutShortError as e:
        if isinstance(e.cause, issue.CommandFailedError):
            failed = {"ok": False, "error": ErrorCode.COMMAND_FAILED, "message": str(e.cause)}
            envelope = issue.rate_limited(e.cause, cwd) or failed
        else:
            envelope = {"ok": False, "error": ErrorCode.INTERRUPTED, "message": "interrupted"}
        # A rate limit's own hint says when.
        envelope["hint"] = f"{envelope['hint']}; {e.hint}" if "hint" in envelope else e.hint
        return envelope
    except issue.CommandFailedError as e:
        return issue.rate_limited(e, cwd) or {"ok": False, "error": ErrorCode.COMMAND_FAILED, "message": str(e)}
    except KeyboardInterrupt:
        return {"ok": False, "error": ErrorCode.INTERRUPTED, "message": "interrupted"}
    except Exception as e:  # the caller gets an envelope, never a traceback
        return {"ok": False, "error": ErrorCode.INTERNAL, "message": f"{type(e).__name__}: {e}"}
