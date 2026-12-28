"""What is held (caliper's contract issues, E4): `caliper issue status` for one issue, `caliper issue list` for all."""

from dataclasses import asdict
from typing import Any

from caliper.issues import mail
from caliper.issues.claims import Claim, claim_in, find_claim, held, liveness, this_session
from caliper.issues.github import GitHub
from caliper.issues.worktrees import Repo


def claim_report(holder: Claim | None) -> dict[str, Any] | None:
    # Only a claim someone still holds; a finished one is history, kept on the issue.
    if holder is None:
        return None
    return {**asdict(holder), "yours": holder.session == this_session(), **liveness(holder)}


def branches_report(repo: Repo, gh: GitHub, branches: list[str]) -> list[dict[str, Any]]:
    report = []
    for b in branches:
        pr = repo.pr_of(gh, b)
        wt = repo.worktree_of(b)
        report.append({
            "branch": b,
            "worktree": str(wt) if wt is not None else None,
            "pr": {"number": pr.number, "state": pr.state} if pr is not None else None,
        })  # fmt: skip
    return report


def status(repo: Repo, gh: GitHub, n: int) -> dict[str, Any]:
    state, state_reason = gh.issue_state(n)
    return {
        "issue": n,
        "state": state,
        "state_reason": state_reason,
        "claim": claim_report(held(find_claim(gh, n))),
        "branches": branches_report(repo, gh, repo.issue_branches(n)),
        **mail.around(gh, n).report(),
    }


def list_held(repo: Repo, gh: GitHub) -> dict[str, Any]:
    """Every open issue that has a claim or a branch, as status reports it; free issues are left out."""
    by_issue = repo.branches_by_issue()
    held_issues = []
    for i, comments in sorted(gh.open_issues_with_comments(), key=lambda found: found[0].number):
        holder = held(claim_in(gh, i.number, comments))
        branches = by_issue.get(i.number, [])
        if holder is None and not branches:
            continue
        held_issues.append({
            "issue": i.number,
            "title": i.title,
            "claim": claim_report(holder),
            "branches": branches_report(repo, gh, branches),
        })  # fmt: skip
    return {"issues": held_issues}
