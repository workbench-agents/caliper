import shutil

import pytest

from caliper.core.reply import CommandFailedError
from caliper.issues import claims, worktrees
from caliper.issues.github import PR
from caliper.issues.worktrees import branch_pr
from tests.support import (
    FakePR,
    World,
    git,
    piece_merged,
    split,
    started,
)


# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")


def test_start_refuses_branch_moved_since_its_pr_closed(world: World) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"
    world.push_commit("7-work")

    result = world.run("start", "7", "work")

    assert result["error"] == "branch_moved"
    assert "commits since PR #100" in result["message"]
    assert "removed" not in result
    assert world.worktree("7-work").exists()


def test_a_reused_branch_name_is_not_taken_for_its_old_pr(world: World) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"
    assert world.run("start", "7", "work")["ok"]  # 7-work again, fresh from main

    assert world.run("start", "7", "other")["error"] == "branch_without_pr"
    assert world.run("finish", "7", "--not-planned")["error"] == "branch_without_pr"
    world.open_pr("7-work")
    assert world.run("finish", "7", "--not-planned")["error"] == "open_pr"


@pytest.mark.parametrize("push", [False, True])
def test_a_reused_branch_name_is_not_taken_for_its_old_pr_when_it_is_in_one_place(world: World, push: bool) -> None:
    world.open_pr(started(world)).state = "CLOSED"
    assert world.run("finish", "7", "--not-planned")["ok"]
    # 7-work again, only on origin or only here.
    git(world.main, *(["push", "-q", "origin", "main:refs/heads/7-work"] if push else ["branch", "7-work"]))

    assert world.run("status", "7")["branches"] == [{"branch": "7-work", "worktree": None, "pr": None}]


@pytest.mark.parametrize("how", ["merge", "squash"])
def test_a_branch_cut_after_a_merge_is_not_taken_for_the_merged_pr(world: World, how: str) -> None:
    world.merge(world.open_pr(started(world)), how)
    world.gh.issues[7] = ("OPEN", "REOPENED")
    assert world.run("start", "7", "work")["ok"]  # 7-work again, from the new main

    assert world.run("start", "7", "other")["error"] == "branch_without_pr"
    world.push_commit("7-work")
    assert world.run("finish", "7", "--not-planned")["error"] == "branch_without_pr"


def test_commits_only_origin_has_keep_the_branch(world: World) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"
    world.push_commit("7-work")
    git(world.worktree("7-work"), "reset", "-q", "--hard", pr.head)  # as when the commit was pushed from elsewhere

    for command in (("start", "7", "other"), ("finish", "7", "--not-planned")):
        result = world.run(*command)

        assert result["error"] == "branch_moved"
        assert "refs/remotes/origin/7-work has commits since PR #100" in result["message"]
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])


def test_commits_after_a_merge_keep_the_branch(world: World) -> None:
    world.merge(world.open_pr(started(world)))
    wt = world.worktree("7-work")
    (wt / "more.txt").write_text("after the merge\n")
    git(wt, "add", "more.txt")
    git(wt, "commit", "-q", "-m", "more")

    result = world.run("finish", "7")

    assert result["error"] == "branch_moved"
    assert wt.exists()


def test_finish_refuses_locked_worktree_before_deleting(world: World) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"
    git(world.main, "worktree", "lock", str(world.worktree("7-work")))

    result = world.run("finish", "7", "--not-planned")

    assert result["error"] == "locked_worktree"
    assert "removed" not in result
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])


def test_finish_refuses_a_worktree_deleted_by_hand(world: World) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"
    shutil.rmtree(world.worktree("7-work"))

    result = world.run("finish", "7", "--not-planned")

    assert result["error"] == "missing_worktree"
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])


def test_finish_refuses_a_branch_checked_out_in_the_main_checkout(world: World) -> None:
    first = world.open_pr(started(world, "a"))
    first.state = "CLOSED"
    git(world.main, "switch", "-q", "-c", "7-b")  # sorts after 7-a
    git(world.main, "push", "-q", "origin", "7-b")
    head = git(world.main, "rev-parse", "HEAD")
    world.gh.prs.append(FakePR(200, "7-b", "CLOSED", head, 7))

    result = world.run("finish", "7", "--not-planned")

    assert result["error"] == "checked_out_in_main"
    assert world.branches() == (["7-a", "7-b", "main"], ["7-a", "7-b", "main"])


def test_start_refuses_dirty_worktree_of_closed_pr_before_deleting(
    world: World,
) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"
    (world.worktree("7-work") / "scratch").write_text("unsaved")

    assert world.run("start", "7", "work")["error"] == "dirty_worktree"
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])


