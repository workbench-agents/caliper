"""What to work on next (caliper's contract issue-forms, I3): `caliper issue next`.

Only a phase or an issue by someone with write access to the repo is planned from; an outsider's issue is, once one of
them took it into an issue or a phase.
"""

from dataclasses import dataclass
from typing import Any

from caliper.issues.github import PHASE_LABEL, GitHub, Issue, OpenIssue
from caliper.issues.phase import by_ordinal
from caliper.issues.status import status
from caliper.issues.worktrees import Repo


def pick(repo: Repo, gh: GitHub, i: Issue, skipped: list[dict[str, Any]]) -> tuple[Issue | None, list[Issue]]:
    """Issue i when it is free, or the first free one of its open sub-issues when it was split.

    Otherwise None, with why added to skipped. Also the open blockers of i, or of its sub-issues.
    """
    if i.repo is not None:
        # Its number is another issue's here, so nothing is looked up by it.
        skipped.append({
            "issue": i.ref,
            "title": i.title,
            "reason": "other_repo",
            "hint": f"it is worked in {i.repo}",
        })  # fmt: skip
        return None, []
    if blockers := [b for b in gh.blockers(i.number) if b.state == "OPEN"]:
        skipped.append({
            "issue": i.number,
            "title": i.title,
            "reason": "blocked",
            "blockers": [b.ref for b in blockers],
        })  # fmt: skip
        return None, blockers
    if subs := gh.sub_issues(i.number):
        # A split issue is worked through its sub-issues: their claims count, not the one its own
        # branch and claim still carry, which a later session could not take.
        met: list[Issue] = []
        for s in subs:
            if s.state != "OPEN":
                continue
            found, blockers = pick(repo, gh, s, skipped)
            if found is not None:
                return found, []
            met += blockers
        if all(s.state != "OPEN" for s in subs):
            skipped.append({
                "issue": i.number,
                "title": i.title,
                "reason": "sub_issues_closed",
                "hint": f"caliper issue finish {i.number}",
            })  # fmt: skip
        return None, met
    st = status(repo, gh, i.number)
    # Held by another session: its claim, or with no claim (started before claims existed), a branch.
    if (st["claim"] is not None and not st["claim"]["yours"]) or (st["claim"] is None and st["branches"]):
        skip = {"issue": i.number, "title": i.title, "reason": "held", "claim": st["claim"], "branches": st["branches"]}
        skipped.append(skip)
        return None, []
    return i, []


def under(gh: GitHub, n: int, tops: set[int]) -> bool:
    """Whether issue n is a sub-issue, at any depth, of one of tops: a piece of a split issue of the phase."""
    while (p := gh.parent(n)) is not None and p.repo is None:
        if p.number in tops:
            return True
        n = p.number
    return False


URGENT = "P0"  # the Priority other work stops for (E3)


@dataclass(frozen=True)
class Plan:
    """The open issues, sorted into what `next` looks through."""

    phases: list[Issue]  # by the <n> of their title
    urgent: list[Issue]
    unphased: list[OpenIssue]  # by Priority, then number; a split issue stands for its pieces
    triage: list[Issue]  # filed by an outsider, and taken into no issue or phase of ours
    ancestors: dict[int, list[Issue]]  # each issue of ours that is no phase, with the open ones it is a piece of


def open_phases(gh: GitHub, found: list[OpenIssue], skipped: list[dict[str, Any]]) -> list[Issue]:
    ours: list[Issue] = []
    for i in found:
        if not i.is_phase:
            continue
        p = i.issue
        if not gh.is_writer(i.author):
            # Anyone can file the Phase form; one filed by an outsider is reported, never planned from.
            skipped.append({
                "issue": p.number,
                "title": p.title,
                "reason": "filed_by_outsider",
                "author_association": i.author.association,
                "hint": f"its author has no write access, so it is not a phase; if it is a proposal, "
                f"gh issue edit {p.number} --remove-label {PHASE_LABEL}",
            })  # fmt: skip
            continue
        ours.append(p)
    return [p for _, p in sorted(by_ordinal(ours).items())]


def line(found: dict[int, OpenIssue], i: OpenIssue) -> list[OpenIssue]:
    """The issue, its open parent, and so on up; found is by number."""
    up = [i]
    while (p := found.get(up[-1].parent or 0)) is not None:
        up.append(p)
    return up


def holding(gh: GitHub, n: int) -> list[Issue]:
    """The open issues that issue n is a piece of, the nearest first, whose blockers hold it up as they do in `next`:
    an outsider's that no one took in, or a phase, holds nothing up."""
    found = {i.issue.number: i for i in gh.issues_to_plan()}
    if n not in found:
        return []
    return [
        a.issue
        for a in line(found, found[n])[1:]
        if not a.is_phase and any(gh.is_writer(up.author) for up in line(found, a))
    ]


