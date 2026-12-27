import json
import os
import re
import shutil
import subprocess
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from caliper.core import settings
from caliper.issues import issue
from caliper.issues.issue import (
    Author,
    REVIEWED,
    PR,
    CommandFailedError,
    Comment,
    GitHub,
    Issue,
    OpenIssue,
    RefusalError,
    Step,
    branch_pr,
    execute,
    run_steps,
)
from tests.support import (
    FILES,
    MAY_WRITE,
    READ_ONLY,
    SETTINGS,
    FakeGitHub,
    FakePR,
    clear_git_variables,
    copy_repos,
    git,
)


@dataclass
class World:
    main: Path
    origin: Path
    hub: Path  # where GitHub merges PRs
    gh: FakeGitHub

    def run(self, *argv: str) -> dict:
        return execute(list(argv), self.main, self.gh)

    def worktree(self, branch: str) -> Path:
        return self.main.parent / "blueprint-worktrees" / f"blueprint-{branch}"

    def push_commit(self, branch: str) -> str:
        wt = self.worktree(branch)
        (wt / "work.txt").write_text(f"{(wt / 'work.txt').exists()} more\n")
        git(wt, "add", "work.txt")
        git(wt, "commit", "-q", "-m", "work")
        git(wt, "push", "-q", "origin", branch)
        return git(wt, "rev-parse", "HEAD")

    def open_pr(self, branch: str) -> FakePR:
        head = self.push_commit(branch)
        pr = FakePR(100 + len(self.gh.prs), branch, "OPEN", head, int(branch.split("-", maxsplit=1)[0]))
        self.gh.prs.append(pr)
        return pr

    def merge(self, pr: FakePR, how: str = "merge") -> None:
        """As GitHub does: main gains the PR, the head branch is deleted, the issue closes."""
        git(self.hub, "fetch", "-q", "origin")
        git(self.hub, "checkout", "-q", "-B", "main", "origin/main")
        if how == "squash":
            git(self.hub, "merge", "-q", "--squash", pr.head)
            git(self.hub, "commit", "-q", "-m", f"squash #{pr.number}")
        else:
            mode = {"merge": "--no-ff", "fast-forward": "--ff-only"}[how]
            git(self.hub, "merge", "-q", mode, "-m", f"merge #{pr.number}", pr.head)
        git(self.hub, "push", "-q", "origin", "main")
        git(self.origin, "branch", "-D", pr.branch)
        pr.state = "MERGED"
        self.gh.issues[pr.closes] = ("CLOSED", "COMPLETED")

    def branches(self) -> tuple[list[str], list[str]]:
        git(self.main, "fetch", "-q", "--prune", "origin")
        local = git(self.main, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads")
        remote = git(self.origin, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads")
        return local.split(), remote.split()


# Every test in this file is kept off the real git config and Claude Code folder.
pytestmark = pytest.mark.usefixtures("isolated_git", "isolated_claude")


def test_git_variables_from_the_caller_are_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_KEY_0"):
        monkeypatch.setenv(name, "/the/real/repo")
    clear_git_variables(monkeypatch)
    assert not [n for n in os.environ if n.startswith("GIT_")]


@pytest.fixture(scope="module")
def repos(template: Path) -> Path:
    """GitHub's repo, the user's checkout, and the clone GitHub merges in."""
    origin, main = template / "origin.git", template / "blueprint"
    git(template, "init", "-q", "--bare", "-b", "main", str(origin))
    git(template, "clone", "-q", str(origin), str(main))
    (main / "README").write_text("blueprint\n")
    git(main, "add", "README")
    git(main, "commit", "-q", "-m", "init")
    git(main, "push", "-q", "origin", "main")
    git(template, "clone", "-q", str(origin), str(template / "hub"))
    return template


@pytest.fixture
def world(repos: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
    copy_repos(repos, tmp_path)
    origin, main = tmp_path / "origin.git", tmp_path / "blueprint"
    gh = FakeGitHub(origin=origin, issues={7: ("OPEN", ""), 8: ("OPEN", "")})
    return World(main, origin, tmp_path / "hub", gh)


def started(world: World, slug: str = "work") -> str:
    assert world.run("start", "7", slug)["ok"]
    return f"7-{slug}"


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


def test_start_points_git_at_the_committed_hooks(world: World) -> None:
    world.run("start", "7", "work")

    assert git(world.worktree("7-work"), "config", "core.hooksPath") == ".githooks"


def test_start_refuses_closed_issue(world: World) -> None:
    world.gh.issues[7] = ("CLOSED", "COMPLETED")

    assert world.run("start", "7", "work")["error"] == "issue_not_open"
    assert world.gh.calls == []


def test_start_refuses_while_issue_has_open_pr(world: World) -> None:
    world.open_pr(started(world))

    result = world.run("start", "7", "other")

    assert result["error"] == "open_pr"
    assert "#100" in result["message"]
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


@pytest.mark.parametrize("how", ["merge", "squash"])
def test_a_branch_cut_after_a_merge_is_not_taken_for_the_merged_pr(world: World, how: str) -> None:
    world.merge(world.open_pr(started(world)), how)
    world.gh.issues[7] = ("OPEN", "REOPENED")
    assert world.run("start", "7", "work")["ok"]  # 7-work again, from the new main

    assert world.run("start", "7", "other")["error"] == "branch_without_pr"
    world.push_commit("7-work")
    assert world.run("finish", "7", "--not-planned")["error"] == "branch_without_pr"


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


def test_start_refuses_existing_path(world: World) -> None:
    world.worktree("7-work").mkdir(parents=True)

    assert world.run("start", "7", "work")["error"] == "path_exists"
    assert world.gh.calls == []


def test_start_ignores_branches_of_other_issues(world: World) -> None:
    started(world)

    assert world.run("start", "8", "work")["ok"]


# the claim: start, status, claim, finish


def as_session(monkeypatch: pytest.MonkeyPatch, session: str | None) -> None:
    if session is None:
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)


def test_start_leaves_a_claim_comment_naming_the_session(world: World) -> None:
    result = world.run("start", "7", "work")

    [body] = world.gh.bodies(7)
    assert result["claim"]["since"] in body
    assert "claude --resume s-1" in body
    assert issue.find_claim(world.gh, 7) == (1, issue.Claim("s-1", result["claim"]["since"]))


@pytest.mark.parametrize("argv", [["start", "7", "work"], ["claim", "7"]])
def test_a_claim_needs_a_session(world: World, monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    as_session(monkeypatch, None)

    result = world.run(*argv)

    assert result["error"] == "no_session"
    assert world.gh.calls == []
    assert world.branches() == (["main"], ["main"])


def test_start_refuses_an_issue_another_session_holds(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    transcript("s-1")
    as_session(monkeypatch, "s-2")

    result = world.run("start", "7", "other")

    assert result["error"] == "claimed"
    assert "session s-1" in result["message"]
    assert "claude --resume s-1" in result["hint"]
    assert "caliper issue claim 7" in result["hint"]
    assert world.branches() == (["7-work", "main"], ["7-work", "main"])
    assert len(world.gh.bodies(7)) == 1


def test_a_claim_left_without_a_session_is_gone(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    world.gh.comments_by_issue.clear()
    world.gh.add_comment(7, issue.Claim(None, "2026-11-01T00:00:00Z").render())  # as start once left them
    as_session(monkeypatch, "s-2")

    result = world.run("start", "7", "other")

    assert result["error"] == "claimed"
    assert "without a session id" in result["message"]
    assert "--resume" not in result["hint"]
    assert world.run("status", "7")["claim"]["state"] == "gone"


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
            "state": "active",
            "last_active": None,
        },
        "branches": [
            {
                "branch": "7-work",
                "worktree": str(world.worktree("7-work")),
                "pr": {"number": pr.number, "state": "OPEN"},
            }
        ],
    }


def test_status_says_whose_claim_it_is(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    as_session(monkeypatch, "s-2")

    assert world.run("status", "7")["claim"]["yours"] is False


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


def test_status_of_an_issue_never_started(world: World) -> None:
    result = world.run("status", "8")

    assert (result["claim"], result["branches"]) == (None, [])


def test_claim_moves_the_claim_to_this_session(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    as_session(monkeypatch, "s-2")

    result = world.run("claim", "7")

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
    assert issue.find_claim(world.gh, 7) is not None


def test_a_claim_whose_branch_is_gone_can_be_taken_over_and_started(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    branch = started(world)
    git(world.main, "worktree", "remove", str(world.worktree(branch)))
    git(world.main, "branch", "-q", "-D", branch)
    git(world.origin, "branch", "-D", branch)
    as_session(monkeypatch, "s-2")
    assert world.run("start", "7", "again")["error"] == "claimed"

    assert world.run("claim", "7")["previous"]["session"] == "s-1"

    assert world.run("start", "7", "again")["ok"]
    [body] = world.gh.bodies(7)  # start rewrote the claim it held, and left no second one open
    assert "s-2" in body


def test_start_leaves_its_claim_even_when_the_issue_is_not_on_the_project(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_on_project(n: int, status: str) -> None:
        raise RefusalError(issue.ErrorCode.NOT_ON_PROJECT, f"issue #{n} is not on project")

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
    found = issue.find_claim(world.gh, 7)
    assert found is not None
    assert found[1].finished is not None
    assert world.run("status", "7")["claim"] is None  # nobody holds it now


def test_start_after_a_finished_claim_leaves_a_new_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.merge(world.open_pr(started(world)))
    world.run("finish", "7", "--not-planned")
    world.gh.issues[7] = ("OPEN", "REOPENED")
    as_session(monkeypatch, "s-2")

    assert world.run("start", "7", "again")["ok"]

    assert len(world.gh.bodies(7)) == 2
    assert world.run("status", "7")["claim"]["session"] == "s-2"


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

    assert issue.find_claim(world.gh, 7) is None


# what someone without write access writes: anyone can comment on an outsider's issue, a proposal

OUTSIDER_CLAIMS = [
    issue.Claim("s-9", "2026-12-01T00:00:00Z").render(),  # well-formed: it would hold the issue
    f"{issue.CLAIM_MARK}{{}} -->",  # malformed: it would stop every command that reads claims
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
    world.gh.add_comment(7, issue.Claim("s-9", "2026-12-01T00:00:00Z").render(), who)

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


# the state of the session that holds a claim


def claude_folder() -> Path:
    return Path(os.environ["CLAUDE_CONFIG_DIR"])


def lstart(pid: int) -> str:
    """The process's start as Claude Code writes procStart: ps -o lstart= in English and UTC, padding kept."""
    env = {**os.environ, "LC_ALL": "C", "TZ": "UTC"}
    argv = ["ps", "-p", str(pid), "-o", "lstart="]
    return subprocess.run(argv, check=True, capture_output=True, text=True, env=env).stdout.strip()


def running(session: str, *, pid: int | None = None, started: str | None = None, version: str = "2.1.335") -> None:
    """A file of Claude Code's for a running session; by default the process is this test's."""
    pid = pid or os.getpid()
    facts = {"pid": pid, "sessionId": session, "procStart": started or lstart(pid), "version": version}
    (claude_folder() / "sessions" / f"{session}.json").write_text(json.dumps(facts))


def transcript(session: str, folder: str = "-repo", when: str = "2026-12-01T10:00:00Z") -> None:
    path = claude_folder() / "projects" / folder / f"{session}.jsonl"
    path.parent.mkdir(exist_ok=True)
    path.write_text("{}\n")
    t = issue.datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=issue.UTC).timestamp()
    os.utime(path, (t, t))


def exited_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def held_by_another(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started(world)
    as_session(monkeypatch, "s-2")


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

    assert issue.last_active("*") is None
    assert issue.last_active("s-1") == "2026-12-01T10:00:00Z"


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

    monkeypatch.setattr(issue.subprocess, "run", sandboxed)

    result = world.run("status", "7")

    assert result["error"] == "command_failed"
    assert "Operation not permitted" in result["message"]


def test_a_start_on_a_one_digit_day_matches_its_process() -> None:
    assert issue.iso_from_lstart("Thu Dec  3 18:30:56 2026") == "2026-12-03T18:30:56Z"
    assert issue.iso_from_lstart("Thu Dec 3 18:30:56 2026") == "2026-12-03T18:30:56Z"


@pytest.mark.parametrize(
    ("state", "hint"),
    [
        ("active", "ask the user whether to take it over with caliper issue claim 7 --force"),
        ("dormant", "ask it with claude --resume s-1; or, if the user agrees, caliper issue claim 7"),
        ("gone", "if the user agrees, caliper issue claim 7"),
    ],
)
def test_start_says_how_to_take_over_by_the_holders_state(
    world: World, monkeypatch: pytest.MonkeyPatch, state: str, hint: str
) -> None:
    held_by_another(world, monkeypatch)
    if state == "active":
        running("s-1")
    if state == "dormant":
        transcript("s-1")

    result = world.run("start", "7", "other")

    assert result["error"] == "claimed"
    assert result["hint"].endswith(hint)


@pytest.mark.parametrize("state", ["dormant", "gone"])
def test_claim_takes_over_a_holder_that_does_not_run(world: World, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    held_by_another(world, monkeypatch)
    if state == "dormant":
        transcript("s-1")

    result = world.run("claim", "7")

    assert result["ok"], result
    assert (result["previous"]["session"], result["previous"]["state"]) == ("s-1", state)
    assert result["claim"]["session"] == "s-2"
    assert "warning" not in result


def test_claim_refuses_an_active_holder_without_force(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)
    running("s-1")
    before = world.gh.bodies(7)

    result = world.run("claim", "7")

    assert result["error"] == "claim_active"
    assert "s-1" in result["message"]
    assert result["hint"] == "ask the user whether to take it over with caliper issue claim 7 --force"
    assert world.gh.bodies(7) == before


def test_claim_with_force_takes_over_an_active_holder_and_warns(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_another(world, monkeypatch)
    running("s-1")

    result = world.run("claim", "7", "--force")

    assert result["ok"], result
    assert (result["previous"]["session"], result["previous"]["state"]) == ("s-1", "active")
    assert "s-1 still runs" in result["warning"]
    assert "s-2" in world.gh.bodies(7)[0]

    again = world.run("claim", "7", "--force")  # now this session's: nothing to take over

    assert (again["ok"], again["previous"], "warning" in again) == (True, None, False)
    assert world.gh.bodies(7) == [world.gh.bodies(7)[0]]


@pytest.mark.parametrize(
    "argv", [["claim", "7", "--forced"], ["claim", "7", "--force", "--force"], ["claim", "7", "8"]]
)
def test_claim_refuses_other_arguments(world: World, argv: list[str]) -> None:
    assert world.run(*argv)["error"] == "usage"


# next


def plan(world: World, phase: int, title: str, subs: list[int]) -> None:
    for n in (phase, *subs):
        world.gh.issues.setdefault(n, ("OPEN", ""))
    world.gh.titles[phase] = title
    world.gh.subs[phase] = subs


def only(world: World, *open_issues: int) -> None:
    """Close every other issue, so nothing outside the phases is left to name."""
    for n in world.gh.issues:
        if n not in open_issues:
            world.gh.issues[n] = ("CLOSED", "COMPLETED")


def held_by_s1(world: World, monkeypatch: pytest.MonkeyPatch, n: int = 7) -> None:
    as_session(monkeypatch, "s-1")
    assert world.run("start", str(n), "work")["ok"]
    as_session(monkeypatch, "s-2")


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


@pytest.mark.parametrize("state", ["active", "dormant", "gone"])
def test_next_names_the_state_of_a_holder_and_how_to_take_over_a_gone_one(
    world: World, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    plan(world, 30, "Phase 1: first", [7, 8])
    held_by_s1(world, monkeypatch)
    if state == "active":
        running("s-1")
    if state == "dormant":
        transcript("s-1")

    [skip] = world.run("next")["skipped"]

    assert (skip["reason"], skip["claim"]["state"]) == ("held", state)
    assert ("hint" in skip) == (state == "gone")
    if state == "gone":
        assert skip["hint"].endswith("if the user agrees, caliper issue claim 7")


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
    world.gh.blocked_by[40] = [30]  # as caliper phase chains them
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
    split(world, 7, [71])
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


def split(world: World, parent: int, pieces: list[int]) -> None:
    """The parent's work goes on in its sub-issues, as when an issue is split."""
    for n in pieces:
        world.gh.issues.setdefault(n, ("OPEN", ""))
    world.gh.subs[parent] = pieces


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


# list


def test_list_reports_each_open_issue_with_a_claim_or_a_branch(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    # GitHub's order is not the issues' numbers: list sorts them.
    world.gh.issues = {11: ("CLOSED", "COMPLETED"), 10: ("OPEN", ""), 9: ("OPEN", ""), **world.gh.issues}
    world.gh.titles[8] = "branch only"
    held_by_s1(world, monkeypatch, 9)  # held by s-1, which is dormant; this session is s-2
    transcript("s-1")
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
            "state": "dormant",
            "last_active": "2026-12-01T10:00:00Z",
        }


def test_an_issue_s_branches_are_named_its_number_a_dash_and_a_slug(world: World) -> None:
    world.gh.issues[70] = ("OPEN", "")
    for b in ("7-a", "7-b/c", "007-x", "70-x"):
        git(world.main, "branch", b)

    assert [b["branch"] for b in world.run("status", "7")["branches"]] == ["7-a"]
    assert [(e["issue"], [b["branch"] for b in e["branches"]]) for e in world.run("list")["issues"]] == [
        (7, ["7-a"]),
        (70, ["70-x"]),
    ]


def test_list_reads_every_claim_in_one_call(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    held_by_s1(world, monkeypatch, 7)
    held_by_s1(world, monkeypatch, 8)
    world.gh.calls.clear()
    world.gh.comment_reads.clear()

    assert len(world.run("list")["issues"]) == 2
    assert world.gh.calls == ["open issues with comments"]
    assert world.gh.comment_reads == []


@pytest.mark.parametrize("state", ["active", "dormant", "gone"])
def test_list_gives_the_state_of_each_holder(world: World, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    held_by_s1(world, monkeypatch)
    if state == "active":
        running("s-1")
    if state == "dormant":
        transcript("s-1")

    [entry] = world.run("list")["issues"]

    assert entry["claim"]["state"] == state


def test_list_counts_a_claim_whose_branch_is_gone(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.gh.add_comment(7, issue.Claim("s-1", "2026-11-01T00:00:00Z").render())

    [entry] = world.run("list")["issues"]

    assert (entry["issue"], entry["claim"]["session"], entry["branches"]) == (7, "s-1", [])


def test_list_leaves_out_an_issue_whose_claim_is_finished(world: World) -> None:
    world.gh.add_comment(7, issue.Claim("s-1", "2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z").render())

    assert world.run("list") == {"ok": True, "issues": []}


def test_list_refuses_a_claim_comment_it_cannot_read(world: World) -> None:
    world.gh.add_comment(7, f"{issue.CLAIM_MARK}{{}} -->")

    result = world.run("list")

    assert result["error"] == "bad_claim"
    assert "#7" in result["message"]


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


def test_finish_counts_a_remote_branch_github_deleted_after_the_fetch_as_gone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = world.open_pr(started(world))
    world.merge(pr)
    git(world.origin, "branch", pr.branch, pr.head)  # GitHub has not deleted it yet
    real_issue_branches = issue.Repo.issue_branches

    def then_github_deletes_it(self: issue.Repo, n: int) -> list[str]:
        found = real_issue_branches(self, n)
        git(world.origin, "branch", "-D", pr.branch)
        return found

    monkeypatch.setattr(issue.Repo, "issue_branches", then_github_deletes_it)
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
    found = issue.find_claim(world.gh, 7)  # the rest of finish ran
    assert found is not None
    assert found[1].finished is not None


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


# finish of a split issue


def piece_merged(world: World, n: int) -> None:
    assert world.run("start", str(n), "piece")["ok"]
    world.merge(world.open_pr(f"{n}-piece"), "squash")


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

    result = world.run("finish", "7")

    assert result["ok"], result
    assert git(world.main, "rev-parse", "main") != pr.head


# ready and draft


def test_ready_labels_the_pr_marks_it_ready_and_moves_the_issue_to_in_review(world: World) -> None:
    pr = world.open_pr(started(world))

    result = world.run("ready", "7")

    assert result == {"ok": True, "issue": 7, "pr": pr.number, "status": "In Review"}
    assert (pr.draft, pr.labels, world.gh.status[7]) == (False, {"pr:reviewed"}, "In Review")
    assert world.gh.calls[-2:] == [f"reviewed {pr.number} True", f"draft {pr.number} False"]


def test_ready_twice_leaves_the_pr_as_the_first_did(world: World) -> None:
    pr = world.open_pr(started(world))
    first = world.run("ready", "7")

    assert world.run("ready", "7") == first
    assert (pr.draft, pr.labels, world.gh.status[7]) == (False, {"pr:reviewed"}, "In Review")


def test_draft_undoes_ready(world: World) -> None:
    pr = world.open_pr(started(world))
    assert world.run("ready", "7")["ok"]

    result = world.run("draft", "7")

    assert result == {"ok": True, "issue": 7, "pr": pr.number, "status": "In Progress"}
    assert (pr.draft, pr.labels, world.gh.status[7]) == (True, set(), "In Progress")
    assert world.gh.calls[-2:] == [f"draft {pr.number} True", f"reviewed {pr.number} False"]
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
    assert (pr.draft, pr.labels, world.gh.status[7]) == (True, set(), "In Progress")


@pytest.mark.parametrize(
    ("runs", "message", "hint"),
    [
        (["completed", "in_progress"], "has not finished", "gh run watch"),
        ([], "has started", "conflicts with main"),
    ],
)
def test_ready_refuses_while_the_labels_run_on_the_head_is_unfinished(
    world: World, runs: list[str], message: str, hint: str
) -> None:
    pr = world.open_pr(started(world))
    world.gh.runs[pr.head] = runs

    result = world.run("ready", "7")

    assert result["error"] == "labels_run_unfinished"
    assert message in result["message"]
    assert hint in result["hint"]
    assert (pr.draft, pr.labels, world.gh.status[7]) == (True, set(), "In Progress")


def test_ready_refuses_until_a_push_has_reached_the_pr(world: World) -> None:
    pr = world.open_pr(started(world))
    pushed = world.push_commit("7-work")  # GitHub still shows the PR at its old head

    result = world.run("ready", "7")

    assert result["error"] == "labels_run_unfinished"
    assert "has not reached the PR" in result["message"]
    assert (pr.draft, pr.labels) == (True, set())

    pr.head = pushed
    assert world.run("ready", "7")["ok"]


def test_ready_is_not_stopped_by_a_branch_that_gave_way_to_one_under_its_name(world: World) -> None:
    world.open_pr(started(world))
    git(world.origin, "branch", "topic", "main")
    git(world.main, "fetch", "-q", "origin")
    git(world.origin, "branch", "-D", "topic")
    git(world.origin, "branch", "topic/part", "main")  # git cannot store it while the checkout still has topic

    assert world.run("ready", "7")["ok"]


def test_draft_does_not_wait_for_the_labels_run(world: World) -> None:
    pr = world.open_pr(started(world))
    world.gh.runs[pr.head] = ["in_progress"]

    assert world.run("draft", "7")["ok"]


@pytest.mark.parametrize("command", ["ready", "draft"])
def test_ready_and_draft_refuse_an_issue_another_session_holds(
    world: World, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    pr = world.open_pr(started(world))
    as_session(monkeypatch, "s-2")

    result = world.run(command, "7")

    assert result["error"] == "claimed"
    assert (pr.draft, pr.labels, world.gh.status[7]) == (True, set(), "In Progress")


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
    real_git = issue.Repo.git

    def git_failing(self: issue.Repo, *args: str) -> str:
        if args[: len(failing)] == failing:
            raise CommandFailedError(["git", *args], "failed")
        return real_git(self, *args)

    monkeypatch.setattr(issue.Repo, "git", git_failing)
    result = world.run("finish", "7", "--not-planned")

    assert result["error"] == "command_failed"
    if removed is None:
        assert "removed" not in result
    else:
        assert len(result["removed"]) == 1
        assert set(result["removed"][0]) - {"branch"} == removed


def test_unexpected_exception_is_an_envelope(world: World) -> None:
    del world.gh.issues[7]

    result = world.run("start", "7", "work")

    assert result["error"] == "internal"
    assert result["message"].startswith("KeyError")


def test_branch_pr_prefers_open_then_latest() -> None:
    closed, merged, opened = (
        PR(1, "CLOSED", "a"),
        PR(3, "MERGED", "c"),
        PR(2, "OPEN", "b"),
    )
    assert branch_pr([]) is None
    assert branch_pr([closed, merged, opened]) == opened
    assert branch_pr([closed, merged]) == merged


# the real GitHub class, against gh output in the shape recorded from the live repo


def recorded_gh(monkeypatch: pytest.MonkeyPatch, outputs: dict[str, str]) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], cwd: Path, _stdin: str | None = None) -> str:
        calls.append(argv)
        return outputs.get(" ".join(argv[1:3]), "")

    monkeypatch.setattr(issue, "run", fake_run)
    return calls


def test_github_marks_a_pr_reviewed_and_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(
        monkeypatch,
        {
            "pr view": '{"headRefName": "12-work", "headRefOid": "f39d0b8"}',
            "run list": '[{"status": "completed"}, {"status": "in_progress"}]',
        },
    )
    gh = GitHub(Path(), SETTINGS)

    assert gh.pr_head(12) == ("12-work", "f39d0b8")
    assert gh.labels_runs("f39d0b8") == ["completed", "in_progress"]
    gh.set_reviewed(12, reviewed=True)
    gh.set_reviewed(12, reviewed=False)
    gh.set_draft(12, draft=False)
    gh.set_draft(12, draft=True)
    assert calls == [
        ["gh", "pr", "view", "12", "--json", "headRefName,headRefOid"],
        ["gh", "run", "list", "--workflow", "pr-labels.yml", "--commit", "f39d0b8", "--json", "status"],
        LABEL,
        ["gh", "pr", "edit", "12", "--add-label", "pr:reviewed"],
        LABEL,
        ["gh", "pr", "edit", "12", "--remove-label", "pr:reviewed"],
        ["gh", "pr", "ready", "12"],
        ["gh", "pr", "ready", "12", "--undo"],
    ]


LABEL = [
    "gh", "label", "create", "pr:reviewed", "--color", "5319E7",
    "--description", "PR: its current commits were reviewed; ready to merge", "--force",
]  # fmt: skip


def ref(n: int) -> str:
    return f'{{"id": "I_{n}", "number": {n}, "repository": {{"name": "blueprint"}}, "url": "u"}}'


def test_github_reads_issue_and_pr_state(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_gh(
        monkeypatch,
        {
            "issue view": '{"state": "OPEN", "stateReason": ""}',
            "pr list": f"""[
              {{"number": 27, "closingIssuesReferences": [{ref(10)}]}},
              {{"number": 26, "closingIssuesReferences": [{ref(24)}, {ref(10)}]}},
              {{"number": 25, "closingIssuesReferences": []}}
            ]""",
        },
    )
    gh = GitHub(Path(), SETTINGS)

    assert gh.issue_state(10) == ("OPEN", "")
    assert gh.open_prs_linked(10) == [27, 26]
    assert gh.open_prs_linked(24) == [26]


def test_github_reads_prs_of_a_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_gh(
        monkeypatch,
        {"pr list": '[{"headRefOid": "f39d0b8", "number": 12, "state": "MERGED"}]'},
    )

    assert GitHub(Path(), SETTINGS).prs_of_branch("5-x") == [PR(12, "MERGED", "f39d0b8")]


def status_target(items: list[tuple[str, str]], status_field: bool = True) -> str:
    """What the query of set_status answers: the issue's items, each with its project, and the Status field."""
    options = [{"id": "o_todo", "name": "Todo"}, {"id": "o_prog", "name": "In Progress"}]
    nodes = [{"id": i, "project": {"id": p}} for i, p in items]
    field = {"id": "F_status", "options": options} if status_field else None
    return json.dumps({
        "data": {
            "repository": {"issue": {"projectItems": {"nodes": nodes}}},
            "repositoryOwner": {"projectV2": {"id": "P_1", "field": field}},
        }
    })  # fmt: skip


PROJECT_OUTPUTS = {"api graphql": status_target([("I_other", "P_9"), ("I_10", "P_1")])}


def test_github_reads_and_writes_comments(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(
        monkeypatch,
        {
            "api --paginate": '{"author_association":"OWNER","body":"first\\nline","id":11,"login":"octocat"}\n'
            '{"author_association":"NONE","body":"x","id":12,"login":null}\n'
        },
    )
    gh = GitHub(Path(), SETTINGS)

    assert gh.comments(5) == [Comment(11, "first\nline", OCTOCAT), Comment(12, "x", Author(None, "NONE"))]
    gh.add_comment(5, "hello")
    gh.edit_comment(12, "bye")

    assert calls[0] == [
        "gh", "api", "--paginate", "repos/{owner}/{repo}/issues/5/comments",
        "--jq", ".[] | {id, body, author_association, login: .user.login}",
    ]  # fmt: skip
    assert calls[1] == ["gh", "api", "-X", "POST", "repos/{owner}/{repo}/issues/5/comments", "-f", "body=hello"]
    assert calls[2] == ["gh", "api", "-X", "PATCH", "repos/{owner}/{repo}/issues/comments/12", "-f", "body=bye"]


def test_github_set_status_edits_the_issue_item_with_one_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = recorded_gh(monkeypatch, PROJECT_OUTPUTS)

    GitHub(Path(), SETTINGS).set_status(10, "In Progress")

    # One read, of the issue's own items and the project the repo's settings name: never the whole board,
    # which GitHub prices at hundreds of points.
    [read, edit] = calls
    assert read[:3] == ["gh", "api", "graphql"]
    for var in ("owner={owner}", "name={repo}", "number=10", "login=octocat", "project=7"):
        assert var in read
    assert "projectItems" in next(a for a in read if a.startswith("query="))
    assert edit == [
        "gh", "project", "item-edit", "--project-id", "P_1", "--id", "I_10",
        "--field-id", "F_status", "--single-select-option-id", "o_prog",
    ]  # fmt: skip


def test_github_set_status_refuses_an_issue_not_on_the_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On another project only, and on one the token cannot read, which GitHub answers as null.
    recorded_gh(monkeypatch, {"api graphql": status_target([("I_other", "P_9")]).replace("[", "[null, ", 1)})

    with pytest.raises(RefusalError) as e:
        GitHub(Path(), SETTINGS).set_status(99, "In Progress")
    assert e.value.code == "not_on_project"


def test_github_set_status_refuses_an_owner_github_does_not_know(monkeypatch: pytest.MonkeyPatch) -> None:
    unknown = {"data": {"repository": {"issue": {"projectItems": {"nodes": []}}}, "repositoryOwner": None}}
    calls = recorded_gh(monkeypatch, {"api graphql": json.dumps(unknown)})

    with pytest.raises(settings.SettingsError) as e:
        GitHub(Path(), SETTINGS).set_status(10, "Todo")
    assert e.value.field == "caliper.repo.owner"
    assert len(calls) == 1  # nothing written


def test_github_set_status_reads_the_project_through_its_owner_be_it_a_user_or_an_organization() -> None:
    assert "repositoryOwner(login: $login)" in issue.STATUS_TARGET
    assert "... on ProjectV2Owner" in issue.STATUS_TARGET
    assert "user(" not in issue.STATUS_TARGET


def test_github_set_status_names_a_missing_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_gh(monkeypatch, PROJECT_OUTPUTS)

    with pytest.raises(RuntimeError, match="no Status option 'Blocked'"):
        GitHub(Path(), SETTINGS).set_status(10, "Blocked")


def test_github_set_status_names_a_missing_status_field(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_gh(monkeypatch, {"api graphql": status_target([("I_10", "P_1")], status_field=False)})

    with pytest.raises(RuntimeError, match="no Status field"):
        GitHub(Path(), SETTINGS).set_status(10, "Todo")


def limits(graphql: int, core: int = 4000) -> str:
    """What gh api rate_limit answers: the points left of each budget, and when each resets."""
    return json.dumps({
        "resources": {
            "core": {"limit": 5000, "remaining": core, "reset": 1796898000},
            "graphql": {"limit": 5000, "remaining": graphql, "reset": 1796895153},
            "search": {"limit": 30, "remaining": 0, "reset": 1796891000},
        }
    })  # fmt: skip


def rate_limited_gh(monkeypatch: pytest.MonkeyPatch, said: str, answer: str | None) -> None:
    """GitHub turns down the command with what gh says, and gh api rate_limit answers, or fails when None."""

    real = issue.run

    def fake_run(argv: list[str], cwd: Path, _stdin: str | None = None) -> str:
        if argv[0] != "gh":
            return real(argv, cwd)
        if argv[1:3] == ["api", "rate_limit"] and answer is not None:
            return answer
        raise issue.CommandFailedError(argv, said)

    monkeypatch.setattr(issue, "run", fake_run)


PRIMARY = "GraphQL: API rate limit already exceeded for user ID 1."


@pytest.mark.parametrize(
    ("said", "answer", "when"),
    [
        (PRIMARY, limits(0), "after 2026-12-10T09:32:33Z"),  # the hourly GraphQL budget is spent
        (PRIMARY, limits(40), "after 2026-12-10T09:32:33Z"),  # a query cost more than the 40 points left
        ("HTTP 403: API rate limit exceeded for user ID 1.", limits(3000, 0), "after 2026-12-10T10:20:00Z"),
        ("HTTP 403: You have exceeded a secondary rate limit.", limits(3000), "in a minute"),
        (PRIMARY, None, "after the budget resets"),  # the limits could not be read
    ],
)
def test_a_rate_limited_command_is_refused_with_when_to_rerun(
    world: World, monkeypatch: pytest.MonkeyPatch, said: str, answer: str | None, when: str
) -> None:
    rate_limited_gh(monkeypatch, said, answer)

    result = execute(["next"], world.main, GitHub(world.main, SETTINGS))

    assert result["error"] == "rate_limited"
    assert said in result["message"]
    assert result["hint"].startswith(f"rerun {when}")


def test_another_failure_of_gh_is_not_read_as_a_rate_limit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    rate_limited_gh(monkeypatch, "HTTP 404: Not Found", limits(0))
    assert execute(["next"], world.main, GitHub(world.main, SETTINGS))["error"] == "command_failed"


OCTOCAT = Author("octocat", "OWNER")


def plan_node(n: int, **more: Any) -> str:
    repo = {"nameWithOwner": "octocat/repo"}
    node = {
        "number": n, "title": f"issue {n}", "authorAssociation": "OWNER", "author": {"login": "octocat"},
        "repository": repo, "labels": {"nodes": []}, "parent": None, "projectItems": {"nodes": []},
    }  # fmt: skip
    return json.dumps(node | more, ensure_ascii=False)


def on_project(number: int, owner: str, priority: str | None) -> dict[str, Any]:
    value = {"name": priority} if priority else None
    return {"project": {"number": number, "owner": {"login": owner}}, "fieldValueByName": value}


def test_github_reads_what_next_plans_from_in_one_query(monkeypatch: pytest.MonkeyPatch) -> None:
    here, there = {"nameWithOwner": "octocat/repo"}, {"nameWithOwner": "other/repo"}
    lines = [
        plan_node(62, title="Phase 2: Bootstrap", labels={"nodes": [{"name": "ask"}, {"name": "phase"}]}),
        plan_node(
            61,
            authorAssociation="NONE",
            author=None,
            parent={"number": 62, "repository": here},
            projectItems={
                "nodes": [
                    None,
                    on_project(7, "Octocat", "P0"),
                    on_project(7, "x", "P1"),
                    on_project(8, "octocat", "P2"),
                ]
            },
        ),
        plan_node(
            60,
            title="sixty\u2028one",
            parent={"number": 62, "repository": there},
            projectItems={"nodes": [on_project(7, "octocat", None)]},
        ),
    ]
    calls = recorded_gh(monkeypatch, {"api graphql": "\n".join(lines) + "\n"})

    assert GitHub(Path(), SETTINGS).issues_to_plan() == [
        OpenIssue(Issue(62, "OPEN", "Phase 2: Bootstrap"), OCTOCAT, is_phase=True),
        OpenIssue(Issue(61, "OPEN", "issue 61"), Author(None, "NONE"), parent=62, priority="P0"),
        OpenIssue(Issue(60, "OPEN", "sixty\u2028one"), OCTOCAT),
    ]
    [call] = calls
    assert call[:4] == ["gh", "api", "graphql", "--paginate"]
    assert {"owner={owner}", "name={repo}"} <= set(call)
    assert 'fieldValueByName(name: "Priority")' in next(a for a in call if a.startswith("query="))
    assert call[-2:] == ["--jq", ".data.repository.issues.nodes[]"]


def issue_node(n: int, title: str, comments: list[tuple[int, str]], total: int | None = None) -> str:
    nodes = [
        {"databaseId": i, "body": b, "authorAssociation": "OWNER", "author": {"login": "octocat"}} for i, b in comments
    ]
    count = len(comments) if total is None else total
    return json.dumps({"number": n, "title": title, "comments": {"totalCount": count, "nodes": nodes}})


def test_github_reads_open_issues_with_their_comments_in_one_query(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [issue_node(51, "Bootstrap", [(301, "a claim"), (302, "later")]), issue_node(52, "Other", [])]
    calls = recorded_gh(monkeypatch, {"api graphql": "\n".join(lines) + "\n"})

    assert GitHub(Path(), SETTINGS).open_issues_with_comments() == [
        (Issue(51, "OPEN", "Bootstrap"), [Comment(301, "a claim", OCTOCAT), Comment(302, "later", OCTOCAT)]),
        (Issue(52, "OPEN", "Other"), []),
    ]
    [call] = calls
    assert call[:4] == ["gh", "api", "graphql", "--paginate"]
    assert "-F" in call and "owner={owner}" in call and "name={repo}" in call
    assert call[-2:] == ["--jq", ".data.repository.issues.nodes[]"]


def test_github_reads_all_comments_of_an_issue_with_more_than_one_page(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(
        monkeypatch,
        {
            "api graphql": issue_node(51, "Long", [(399, "the last")], total=150) + "\n",
            "api --paginate": '{"id": 301, "body": "a claim", "author_association": "OWNER", "login": "octocat"}\n'
            '{"id": 399, "body": "the last", "author_association": "OWNER", "login": "octocat"}\n',
        },
    )

    assert GitHub(Path(), SETTINGS).open_issues_with_comments() == [
        (Issue(51, "OPEN", "Long"), [Comment(301, "a claim", OCTOCAT), Comment(399, "the last", OCTOCAT)])
    ]
    assert calls[1][:4] == ["gh", "api", "--paginate", "repos/{owner}/{repo}/issues/51/comments"]


def test_a_comment_holding_a_line_separator_is_read_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    comment = '{"id": 301, "body": "one\u0085two\u2028three", "author_association": "OWNER", "login": "octocat"}\n'
    recorded_gh(monkeypatch, {"api --paginate": comment})

    assert GitHub(Path(), SETTINGS).comments(51) == [Comment(301, "one\u0085two\u2028three", OCTOCAT)]


def node(n: int, state: str, title: str) -> str:
    return f'{{"id": "I_{n}", "number": {n}, "state": "{state}", "title": "{title}", "url": "u"}}'


def test_github_reads_sub_issues_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(
        monkeypatch,
        {
            "issue view": f"""{{"subIssues": {{"nodes": [
                {node(45, "CLOSED", "Record core 1")}, {node(46, "OPEN", "Record core 2")}
            ], "totalCount": 2}}}}"""
        },
    )

    assert GitHub(Path(), SETTINGS).sub_issues(61) == [
        Issue(45, "CLOSED", "Record core 1"),
        Issue(46, "OPEN", "Record core 2"),
    ]
    assert calls[0] == ["gh", "issue", "view", "61", "--json", "subIssues"]


def test_github_reads_the_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {"issue view": f'{{"parent": {node(61, "OPEN", "Phase 1: Record core")}}}'})

    assert GitHub(Path(), SETTINGS).parent(47) == Issue(61, "OPEN", "Phase 1: Record core")
    assert calls[0] == ["gh", "issue", "view", "47", "--json", "parent"]


def test_github_reads_no_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_gh(monkeypatch, {"issue view": '{"parent": null}'})

    assert GitHub(Path(), SETTINGS).parent(47) is None


def test_github_reads_blockers(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(
        monkeypatch,
        {"issue view": f"""{{"blockedBy": {{"nodes": [{node(46, "OPEN", "Record core 2")}], "totalCount": 1}}}}"""},
    )

    assert GitHub(Path(), SETTINGS).blockers(47) == [Issue(46, "OPEN", "Record core 2")]
    assert calls[0] == ["gh", "issue", "view", "47", "--json", "blockedBy"]


def test_github_refuses_a_list_gh_cut_short(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_gh(
        monkeypatch,
        {"issue view": f"""{{"blockedBy": {{"nodes": [{node(46, "OPEN", "x")}], "totalCount": 51}}}}"""},
    )

    with pytest.raises(RuntimeError, match="51 blockedBy, more than gh returned"):
        GitHub(Path(), SETTINGS).blockers(47)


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


def test_the_label_workflow_removes_the_label_ready_adds() -> None:
    workflow = (Path(__file__).parents[2] / "src/caliper/files/workflows/pr-labels.yml").read_text()
    assert f"--remove-label {REVIEWED}" in workflow


def test_a_failed_look_up_of_a_permission_stops_the_command(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: FakeGitHub, login: str) -> str:
        raise CommandFailedError(["gh", "api"], "boom")

    monkeypatch.setattr(FakeGitHub, "permission", fail)
    world.gh.add_comment(7, issue.Claim("s-9", "2026-12-01T00:00:00Z").render(), "writer")

    assert world.run("start", "7", "work")["error"] == "command_failed"
    assert not world.worktree("7-work").exists()


def test_a_members_permission_is_looked_up_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {"api repos/{owner}/{repo}/collaborators/ann/permission": "write\n"})
    gh = GitHub(Path(), SETTINGS)

    assert [gh.is_writer(Author("ann", a)) for a in ("MEMBER", "COLLABORATOR", "OWNER")] == [True, True, True]
    assert not gh.is_writer(Author("ann", "NONE"))
    assert not gh.is_writer(Author(None, "MEMBER"))  # a deleted account
    assert calls == [["gh", "api", "repos/{owner}/{repo}/collaborators/ann/permission", "--jq", ".permission"]]


# the workflows that tell the repo's own people from outsiders, run as GitHub runs them: with bash -e


def run_workflow(tmp: Path, name: str, author: str, association: str, permission: str | None) -> tuple[int, list[str]]:
    """Run the workflow's one step against a gh that knows the author's permission, or fails to read it when None.

    Returns its exit status and the gh calls that change something."""
    workflow = (FILES / "workflows" / name).read_text()
    [script] = re.findall(r"^        run: \|\n((?:          .*\n|\n)+)", workflow, re.MULTILINE)
    log = tmp / "gh.log"
    log.write_text("")
    gh = tmp / "gh"
    answer = "exit 1" if permission is None else f"echo {permission}"
    gh.write_text(
        f'#!/bin/sh\ncase "$*" in\n"api repos/o/r/collaborators/{author}/permission --jq .permission") {answer} ;;\n'
        f'*) printf "%s\\n" "$1 $2 $3" >>"{log}" ;;\nesac\n'
    )
    gh.chmod(0o755)
    env = {
        "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}", "GH_REPO": "o/r", "NUMBER": "7", "LABELS": '["ask"]',
        "AUTHOR": author, "ASSOCIATION": association,
    }  # fmt: skip
    proc = subprocess.run(["bash", "-e", "-c", textwrap.dedent(script)], env=env, capture_output=True, check=False)
    return proc.returncode, log.read_text().splitlines()


@pytest.mark.parametrize(
    ("author", "association", "permission", "ours"),
    [
        ("ann", "OWNER", None, True),  # not looked up
        ("ann", "MEMBER", "admin", True),
        ("ann", "MEMBER", "write", True),
        ("ann", "MEMBER", "read", False),
        ("ann", "COLLABORATOR", "write", True),
        ("ann", "COLLABORATOR", "read", False),
    ],
)
def test_the_workflows_take_a_read_only_member_for_an_outsider(
    tmp_path: Path, author: str, association: str, permission: str | None, ours: bool
) -> None:
    lock = run_workflow(tmp_path, "lock-own-threads.yml", author, association, permission)
    assert lock == (0, ["api -X PUT"] if ours else [])
    if association != "OWNER":  # the job's own condition leaves the owner out
        forms = run_workflow(tmp_path, "outsider-forms.yml", author, association, permission)
        assert forms == (0, [] if ours else ["issue edit 7", "issue close 7", "issue comment 7"])


def test_the_outsider_forms_job_runs_for_everyone_but_the_owner() -> None:
    # GitHub evaluates the job's condition, which no test here can: only that it leaves the rest to the script is held.
    workflow = (FILES / "workflows" / "outsider-forms.yml").read_text()
    [condition] = re.findall(r"^    if: >-\n((?:      .*\n)+)", workflow, re.MULTILINE)
    assert re.findall(r"author_association.*", condition) == ["author_association != 'OWNER'"]


def test_the_workflows_close_an_outsiders_form_and_lock_dependabots_pr(tmp_path: Path) -> None:
    forms = run_workflow(tmp_path, "outsider-forms.yml", "ann", "NONE", None)
    assert forms == (0, ["issue edit 7", "issue close 7", "issue comment 7"])
    assert run_workflow(tmp_path, "lock-own-threads.yml", "dependabot[bot]", "NONE", None) == (0, ["api -X PUT"])


@pytest.mark.parametrize("name", ["lock-own-threads.yml", "outsider-forms.yml"])
def test_a_workflow_that_cannot_read_a_members_permission_fails_and_does_nothing(tmp_path: Path, name: str) -> None:
    assert run_workflow(tmp_path, name, "ann", "MEMBER", None) == (1, [])
