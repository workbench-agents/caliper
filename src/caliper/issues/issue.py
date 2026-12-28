"""Start or finish work on an issue (caliper's contract issues, E4), and mark its PR reviewed and ready (E5).

    caliper issue start <n> <slug>
    caliper issue status <n>
    caliper issue claim <n> [--force]
    caliper issue next
    caliper issue list
    caliper issue ready <n>
    caliper issue draft <n>
    caliper issue finish <n> [--not-planned]

An issue split into sub-issues is worked through them: start refuses it, next steps into it,
and the finish of its last open sub-issue closes it and removes its branch.

Only issues and comments by people with write access to the repo count as phases and claims.

A claim names the Claude Code session that holds it, which is active (running on this machine),
dormant (not running, but its transcript is here, so it can be resumed) or gone (no transcript here).

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"?, ...}.
"""

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any

from caliper.core import settings
from caliper.core.reply import CommandFailedError, RefusalError
from caliper.core.github import failure
from caliper.issues import letters, mail
from caliper.issues.claims import (
    SESSION_ID,
    Claim,
    SessionState,
    find_claim,
    held,
    held_refusal,
    liveness,
    now,
    this_session,
)
from caliper.issues.github import LABELS_WORKFLOW, PR, GitHub, Issue
from caliper.issues.planning import next_issue
from caliper.issues.status import list_held, status
from caliper.issues.worktrees import Repo


class ErrorCode(StrEnum):
    USAGE = "usage"
    ISSUE_NOT_OPEN = "issue_not_open"
    OPEN_PR = "open_pr"
    NO_OPEN_PR = "no_open_pr"
    LABELS_RUN_UNFINISHED = "labels_run_unfinished"
    BRANCH_WITHOUT_PR = "branch_without_pr"
    PATH_EXISTS = "path_exists"
    NO_MERGED_PR = "no_merged_pr"
    OPEN_SUB_ISSUES = "open_sub_issues"
    SUB_ISSUES_CLOSED = "sub_issues_closed"
    CLAIM_ACTIVE = "claim_active"
    NO_SESSION = "no_session"
    NOT_STARTED = "not_started"


def numbers(issues: list[Issue]) -> str:
    return ", ".join(i.name for i in issues)


def refuse_split(gh: GitHub, n: int) -> None:
    """An issue with sub-issues is never worked itself: finish would remove its branch without a PR."""
    if not (subs := gh.sub_issues(n)):
        return
    if still := [s for s in subs if s.state == "OPEN"]:
        ours = next((s for s in still if s.repo is None), None)
        raise RefusalError(
            ErrorCode.OPEN_SUB_ISSUES,
            f"issue #{n} is worked through its sub-issues; {numbers(still)} still open",
            hint=f"caliper issue start {ours.number} <slug>"
            if ours is not None
            else f"start {still[0].name} in {still[0].repo}",
        )
    raise RefusalError(
        ErrorCode.SUB_ISSUES_CLOSED,
        f"issue #{n} is worked through its sub-issues, and all of them are closed",
        hint=f"caliper issue finish {n}; for more work, file a sub-issue and start that",
    )


@dataclass(frozen=True)
class Step[C]:
    name: str
    check: Callable[[C], None] | None = None  # only reads, and may refuse
    apply: Callable[[C], None] | None = None  # writes


def run_steps[C](steps: list[Step[C]], c: C) -> None:
    # A command is a list of steps. Every check runs before the first apply, so a refusal writes
    # nothing. A check and a write that belong at different places in the order are two steps.
    for step in steps:
        if step.check is not None:
            step.check(c)
    for step in steps:
        if step.apply is not None:
            step.apply(c)


@dataclass
class Context:
    """What the steps of one command share: its arguments, what its checks found, and its reply."""

    repo: Repo
    gh: GitHub
    n: int
    result: dict[str, Any] = field(default_factory=dict, kw_only=True)
    inbox: mail.Mail | None = field(default=None, kw_only=True)


