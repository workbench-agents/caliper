import time
from datetime import UTC, datetime, timedelta

import pytest

from caliper.core.github import ISO
from caliper.issues import claims
from tests.support import (
    MAY_WRITE,
    READ_ONLY,
    World,
    as_session,
    held_by_s1,
    plan,
    started,
)


# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")


def test_start_leaves_a_claim_comment_naming_the_session(world: World) -> None:
    result = world.run("start", "7", "work")

    [body] = world.gh.bodies(7)
    assert result["claim"]["since"] in body
    assert "claude --resume s-1" in body
    assert claims.find_claim(world.gh, 7) == (1, claims.Claim("s-1", result["claim"]["since"]))


def test_a_claim_says_in_utc_when_start_ran(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    before = datetime.now(UTC)
    with monkeypatch.context() as m:
        m.setenv("TZ", "JST-9")
        time.tzset()
        since = world.run("start", "7", "work")["claim"]["since"]
    time.tzset()

    ran = datetime.strptime(since, ISO).replace(tzinfo=UTC)
    assert before - timedelta(seconds=1) <= ran <= datetime.now(UTC)  # it is written to the second


def test_an_empty_session_id_is_no_session(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    as_session(monkeypatch, "")

    assert world.run("start", "7", "work")["error"] == "no_session"


def test_a_claim_left_without_a_session_holds_the_issue(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    world.gh.comments_by_issue.clear()
    world.gh.add_comment(7, claims.Claim(None, "2026-11-01T00:00:00Z").render())  # as start once left them
    as_session(monkeypatch, "s-2")

    result = world.run("start", "7", "other")

    assert result["error"] == "claimed"
    assert "without a session id" in result["message"]


@pytest.mark.parametrize("facts", ["{}", '{"session": "s-1", since: oops}', '{"since": 5}'])
@pytest.mark.parametrize("argv", [["status", "7"], ["claim", "7"], ["start", "7", "other"]])
def test_a_claim_comment_edited_by_hand_is_refused_by_name(world: World, facts: str, argv: list[str]) -> None:
    started(world)
    world.gh.add_comment(7, f"<!-- issue.py claim {facts} -->\nedited")

    result = world.run(*argv)

    assert result["error"] == "bad_claim"
    assert "id 2" in result["message"]


def test_finish_refuses_a_bad_claim_before_deleting(world: World) -> None:
    world.merge(world.open_pr(started(world)))
    world.gh.add_comment(7, "<!-- issue.py claim {} -->")

    assert world.run("finish", "7")["error"] == "bad_claim"
    assert world.worktree("7-work").exists()


def test_a_comment_that_only_mentions_the_mark_is_not_a_claim(world: World) -> None:
    world.gh.add_comment(7, "see <!-- issue.py claim {} --> in the docs")

    assert claims.find_claim(world.gh, 7) is None


# what someone without write access writes: anyone can comment on an outsider's issue, a proposal

OUTSIDER_CLAIMS = [
    claims.Claim("s-9", "2026-12-01T00:00:00Z").render(),  # well-formed: it would hold the issue
    f"{claims.CLAIM_MARK}{{}} -->",  # malformed: it would stop every command that reads claims
]


@pytest.mark.parametrize("who", ["NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", *READ_ONLY])
@pytest.mark.parametrize("body", OUTSIDER_CLAIMS)
def test_an_outsiders_claim_comment_is_not_a_claim(world: World, body: str, who: str) -> None:
    plan(world, 30, "Phase 1: first", [7])
    world.gh.add_comment(7, body, who)

    assert world.run("list") == {"ok": True, "issues": []}
    assert world.run("status", "7")["claim"] is None
    assert world.run("next")["next"] == {"number": 7, "title": "issue 7", "from": "phase"}
    assert world.run("start", "7", "work")["ok"]
    assert world.run("status", "7")["claim"]["session"] == "s-1"


@pytest.mark.parametrize("who", MAY_WRITE)
def test_the_claim_of_a_member_or_collaborator_with_write_access_holds_the_issue(world: World, who: str) -> None:
    world.gh.add_comment(7, claims.Claim("s-9", "2026-12-01T00:00:00Z").render(), who)

    assert world.run("status", "7")["claim"]["session"] == "s-9"
    assert world.run("start", "7", "work")["error"] == "claimed"


@pytest.mark.parametrize("body", OUTSIDER_CLAIMS)
def test_an_outsiders_claim_comment_leaves_the_owners_claim_in_force(
    world: World, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    held_by_s1(world, monkeypatch)  # this session is s-2
    world.gh.add_comment(7, body, "NONE")

    assert world.run("status", "7")["claim"]["session"] == "s-1"
    assert [e["claim"]["session"] for e in world.run("list")["issues"]] == ["s-1"]
    [skip] = world.run("next")["skipped"]
    assert (skip["issue"], skip["claim"]["session"]) == (7, "s-1")
    assert world.run("start", "7", "other")["error"] == "claimed"
    assert world.run("claim", "7", "--force")["previous"]["session"] == "s-1"
    world.merge(world.open_pr("7-work"))
    assert world.run("finish", "7")["ok"]
    assert world.gh.bodies(7)[-1] == body  # left as the outsider wrote it