def test_an_untracked_file_keeps_a_worktree_where_git_is_set_to_hide_it(world: World) -> None:
    world.open_pr(started(world)).state = "CLOSED"
    git(world.main, "config", "status.showUntrackedFiles", "no")
    scratch = world.worktree("7-work") / "scratch"
    scratch.write_text("unsaved")

    assert world.run("start", "7", "work")["error"] == "dirty_worktree"
    assert scratch.read_text() == "unsaved"


def test_start_ignores_branches_of_other_issues(world: World) -> None:
    started(world)

    assert world.run("start", "8", "work")["ok"]


def test_an_issue_s_branches_are_named_its_number_a_dash_and_a_slug(world: World) -> None:
    world.gh.issues[70] = ("OPEN", "")
    for b in ("7-a", "7-b/c", "007-x", "70-x"):
        git(world.main, "branch", b)

    assert [b["branch"] for b in world.run("status", "7")["branches"]] == ["7-a"]
    assert [(e["issue"], [b["branch"] for b in e["branches"]]) for e in world.run("list")["issues"]] == [
        (7, ["7-a"]),
        (70, ["70-x"]),
    ]


def test_finish_counts_a_remote_branch_github_deleted_after_the_fetch_as_gone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = world.open_pr(started(world))
    world.merge(pr)
    git(world.origin, "branch", pr.branch, pr.head)  # GitHub has not deleted it yet
    real_issue_branches = worktrees.Repo.issue_branches

    def then_github_deletes_it(self: worktrees.Repo, n: int) -> list[str]:
        found = real_issue_branches(self, n)
        git(world.origin, "branch", "-D", pr.branch)
        return found

    monkeypatch.setattr(worktrees.Repo, "issue_branches", then_github_deletes_it)
    result = world.run("finish", "7")

    assert result["ok"], result
    assert result["removed"] == [
        {
            "branch": "7-work",
            "worktree": str(world.worktree("7-work")),
            "local": "deleted",
            "remote": "already gone",
        }
    ]
    assert not git(world.main, "for-each-ref", "refs/remotes/origin/7-work")
    found = claims.find_claim(world.gh, 7)  # the rest of finish ran
    assert found is not None
    assert found[1].finished is not None


def test_the_head_reported_for_a_split_issue_is_the_local_one(world: World) -> None:
    started(world)
    wt = world.worktree("7-work")
    (wt / "draft.txt").write_text("never pushed\n")
    git(wt, "add", "draft.txt")
    git(wt, "commit", "-q", "-m", "draft")
    split(world, 7, [71])
    piece_merged(world, 71)

    result = world.run("finish", "71")

    gone = result["removed"][1]
    assert git(world.main, "show", "-s", "--format=%s", gone["head"]) == "draft"
    assert gone["remote_head"] == git(world.main, "rev-parse", "main~1")  # where start created the branch


def test_the_head_of_a_split_issue_s_branch_that_is_only_on_origin_is_reported(world: World) -> None:
    git(world.main, "push", "-q", "origin", "main:refs/heads/7-work")
    split(world, 7, [71])
    piece_merged(world, 71)

    result = world.run("finish", "71")

    # The branch was made before the piece was merged into main.
    head = git(world.main, "rev-parse", "origin/main~1")
    assert result["removed"][1] == {"branch": "7-work", "remote": "deleted", "head": head}


@pytest.mark.parametrize(
    ("failing", "removed"),
    [
        (("worktree", "remove"), None),
        (("branch", "-q", "-D"), {"worktree"}),
        (("push", "-q", "origin", "--delete"), {"worktree", "local"}),
    ],
)
def test_a_failed_removal_reports_only_what_was_deleted(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    failing: tuple[str, ...],
    removed: set[str] | None,
) -> None:
    pr = world.open_pr(started(world))
    pr.state = "CLOSED"
    real_git = worktrees.Repo.git

    def git_failing(self: worktrees.Repo, *args: str) -> str:
        if args[: len(failing)] == failing:
            raise CommandFailedError(["git", *args], "failed")
        return real_git(self, *args)

    monkeypatch.setattr(worktrees.Repo, "git", git_failing)
    result = world.run("finish", "7", "--not-planned")

    assert result["error"] == "command_failed"
    if removed is None:
        assert "removed" not in result
    else:
        assert len(result["removed"]) == 1
        assert set(result["removed"][0]) - {"branch"} == removed


def test_branch_pr_prefers_open_then_latest() -> None:
    closed, merged, opened = (
        PR(1, "CLOSED", "a"),
        PR(3, "MERGED", "c"),
        PR(2, "OPEN", "b"),
    )
    assert branch_pr([]) is None
    assert branch_pr([closed, merged, opened]) == opened
    assert branch_pr([closed, merged]) == merged