def issue_is_open(c: Context) -> None:
    if c.gh.issue_state(c.n)[0] != "OPEN":
        raise RefusalError(ErrorCode.ISSUE_NOT_OPEN, f"issue #{c.n} is not open")


def issue_is_not_split(c: Context) -> None:
    refuse_split(c.gh, c.n)


def read_letters(c: Context) -> mail.Mail:
    if c.inbox is None:
        c.inbox = mail.around(c.gh, c.n)
        c.result.update(c.inbox.report())
    return c.inbox


def show_letters(c: Context) -> None:
    read_letters(c)


def letters_are_closed(c: Context) -> None:
    mail.refuse_open(read_letters(c), c.n)


@dataclass
class HeldContext(Context):
    found: tuple[int, Claim] | None = field(default=None, kw_only=True)
    holder: Claim | None = field(default=None, kw_only=True)


def no_other_session_holds_it(c: HeldContext) -> None:
    c.found = find_claim(c.gh, c.n)
    c.holder = held(c.found)
    if c.holder is not None and c.holder.session != this_session():
        raise held_refusal(c.n, c.holder, liveness(c.holder))


def in_a_session(c: Context) -> None:
    # A claim names the session that holds it, so it can be asked, resumed and told from a gone one.
    if this_session() is None:
        raise RefusalError(
            ErrorCode.NO_SESSION,
            "CLAUDE_CODE_SESSION_ID is not set: a claim needs the id of the Claude Code session that holds it",
            hint="run this from a Claude Code session",
        )


@dataclass
class StartContext(HeldContext):
    branch: str
    path: Path
    stale: list[tuple[str, PR]] = field(default_factory=list)


def no_open_pr(c: StartContext) -> None:
    if open_prs := c.gh.open_prs_linked(c.n):
        raise RefusalError(
            ErrorCode.OPEN_PR,
            f"issue #{c.n} already has open PR {', '.join(f'#{p}' for p in open_prs)}",
            hint="continue in its worktree",
        )


def stale_branches_are_removable(c: StartContext) -> None:
    for b in c.repo.issue_branches(c.n):
        pr = c.repo.pr_of(c.gh, b)
        if pr is None:
            raise RefusalError(
                ErrorCode.BRANCH_WITHOUT_PR,
                f"branch {b} has no PR yet",
                hint=f"continue in it (run caliper issue claim {c.n} if it has no claim), or delete it by hand",
            )
        if pr.state == "OPEN":
            raise RefusalError(
                ErrorCode.OPEN_PR,
                f"branch {b} has open PR #{pr.number}",
                hint="continue in its worktree",
            )
        c.repo.check_removable(b, pr)
        c.stale.append((b, pr))


def no_letter_may_name_a_stale_branch(c: StartContext) -> None:
    # The branch of a PR that was closed unmerged may be the work a hand-off is about.
    dropped = [b for b, pr in c.stale if pr.state == "CLOSED"]
    own = read_letters(c).own
    if dropped and own:
        raise RefusalError(
            mail.ErrorCode.OPEN_LETTERS,
            f"start would remove branch {', '.join(dropped)}, whose PR was closed unmerged, while issue #{c.n} has "
            f"open letters: {mail.named(own)}",
            hint=f"read them with caliper letter list {c.n}: to go on with that branch, caliper issue claim {c.n}; if "
            "it is not needed, close the letters with caliper letter close, then rerun",
        )


def remove_stale_branches(c: StartContext) -> None:
    for b, pr in c.stale:
        c.repo.remove_branch(b, pr)


def path_is_free(c: StartContext) -> None:
    reused = {wt.resolve() for b, _ in c.stale if (wt := c.repo.worktree_of(b)) is not None}
    if c.path.exists() and c.path.resolve() not in reused:
        raise RefusalError(ErrorCode.PATH_EXISTS, f"{c.path} already exists")


