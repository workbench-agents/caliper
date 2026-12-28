import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from caliper.issues import claims
from tests.support import (
    MAY_WRITE,
    READ_ONLY,
    World,
    as_session,
    claude_folder,
    held_by_another,
    held_by_s1,
    plan,
    running,
    started,
    transcript,
)


# Every test in this file is kept off the real git config and Claude Code folder.
pytestmark = pytest.mark.usefixtures("isolated_git", "isolated_claude")


def test_start_leaves_a_claim_comment_naming_the_session(world: World) -> None:
    result = world.run("start", "7", "work")

    [body] = world.gh.bodies(7)
    assert result["claim"]["since"] in body
    assert "claude --resume s-1" in body
    assert claims.find_claim(world.gh, 7) == (1, claims.Claim("s-1", result["claim"]["since"]))


def test_a_claim_left_without_a_session_is_gone(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    world.gh.comments_by_issue.clear()
    world.gh.add_comment(7, claims.Claim(None, "2026-11-01T00:00:00Z").render())  # as start once left them
    as_session(monkeypatch, "s-2")

    result = world.run("start", "7", "other")

    assert result["error"] == "claimed"
    assert "without a session id" in result["message"]
    assert "--resume" not in result["hint"]
    assert world.run("status", "7")["claim"]["state"] == "gone"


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
    assert world.run("claim", "7")["previous"]["session"] == "s-1"
    world.merge(world.open_pr("7-work"))
    assert world.run("finish", "7")["ok"]
    assert world.gh.bodies(7)[-1] == body  # left as the outsider wrote it


def exited_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def holder_state(world: World) -> tuple[str, str | None]:
    claim = world.run("status", "7")["claim"]
    return claim["state"], claim["last_active"]


def test_a_holder_running_on_this_machine_is_active(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)
    running("s-1")
    transcript("s-1")

    assert holder_state(world) == ("active", None)


def test_a_holder_not_running_with_a_transcript_is_dormant(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)
    transcript("s-1", folder="-blueprint-worktrees-blueprint-7-work")  # started in a worktree

    assert holder_state(world) == ("dormant", "2026-12-01T10:00:00Z")


def test_a_holder_with_no_transcript_is_gone(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)

    assert holder_state(world) == ("gone", None)


def test_a_session_whose_process_exited_is_not_active(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)
    running("s-1", pid=exited_pid(), started="Thu Dec  3 18:30:56 2026")
    transcript("s-1")

    assert holder_state(world)[0] == "dormant"


def test_a_pid_reused_by_another_process_is_not_active(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)
    running("s-1", started="Mon Jan  1 00:00:00 2024")  # this test's pid, but not the session's start

    assert holder_state(world)[0] == "gone"


def test_your_own_claim_is_active_without_reading_claudes_files(world: World) -> None:
    started(world)
    (claude_folder() / "sessions").rmdir()

    assert holder_state(world) == ("active", None)


def test_a_session_id_is_not_read_as_a_pattern(world: World) -> None:
    transcript("s-1")

    assert claims.last_active("*") is None
    assert claims.last_active("s-1") == "2026-12-01T10:00:00Z"


def damage(kind: str) -> None:
    sessions = claude_folder() / "sessions"
    match kind:
        case "no folder":
            sessions.rmdir()
        case "not json":
            (sessions / "1.json").write_text("{not json")
        case "no pid":
            (sessions / "1.json").write_text('{"sessionId": "x", "procStart": "x", "version": "2.1.335"}')
        case "old":
            running("s-3", version="2.1.300")
        case "not a version":
            running("s-3", version="next")
        case "not a start":
            running("s-3", started="2026-12-04T09:13:51Z")


@pytest.mark.parametrize(
    ("kind", "named"),
    [
        ("no folder", "is not a folder"),
        ("not json", "cannot be read as JSON"),
        ("no pid", "lacks sessionId, pid"),
        ("old", "Claude Code 2.1.300, older than 2.1.316"),
        ("not a version", "'next', which is not a version"),
        ("not a start", "not as ps -o lstart= does"),
    ],
)
def test_session_files_not_as_this_script_reads_them_are_refused(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str, named: str
) -> None:
    held_by_another(world, monkeypatch)
    transcript("s-1")
    damage(kind)
    before = world.gh.bodies(7)

    for argv in (["status", "7"], ["claim", "7"], ["start", "7", "other"]):
        result = world.run(*argv)
        assert result["error"] == "unsupported_claude", argv
        assert named in result["message"]
        assert result["hint"]
    assert world.gh.bodies(7) == before


def test_a_file_left_by_an_old_session_that_does_not_run_is_passed_over(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    held_by_another(world, monkeypatch)
    running("s-3", pid=exited_pid(), started="Thu Dec  3 18:30:56 2026", version="2.1.300")

    assert holder_state(world) == ("gone", None)


@pytest.mark.parametrize(
    ("ps", "named"),
    [
        ("#!/bin/sh\necho 'ps: illegal option -- p' >&2; exit 1\n", "illegal option"),
        ("#!/bin/sh\necho 'Do. 3 Dez. 18:30:56 2026'\n", "not a start time"),
    ],
)
def test_a_ps_that_fails_is_refused_with_what_it_said(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ps: str, named: str
) -> None:
    held_by_another(world, monkeypatch)
    running("s-1")
    fake = tmp_path / "bin" / "ps"
    fake.parent.mkdir()
    fake.write_text(ps)
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")

    result = world.run("status", "7")

    assert result["error"] == "command_failed"
    assert "ps -p" in result["message"]
    assert named in result["message"]


def test_a_ps_that_cannot_be_run_is_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)
    running("s-1")
    run = subprocess.run

    def sandboxed(argv: list[str], **kwargs: Any) -> object:
        if argv[0] == "ps":
            raise PermissionError(1, "Operation not permitted", "ps")
        return run(argv, **kwargs)

    monkeypatch.setattr(claims.subprocess, "run", sandboxed)

    result = world.run("status", "7")

    assert result["error"] == "command_failed"
    assert "Operation not permitted" in result["message"]


def test_a_start_on_a_one_digit_day_matches_its_process() -> None:
    assert claims.iso_from_lstart("Thu Dec  3 18:30:56 2026") == "2026-12-03T18:30:56Z"
    assert claims.iso_from_lstart("Thu Dec 3 18:30:56 2026") == "2026-12-03T18:30:56Z"
