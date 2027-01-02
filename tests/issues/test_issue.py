import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from caliper.core.reply import CommandFailedError, RefusalError
from caliper.issues import claims, github, issue
from caliper.issues.github import GitHub, Issue
from caliper.issues.issue import Step, execute, run_steps
from tests.support import (
    FILES,
    FakePR,
    World,
    as_session,
    clear_git_variables,
    fake_gh,
    git,
    held_by_another,
    held_by_s1,
    piece_merged,
    plan,
    split,
    started,
    step_script,
    two_closed_branches,
)


# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")


def test_git_variables_from_the_caller_are_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_KEY_0"):
        monkeypatch.setenv(name, "/the/real/repo")
    clear_git_variables(monkeypatch)
    assert not [n for n in os.environ if n.startswith("GIT_")]


# start


def test_start_creates_linked_branch_and_worktree(world: World) -> None:
    result = world.run("start", "7", "work")

    assert result == {
        "ok": True,
        "issue": 7,
        "branch": "7-work",
        "worktree": str(world.worktree("7-work")),
        "status": "In Progress",
        "claim": {"session": "s-1", "since": result["claim"]["since"], "finished": None},
    }
    assert git(world.worktree("7-work"), "branch", "--show-current") == "7-work"
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])
    assert world.gh.status == {7: "In Progress"}


def test_start_takes_a_slug_of_several_words(world: World) -> None:
    assert world.run("start", "7", "fix-login-2")["branch"] == "7-fix-login-2"
    assert world.branches() == (["7-fix-login-2", "main"], ["7-fix-login-2", "main"])


def test_start_points_git_at_the_committed_hooks(world: World) -> None:
    world.run("start", "7", "work")

    assert git(world.worktree("7-work"), "config", "core.hooksPath") == ".githooks"


def test_start_refuses_closed_issue(world: World) -> None:
    world.gh.issues[7] = ("CLOSED", "COMPLETED")

    assert world.run("start", "7", "work")["error"] == "issue_not_open"
    assert world.gh.calls == []


def test_start_refuses_an_issue_that_waits_for_others_and_names_only_the_open_ones(world: World) -> None:
    world.gh.issues |= {8: ("OPEN", ""), 9: ("CLOSED", "COMPLETED"), 10: ("OPEN", "")}
    world.gh.blocked_by[7] = [8, 9, 10]

    result = world.run("start", "7", "work")

    assert result["error"] == "blocked"
    assert "#8, #10, still open" in result["message"]
    assert "caliper issue start 7 <slug> --blocked" in result["hint"]
    assert world.gh.calls == []
    assert world.branches() == (["main"], ["main"])


def test_start_takes_an_issue_once_what_blocked_it_is_closed(world: World) -> None:
    world.gh.issues |= {8: ("CLOSED", "COMPLETED"), 9: ("CLOSED", "COMPLETED")}
    world.gh.blocked_by[7] = [8, 9]

    assert world.run("start", "7", "work")["ok"]


def test_start_blocked_starts_an_issue_that_waits_from_main(world: World) -> None:
    world.gh.issues[8] = ("OPEN", "")
    world.gh.blocked_by[7] = [8]

    result = world.run("start", "7", "work", "--blocked")

    assert result["ok"], result
    assert git(world.worktree("7-work"), "rev-parse", "HEAD") == git(world.main, "rev-parse", "HEAD")


def test_start_blocked_lifts_no_other_refusal(world: World) -> None:
    world.open_pr(started(world))

    assert world.run("start", "7", "other", "--blocked")["error"] == "open_pr"


def test_start_refuses_a_piece_of_a_blocked_issue_at_any_depth(world: World) -> None:
    world.gh.issues |= dict.fromkeys((8, 50, 60), ("OPEN", ""))
    world.gh.subs |= {60: [50], 50: [7]}
    world.gh.blocked_by[60] = [8]

    result = world.run("start", "7", "work")

    assert result["error"] == "blocked"
    assert "issue #7 is a piece of #60, which is blocked by #8" in result["message"]
    assert world.gh.calls == []
    assert world.run("start", "7", "work", "--blocked")["ok"]


@pytest.mark.parametrize("why", ["closed", "filed by an outsider"])
def test_start_does_not_wait_with_a_parent_next_does_not_wait_with(world: World, why: str) -> None:
    world.gh.issues |= {8: ("OPEN", ""), 50: ("OPEN", "")}
    world.gh.subs[50] = [7]
    world.gh.blocked_by[50] = [8]
    if why == "closed":
        world.gh.issues[50] = ("CLOSED", "COMPLETED")
    else:
        world.gh.authors[50] = "NONE"

    assert world.run("start", "7", "work")["ok"]


def test_start_refuses_an_issue_an_open_one_of_another_repo_blocks(world: World) -> None:
    another_repos_8(world)
    world.gh.blocked_by[7] = [THEIRS]

    result = world.run("start", "7", "work")

    assert result["error"] == "blocked"
    assert "blocked by other/repo#8, still open" in result["message"]


def test_start_does_not_take_a_parent_in_another_repo_for_the_issue_of_that_number_here(world: World) -> None:
    another_repos_8(world)
    world.gh.issues[9] = ("OPEN", "")
    world.gh.subs[THEIRS] = [7]
    world.gh.blocked_by[8] = [9]

    assert world.run("start", "7", "work")["ok"]


def test_start_of_a_blocked_issue_that_has_a_branch_says_to_go_on_in_it(world: World) -> None:
    started(world)
    world.gh.issues[8] = ("OPEN", "")
    world.gh.blocked_by[7] = [8]

    assert world.run("start", "7", "other")["error"] == "branch_without_pr"


def test_start_takes_an_issue_of_a_blocked_phase(world: World) -> None:
    world.gh.issues |= {8: ("OPEN", ""), 40: ("OPEN", "")}
    world.gh.titles[40] = "Phase 1: First"
    world.gh.subs[40] = [7]
    world.gh.blocked_by[40] = [8]

    assert world.run("start", "7", "work")["ok"]


def test_start_refuses_while_issue_has_open_pr(world: World) -> None:
    world.open_pr(started(world))

    result = world.run("start", "7", "other")

    assert result["error"] == "open_pr"
    assert "#100" in result["message"]
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])


def test_start_refuses_while_a_branch_of_the_issue_has_an_open_pr_that_does_not_close_it(world: World) -> None:
    world.open_pr(started(world)).closes = 8

    result = world.run("start", "7", "other")

    assert result["error"] == "open_pr"
    assert "branch 7-work has open PR #100" in result["message"]
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])