def create_worktree(c: StartContext) -> None:
    c.gh.develop(c.n, c.branch)
    c.repo.git("fetch", "-q", "origin", c.branch)
    c.repo.worktrees_dir.mkdir(exist_ok=True)
    c.repo.git("worktree", "add", "-q", str(c.path), c.branch)


def write_claim(c: "StartContext | ClaimContext") -> dict[str, Any]:
    """Claims the issue for this session: an open claim is rewritten rather than left open beside a new one."""
    claim = Claim(this_session(), now())
    if c.found is not None and c.holder is not None:
        c.gh.edit_comment(c.found[0], claim.render())
    else:
        c.gh.add_comment(c.n, claim.render())
    return asdict(claim)


def leave_claim(c: StartContext) -> None:
    c.result["claim"] = write_claim(c)


def point_git_at_hooks(c: StartContext) -> None:
    # Shared by every worktree of the clone; the path is relative to each worktree's root.
    c.repo.git("config", "core.hooksPath", ".githooks")


def set_in_progress(c: Context) -> None:
    c.gh.set_status(c.n, "In Progress")
    c.result["status"] = "In Progress"


START: list[Step[StartContext]] = [
    Step("in a session", check=in_a_session),
    Step("the issue is open", check=issue_is_open),
    Step("the issue is not split", check=issue_is_not_split),
    Step("no other session holds it", check=no_other_session_holds_it),
    Step("no open PR", check=no_open_pr),
    Step("stale branches", check=stale_branches_are_removable, apply=remove_stale_branches),
    Step("letters", check=no_letter_may_name_a_stale_branch),
    Step("worktree", check=path_is_free, apply=create_worktree),
    # Written as soon as the worktree exists, so a later failure leaves the work claimed.
    Step("claim", apply=leave_claim),
    Step("hooks", apply=point_git_at_hooks),
    Step("status", apply=set_in_progress),
]


def start(repo: Repo, gh: GitHub, n: int, slug: str) -> dict[str, Any]:
    branch = f"{n}-{slug}"
    c = StartContext(repo, gh, n, branch, repo.worktree_path(branch))
    run_steps(START, c)
    return {
        "issue": n,
        "branch": branch,
        "worktree": str(c.path),
        "status": c.result["status"],
        "claim": c.result["claim"],
        **read_letters(c).report(),
    }


@dataclass
class ReviewContext(HeldContext):
    pr: int = 0
    branch: str = ""
    head: str = ""


def has_one_open_pr(c: ReviewContext) -> None:
    prs = c.gh.open_prs_linked(c.n)
    if not prs:
        raise RefusalError(
            ErrorCode.NO_OPEN_PR,
            f"issue #{c.n} has no open PR",
            hint="open its PR as a draft first (gh pr create --draft)",
        )
    if len(prs) > 1:
        raise RefusalError(
            ErrorCode.OPEN_PR,
            f"issue #{c.n} has several open PRs: {', '.join(f'#{p}' for p in prs)}",
            hint=f"close all but one, or take the closing link to #{c.n} out of the others (E1), then rerun",
        )
    c.pr = prs[0]
    c.branch, c.head = c.gh.pr_head(c.pr)
    # A PR can link more issues than its own (E1 checks only the one its branch names).
    if not c.branch.startswith(f"{c.n}-"):
        raise RefusalError(
            ErrorCode.NO_OPEN_PR,
            f"PR #{c.pr} closes issue #{c.n} but is on branch {c.branch}, which is not a branch of that issue",
            hint=f"run this for the issue the branch names, or take the closing link to #{c.n} out of PR #{c.pr}",
        )
    c.result["pr"] = c.pr


