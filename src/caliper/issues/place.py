"""Put an issue in a phase, at its place in the order (caliper's contract issue-forms, I3).

    caliper issue place <n> --phase <phase> [--before <issue>]

<phase> is the phase's issue number. The issue goes last in the phase, or before the sub-issue of it named, open or
closed, and leaves the phase it was in. Any open issue may go in any open phase, but for a phase itself and a
piece of a split issue, which is in a phase through the issue it is a piece of.

It changes only what differs, so running it again is safe, and finishes a run that was cut short.

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"?, ...}.
"""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from caliper.core import settings
from caliper.core.reply import CommandFailedError, RefusalError
from caliper.issues import phase
from caliper.issues.github import PHASE_LABEL

USAGE = "caliper issue place <n> --phase <phase> [--before <issue>]"


class ErrorCode(StrEnum):
    USAGE = "usage"
    NO_SUCH_ISSUE = "no_such_issue"
    ISSUE_NOT_OPEN = "issue_not_open"
    IS_A_PHASE = "is_a_phase"
    PIECE_OF_AN_ISSUE = "piece_of_an_issue"
    NOT_IN_PHASE = "not_in_phase"
    TOO_MANY_SUB_ISSUES = "too_many_sub_issues"


@dataclass(frozen=True)
class SubIssue:
    id: str  # the node id, which the mutations take
    name: str  # #<n>, or <owner>/<repo>#<n> for another repo's
    is_open: bool


@dataclass(frozen=True)
class Placing:
    """What GitHub has of the issue to place, and of the phase it goes in."""

    id: str
    title: str
    is_open: bool
    is_phase: bool  # labelled phase, whoever filed it
    parent_id: str | None
    parent: str | None  # as SubIssue.name
    parent_is_phase: bool
    subs: tuple[SubIssue, ...]  # the phase's, in their order


LABELS = "labels(first: 100) { nodes { name } }"
NAMED = "id number repository { nameWithOwner }"

PLACING = f"""
query($owner: String!, $name: String!, $issue: Int!, $phase: Int!) {{
  repository(owner: $owner, name: $name) {{
    nameWithOwner
    issue(number: $issue) {{ id title state {LABELS} parent {{ {NAMED} {LABELS} }} }}
    phase: issue(number: $phase) {{ subIssues(first: 100) {{ totalCount nodes {{ {NAMED} state }} }} }}
  }}
}}
"""

ADD = """
mutation($phase: ID!, $issue: ID!) {
  addSubIssue(input: {issueId: $phase, subIssueId: $issue, replaceParent: true}) {
    issue { subIssues(first: 100) { nodes { id } } }
  }
}
"""

MOVE = """
mutation($phase: ID!, $issue: ID!, $before: ID, $after: ID) {
  reprioritizeSubIssue(input: {issueId: $phase, subIssueId: $issue, beforeId: $before, afterId: $after}) {
    clientMutationId
  }
}
"""


def is_phase(labels: dict[str, Any]) -> bool:
    return any(label["name"] == PHASE_LABEL for label in labels["nodes"])


class GitHub(phase.GitHub):
    def placing(self, number: int, phase_number: int) -> Placing:
        try:
            out = self._gh(
                "api", "graphql", "-F", "owner={owner}", "-F", "name={repo}", "-F", f"issue={number}",
                "-F", f"phase={phase_number}", "-f", f"query={PLACING}",
            )  # fmt: skip
        except CommandFailedError as e:
            if f"Could not resolve to an Issue with the number of {number}." not in e.stderr:
                raise
            raise RefusalError(
                ErrorCode.NO_SUCH_ISSUE,
                f"the repo has no issue #{number}; it may be a pull request, which is not placed",
                hint="gh issue list shows the open issues",
                field="n",
            ) from e
        repo = json.loads(out)["data"]["repository"]
        found, parent, subs = repo["issue"], repo["issue"]["parent"], repo["phase"]["subIssues"]
        listed = [s for s in subs["nodes"] if s]  # None: an issue the token cannot read
        # One page is read; with one left out, a place in the order could be the wrong one without saying so.
        if subs["totalCount"] > len(listed):
            raise RefusalError(
                ErrorCode.TOO_MANY_SUB_ISSUES,
                f"phase #{phase_number} has {subs['totalCount']} sub-issues, of which GitHub lists {len(listed)}",
                hint="one may be in a repo this gh login cannot read: take it out of the phase, or use one that can",
                field="phase",
            )

        def name(node: dict[str, Any]) -> str:
            other = node["repository"]["nameWithOwner"]
            return f"{'' if other == repo['nameWithOwner'] else other}#{node['number']}"

        return Placing(
            found["id"], found["title"], found["state"] == "OPEN", is_phase(found["labels"]),
            parent["id"] if parent else None, name(parent) if parent else None,
            parent is not None and is_phase(parent["labels"]),
            tuple(SubIssue(s["id"], name(s), s["state"] == "OPEN") for s in listed),
        )  # fmt: skip

    def add(self, phase_id: str, issue_id: str) -> list[str]:
        """Make the issue a sub-issue of the phase, taken from any other; the phase's sub-issues, in their order."""
        nodes = self._graphql(ADD, {"phase": phase_id, "issue": issue_id})["addSubIssue"]["issue"]["subIssues"]["nodes"]
        return [n["id"] for n in nodes if n]

    def move(self, phase_id: str, issue_id: str, **beside: str) -> None:
        """Put the sub-issue right before=, or right after=, another one of the phase."""
        self._graphql(MOVE, {"phase": phase_id, "issue": issue_id, **beside})