def test_start_refuses_branch_without_pr(world: World) -> None:
    started(world)

    assert world.run("start", "7", "other")["error"] == "branch_without_pr"
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])


def test_start_removes_closed_pr_branch_and_reuses_its_slug(world: World) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"

    result = world.run("start", "7", "work")

    assert result["ok"], result
    assert result["removed"] == [
        {
            "branch": "7-work",
            "worktree": str(world.worktree("7-work")),
            "local": "deleted",
            "remote": "deleted",
        }
    ]
    assert git(world.worktree("7-work"), "rev-parse", "HEAD") == git(world.main, "rev-parse", "HEAD")


def test_start_removes_every_branch_that_closed_prs_left(world: World) -> None:
    two_closed_branches(world)

    result = world.run("start", "7", "c")

    assert [r["branch"] for r in result["removed"]] == ["7-a", "7-b"]
    assert world.branches() == (["7-c", "main"], ["7-c", "main"])


def test_start_removes_a_closed_prs_branch_that_has_no_worktree_any_more(world: World) -> None:
    world.open_pr(started(world)).state = "CLOSED"
    git(world.main, "worktree", "remove", str(world.worktree("7-work")))

    result = world.run("start", "7", "other")

    assert result["removed"] == [{"branch": "7-work", "local": "deleted", "remote": "deleted"}]
    assert world.branches() == (["7-other", "main"], ["7-other", "main"])


def test_start_refuses_existing_path(world: World) -> None:
    world.worktree("7-work").mkdir(parents=True)

    assert world.run("start", "7", "work")["error"] == "path_exists"
    assert world.gh.calls == []


@pytest.mark.parametrize("argv", [["start", "7", "work"], ["claim", "7"]])
def test_a_claim_needs_a_session(world: World, monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    as_session(monkeypatch, None)

    result = world.run(*argv)

    assert result["error"] == "no_session"
    assert world.gh.calls == []
    assert world.branches() == (["main"], ["main"])


def test_start_refuses_an_issue_another_session_holds(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    as_session(monkeypatch, "s-2")

    result = world.run("start", "7", "other")

    assert result["error"] == "claimed"
    assert "session s-1" in result["message"]
    assert "caliper letter send 7" in result["hint"]
    assert "caliper issue claim 7 --force" in result["hint"]
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])
    assert len(world.gh.bodies(7)) == 1


def test_claim_after_a_finished_claim_leaves_a_new_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"
    world.run("finish", "7", "--not-planned")
    world.gh.issues[7] = ("OPEN", "REOPENED")
    git(world.main, "branch", "7-later", "main")
    as_session(monkeypatch, "s-2")

    assert world.run("claim", "7")["previous"] is None

    first, second = world.gh.bodies(7)
    assert first.splitlines()[1].startswith("**Finished**")
    assert "s-2" in second