def labels_run_is_finished(c: ReviewContext) -> None:
    # A run still going would remove the label this command is about to add.
    # GitHub moves a PR's head a moment after a push; until then the run to wait for cannot be found.
    c.repo.git("fetch", "-q", "--prune", "origin")
    tip = c.repo.oid(f"refs/remotes/origin/{c.branch}")
    if tip != c.head:
        raise RefusalError(
            ErrorCode.LABELS_RUN_UNFINISHED,
            f"PR #{c.pr} is at {c.head[:7]} on GitHub, but its branch {c.branch} is at "
            f"{tip[:7] if tip else 'no commit'}: the last push has not reached the PR",
            hint="rerun in a few seconds",
        )
    runs = c.gh.labels_runs(c.head)
    if not runs:
        raise RefusalError(
            ErrorCode.LABELS_RUN_UNFINISHED,
            f"no run of {LABELS_WORKFLOW} on {c.head[:7]}, the head of PR #{c.pr}, has started",
            hint="rerun in a few seconds; a head that conflicts with main gets no run until main is merged into it",
        )
    if any(status != "completed" for status in runs):
        raise RefusalError(
            ErrorCode.LABELS_RUN_UNFINISHED,
            f"the run of {LABELS_WORKFLOW} on {c.head[:7]}, the head of PR #{c.pr}, has not finished",
            hint=f"wait for it (gh run list --workflow {LABELS_WORKFLOW} --commit {c.head}, then gh run watch <id>) "
            f"and rerun",
        )


def add_reviewed_label(c: ReviewContext) -> None:
    c.gh.set_reviewed(c.pr, reviewed=True)


def remove_reviewed_label(c: ReviewContext) -> None:
    c.gh.set_reviewed(c.pr, reviewed=False)


def mark_ready(c: ReviewContext) -> None:
    c.gh.set_draft(c.pr, draft=False)


def mark_draft(c: ReviewContext) -> None:
    c.gh.set_draft(c.pr, draft=True)


def set_in_review(c: ReviewContext) -> None:
    c.gh.set_status(c.n, "In Review")
    c.result["status"] = "In Review"


# In Review means the PR's review is settled and it waits for its merge (E5): it is ready and labelled.
READY: list[Step[ReviewContext]] = [
    Step("the issue is open", check=issue_is_open),
    Step("no other session holds it", check=no_other_session_holds_it),
    Step("letters", check=letters_are_closed),
    Step("pull request", check=has_one_open_pr),
    Step("labels run", check=labels_run_is_finished),
    Step("label", apply=add_reviewed_label),
    Step("ready", apply=mark_ready),
    Step("status", apply=set_in_review),
]

DRAFT: list[Step[ReviewContext]] = [
    Step("the issue is open", check=issue_is_open),
    Step("no other session holds it", check=no_other_session_holds_it),
    Step("pull request", check=has_one_open_pr),
    Step("draft", apply=mark_draft),
    Step("label", apply=remove_reviewed_label),
    Step("status", apply=set_in_progress),
]


def review(steps: list[Step[ReviewContext]], repo: Repo, gh: GitHub, n: int) -> dict[str, Any]:
    c = ReviewContext(repo, gh, n)
    run_steps(steps, c)
    return {"issue": n, **c.result}


@dataclass
class ClaimContext(HeldContext):
    force: bool = field(default=False, kw_only=True)
    state: dict[str, Any] | None = field(default=None, kw_only=True)


def has_a_branch_or_a_claim(c: ClaimContext) -> None:
    c.found = find_claim(c.gh, c.n)
    c.holder = held(c.found)
    # A held claim can be taken over even when its branch is gone: start refuses it, so claim must not.
    if c.holder is None and not c.repo.issue_branches(c.n):
        raise RefusalError(
            ErrorCode.NOT_STARTED,
            f"issue #{c.n} has no branch and no claim to take over",
            hint=f"caliper issue start {c.n} <slug>",
        )
    if c.holder is None or c.holder.session == this_session():
        return
    # A running session is not pushed aside unless the user said so: it would go on working on the issue.
    c.state = liveness(c.holder)
    if c.state["state"] == SessionState.ACTIVE and not c.force:
        raise RefusalError(
            ErrorCode.CLAIM_ACTIVE,
            f"issue #{c.n} is held by session {c.holder.session}, running on this machine, since {c.holder.since}",
            hint=f"ask the user whether to take it over with caliper issue claim {c.n} --force",
        )