def place(gh: GitHub, n: int, phase_arg: str, before_arg: str | None) -> dict[str, Any]:
    phases = phase.read(gh)
    target = phase.open_phase(phases, phase_arg, "phase")
    found = gh.placing(n, target.number)
    if not found.is_open:
        raise RefusalError(ErrorCode.ISSUE_NOT_OPEN, f"issue #{n} is closed", field="n")
    if found.is_phase:
        # One filed by someone without write access is not a phase, and `phase move` would refuse it.
        ours = any(p.number == n for p in phases)
        raise RefusalError(
            ErrorCode.IS_A_PHASE,
            f"issue #{n} is labelled {PHASE_LABEL}: {found.title!r}",
            hint=f"a phase is put in its place with caliper phase move {n} [--before <phase>]"
            if ours
            else f"its author has no write access, so it is not a phase: gh issue edit {n} --remove-label "
            f"{PHASE_LABEL}, then rerun",
            field="n",
        )
    if found.parent is not None and not found.parent_is_phase:
        raise RefusalError(
            ErrorCode.PIECE_OF_AN_ISSUE,
            f"issue #{n} is a sub-issue of {found.parent}, which is no phase",
            hint=f"it is worked where {found.parent} is: place that one, or first take #{n} out of it with "
            f"gh issue edit {n} --remove-parent",
            field="n",
        )
    names = {s.id: s.name for s in found.subs} | {found.id: f"#{n}"}
    rest = [s.id for s in found.subs if s.id != found.id]
    at = len(rest)
    if before_arg is not None:
        before = next((s for s in found.subs if s.name == f"#{int(before_arg)}"), None)
        if before is None:
            listed = ", ".join(s.name for s in found.subs if s.is_open and s.id != found.id) or "none"
            raise RefusalError(
                ErrorCode.NOT_IN_PHASE,
                f"issue #{int(before_arg)} is not a sub-issue of phase #{target.number}",
                hint=f"its open sub-issues, in order: {listed}",
                field="before",
            )
        at = rest.index(before.id)
    wanted = [*rest[:at], found.id, *rest[at:]]
    order = [s.id for s in found.subs]
    changed = order != wanted
    with phase.cut_short("rerun the same command, which does what is left"):
        if found.parent_id != target.id:
            order = gh.add(target.id, found.id)
        if order != wanted:
            if at < len(rest):
                gh.move(target.id, found.id, before=rest[at])
            elif order[-1] != found.id:
                gh.move(target.id, found.id, after=order[-1])
    return {
        "issue": n,
        "phase": {"number": target.number, "title": target.title},
        "from": found.parent,
        "changed": changed,
        "sub_issues": [names[i] for i in wanted],
    }


def number(arg: str, field: str) -> str:
    if not re.fullmatch(r"[0-9]+", arg):
        raise RefusalError(ErrorCode.USAGE, f"an issue is named by its number, digits: {arg}", field=field)
    return arg


def dispatch(argv: list[str], cwd: Path, gh: GitHub | None, sync: phase.Sync | None) -> dict[str, Any]:
    match argv:
        case ["place", n, "--phase", phase_arg]:
            before = None
        case ["place", n, "--phase", phase_arg, "--before", before] | [
            "place", n, "--before", before, "--phase", phase_arg,
        ]:  # fmt: skip
            number(before, "before")
        case _:
            raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")
    number(n, "n")
    number(phase_arg, "phase")
    for other, field in ((phase_arg, "phase"), (before, "before")):
        if other is not None and int(other) == int(n):
            raise RefusalError(ErrorCode.USAGE, f"issue #{int(n)} cannot be placed by itself", field=field)
    # The settings are read once the arguments are checked.
    return phase.with_board(place(gh or GitHub(cwd, settings.load(cwd).repo), int(n), phase_arg, before), cwd, sync)


def execute(argv: list[str], cwd: Path, gh: GitHub | None = None, sync: phase.Sync | None = None) -> dict[str, Any]:
    return phase.reply(lambda: dispatch(argv, cwd, gh, sync), cwd)