def test_claim_moves_the_claim_to_this_session(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    as_session(monkeypatch, "s-2")

    result = world.run("claim", "7", "--force")

    assert result["ok"], result
    assert result["previous"]["session"] == "s-1"
    assert result["claim"]["session"] == "s-2"
    [body] = world.gh.bodies(7)  # the same comment, rewritten
    assert "claude --resume s-2" in body
    assert world.run("start", "7", "other")["error"] == "branch_without_pr"  # s-2 now holds it


def test_claim_of_a_claim_already_held_changes_nothing(world: World) -> None:
    started(world)
    before = world.gh.bodies(7)

    result = world.run("claim", "7")

    assert (result["ok"], result["previous"]) == (True, None)
    assert world.gh.bodies(7) == before


def test_claim_of_an_issue_started_before_claims_existed(world: World) -> None:
    started(world)
    world.gh.comments_by_issue.clear()

    result = world.run("claim", "7")

    assert (result["ok"], result["previous"]) == (True, None)
    assert claims.find_claim(world.gh, 7) is not None


def test_a_claim_whose_branch_is_gone_can_be_taken_over_and_started(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    branch = started(world)
    git(world.main, "worktree", "remove", str(world.worktree(branch)))
    git(world.main, "branch", "-q", "-D", branch)
    git(world.origin, "branch", "-D", branch)
    as_session(monkeypatch, "s-2")
    assert world.run("start", "7", "again")["error"] == "claimed"

    assert world.run("claim", "7", "--force")["previous"]["session"] == "s-1"

    assert world.run("start", "7", "again")["ok"]
    [body] = world.gh.bodies(7)  # start rewrote the claim it held, and left no second one open
    assert "s-2" in body


def test_start_leaves_its_claim_even_when_the_issue_is_not_on_the_project(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_on_project(n: int, status: str) -> None:
        raise RefusalError(github.ErrorCode.NOT_ON_PROJECT, f"issue #{n} is not on project")

    monkeypatch.setattr(world.gh, "set_status", not_on_project)

    assert world.run("start", "7", "work")["error"] == "not_on_project"
    assert world.run("status", "7")["claim"]["session"] == "s-1"
    assert "caliper issue claim 7" in world.run("start", "7", "work")["hint"]


def test_claim_refuses_an_issue_with_no_branch(world: World) -> None:
    result = world.run("claim", "7")

    assert result["error"] == "not_started"
    assert "caliper issue start 7" in result["hint"]
    assert world.gh.bodies(7) == []


def test_claim_refuses_a_closed_issue(world: World) -> None:
    world.gh.issues[7] = ("CLOSED", "COMPLETED")

    assert world.run("claim", "7")["error"] == "issue_not_open"


def test_finish_marks_the_claim_finished(world: World) -> None:
    world.merge(world.open_pr(started(world)))

    assert world.run("finish", "7")["ok"]

    [body] = world.gh.bodies(7)
    assert body.splitlines()[1].startswith("**Finished**")
    found = claims.find_claim(world.gh, 7)
    assert found is not None
    assert found[1].finished is not None
    assert world.run("status", "7")["claim"] is None  # nobody holds it now


def test_a_finished_claim_still_says_who_held_the_issue_and_since_when(world: World) -> None:
    world.merge(world.open_pr(started(world)))
    world.gh.edit_comment(1, claims.Claim("s-1", "2026-11-01T00:00:00Z").render())

    assert world.run("finish", "7")["ok"]

    found = claims.find_claim(world.gh, 7)
    assert found is not None
    assert (found[1].session, found[1].since) == ("s-1", "2026-11-01T00:00:00Z")


def test_start_after_a_finished_claim_leaves_a_new_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.merge(world.open_pr(started(world)))
    world.run("finish", "7", "--not-planned")
    world.gh.issues[7] = ("OPEN", "REOPENED")
    as_session(monkeypatch, "s-2")

    assert world.run("start", "7", "again")["ok"]

    assert len(world.gh.bodies(7)) == 2
    assert world.run("status", "7")["claim"]["session"] == "s-2"


def test_claim_refuses_an_issue_another_session_holds(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)
    before = world.gh.bodies(7)

    result = world.run("claim", "7")

    assert result["error"] == "claimed"
    assert "s-1" in result["message"]
    assert result["hint"].endswith("caliper issue claim 7 --force")
    assert world.gh.bodies(7) == before


def test_claim_with_force_takes_the_issue_over_and_warns(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)

    result = world.run("claim", "7", "--force")

    assert result["ok"], result
    assert (result["previous"]["session"], result["claim"]["session"]) == ("s-1", "s-2")
    assert "session s-1 still runs" in result["warning"]
    assert "s-2" in world.gh.bodies(7)[0]

    again = world.run("claim", "7", "--force")  # now this session's: nothing to take over

    assert (again["ok"], again["previous"], "warning" in again) == (True, None, False)
    assert world.gh.bodies(7) == [world.gh.bodies(7)[0]]


@pytest.mark.parametrize(
    "argv", [["claim", "7", "--forced"], ["claim", "7", "--force", "--force"], ["claim", "7", "8"]]
)
def test_claim_refuses_other_arguments(world: World, argv: list[str]) -> None:
    assert world.run(*argv)["error"] == "usage"


# finish


@pytest.mark.parametrize("how", ["merge", "squash", "fast-forward"])
def test_finish_after_merge_removes_everything_and_fast_forwards_main(world: World, how: str) -> None:
    pr = world.open_pr(started(world))
    world.merge(pr, how)

    result = world.run("finish", "7")

    assert result["ok"], result
    assert (result["state"], result["state_reason"]) == ("CLOSED", "COMPLETED")
    assert result["removed"] == [
        {
            "branch": "7-work",
            "worktree": str(world.worktree("7-work")),
            "local": "deleted",
        }
    ]
    assert not world.worktree("7-work").exists()
    assert world.branches() == (["main"], ["main"])
    assert git(world.main, "rev-parse", "main") == git(world.origin, "rev-parse", "main")
    assert world.gh.calls == ["develop 7 7-work"]


def test_finish_removes_every_branch_of_the_issue_also_one_only_on_origin(world: World) -> None:
    two_closed_branches(world)

    result = world.run("finish", "7", "--not-planned")

    assert [r["branch"] for r in result["removed"]] == ["7-a", "7-b"]
    assert world.branches() == (["main"], ["main"])


def test_finish_fast_forwards_main_before_it_checks_the_rest(world: World) -> None:
    world.merge(world.open_pr(started(world)))
    (world.worktree("7-work") / "scratch").write_text("unsaved")

    assert world.run("finish", "7")["error"] == "dirty_worktree"

    assert git(world.main, "rev-parse", "main") == git(world.origin, "rev-parse", "main")


def test_finish_goes_on_and_warns_when_main_cannot_be_fast_forwarded(world: World) -> None:
    world.merge(world.open_pr(started(world)))
    git(world.main, "commit", "-q", "--allow-empty", "-m", "only here")

    result = world.run("finish", "7")

    assert result["ok"], result
    assert "could not fast-forward main" in result["warnings"][0]
    assert world.branches() == (["main"], ["main"])


def test_finish_closes_an_issue_left_open_by_its_merge_as_completed(world: World) -> None:
    world.merge(world.open_pr(started(world)))
    world.gh.issues[7] = ("OPEN", "REOPENED")

    result = world.run("finish", "7")

    assert (result["state"], result["state_reason"]) == ("CLOSED", "COMPLETED")


def test_finish_removes_a_worktree_with_its_ignored_venv(world: World) -> None:
    pr = world.open_pr(started(world))
    world.merge(pr, "squash")
    exclude = world.main / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text(".venv\n")
    (world.worktree("7-work") / ".venv" / "bin").mkdir(parents=True)
    (world.worktree("7-work") / ".venv" / "bin" / "python").write_text("")

    result = world.run("finish", "7")

    assert result["ok"], result
    assert not world.worktree("7-work").exists()


def test_finish_not_planned_rewrites_the_completed_close_of_a_merge(
    world: World,
) -> None:
    world.merge(world.open_pr(started(world)))

    result = world.run("finish", "7", "--not-planned")

    assert (result["state"], result["state_reason"]) == ("CLOSED", "NOT_PLANNED")
    assert world.gh.calls[1:] == ["reopen 7", "close 7 not planned"]


def test_finish_keeps_a_close_reason_set_by_hand(world: World) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"
    world.gh.issues[7] = ("CLOSED", "DUPLICATE")

    result = world.run("finish", "7", "--not-planned")

    assert (result["state"], result["state_reason"]) == ("CLOSED", "DUPLICATE")
    assert world.gh.calls == ["develop 7 7-work"]


def test_finish_refuses_completed_close_without_merge_before_deleting(
    world: World,
) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"

    result = world.run("finish", "7")

    assert result["error"] == "no_merged_pr"
    assert world.worktree("7-work").exists()
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])


def test_finish_not_planned_closes_an_open_issue_and_its_closed_pr_branches(
    world: World,
) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"

    result = world.run("finish", "7", "--not-planned")

    assert (result["state"], result["state_reason"]) == ("CLOSED", "NOT_PLANNED")
    assert world.branches() == (["main"], ["main"])


def test_finish_refuses_open_pr(world: World) -> None:
    world.open_pr(started(world))

    assert world.run("finish", "7")["error"] == "open_pr"
    assert world.worktree("7-work").exists()


def test_finish_refuses_branch_without_pr(world: World) -> None:
    started(world)

    assert world.run("finish", "7", "--not-planned")["error"] == "branch_without_pr"
    assert world.gh.issues[7] == ("OPEN", "")


def test_finish_checks_every_branch_before_deleting_any(world: World) -> None:
    first = world.open_pr(started(world, "a"))
    first.state = "CLOSED"
    git(world.main, "branch", "7-b")  # sorts after 7-a, has no PR
    git(world.main, "push", "-q", "origin", "7-b")

    assert world.run("finish", "7", "--not-planned")["error"] == "branch_without_pr"
    assert world.branches() == (["7-a", "7-b", "main"], ["7-a", "7-b", "main"])


def test_start_refuses_an_issue_with_open_sub_issues(world: World) -> None:
    split(world, 7, [71, 72])
    world.gh.issues[71] = ("CLOSED", "COMPLETED")

    result = world.run("start", "7", "work")

    assert result["error"] == "open_sub_issues"
    assert "#72" in result["message"]
    assert "#71" not in result["message"]
    assert result["hint"] == "caliper issue start 72 <slug>"
    assert world.gh.calls == []


def test_start_refuses_an_issue_whose_sub_issues_are_all_closed(world: World) -> None:
    split(world, 7, [71])
    world.gh.issues[71] = ("CLOSED", "COMPLETED")

    result = world.run("start", "7", "work")

    assert result["error"] == "sub_issues_closed"
    assert "caliper issue finish 7" in result["hint"]
    assert world.gh.calls == []


def test_claim_refuses_an_issue_with_sub_issues(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_s1(world, monkeypatch)
    split(world, 7, [71])

    assert world.run("claim", "7")["error"] == "open_sub_issues"
    world.gh.issues[71] = ("CLOSED", "COMPLETED")
    assert world.run("claim", "7")["error"] == "sub_issues_closed"
    assert world.run("status", "7")["claim"]["session"] == "s-1"


def test_finish_of_the_last_sub_issue_closes_the_parent_and_removes_its_branch(world: World) -> None:
    head = world.push_commit(started(world))  # work begun on the parent, then split
    split(world, 7, [71, 72])
    world.gh.issues[71] = ("CLOSED", "COMPLETED")
    piece_merged(world, 72)

    result = world.run("finish", "72")

    assert result["ok"], result
    assert result["parents"] == [{"issue": 7, "state": "CLOSED", "state_reason": "COMPLETED"}]
    assert result["removed"] == [
        {"branch": "72-piece", "worktree": str(world.worktree("72-piece")), "local": "deleted"},
        {
            "branch": "7-work",
            "worktree": str(world.worktree("7-work")),
            "local": "deleted",
            "remote": "deleted",
            "head": head,
        },
    ]
    assert world.branches() == (["main"], ["main"])
    assert world.run("status", "7")["claim"] is None
    assert world.gh.bodies(7)[0].splitlines()[1].startswith("**Finished**")


def test_finish_leaves_the_parent_open_while_another_sub_issue_is(world: World) -> None:
    started(world)
    split(world, 7, [71, 72])
    piece_merged(world, 71)

    result = world.run("finish", "71")

    assert result["ok"], result
    assert "parents" not in result
    assert world.gh.issues[7] == ("OPEN", "")
    assert world.worktree("7-work").exists()


def test_finish_closes_the_phase_with_its_last_sub_issue(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    split(world, 7, [71])
    piece_merged(world, 71)

    result = world.run("finish", "71")

    assert [p["issue"] for p in result["parents"]] == [7, 30]
    assert world.gh.issues[30] == ("CLOSED", "COMPLETED")


def test_finish_leaves_a_phase_with_another_open_sub_issue(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    world.merge(world.open_pr(started(world)))

    result = world.run("finish", "7")

    assert result["ok"], result
    assert "parents" not in result
    assert world.gh.issues[30] == ("OPEN", "")


THEIRS = 900  # the key in world.gh.foreign of another repo's issue 8, the number an open issue of this repo has too


def another_repos_8(world: World, state: str = "OPEN", reason: str = "") -> None:
    assert world.gh.issues[8] == ("OPEN", "")
    world.gh.foreign[THEIRS] = Issue(8, state, "theirs", "other/repo")
    world.gh.foreign_reasons["other/repo#8"] = reason


def test_start_of_a_split_issue_names_an_open_piece_in_another_repo_with_its_repo(world: World) -> None:
    another_repos_8(world)
    split(world, 7, [71])
    world.gh.issues[71] = ("CLOSED", "COMPLETED")
    world.gh.subs[7].append(THEIRS)

    result = world.run("start", "7", "work")

    assert (result["error"], result["hint"]) == ("open_sub_issues", "start other/repo#8 in other/repo")
    assert "other/repo#8 still open" in result["message"]


def test_start_of_a_split_issue_points_to_its_first_open_piece_of_this_repo(world: World) -> None:
    another_repos_8(world)
    world.gh.issues[71] = ("OPEN", "")
    world.gh.subs[7] = [THEIRS, 71]

    assert world.run("start", "7", "work")["hint"] == "caliper issue start 71 <slug>"


def test_finish_leaves_an_issue_alone_that_has_the_number_of_a_parent_in_another_repo(world: World) -> None:
    another_repos_8(world)
    assert world.run("start", "8", "ours")["ok"]
    world.merge(world.open_pr(started(world)))
    world.gh.subs[THEIRS] = [7]

    result = world.run("finish", "7")

    assert result["ok"], result
    assert "parents" not in result
    assert result["parent_in_other_repo"] == {
        "issue": "other/repo#8",
        "title": "theirs",
        "hint": "once its sub-issues are all closed, close it from other/repo: caliper issue finish 8",
    }
    assert world.gh.issues[8] == ("OPEN", "")
    assert world.worktree("8-ours").exists()
    assert world.run("status", "8")["claim"]["yours"]


def test_finish_takes_no_piece_of_an_issue_here_for_one_of_a_parent_in_another_repo(world: World) -> None:
    another_repos_8(world)
    split(world, 8, [81])  # this repo's 8, whose piece is open
    world.merge(world.open_pr(started(world)))
    world.gh.subs[THEIRS] = [7]

    assert world.run("finish", "7")["parent_in_other_repo"]["issue"] == "other/repo#8"


def test_finish_does_not_name_a_closed_parent_in_another_repo(world: World) -> None:
    another_repos_8(world, "CLOSED")
    world.merge(world.open_pr(started(world)))
    world.gh.subs[THEIRS] = [7]

    result = world.run("finish", "7")

    assert result["ok"], result
    assert not {"parents", "parent_in_other_repo"} & set(result)


def test_finish_leaves_the_parent_open_while_a_piece_in_another_repo_is(world: World) -> None:
    # The open one has the number of the piece finished, so numbers alone would take the two for one.
    another_repos_8(world)
    split(world, 7, [8])
    world.gh.subs[7].append(THEIRS)
    piece_merged(world, 8)

    result = world.run("finish", "8")

    assert result["ok"], result
    assert "parents" not in result
    assert world.gh.issues[7] == ("OPEN", "")
    refused = world.run("finish", "7")
    assert "other/repo#8" in refused["message"]
    assert "then rerun caliper issue finish 7 here" in refused["hint"]


def test_the_close_reason_of_a_piece_in_another_repo_is_read_there(world: World) -> None:
    another_repos_8(world, "CLOSED", "COMPLETED")
    world.gh.subs[7] = [THEIRS]

    result = world.run("finish", "7")

    assert (result["state"], result["state_reason"]) == ("CLOSED", "COMPLETED")
    assert world.gh.issues[8] == ("OPEN", "")


def test_finish_checks_the_parent_before_deleting_anything(world: World) -> None:
    started(world)
    (world.worktree("7-work") / "scratch").write_text("unsaved")
    split(world, 7, [71])
    piece_merged(world, 71)

    result = world.run("finish", "71")

    assert result["error"] == "dirty_worktree"
    assert "removed" not in result
    assert world.worktree("71-piece").exists()
    assert world.gh.issues[7] == ("OPEN", "")


def test_finish_refuses_while_the_parent_has_an_open_pr(world: World) -> None:
    world.open_pr(started(world))
    split(world, 7, [71])
    piece_merged(world, 71)

    result = world.run("finish", "71")

    assert result["error"] == "open_pr"
    assert world.worktree("71-piece").exists()


def test_finish_refuses_an_issue_with_open_sub_issues(world: World) -> None:
    started(world)
    split(world, 7, [71, 72])

    result = world.run("finish", "7", "--not-planned")

    assert result["error"] == "open_sub_issues"
    assert "#71, #72" in result["message"]
    assert world.worktree("7-work").exists()


def test_finish_of_a_parent_whose_sub_issues_were_closed_by_hand(world: World) -> None:
    started(world)
    split(world, 7, [71, 72])
    world.gh.issues[71] = ("CLOSED", "NOT_PLANNED")
    world.gh.issues[72] = ("CLOSED", "COMPLETED")

    result = world.run("finish", "7")

    assert (result["state"], result["state_reason"]) == ("CLOSED", "COMPLETED")
    assert result["removed"][0]["head"]
    assert world.branches() == (["main"], ["main"])


def test_finish_keeps_a_parents_close_reason_set_by_hand(world: World) -> None:
    split(world, 7, [71])
    world.gh.issues[71] = ("CLOSED", "NOT_PLANNED")
    world.gh.issues[7] = ("CLOSED", "COMPLETED")

    result = world.run("finish", "7")

    assert (result["state"], result["state_reason"]) == ("CLOSED", "COMPLETED")
    assert world.gh.calls == []


def test_finish_passes_through_a_parent_already_closed(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    started(world)
    split(world, 7, [71])
    piece_merged(world, 71)
    world.gh.issues[7] = ("CLOSED", "NOT_PLANNED")  # by hand, or by a finish that then failed

    result = world.run("finish", "71")

    assert result["parents"] == [
        {"issue": 7, "state": "CLOSED", "state_reason": "NOT_PLANNED"},
        {"issue": 30, "state": "CLOSED", "state_reason": "NOT_PLANNED"},
    ]
    assert "close 7" not in " ".join(world.gh.calls)
    assert world.run("status", "7")["claim"] is None
    assert world.branches() == (["main"], ["main"])


def test_a_rerun_of_finish_closes_the_phase_the_first_run_failed_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan(world, 30, "Phase 1: first", [7])
    split(world, 7, [71])
    piece_merged(world, 71)
    close = world.gh.close

    def fail_on_the_phase(n: int, reason: str) -> None:
        if n == 30:
            raise CommandFailedError(["gh", "issue", "close"], "boom")
        close(n, reason)

    monkeypatch.setattr(world.gh, "close", fail_on_the_phase)
    assert world.run("finish", "71")["error"] == "command_failed"
    assert world.gh.issues[7][0] == "CLOSED"
    monkeypatch.setattr(world.gh, "close", close)

    result = world.run("finish", "71")

    assert result["ok"], result
    assert world.gh.issues[30] == ("CLOSED", "COMPLETED")


def test_a_failure_reading_the_parents_reason_leaves_its_branch(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    split(world, 7, [71])
    piece_merged(world, 71)

    def fail(gh: GitHub, subs: list[Issue]) -> str:
        raise CommandFailedError(["gh", "issue", "view"], "boom")

    monkeypatch.setattr(issue, "reason_from", fail)

    result = world.run("finish", "71")

    assert result["error"] == "command_failed"
    assert [r["branch"] for r in result["removed"]] == ["71-piece"]
    assert world.worktree("7-work").exists()
    assert world.gh.issues[7] == ("OPEN", "")


def test_not_planned_on_a_merged_last_sub_issue_reaches_the_parent(world: World) -> None:
    split(world, 7, [71, 72])
    world.gh.issues[71] = ("CLOSED", "NOT_PLANNED")
    piece_merged(world, 72)  # GitHub closed 72 as completed

    result = world.run("finish", "72", "--not-planned")

    assert result["parents"] == [{"issue": 7, "state": "CLOSED", "state_reason": "NOT_PLANNED"}]


def test_a_parent_whose_sub_issues_were_all_dropped_is_not_planned(world: World) -> None:
    split(world, 7, [71, 72])
    world.gh.issues[71] = ("CLOSED", "NOT_PLANNED")
    assert world.run("start", "72", "piece")["ok"]
    pr = world.open_pr("72-piece")
    pr.state = "CLOSED"

    result = world.run("finish", "72", "--not-planned")

    assert result["parents"] == [{"issue": 7, "state": "CLOSED", "state_reason": "NOT_PLANNED"}]


def test_finish_with_main_not_checked_out_leaves_it(world: World) -> None:
    pr = world.open_pr(started(world))
    world.merge(pr)
    git(world.main, "switch", "-q", "-c", "elsewhere")
    before = git(world.main, "rev-parse", "main")

    result = world.run("finish", "7")

    assert result["ok"], result
    assert git(world.main, "rev-parse", "main", "elsewhere").split() == [before, before]


# ready and draft


def test_ready_marks_the_pr_ready_and_moves_the_issue_to_in_review(world: World) -> None:
    pr = world.open_pr(started(world))

    result = world.run("ready", "7")

    assert result == {"ok": True, "issue": 7, "pr": pr.number, "status": "In Review"}
    assert (pr.draft, world.gh.status[7]) == (False, "In Review")
    assert world.gh.calls[-1] == f"draft {pr.number} False"


def test_ready_twice_leaves_the_pr_as_the_first_did(world: World) -> None:
    pr = world.open_pr(started(world))
    first = world.run("ready", "7")

    assert world.run("ready", "7") == first
    assert (pr.draft, world.gh.status[7]) == (False, "In Review")


def test_draft_undoes_ready(world: World) -> None:
    pr = world.open_pr(started(world))
    assert world.run("ready", "7")["ok"]

    result = world.run("draft", "7")

    assert result == {"ok": True, "issue": 7, "pr": pr.number, "status": "In Progress"}
    assert (pr.draft, world.gh.status[7]) == (True, "In Progress")
    assert world.gh.calls[-1] == f"draft {pr.number} True"
    assert world.run("draft", "7") == result  # a second draft is harmless


@pytest.mark.parametrize("command", ["ready", "draft"])
def test_ready_and_draft_refuse_an_issue_with_no_open_pr(world: World, command: str) -> None:
    started(world)

    result = world.run(command, "7")

    assert result["error"] == "no_open_pr"
    assert world.gh.status[7] == "In Progress"


@pytest.mark.parametrize("command", ["ready", "draft"])
def test_ready_and_draft_refuse_an_issue_with_several_open_prs(world: World, command: str) -> None:
    pr = world.open_pr(started(world))
    world.gh.prs.append(FakePR(pr.number + 1, "7-other", "OPEN", pr.head, 7))

    result = world.run(command, "7")

    assert result["error"] == "open_pr"
    assert f"#{pr.number}, #{pr.number + 1}" in result["message"]
    assert world.gh.calls == ["develop 7 7-work"]


@pytest.mark.parametrize("command", ["ready", "draft"])
def test_ready_and_draft_refuse_a_pr_of_another_issue_that_also_closes_this_one(world: World, command: str) -> None:
    started(world)
    assert world.run("start", "8", "other")["ok"]
    pr = world.open_pr("8-other")
    pr.closes = 7  # its body links issue 7 as well

    result = world.run(command, "7")

    assert result["error"] == "no_open_pr"
    assert "8-other" in result["message"]
    assert (pr.draft, world.gh.status[7]) == (True, "In Progress")


@pytest.mark.parametrize("command", ["ready", "draft"])
def test_ready_and_draft_refuse_an_issue_another_session_holds(
    world: World, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    pr = world.open_pr(started(world))
    as_session(monkeypatch, "s-2")

    result = world.run(command, "7")

    assert result["error"] == "claimed"
    assert (pr.draft, world.gh.status[7]) == (True, "In Progress")


@pytest.mark.parametrize("command", ["ready", "draft"])
def test_ready_and_draft_refuse_a_closed_issue(world: World, command: str) -> None:
    world.open_pr(started(world))
    world.gh.issues[7] = ("CLOSED", "COMPLETED")

    assert world.run(command, "7")["error"] == "issue_not_open"


def test_a_failure_marking_the_pr_ready_leaves_the_issue_in_progress(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = world.open_pr(started(world))

    def fail(pr: int, *, draft: bool) -> None:
        raise CommandFailedError(["gh", "pr", "ready"], "HTTP 502")

    with monkeypatch.context() as m:
        m.setattr(world.gh, "set_draft", fail)
        assert world.run("ready", "7")["error"] == "command_failed"
    assert world.gh.status[7] == "In Progress"

    assert world.run("ready", "7")["ok"]  # a rerun finishes it
    assert (pr.draft, world.gh.status[7]) == (False, "In Review")


@pytest.mark.parametrize(("command", "status"), [("ready", "In Review"), ("draft", "In Progress")])
def test_a_rerun_finishes_a_ready_or_draft_that_marked_the_pr_and_did_not_move_the_issue(
    world: World, monkeypatch: pytest.MonkeyPatch, command: str, status: str
) -> None:
    pr = world.open_pr(started(world))
    if command == "draft":
        assert world.run("ready", "7")["ok"]

    def fail(n: int, status: str) -> None:
        raise RefusalError(github.ErrorCode.NOT_ON_PROJECT, f"issue #{n} is not on the project")

    with monkeypatch.context() as m:
        m.setattr(world.gh, "set_status", fail)
        assert world.run(command, "7")["error"] == "not_on_project"
    assert pr.draft == (command == "draft")  # the PR is marked, the issue not moved

    assert world.run(command, "7")["ok"]
    assert (pr.draft, world.gh.status[7]) == (command == "draft", status)


# interface


@pytest.mark.parametrize(
    ("argv", "field"),
    [
        ([], None),
        (["start", "7"], None),
        (["start", "x", "work"], "n"),
        (["start", "7", "Work"], "slug"),
        (["finish", "7", "--nope"], None),
        (["status"], None),
        (["status", "7", "extra"], None),
        (["claim", "x"], "n"),
        (["next", "extra"], None),
        (["next", "7"], None),
        (["list", "extra"], None),
        (["ready"], None),
        (["ready", "x"], "n"),
        (["ready", "7", "extra"], None),
        (["draft"], None),
        (["draft", "x"], "n"),
        (["draft", "7", "extra"], None),
    ],
)
def test_usage_errors(world: World, argv: list[str], field: str | None) -> None:
    result = world.run(*argv)

    assert result["error"] == "usage"
    assert result.get("field") == field


def test_failed_command_is_an_envelope_with_what_was_done(world: World) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"

    def fail(n: int, branch: str) -> None:
        raise CommandFailedError(["gh", "issue", "develop"], "HTTP 502")

    world.gh.develop = fail  # type: ignore[method-assign]
    result = world.run("start", "7", "work")

    assert result["error"] == "command_failed"
    assert "HTTP 502" in result["message"]
    assert result["removed"] == [
        {
            "branch": "7-work",
            "worktree": str(world.worktree("7-work")),
            "local": "deleted",
            "remote": "deleted",
        }
    ]


def test_unexpected_exception_is_an_envelope(world: World) -> None:
    del world.gh.issues[7]

    result = world.run("start", "7", "work")

    assert result["error"] == "internal"
    assert result["message"].startswith("KeyError")


def logging_step(name: str, *, refuse: bool = False, fail: bool = False) -> Step[list[str]]:
    def check(log: list[str]) -> None:
        log.append(f"check {name}")
        if refuse:
            raise RefusalError(issue.ErrorCode.OPEN_PR, name)

    def apply(log: list[str]) -> None:
        log.append(f"apply {name}")
        if fail:
            raise CommandFailedError(["gh"], name)

    return Step(name, check=check, apply=apply)


def test_every_check_runs_before_the_first_apply() -> None:
    log: list[str] = []

    run_steps([logging_step("a"), logging_step("b")], log)

    assert log == ["check a", "check b", "apply a", "apply b"]


def test_a_refusal_in_a_later_check_applies_nothing() -> None:
    log: list[str] = []

    with pytest.raises(RefusalError):
        run_steps([logging_step("a"), logging_step("b", refuse=True), logging_step("c")], log)

    assert log == ["check a", "check b"]


def test_a_failing_apply_stops_the_ones_after_it() -> None:
    log: list[str] = []

    with pytest.raises(CommandFailedError):
        run_steps([logging_step("a", fail=True), logging_step("b")], log)

    assert log == ["check a", "check b", "apply a"]


def test_a_step_may_have_only_a_check_or_only_an_apply() -> None:
    log: list[str] = []
    steps: list[Step[list[str]]] = [
        Step("checked early", check=lambda log: log.append("check")),
        logging_step("a"),
        Step("written late", apply=lambda log: log.append("apply")),
    ]

    run_steps(steps, log)

    assert log == ["check", "check a", "apply a", "apply"]


def test_a_bad_settings_file_is_refused_naming_its_key(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    (tmp_path / ".workbench.toml").write_text('[caliper.repo]\nowner = "octocat"\n')

    reply = execute(["status", "1"], tmp_path)

    assert reply["ok"] is False
    assert reply["error"] == "bad_settings"
    assert reply["field"] == "caliper.repo.project"


def test_a_bad_argument_is_refused_before_the_settings_are_read(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    (tmp_path / ".workbench.toml").write_text("")

    reply = execute(["status", "abc"], tmp_path)

    assert reply["error"] == "usage"


# issue-link, run as GitHub runs it, with bash -e, against a gh that applies --jq with jq

HERE, THERE = "https://github.com/o/r/issues", "https://github.com/o/other/issues"
needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="the fake gh runs --jq through jq")


def run_issue_link(
    tmp: Path, closes: dict[int, list[str]], closed_pr: int = 0, issue_state: str = "OPEN", **event: str
) -> subprocess.CompletedProcess[str]:
    """Run the workflow's one step on a repo o/r whose PRs, all open but closed_pr, close the issues named by URL."""
    workflow = (FILES / "workflows" / "issue-link.yml").read_text()
    [script] = re.findall(r"^        run: \|\n((?:          .*\n|\n)+)", workflow, re.MULTILINE)
    [variables] = re.findall(r"^    env:\n((?:      .*\n)+)", workflow, re.MULTILINE)
    pr = "github.event.pull_request"
    github_gives = {
        "github.token": "t", "github.server_url": "https://github.com", "github.repository": "o/r",
        "github.actor": "whoever-acted-last", f"{pr}.number": "5", f"{pr}.head.ref": event.get("BRANCH", "12-work"),
        f"{pr}.user.login": event.get("AUTHOR", "ann"), f"{pr}.head.repo.full_name": event.get("HEAD_REPO", "o/r"),
    }  # fmt: skip
    prs = [
        {
            "number": n,
            "closingIssuesReferences": [{"number": int(u.rsplit("/", 1)[1]), "url": u} for u in urls],
        }
        for n, urls in closes.items()
    ]
    (tmp / "list-all.json").write_text(json.dumps(prs))
    (tmp / "list-open.json").write_text(json.dumps([p for p in prs if p["number"] != closed_pr]))
    for pr in prs:
        (tmp / f"view-{pr['number']}.json").write_text(json.dumps(pr))
    gh = tmp / "gh"
    gh.write_text(
        f'#!/bin/bash\ncd "{tmp}"\nfilter="${{@: -1}}"\ncase "$1 $2" in\n"pr view") jq -r "$filter" "view-$3.json" ;;\n'
        '"pr list") [[ $* =~ --state\\ ([a-z]+) ]]; list="list-${BASH_REMATCH[1]:-open}.json"\n'
        # As gh does, it lists 30 when no limit is given.
        '[[ $* =~ --limit\\ ([0-9]+) ]]; jq ".[:${BASH_REMATCH[1]:-30}]" "$list" | jq -r "$filter" ;;\n'
        f'"issue view") [[ $3 == 12 ]] && echo {issue_state} ;;\n*) exit 9 ;;\nesac\n'
    )
    gh.chmod(0o755)
    env = {
        "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}",
        **{
            name: re.sub(r"\$\{\{ (.+?) \}\}", lambda m: github_gives[m[1]], value)
            for name, value in re.findall(r"^ +([A-Z_]+): (.+)$", variables, re.MULTILINE)
        },
    }
    return subprocess.run(
        ["bash", "-e", "-c", textwrap.dedent(script)], env=env, capture_output=True, text=True, check=False
    )


@needs_jq
@pytest.mark.parametrize(
    ("closes", "says"),
    [
        ({5: [f"{HERE}/12"]}, None),
        ({5: [f"{THERE}/12", f"{HERE}/12"], 6: [f"{HERE}/13"]}, None),
        ({5: [f"{HERE}/12"], 6: [f"{THERE}/12"]}, None),  # another PR, on another repo's 12
        ({5: [f"{THERE}/12"]}, "PR is not linked to issue #12"),
        ({5: [f"{HERE}/121"]}, "PR is not linked to issue #12"),
        ({5: [f"{HERE}/12"], 6: [f"{HERE}/12"]}, "issue #12 already has open PR #6"),
    ],
)
def test_issue_link_counts_only_the_issues_of_this_repo(
    tmp_path: Path, closes: dict[int, list[str]], says: str | None
) -> None:
    proc = run_issue_link(tmp_path, closes, PR="5", BRANCH="12-work")

    assert (proc.returncode == 0) == (says is None), proc.stdout + proc.stderr
    assert (says or "is its only open PR") in proc.stdout


@needs_jq
@pytest.mark.parametrize("branch", ["work", "work-12", "12", "12_work", "12-Work", "fix-12-work", "ann/12-work"])
def test_issue_link_refuses_a_branch_not_named_after_its_issue(tmp_path: Path, branch: str) -> None:
    proc = run_issue_link(tmp_path, {5: [f"{HERE}/12"]}, BRANCH=branch)

    assert proc.returncode == 1
    assert f"branch {branch} is not <issue#>-<slug>" in proc.stdout


@needs_jq
@pytest.mark.parametrize(("branch", "passes"), [("12-add-tests-2", True), ("12-add_tests", False), ("12-a/b", False)])
def test_issue_link_reads_the_whole_slug(tmp_path: Path, branch: str, passes: bool) -> None:
    proc = run_issue_link(tmp_path, {5: [f"{HERE}/12"]}, BRANCH=branch)

    assert (proc.returncode == 0) == passes, proc.stdout + proc.stderr


@needs_jq
def test_issue_link_refuses_a_closed_issue(tmp_path: Path) -> None:
    proc = run_issue_link(tmp_path, {5: [f"{HERE}/12"]}, issue_state="CLOSED")

    assert proc.returncode == 1
    assert "issue #12 is not open" in proc.stdout


@needs_jq
def test_issue_link_counts_another_open_pr_whatever_else_it_closes_and_no_closed_one(tmp_path: Path) -> None:
    closes = {5: [f"{HERE}/12"], 6: [f"{HERE}/13", f"{HERE}/12"]}

    assert "issue #12 already has open PR #6" in run_issue_link(tmp_path, closes).stdout
    assert run_issue_link(tmp_path, closes, closed_pr=6).returncode == 0


@needs_jq
def test_issue_link_finds_the_other_open_pr_among_many(tmp_path: Path) -> None:
    others = {n: [f"{HERE}/{n}"] for n in range(20, 60)}

    proc = run_issue_link(tmp_path, {5: [f"{HERE}/12"], **others, 6: [f"{HERE}/12"]})

    assert "issue #12 already has open PR #6" in proc.stdout


@needs_jq
def test_issue_link_asks_an_issue_of_dependabots_pr_from_a_branch_of_another_name(tmp_path: Path) -> None:
    assert run_issue_link(tmp_path, {5: []}, AUTHOR="dependabot[bot]", BRANCH="uv/dependabot/ruff").returncode == 1


@needs_jq
@pytest.mark.parametrize(
    ("author", "head_repo", "passes"),
    [("dependabot[bot]", "o/r", True), ("ann", "o/r", False), ("dependabot[bot]", "ann/r", False)],
)
def test_issue_link_passes_only_dependabots_own_pr_with_no_issue(
    tmp_path: Path, author: str, head_repo: str, passes: bool
) -> None:
    proc = run_issue_link(tmp_path, {5: []}, AUTHOR=author, HEAD_REPO=head_repo, BRANCH="dependabot/uv/ruff-1.2")

    assert (proc.returncode == 0) == passes, proc.stdout + proc.stderr


@pytest.mark.parametrize("name", ["issue-link", "commit-format"])
def test_a_required_check_of_a_pr_runs_as_it_is_on_main_at_every_change_of_the_pr(name: str) -> None:
    workflow = (FILES / "workflows" / f"{name}.yml").read_text()

    [(event, types)] = re.findall(r"^on:\n  (\w+):\n    types: \[(.+)\]\npermissions:", workflow, re.MULTILINE)
    assert event == "pull_request_target"  # the workflow file and a plain checkout are main's
    assert set(types.split(", ")) == {"opened", "reopened", "synchronize", "edited"}
    # The two ways to the PR's own code: a checkout told which ref to take, and gh's or git's.
    assert not re.search(r"^ +(ref|repository): |gh pr checkout|git (fetch|checkout|clone)", workflow, re.MULTILINE)


# pr-labels, run the same way


@needs_jq
@pytest.mark.parametrize(
    ("files", "flag"),
    [
        ([{"filename": "README.md"}, {"filename": ".claude/rules/code.md"}], "--add-label"),
        ([{"filename": "docs/code.md", "previous_filename": ".claude/rules/code.md"}], "--add-label"),  # moved out
        ([{"filename": "docs/.claude/rules/code.md"}, {"filename": ".claude/settings.json"}], "--remove-label"),
    ],
)
def test_pr_labels_follows_whether_a_rule_is_edited(tmp_path: Path, files: list[dict[str, str]], flag: str) -> None:
    workflow = (FILES / "workflows" / "pr-labels.yml").read_text()
    [script] = re.findall(r"^        run: \|\n((?:          .*\n|\n)+)", workflow, re.MULTILINE)
    (tmp_path / "files.json").write_text(json.dumps(files))
    gh = tmp_path / "gh"
    gh.write_text(
        f'#!/bin/bash\ncd "{tmp_path}"\ncase "$1" in\n'
        # Without --paginate gh gives the first page alone: here one file.
        'api) [[ " $* " == *" --paginate "* ]] && page=. || page=".[:1]"; jq "$page" files.json | jq -r "${@: -1}" ;;\n'
        '*) echo "$*" >>calls ;;\nesac\n'
    )
    gh.chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "GH_REPO": "o/r", "PR": "5"}

    subprocess.run(["bash", "-e", "-c", textwrap.dedent(script)], env=env, check=True)

    assert (tmp_path / "calls").read_text() == f"pr edit 5 {flag} pr:contract-change\n"


def test_pr_labels_runs_when_a_pr_opens_or_reopens_and_on_each_push() -> None:
    workflow = (FILES / "workflows" / "pr-labels.yml").read_text()
    assert re.findall(r"^on:\n  pull_request:\n    types: \[(.*)\]\n\n", workflow, re.MULTILINE) == [
        "opened, reopened, synchronize"
    ]


@needs_jq
def test_outsider_forms_takes_a_member_with_no_permission_for_an_outsider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = fake_gh(tmp_path, monkeypatch, {"collaborators/ann/permission": "none", "issue ": ""})
    event = {"GH_REPO": "o/r", "NUMBER": "7", "LABELS": '["ask"]', "AUTHOR": "ann", "ASSOCIATION": "MEMBER"}

    script = step_script("outsider-forms.yml", "label as a proposal, close, comment")
    subprocess.run(["bash", "-e", "-c", script], env={**os.environ, **event}, stdin=subprocess.DEVNULL, check=True)

    calls = [json.loads(line)[0] for line in log.read_text().splitlines()]
    assert [argv[:3] for argv in calls[1:]] == [["issue", verb, "7"] for verb in ("edit", "close", "comment")]