def move_claim(c: ClaimContext) -> None:
    if c.found is not None and c.holder is not None and c.holder.session == this_session():
        c.result.update(claim=asdict(c.holder), previous=None)
        return
    previous = {**asdict(c.holder), **(c.state or {})} if c.holder else None
    c.result.update(claim=write_claim(c), previous=previous)
    if c.holder is not None and c.state is not None and c.state["state"] == SessionState.ACTIVE:
        c.result["warning"] = (
            f"session {c.holder.session} still runs and may go on working in the issue's worktree; stop it"
        )


CLAIM: list[Step[ClaimContext]] = [
    Step("in a session", check=in_a_session),
    Step("the issue is open", check=issue_is_open),
    Step("the issue is not split", check=issue_is_not_split),
    Step("letters", check=show_letters),
    Step("claim", check=has_a_branch_or_a_claim, apply=move_claim),
]


def claim(repo: Repo, gh: GitHub, n: int, *, force: bool = False) -> dict[str, Any]:
    c = ClaimContext(repo, gh, n, force=force)
    run_steps(CLAIM, c)
    return {"issue": n, **c.result}


def finish(repo: Repo, gh: GitHub, n: int, reason: str) -> dict[str, Any]:
    # main is fast-forwarded first, so the checkout has what the PR merged.
    repo.git("fetch", "-q", "--prune", "origin")
    warnings = []
    if repo.git("branch", "--show-current").strip() == "main":
        try:
            repo.git("merge", "-q", "--ff-only", "origin/main")
        except CommandFailedError as e:
            warnings.append(f"could not fast-forward main in {repo.main_dir}: {e}")
    c = FinishContext(repo, gh, n, reason)
    run_steps(FINISH, c)
    if warnings:
        c.result["warnings"] = warnings
    return c.result


@dataclass
class FinishContext(Context):
    reason: str
    subs: list[Issue] = field(default_factory=list)
    branches: list[tuple[str, PR | None]] = field(default_factory=list)
    found: tuple[int, Claim] | None = None
    state: str = ""
    state_reason: str = ""
    # Each parent this finish closes, with its branches and its claim.
    parents: list[tuple[Issue, list[tuple[str, PR | None]], tuple[int, Claim] | None]] = field(default_factory=list)
    elsewhere: Issue | None = None  # the parent in another repo that the way up ends at
    held_up: dict[str, Any] | None = None  # the parent that its open letters keep open, where the way up ends too


def sub_issues_are_closed(c: FinishContext) -> None:
    c.subs = c.gh.sub_issues(c.n)
    if still := [s for s in c.subs if s.state == "OPEN"]:
        elsewhere = any(s.repo is not None for s in still)  # a finish there never closes an issue here
        raise RefusalError(
            ErrorCode.OPEN_SUB_ISSUES,
            f"issue #{c.n} has open sub-issues {numbers(still)}",
            hint=f"finish each in its own repo, then rerun caliper issue finish {c.n} here if it is still open"
            if elsewhere
            else "finish them; the finish of the last one closes this issue too",
        )


def branches_are_removable(c: FinishContext) -> None:
    c.branches = removable_branches(c.repo, c.gh, c.n, split=bool(c.subs))


def remove_branches(c: FinishContext) -> None:
    for b, pr in c.branches:
        c.repo.remove_branch(b, pr)


def claim_is_readable(c: FinishContext) -> None:
    c.found = find_claim(c.gh, c.n)


def close_reason_is_known(c: FinishContext) -> None:
    merged = sum(pr is not None and pr.state == "MERGED" for _, pr in c.branches)
    c.state, c.state_reason = c.gh.issue_state(c.n)
    if c.subs and c.reason == "completed":
        # Only an open issue takes its reason from its sub-issues; a close set by hand is kept.
        if c.state == "OPEN":
            c.reason = reason_from(c.gh, c.subs)
    elif c.state == "OPEN" and c.reason == "completed" and merged == 0:
        raise RefusalError(
            ErrorCode.NO_MERGED_PR,
            f"issue #{c.n} has no merged branch",
            hint="pass --not-planned to close it unmerged",
        )


