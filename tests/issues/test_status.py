import pytest

from caliper.issues import claims
from tests.support import (
    World,
    as_session,
    git,
    held_by_s1,
    started,
    two_closed_branches,
)


# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")


def test_status_reports_the_claim_and_each_branch_as_it_is_now(world: World) -> None:
    pr = world.open_pr(started(world))

    result = world.run("status", "7")

    assert result == {
        "ok": True,
        "issue": 7,
        "state": "OPEN",
        "state_reason": "",
        "claim": {
            "session": "s-1",
            "since": result["claim"]["since"],
            "finished": None,
            "yours": True,
        },
        "branches": [
            {
                "branch": "7-work",
                "worktree": str(world.worktree("7-work")),
                "pr": {"number": pr.number, "state": "OPEN"},
            }
        ],
    }


def test_an_open_pr_is_reported_while_the_branch_here_is_behind_it(world: World) -> None:
    pr = world.open_pr(started(world))
    git(world.worktree("7-work"), "reset", "-q", "--hard", "HEAD~1")  # as when the PR's head was pushed from elsewhere

    [branch] = world.run("status", "7")["branches"]
    assert branch["pr"] == {"number": pr.number, "state": "OPEN"}


def test_status_says_whose_claim_it_is(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    as_session(monkeypatch, "s-2")

    assert world.run("status", "7")["claim"]["yours"] is False


def test_status_of_an_issue_never_started(world: World) -> None:
    result = world.run("status", "8")

    assert (result["claim"], result["branches"]) == (None, [])


def test_status_and_list_report_every_branch_also_one_only_on_origin(world: World) -> None:
    two_closed_branches(world)

    reports = [world.run("status", "7")["branches"], world.run("list")["issues"][0]["branches"]]

    for branches in reports:
        assert [(b["branch"], b["worktree"] is None, b["pr"]["number"]) for b in branches] == [
            ("7-a", False, 100),
            ("7-b", True, 200),
        ]


# list


def test_list_reports_each_open_issue_with_a_claim_or_a_branch(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    # GitHub's order is not the issues' numbers: list sorts them.
    world.gh.issues = {11: ("CLOSED", "COMPLETED"), 10: ("OPEN", ""), 9: ("OPEN", ""), **world.gh.issues}
    world.gh.titles[8] = "branch only"
    held_by_s1(world, monkeypatch, 9)  # this session is s-2
    as_session(monkeypatch, "s-1")
    assert world.run("start", "7", "work")["ok"]
    pr = world.open_pr("7-work")
    as_session(monkeypatch, "s-2")
    git(world.main, "branch", "8-before-claims")
    git(world.main, "branch", "11-closed-issue")

    result = world.run("list")

    assert result == {
        "ok": True,
        "issues": [
            {
                "issue": 7,
                "title": "issue 7",
                "claim": result["issues"][0]["claim"],
                "branches": [
                    {
                        "branch": "7-work",
                        "worktree": str(world.worktree("7-work")),
                        "pr": {"number": pr.number, "state": "OPEN"},
                    }
                ],
            },
            {
                "issue": 8,
                "title": "branch only",
                "claim": None,
                "branches": [{"branch": "8-before-claims", "worktree": None, "pr": None}],
            },
            {
                "issue": 9,
                "title": "issue 9",
                "claim": result["issues"][2]["claim"],
                "branches": [{"branch": "9-work", "worktree": str(world.worktree("9-work")), "pr": None}],
            },
        ],
    }
    for entry in (result["issues"][0], result["issues"][2]):
        assert entry["claim"] == {
            "session": "s-1",
            "since": entry["claim"]["since"],
            "finished": None,
            "yours": False,
        }


def test_list_reads_every_claim_in_one_call(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_s1(world, monkeypatch, 7)
    held_by_s1(world, monkeypatch, 8)
    world.gh.calls.clear()
    world.gh.comment_reads.clear()

    assert len(world.run("list")["issues"]) == 2
    assert world.gh.calls == ["open issues with comments"]
    assert world.gh.comment_reads == []


def test_list_counts_a_claim_whose_branch_is_gone(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.gh.add_comment(7, claims.Claim("s-1", "2026-11-01T00:00:00Z").render())

    [entry] = world.run("list")["issues"]

    assert (entry["issue"], entry["claim"]["session"], entry["branches"]) == (7, "s-1", [])


def test_list_leaves_out_an_issue_whose_claim_is_finished(world: World) -> None:
    world.gh.add_comment(7, claims.Claim("s-1", "2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z").render())

    assert world.run("list") == {"ok": True, "issues": []}


def test_list_refuses_a_claim_comment_it_cannot_read(world: World) -> None:
    world.gh.add_comment(7, f"{claims.CLAIM_MARK}{{}} -->")

    result = world.run("list")

    assert result["error"] == "bad_claim"
    assert "#7" in result["message"]