def plan_from(gh: GitHub, found: list[OpenIssue], skipped: list[dict[str, Any]]) -> Plan:
    phases = open_phases(gh, found, skipped)
    by_number = {i.issue.number: i for i in found}

    work: dict[int, OpenIssue] = {}
    triage, unphased = [], []
    for i in sorted(found, key=lambda i: i.issue.number):
        if i.is_phase:
            continue
        above = line(by_number, i)[1:]
        # An outsider's issue is ours once someone with write access took it into an issue or a phase.
        taken_in = any(gh.is_writer(a.author) for a in above)
        if not taken_in and not gh.is_writer(i.author):
            triage.append(i.issue)
            continue
        work[i.issue.number] = i
        if not taken_in:
            unphased.append(i)
    # An outsider's issue, or a phase, that ours is under holds nothing up.
    ancestors = {n: [a.issue for a in line(by_number, i)[1:] if a.issue.number in work] for n, i in work.items()}
    urgent = [i.issue for i in work.values() if i.priority == URGENT]
    unphased.sort(key=lambda i: (i.priority is None, i.priority or "", i.issue.number))
    return Plan(phases, urgent, unphased, triage, ancestors)


def standing(gh: GitHub, plan: Plan, i: Issue) -> Issue:
    """The issue i is a piece of when that one is blocked, as i then waits with it; else i itself."""
    blocked = [a for a in plan.ancestors[i.number] if any(b.state == "OPEN" for b in gh.blockers(a.number))]
    return blocked[-1] if blocked else i


def first_free(repo: Repo, gh: GitHub, plan: Plan, issues: list[Issue], skipped: list[dict[str, Any]]) -> Issue | None:
    """The first free one of issues, in order, or else the first free one of the open issues that block them."""
    own = {i.number for i in issues if i.repo is None}
    outside: dict[int, Issue] = {}  # open blockers from outside issues, in the order first named
    for i in issues:
        found, blockers = pick(repo, gh, i, skipped)
        if found is not None:
            return found
        # A phase is not work, and an outsider's issue is not ours to do: neither is in ancestors.
        ours = [b for b in blockers if b.repo is None]
        outside |= {b.number: b for b in ours if b.number in plan.ancestors.keys() - own - outside.keys()}
    # None is free, so the blockers come first; one level deep: their own blockers are named in the skip
    # list but not followed.
    for b in outside.values():
        if not under(gh, b.number, own):
            found, _ = pick(repo, gh, standing(gh, plan, b), skipped)
            if found is not None:
                return found
    return None


def first_urgent(repo: Repo, gh: GitHub, plan: Plan, skipped: list[dict[str, Any]]) -> Issue | None:
    """The first free P0, or else the first free issue that blocks one."""
    stand = {i.number: i for i in (standing(gh, plan, i) for i in plan.urgent)}
    return first_free(repo, gh, plan, list(stand.values()), skipped)


def first_phased(
    repo: Repo, gh: GitHub, plan: Plan, skipped: list[dict[str, Any]]
) -> tuple[Issue | None, Issue | None]:
    """The lowest phase with an open sub-issue, and the first free one in it; never one of a later phase."""
    for phase in plan.phases:
        subs = gh.sub_issues(phase.number)
        if opened := [s for s in subs if s.state == "OPEN"]:
            return phase, first_free(repo, gh, plan, opened, skipped)
        skipped.append({
            "issue": phase.number,
            "title": phase.title,
            "reason": "no_open_sub_issues",
            "hint": f"caliper issue finish {phase.number}"
            if subs
            else f"plan it: caliper issue place <n> --phase {phase.number}",
        })  # fmt: skip
    return None, None


def next_issue(repo: Repo, gh: GitHub) -> dict[str, Any]:
    skipped: list[dict[str, Any]] = []
    plan = plan_from(gh, gh.issues_to_plan(), skipped)
    phase, source = None, "urgent"
    found = first_urgent(repo, gh, plan, skipped)
    if found is None:
        source = "phase"
        phase, found = first_phased(repo, gh, plan, skipped)
    if found is None:
        source = "unphased"
        # What blocks these from outside them is in a phase, whose turn it is not.
        tries = (pick(repo, gh, i.issue, skipped)[0] for i in plan.unphased)
        found = next((i for i in tries if i is not None), None)
    return {
        "next": {"number": found.number, "title": found.title, "from": source} if found is not None else None,
        "phase": {"number": phase.number, "title": phase.title} if phase is not None else None,
        # An issue looked at twice, such as a held P0 in the phase, is named once.
        "skipped": list({s["issue"]: s for s in skipped}.values()),
        "unphased": [{"issue": i.issue.number, "title": i.issue.title, "priority": i.priority} for i in plan.unphased],
        "triage": [
            {
                "issue": i.number,
                "title": i.title,
                "hint": f"to accept it, caliper issue place {i.number} --phase <phase>; else close it",
            }
            for i in plan.triage
        ],
    }