def close_issue(c: FinishContext) -> None:
    # Merging a linked branch closes its issue as completed, whatever was intended;
    # that is the one closed state rewritten. Other close reasons set by hand are kept.
    if c.state == "OPEN":
        c.gh.close(c.n, c.reason)
    elif c.state_reason == "COMPLETED" and c.reason == "not planned":
        c.gh.reopen(c.n)
        c.gh.close(c.n, c.reason)
    state, state_reason = c.gh.issue_state(c.n)
    c.result.update(issue=c.n, state=state, state_reason=state_reason)


def mark_claim_finished(c: FinishContext) -> None:
    finish_claim(c.gh, c.found)


def parents_are_removable(c: FinishContext) -> None:
    # A parent closes with its last open sub-issue, and so on up: a piece, the issue it was split
    # from, that issue's phase. A parent already closed is passed through, and what it left behind
    # is removed: a rerun after a failure, or a close by hand, still reaches the top. A parent in another
    # repo is that repo's to close: it is named, and nothing here is looked up by its number.
    child = c.n
    while (p := c.gh.parent(child)) is not None:
        if p.repo is not None:
            c.elsewhere = p
            break
        if any(s.state == "OPEN" and (s.repo is not None or s.number != child) for s in c.gh.sub_issues(p.number)):
            break
        if p.state == "OPEN" and (on_it := read_letters(c).parents[p.number]).own:
            c.held_up = mail.held_up(p, on_it)
            break
        c.parents.append((p, removable_branches(c.repo, c.gh, p.number, split=True), find_claim(c.gh, p.number)))
        child = p.number


def close_parents(c: FinishContext) -> None:
    closed = []
    for parent, its_branches, its_claim in c.parents:
        # Read before its branch is removed; a close reason it already has is kept.
        its_reason = reason_from(c.gh, c.gh.sub_issues(parent.number)) if parent.state == "OPEN" else None
        for b, pr in its_branches:
            c.repo.remove_branch(b, pr)
        if its_reason is not None:
            c.gh.close(parent.number, its_reason)
        finish_claim(c.gh, its_claim)
        state, state_reason = c.gh.issue_state(parent.number)
        closed.append({"issue": parent.number, "state": state, "state_reason": state_reason})
    if closed:
        c.result["parents"] = closed
    if c.held_up is not None:
        c.result["parent_with_letters"] = c.held_up
    if (p := c.elsewhere) is not None and p.state == "OPEN":
        c.result["parent_in_other_repo"] = {
            "issue": p.ref,
            "title": p.title,
            "hint": f"once its sub-issues are all closed, close it from {p.repo}: caliper issue finish {p.number}",
        }


# Every branch, of this issue and of the parents it closes, and the close reason are checked
# before anything is deleted.
FINISH: list[Step[FinishContext]] = [
    Step("sub-issues are closed", check=sub_issues_are_closed),
    Step("letters", check=letters_are_closed),
    Step("branches", check=branches_are_removable, apply=remove_branches),
    Step("the claim is readable", check=claim_is_readable),
    Step("close", check=close_reason_is_known, apply=close_issue),
    Step("claim", apply=mark_claim_finished),
    Step("parents", check=parents_are_removable, apply=close_parents),
]


def removable_branches(repo: Repo, gh: GitHub, n: int, *, split: bool) -> list[tuple[str, PR | None]]:
    """The issue's branches with their PRs, each checked for removal; a refusal deletes nothing.

    The branch of a split issue needs no PR: its work was carried into the sub-issues.
    """
    branches = []
    for b in repo.issue_branches(n):
        pr = repo.pr_of(gh, b)
        if pr is None and not split:
            raise RefusalError(
                ErrorCode.BRANCH_WITHOUT_PR,
                f"branch {b} has no PR; not deleting anything",
                hint="delete it by hand if abandoned",
            )
        if pr is not None and pr.state == "OPEN":
            raise RefusalError(
                ErrorCode.OPEN_PR,
                f"branch {b} has open PR #{pr.number}",
                hint="merge or close it first",
            )
        repo.check_removable(b, pr)
        branches.append((b, pr))
    return branches


