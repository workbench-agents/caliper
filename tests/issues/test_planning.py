import pytest

from caliper.issues.github import Issue
from tests.support import (
    MAY_WRITE,
    READ_ONLY,
    World,
    git,
    held_by_s1,
    plan,
    split,
    started,
)


# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")


def only(world: World, *open_issues: int) -> None:
    """Close every other issue, so nothing outside the phases is left to name."""
    for n in world.gh.issues:
        if n not in open_issues:
            world.gh.issues[n] = ("CLOSED", "COMPLETED")


def test_next_is_the_first_open_sub_issue_of_the_lowest_open_phase(world: World) -> None:
    plan(world, 20, "Phase 2: later", [21])
    plan(world, 30, "Phase 1: first", [31, 7, 8])
    plan(world, 10, "Phase 0: done", [11])
    world.gh.issues[10] = world.gh.issues[11] = world.gh.issues[31] = ("CLOSED", "COMPLETED")

    result = world.run("next")

    assert result == {
        "ok": True,
        "next": {"number": 7, "title": "issue 7", "from": "phase"},
        "phase": {"number": 30, "title": "Phase 1: first"},
        "skipped": [],
        "unphased": [],
        "triage": [],
    }


def test_next_skips_a_sub_issue_with_an_open_blocker(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    world.gh.blocked_by[7] = [12, 8, 13]
    world.gh.issues[12] = ("CLOSED", "COMPLETED")
    world.gh.issues[13] = ("OPEN", "")

    result = world.run("next")

    assert result["skipped"] == [{"issue": 7, "title": "issue 7", "reason": "blocked", "blockers": [8, 13]}]
    assert result["next"]["number"] == 8


def test_next_skips_an_issue_another_session_holds_and_writes_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    held_by_s1(world, monkeypatch)
    before = (world.branches(), world.gh.bodies(7), dict(world.gh.status), list(world.gh.calls))

    result = world.run("next")

    [skip] = result["skipped"]
    assert (skip["issue"], skip["reason"], skip["claim"]["session"]) == (7, "held", "s-1")
    assert skip["branches"] == [{"branch": "7-work", "worktree": str(world.worktree("7-work")), "pr": None}]
    assert result["next"]["number"] == 8
    assert (world.branches(), world.gh.bodies(7), world.gh.status, world.gh.calls) == before


def test_next_takes_a_branch_without_a_claim_as_held(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    git(world.main, "branch", "7-before-claims")

    result = world.run("next")

    [skip] = result["skipped"]
    assert (skip["reason"], skip["claim"], skip["branches"][0]["branch"]) == ("held", None, "7-before-claims")
    assert result["next"]["number"] == 8


def test_next_returns_the_issue_this_session_holds(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    started(world)

    assert world.run("next")["next"]["number"] == 7


def test_next_never_names_an_issue_of_a_later_phase(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    plan(world, 40, "Phase 2: later", [41])
    world.gh.blocked_by[8] = [7]
    held_by_s1(world, monkeypatch)

    result = world.run("next")

    assert result["phase"]["number"] == 30
    assert result["next"] is None
    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(7, "held"), (8, "blocked")]


def test_when_every_sub_issue_is_blocked_their_blockers_from_outside_the_phase_come_first(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    world.gh.blocked_by |= {7: [12], 8: [7, 12, 13], 12: [14]}
    for n in (12, 13, 14):
        world.gh.issues[n] = ("OPEN", "")

    result = world.run("next")

    assert [(s["issue"], s.get("blockers")) for s in result["skipped"]] == [(7, [12]), (8, [7, 12, 13]), (12, [14])]
    assert result["next"] == {"number": 13, "title": "issue 13", "from": "phase"}


def test_a_blockers_own_blockers_are_not_followed(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    world.gh.blocked_by |= {7: [12], 12: [14]}
    world.gh.issues[12] = world.gh.issues[14] = ("OPEN", "")
    world.gh.authors[14] = "NONE"  # in triage: not named from outside the phase either
    only(world, 30, 7, 12, 14)

    result = world.run("next")

    assert result["next"] is None
    assert [s["issue"] for s in result["skipped"]] == [7, 12]


def test_a_phase_with_no_open_sub_issue_is_passed_over_and_says_what_to_do(world: World) -> None:
    plan(world, 30, "Phase 1: done", [31])
    plan(world, 40, "Phase 2: to plan", [])
    plan(world, 50, "Phase 3: now", [7])
    world.gh.issues[31] = ("CLOSED", "COMPLETED")

    result = world.run("next")

    assert (result["phase"]["number"], result["next"]["number"]) == (50, 7)
    assert result["skipped"] == [
        {
            "issue": 30,
            "title": "Phase 1: done",
            "reason": "no_open_sub_issues",
            "hint": "caliper issue finish 30",
        },
        {
            "issue": 40,
            "title": "Phase 2: to plan",
            "reason": "no_open_sub_issues",
            "hint": "plan it: caliper issue place <n> --phase 40",
        },
    ]


def test_next_takes_the_phases_by_number_and_their_issues_in_the_order_they_were_put(world: World) -> None:
    plan(world, 30, "Phase 10: later", [7])
    plan(world, 40, "Phase 2: first", [41, 8])

    result = world.run("next")

    assert (result["phase"]["number"], result["next"]["number"]) == (40, 41)


# next: the issues outside any phase


def test_with_no_phase_next_is_the_first_issue_by_priority_then_number(world: World) -> None:
    for n in (9, 10, 11):
        world.gh.issues[n] = ("OPEN", "")
    world.gh.priorities = {8: "P2", 9: "P1", 10: "P1", 11: "P2"}  # 7 has none

    result = world.run("next")

    assert (result["phase"], result["next"]) == (None, {"number": 9, "title": "issue 9", "from": "unphased"})
    assert [(i["issue"], i["priority"]) for i in result["unphased"]] == [
        (9, "P1"), (10, "P1"), (8, "P2"), (11, "P2"), (7, None),
    ]  # fmt: skip


def test_with_no_phase_an_issue_that_is_not_free_is_passed_over_for_the_next(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    held_by_s1(world, monkeypatch)

    result = world.run("next")

    assert result["next"] == {"number": 8, "title": "issue 8", "from": "unphased"}
    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(7, "held")]


def test_a_free_issue_of_a_phase_comes_before_one_outside_of_a_higher_priority(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    world.gh.priorities = {7: "P2", 8: "P1"}

    result = world.run("next")

    assert result["next"] == {"number": 7, "title": "issue 7", "from": "phase"}
    assert result["unphased"] == [{"issue": 8, "title": "issue 8", "priority": "P1"}]


def test_when_nothing_in_the_phase_is_free_an_issue_outside_is_named(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan(world, 30, "Phase 1: first", [7])
    held_by_s1(world, monkeypatch)

    result = world.run("next")

    assert (result["phase"]["number"], result["next"]["number"], result["next"]["from"]) == (30, 8, "unphased")
    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(7, "held")]


def test_a_phase_with_nothing_open_does_not_stop_the_issues_outside(world: World) -> None:
    plan(world, 30, "Phase 1: to plan", [])

    result = world.run("next")

    assert (result["phase"], result["next"]["number"], result["next"]["from"]) == (None, 7, "unphased")


def test_an_issue_of_a_later_phase_is_not_named_for_what_it_blocks_outside(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan(world, 30, "Phase 1: first", [7])
    plan(world, 40, "Phase 2: later", [41])
    held_by_s1(world, monkeypatch)
    world.gh.blocked_by[8] = [41]

    assert world.run("next")["next"] is None


def test_a_split_issue_outside_any_phase_stands_for_its_pieces(world: World) -> None:
    split(world, 7, [71, 72])

    result = world.run("next")

    assert result["next"]["number"] == 71
    assert [i["issue"] for i in result["unphased"]] == [7, 8]


def test_an_issue_whose_phase_was_closed_is_outside_any(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    only(world, 7)

    result = world.run("next")

    assert (result["next"]["number"], [i["issue"] for i in result["unphased"]]) == (7, [7])


def test_with_no_open_issue_next_is_null(world: World) -> None:
    only(world)

    assert world.run("next") == {
        "ok": True, "next": None, "phase": None, "skipped": [], "unphased": [], "triage": [],
    }  # fmt: skip


# next: the urgent issues


def test_a_p0_comes_before_the_phases_wherever_it_is(world: World) -> None:
    plan(world, 30, "Phase 1: first", [31])
    plan(world, 40, "Phase 2: later", [41])
    world.gh.priorities = {8: "P0", 41: "P0"}

    assert world.run("next")["next"] == {"number": 8, "title": "issue 8", "from": "urgent"}
    world.gh.issues[8] = ("CLOSED", "COMPLETED")
    result = world.run("next")
    assert (result["next"]["number"], result["next"]["from"], result["phase"]) == (41, "urgent", None)


def test_a_p0_of_a_later_phase_does_not_wait_for_the_phases_before(world: World) -> None:
    plan(world, 30, "Phase 1: first", [31])
    plan(world, 40, "Phase 2: later", [41])
    world.gh.blocked_by[40] = [30]  # a link someone set by hand
    world.gh.priorities = {41: "P0"}

    assert world.run("next")["next"] == {"number": 41, "title": "issue 41", "from": "urgent"}


def test_p0s_go_by_number(world: World) -> None:
    world.gh.issues = {8: ("OPEN", ""), 7: ("OPEN", "")}
    world.gh.priorities = {7: "P0", 8: "P0"}

    assert world.run("next")["next"]["number"] == 7


def test_a_held_p0_is_named_once_and_the_phase_goes_on(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    world.gh.priorities = {7: "P0"}
    held_by_s1(world, monkeypatch)

    result = world.run("next")

    assert (result["next"]["number"], result["next"]["from"]) == (8, "phase")
    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(7, "held")]


def test_what_blocks_a_p0_is_urgent_too(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    world.gh.priorities = {8: "P0"}
    world.gh.blocked_by[8] = [12]
    world.gh.issues[12] = ("OPEN", "")

    assert world.run("next")["next"] == {"number": 12, "title": "issue 12", "from": "urgent"}


def test_a_p0_piece_of_a_blocked_issue_waits_for_what_blocks_that_issue(world: World) -> None:
    split(world, 7, [71])
    world.gh.priorities = {71: "P0"}
    world.gh.blocked_by[7] = [8]

    result = world.run("next")

    assert (result["next"]["number"], result["next"]["from"]) == (8, "urgent")
    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(7, "blocked")]


def test_a_p0_waits_with_the_highest_blocked_issue_it_is_a_piece_of(world: World) -> None:
    split(world, 7, [71])
    split(world, 71, [72])
    world.gh.priorities = {72: "P0"}
    world.gh.blocked_by |= {7: [8], 71: [9]}
    world.gh.issues[9] = ("OPEN", "")

    result = world.run("next")

    assert (result["next"]["number"], [s["issue"] for s in result["skipped"]]) == (8, [7])


def test_a_p0_piece_does_not_wait_for_a_closed_blocker(world: World) -> None:
    split(world, 7, [70, 71])
    world.gh.priorities = {71: "P0"}
    world.gh.blocked_by[7] = [9]
    world.gh.issues[9] = ("CLOSED", "COMPLETED")

    assert world.run("next")["next"]["number"] == 71


def test_a_blocker_that_is_a_piece_of_a_blocked_issue_waits_with_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    held_by_s1(world, monkeypatch)
    world.gh.issues[50] = ("OPEN", "")
    split(world, 50, [51])
    world.gh.priorities = {8: "P0"}
    world.gh.blocked_by |= {8: [51], 50: [7]}

    result = world.run("next")

    assert result["next"] is None
    assert {s["issue"]: s["reason"] for s in result["skipped"]} == {8: "blocked", 50: "blocked", 7: "held"}


# next: what outsiders file


@pytest.mark.parametrize("blocked", ["P0", "phase", "unphased"])
def test_an_outsiders_phase_that_blocks_ours_is_never_named(world: World, blocked: str) -> None:
    outsiders_phase(world, 40, "Phase 1: mine")
    split(world, 40, [41])
    world.gh.authors[41] = "NONE"
    world.gh.blocked_by[7] = [40]
    if blocked == "P0":
        world.gh.priorities = {7: "P0"}
    if blocked == "phase":
        plan(world, 30, "Phase 1: first", [7])
    only(world, 7, 30, 40, 41)

    result = world.run("next")

    assert result["next"] is None
    assert [i["issue"] for i in result["triage"]] == [41]


def test_our_p0_does_not_wait_for_what_blocks_an_outsiders_issue_it_is_under(world: World) -> None:
    split(world, 7, [71])
    world.gh.authors[7] = "NONE"
    world.gh.priorities = {71: "P0"}
    world.gh.blocked_by[7] = [8]

    assert world.run("next")["next"] == {"number": 71, "title": "issue 71", "from": "urgent"}


def test_an_outsiders_issue_is_taken_in_at_any_depth(world: World) -> None:
    split(world, 7, [71])
    split(world, 71, [72])
    world.gh.authors |= {71: "NONE", 72: "NONE"}

    result = world.run("next")

    assert (result["next"]["number"], result["triage"]) == (72, [])


def test_an_outsiders_issue_is_listed_for_triage_and_never_named(world: World) -> None:
    world.gh.issues[12] = ("OPEN", "")
    world.gh.authors = {12: "NONE", 7: "CONTRIBUTOR"}
    world.gh.priorities = {12: "P0"}
    world.gh.blocked_by[8] = [12]

    result = world.run("next")

    assert result["next"] is None
    assert [(i["issue"], i["title"]) for i in result["triage"]] == [(7, "issue 7"), (12, "issue 12")]
    assert result["triage"][0]["hint"] == "to accept it, caliper issue place 7 --phase <phase>; else close it"
    assert [i["issue"] for i in result["unphased"]] == [8]


def test_an_outsiders_issue_placed_in_a_phase_is_taken_in(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    world.gh.authors[7] = "NONE"

    result = world.run("next")

    assert (result["next"]["number"], result["triage"]) == (7, [])


def test_our_issue_under_an_outsiders_is_ours(world: World) -> None:
    split(world, 7, [71])
    world.gh.authors[7] = "NONE"

    result = world.run("next")

    assert [i["issue"] for i in result["unphased"]] == [8, 71]
    assert [i["issue"] for i in result["triage"]] == [7]


# next: the phases' other cases


def test_when_one_is_held_and_one_blocked_the_blocker_from_outside_comes_first(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    held_by_s1(world, monkeypatch)
    world.gh.blocked_by[8] = [12]
    world.gh.issues[12] = ("OPEN", "")

    result = world.run("next")

    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(7, "held"), (8, "blocked")]
    assert result["next"]["number"] == 12


def test_a_blocker_that_is_a_phase_is_never_returned(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    plan(world, 40, "Phase 2: later", [41])
    world.gh.blocked_by[7] = [40]
    only(world, 30, 7, 40, 41)

    assert world.run("next")["next"] is None


def test_next_steps_into_a_split_issue_whoever_holds_the_parent(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    held_by_s1(world, monkeypatch)  # the session that split 7 is gone; its claim and branch remain
    split(world, 7, [71, 72])
    world.gh.issues[71] = ("CLOSED", "COMPLETED")

    result = world.run("next")

    assert result["next"] == {"number": 72, "title": "issue 72", "from": "phase"}
    assert result["skipped"] == []


def test_next_passes_a_split_issue_with_no_free_sub_issue(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    split(world, 7, [71, 72])
    world.gh.blocked_by[72] = [71]
    held_by_s1(world, monkeypatch, 71)

    result = world.run("next")

    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(71, "held"), (72, "blocked")]
    assert result["next"]["number"] == 8


def test_next_does_not_step_into_a_blocked_split_issue(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    split(world, 7, [71])
    world.gh.blocked_by[7] = [8]

    result = world.run("next")

    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(7, "blocked")]
    assert result["next"]["number"] == 8


def test_next_passes_a_split_issue_whose_sub_issues_are_all_closed(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    split(world, 7, [71])
    world.gh.issues[71] = ("CLOSED", "COMPLETED")

    result = world.run("next")

    assert result["skipped"] == [
        {
            "issue": 7,
            "title": "issue 7",
            "reason": "sub_issues_closed",
            "hint": "caliper issue finish 7",
        }
    ]
    assert result["next"]["number"] == 8


def test_a_sub_issues_blocker_from_outside_the_phase_comes_first(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    split(world, 7, [71, 72])
    world.gh.blocked_by |= {71: [99], 72: [71]}
    world.gh.issues[99] = ("OPEN", "")

    result = world.run("next")

    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(71, "blocked"), (72, "blocked")]
    assert result["next"]["number"] == 99


def test_a_blocker_that_is_a_piece_of_the_phase_is_not_tried_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    split(world, 7, [71])
    world.gh.blocked_by[8] = [71]
    held_by_s1(world, monkeypatch, 71)

    result = world.run("next")

    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(71, "held"), (8, "blocked")]
    assert result["next"] is None


def test_next_never_returns_a_piece_of_a_blocked_split_issue(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    split(world, 7, [71, 72])
    world.gh.blocked_by |= {7: [99], 8: [72], 72: [71]}
    world.gh.issues[99] = ("OPEN", "")
    held_by_s1(world, monkeypatch, 99)

    result = world.run("next")

    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(7, "blocked"), (8, "blocked"), (99, "held")]
    assert result["next"] is None


def test_next_refuses_two_phases_with_one_number(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    plan(world, 40, "Phase 1: also first", [8])

    result = world.run("next")

    assert result["error"] == "bad_phase_title"
    assert "#30 and #40" in result["message"]


@pytest.mark.parametrize("title", ["Phase two: later", "Old Phase 1: x"])
def test_next_refuses_a_phase_titled_otherwise(world: World, title: str) -> None:
    plan(world, 30, "Phase 1: first", [7])
    plan(world, 40, title, [8])

    result = world.run("next")

    assert result["error"] == "bad_phase_title"
    assert "#40" in result["message"]
    assert "gh issue edit 40" in result["hint"]


def outsiders_phase(world: World, n: int, title: str) -> None:
    """An issue filed through the Phase form by someone without write access: it has the label, no sub-issues."""
    plan(world, n, title, [])
    world.gh.authors[n] = "NONE"


def test_next_passes_over_a_phase_an_outsider_filed_and_reports_it(world: World) -> None:
    plan(world, 30, "Phase 1: first", [7])
    outsiders_phase(world, 40, "Phase 0: mine first")
    outsiders_phase(world, 41, "Phase 1: a second phase 1")  # would be refused as two phases with one number
    outsiders_phase(world, 42, "Make it faster")  # would be refused as titled otherwise

    result = world.run("next")

    assert (result["phase"]["number"], result["next"]["number"]) == (30, 7)
    assert [(s["issue"], s["reason"], s["author_association"]) for s in result["skipped"]] == [
        (40, "filed_by_outsider", "NONE"),
        (41, "filed_by_outsider", "NONE"),
        (42, "filed_by_outsider", "NONE"),
    ]
    assert result["skipped"][0]["hint"].endswith("gh issue edit 40 --remove-label phase")


def test_next_with_only_an_outsiders_phase_has_no_phase(world: World) -> None:
    outsiders_phase(world, 40, "Phase 1: mine")
    only(world, 40)

    result = world.run("next")

    assert (result["phase"], result["next"]) == (None, None)
    assert [s["issue"] for s in result["skipped"]] == [40]


@pytest.mark.parametrize("who", ["OWNER", *MAY_WRITE])
def test_a_phase_filed_by_someone_with_write_access_is_planned_from(world: World, who: str) -> None:
    plan(world, 30, "Phase 1: first", [7])
    world.gh.authors[30] = who

    assert world.run("next")["next"]["number"] == 7


@pytest.mark.parametrize("who", READ_ONLY)
def test_what_a_member_or_collaborator_with_read_access_filed_is_an_outsiders(world: World, who: str) -> None:
    plan(world, 30, "Phase 1: first", [7])
    world.gh.authors[30] = who
    world.gh.authors[7] = who

    result = world.run("next")

    assert result["phase"] is None
    assert [(s["issue"], s["reason"]) for s in result["skipped"]] == [(30, "filed_by_outsider")]
    assert [t["issue"] for t in result["triage"]] == [7]


THEIRS = 900  # the key in world.gh.foreign of another repo's issue 8, the number an open issue of this repo has too


def another_repos_8(world: World) -> None:
    assert world.gh.issues[8] == ("OPEN", "")
    world.gh.foreign[THEIRS] = Issue(8, "OPEN", "theirs", "other/repo")


SKIPPED = {"issue": "other/repo#8", "title": "theirs", "reason": "other_repo", "hint": "it is worked in other/repo"}


def test_next_passes_over_a_piece_in_another_repo_and_names_it(world: World) -> None:
    another_repos_8(world)
    plan(world, 30, "Phase 1: first", [7, 71])
    world.gh.subs[7] = [THEIRS]

    result = world.run("next")

    assert result["next"]["number"] == 71
    assert result["skipped"] == [SKIPPED]


def test_next_passes_over_an_issue_of_another_repo_in_a_phase(world: World) -> None:
    another_repos_8(world)
    plan(world, 30, "Phase 1: first", [71])
    world.gh.subs[30] = [THEIRS, 71]

    result = world.run("next")

    assert (result["next"]["number"], result["skipped"]) == (71, [SKIPPED])


def test_next_takes_no_blocker_of_an_issue_here_for_one_of_a_piece_in_another_repo(world: World) -> None:
    another_repos_8(world)
    plan(world, 30, "Phase 1: first", [7, 71])
    world.gh.subs[7] = [THEIRS]
    world.gh.blocked_by[8] = [71]  # this repo's 8

    result = world.run("next")

    assert (result["next"]["number"], result["skipped"]) == (71, [SKIPPED])


def test_next_names_a_blocker_in_another_repo_and_does_not_look_for_it_here(world: World) -> None:
    another_repos_8(world)
    plan(world, 30, "Phase 1: first", [7])
    world.gh.blocked_by[7] = [THEIRS]

    result = world.run("next")

    assert result["skipped"] == [
        {"issue": 7, "title": "issue 7", "reason": "blocked", "blockers": ["other/repo#8"]},
    ]
    # Issue 8 of this repo comes in its own turn, not as what blocks the phase.
    assert result["next"] == {"number": 8, "title": "issue 8", "from": "unphased"}


def test_a_blocker_with_the_number_of_another_repos_issue_in_the_phase_is_still_looked_for(world: World) -> None:
    another_repos_8(world)
    plan(world, 30, "Phase 1: first", [7])
    world.gh.subs[30] = [THEIRS, 7]
    world.gh.blocked_by[7] = [8]  # this repo's

    assert world.run("next")["next"] == {"number": 8, "title": "issue 8", "from": "phase"}


def test_a_blocker_with_a_parent_in_another_repo_is_not_taken_for_a_piece_of_an_issue_here(world: World) -> None:
    # Issue 12 is under another repo's 8, and issue 8 of this repo is in the phase that 12 blocks.
    another_repos_8(world)
    plan(world, 30, "Phase 1: first", [8])
    world.gh.issues[12] = ("OPEN", "")
    world.gh.subs[THEIRS] = [12]
    world.gh.blocked_by[8] = [12]

    assert world.run("next")["next"] == {"number": 12, "title": "issue 12", "from": "phase"}