def reason_from(gh: GitHub, subs: list[Issue]) -> str:
    """A parent is completed when one of its sub-issues was, and not planned when all were dropped."""
    return "completed" if any(gh.issue_state(s.number, s.repo)[1] == "COMPLETED" for s in subs) else "not planned"


def finish_claim(gh: GitHub, found: tuple[int, Claim] | None) -> None:
    if (holder := held(found)) is not None and found is not None:
        gh.edit_comment(found[0], Claim(holder.session, holder.since, now()).render())


def parse_issue_number(arg: str) -> int:
    if not re.fullmatch(r"[0-9]+", arg):
        raise RefusalError(ErrorCode.USAGE, f"issue number must be digits: {arg}", field="n")
    return int(arg)


USAGE = (
    "caliper issue start <n> <slug> | status <n> | claim <n> [--force] | next | list | ready <n> | draft <n>"
    " | finish <n> [--not-planned] | place <n> --phase <phase> [--before <issue>]"
)


def dispatch(argv: list[str], repo: Repo, connect: Callable[[], GitHub]) -> dict[str, Any]:
    match argv:
        case ["start", n, slug]:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
                raise RefusalError(
                    ErrorCode.USAGE,
                    f"slug must be lowercase letters, digits and dashes: {slug}",
                    field="slug",
                )
            number = parse_issue_number(n)
            return start(repo, connect(), number, slug)
        case ["status", n]:
            number = parse_issue_number(n)
            return status(repo, connect(), number)
        case ["claim", n, *rest] if rest in ([], ["--force"]):
            number = parse_issue_number(n)
            return claim(repo, connect(), number, force=bool(rest))
        case ["next"]:
            return next_issue(repo, connect())
        case ["list"]:
            return list_held(repo, connect())
        case ["ready", n]:
            number = parse_issue_number(n)
            return review(READY, repo, connect(), number)
        case ["draft", n]:
            number = parse_issue_number(n)
            return review(DRAFT, repo, connect(), number)
        case ["finish", n, *rest] if rest in ([], ["--not-planned"]):
            reason = "not planned" if rest else "completed"
            number = parse_issue_number(n)
            return finish(repo, connect(), number, reason)
        case _:
            raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")


def answers(gh: GitHub) -> dict[str, Any]:
    """What came of the letters this session sent, which any of these commands shows. What the command was run for is
    done by now, so nothing here makes it fail."""
    session = this_session()
    if session is None or not SESSION_ID.fullmatch(session):
        return {}
    try:
        found, wrong = mail.news(gh.mail, session)
    except Exception as e:
        found, wrong = [], [f"{type(e).__name__}: {e}"]
    return {
        **({"sent_letters": found, "sent_letters_note": letters.NOTE} if found else {}),
        **({"sent_letters_errors": wrong} if wrong else {}),
    }


def execute(argv: list[str], cwd: Path, gh: GitHub | None = None) -> dict[str, Any]:
    repo: Repo | None = None

    @cache
    def connect() -> GitHub:  # the settings are read once, when the arguments are checked: finish may remove cwd
        return gh or GitHub(Repo.at(cwd).main_dir, settings.load(cwd).repo)

    try:
        repo = Repo.at(cwd)
        envelope: dict[str, Any] = {"ok": True, **dispatch(argv, repo, connect)}
        envelope.update(answers(connect()))
    except (Exception, KeyboardInterrupt) as e:
        envelope = failure(e, cwd)
    if repo is not None and repo.removed:
        envelope["removed"] = repo.removed
    return envelope
