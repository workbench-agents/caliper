import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from caliper.core import github as core_github
from caliper.core.github import Author
from caliper.core.reply import CommandFailedError, RefusalError
from caliper.issues import cloud, issue, place, project
from caliper.issues.github import PR, Comment, Issue, OpenIssue
from tests.support import SETTINGS, World, git, started, write_settings

# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")

needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="the fake gh runs --jq through jq")

HERE, THERE = "octocat/repo", "other/repo"
GH = cloud.GitHub(Path(), SETTINGS)


def rest(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> list[str]:
    """A gh that answers a path of the REST API with what GitHub gives, cut down by --jq as gh does; an exception is
    raised. Returns the calls, each as its arguments after `gh api`, without the --jq."""
    calls: list[str] = []

    def fake_run(argv: list[str], _cwd: Path, _stdin: str | None = None) -> str:
        *said, jq = argv[2:] if "--jq" in argv else [*argv[2:], "", ""]
        calls.append(" ".join(said[:-1]))
        path = next(a for a in said if "repos/" in a)
        answer = answers.get(path)
        if isinstance(answer, CommandFailedError):
            raise answer
        if not jq:
            return ""
        assert answer is not None, f"unexpected call: {path}"
        return subprocess.run(
            ["jq", "-rc", jq], input=json.dumps(answer), capture_output=True, text=True, check=True
        ).stdout

    monkeypatch.setattr(core_github, "run", fake_run)
    return calls


def named(n: int, state: str = "open", repo: str = HERE, **more: Any) -> dict[str, Any]:
    """An issue as the REST API gives it."""
    urls = {
        "url": f"https://api.github.com/repos/{repo}/issues/{n}",
        "html_url": f"https://github.com/{repo}/issues/{n}",
    }
    return {"number": n, "title": f"issue {n}", "state": state, "state_reason": None, **urls, **more}


REPO = "repos/{owner}/{repo}"


@needs_jq
def test_the_state_of_an_issue_reads_as_on_the_users_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    rest(
        monkeypatch,
        {
            f"{REPO}/issues/7": named(7),
            f"repos/{THERE}/issues/7": named(7, "closed", THERE, state_reason="not_planned"),
        },
    )

    assert GH.issue_state(7) == ("OPEN", "")
    assert GH.issue_state(7, THERE) == ("CLOSED", "NOT_PLANNED")


def pull(n: int, state: str = "open", head: str | None = HERE, branch: str = "x", **more: Any) -> dict[str, Any]:
    repo = {"full_name": head} if head else None  # None: the fork was deleted
    return {
        "number": n, "state": state, "merged_at": None, "body": None,
        "head": {"sha": f"sha{n}", "ref": branch, "repo": repo},
        "base": {"repo": {"full_name": HERE}}, **more,
    }  # fmt: skip


@needs_jq
def test_the_prs_of_a_branch_are_this_repos_and_say_whether_they_merged(monkeypatch: pytest.MonkeyPatch) -> None:
    found = [pull(4), pull(3, "closed", merged_at="2026-01-01T00:00:00Z"), pull(2, "closed")]
    forks = [pull(5, head="ann/repo"), pull(6, head=None)]
    calls = rest(monkeypatch, {f"{REPO}/pulls?state=all&head={{owner}}:7-x&per_page=100": [*forks, *found]})

    assert GH.prs_of_branch("7-x") == [PR(4, "OPEN", "sha4"), PR(3, "MERGED", "sha3"), PR(2, "CLOSED", "sha2")]
    assert calls[0].startswith("--paginate ")


@needs_jq
@pytest.mark.parametrize(
    ("body", "links"),
    [
        ("Closes #7", True),
        ("Some words.\n\nfixes: #7.", True),
        ("Resolved octocat/Repo#7", True),
        ("Fixed https://github.com/octocat/repo/issues/7", True),
        ("Closes #8, closes #7", True),
        ("Closes #77", False),
        ("Closes other/repo#7", False),
        ("As `Closes #7` says", False),
        ("```\nCloses #7\n```", False),
        ("See #7", False),
        ("<!-- Closes #7 -->", False),
        (None, False),
    ],
)
def test_a_pr_is_linked_to_the_issue_its_text_closes(
    monkeypatch: pytest.MonkeyPatch, body: str | None, links: bool
) -> None:
    rest(monkeypatch, {f"{REPO}/pulls?state=open&base=main&per_page=100": [pull(3), pull(4, body=body)]})

    assert GH.open_prs_linked(7) == ([4] if links else [])


@needs_jq
def test_a_pr_from_the_issues_branch_is_linked_whatever_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    found = [pull(3, branch="7-x"), pull(4, branch="77-x"), pull(5, head="ann/repo", branch="7-x")]
    rest(monkeypatch, {f"{REPO}/pulls?state=open&base=main&per_page=100": found})

    assert GH.open_prs_linked(7) == [3]


@needs_jq
def test_the_number_of_a_pr_is_refused_as_an_issue(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    rest(monkeypatch, {f"{REPO}/issues/7": named(7, pull_request={"url": "x"})})
    monkeypatch.setattr(world.gh, "issue_state", GH.issue_state)

    for command in (["start", "7", "x"], ["finish", "7", "--not-planned"]):
        assert world.run(*command)["error"] == "is_a_pull_request"
    assert world.gh.calls == []


@needs_jq
def test_a_pr_is_marked_through_the_proxy_and_an_issue_closed_and_reopened(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = {f"{REPO}/pulls/4": pull(4, branch="7-x", draft=True)}
    calls = rest(monkeypatch, answers)

    assert GH.pr_branch(4) == "7-x"
    GH.set_draft(4, draft=True)
    GH.set_draft(4, draft=False)
    answers[f"{REPO}/pulls/4"]["draft"] = False
    GH.set_draft(4, draft=False)
    GH.set_draft(4, draft=True)
    GH.close(7, "not planned")
    GH.reopen(7)
    assert [call for call in calls if call.startswith("-X")] == [
        f"-X POST {REPO}/pulls/4/ccr/ready_for_review",
        f"-X POST {REPO}/pulls/4/ccr/convert_to_draft",
        f"-X PATCH {REPO}/issues/7 -f state=closed -f state_reason=not_planned",
        f"-X PATCH {REPO}/issues/7 -f state=open",
    ]


@needs_jq
def test_sub_issues_and_blockers_are_read_in_order_and_told_by_their_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    counts: dict[str, Any] = {
        "sub_issues_summary": {"total": 2},
        "issue_dependencies_summary": {"blocked_by": 0, "total_blocked_by": 1},
    }
    rest(
        monkeypatch,
        {
            f"{REPO}/issues/7": named(7, **counts),
            f"{REPO}/issues/7/sub_issues?per_page=100": [named(9, "closed"), named(8, repo=THERE)],
            f"{REPO}/issues/7/dependencies/blocked_by?per_page=100": [named(6, "closed")],
        },
    )

    assert GH.sub_issues(7) == [Issue(9, "CLOSED", "issue 9"), Issue(8, "OPEN", "issue 8", THERE)]
    assert GH.blockers(7) == [Issue(6, "CLOSED", "issue 6")]


@needs_jq
def test_a_linked_issue_that_is_counted_and_not_listed_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    counts: dict[str, Any] = {"sub_issues_summary": {"total": 2}, "issue_dependencies_summary": {"total_blocked_by": 1}}
    rest(
        monkeypatch,
        {
            f"{REPO}/issues/7": named(7, **counts),
            f"{REPO}/issues/7/sub_issues?per_page=100": [named(9)],
            f"{REPO}/issues/7/dependencies/blocked_by?per_page=100": [],
        },
    )

    for read in (GH.sub_issues, GH.blockers):
        with pytest.raises(RefusalError) as refused:
            read(7)
        assert refused.value.code == "unreadable_link"


def failed(stderr: str) -> CommandFailedError:
    return CommandFailedError(["gh", "api"], stderr)


@needs_jq
def test_the_parent_is_read_where_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    up, across = named(5), named(5, repo=THERE)
    rest(
        monkeypatch,
        {
            f"{REPO}/issues/7": named(7, parent_issue_url=up["url"]),
            f"{REPO}/issues/8": named(8, parent_issue_url=across["url"]),
            f"{REPO}/issues/9": named(9, parent_issue_url=None),
            up["url"]: up,
            across["url"]: across,
        },
    )

    assert GH.parent(7) == Issue(5, "OPEN", "issue 5")
    assert GH.parent(8) == Issue(5, "OPEN", "issue 5", THERE)
    assert GH.parent(9) is None


@needs_jq
@pytest.mark.parametrize(
    ("stderr", "raised"),
    [
        ("gh: Not Found (HTTP 404)", RefusalError),
        ("gh: API rate limit exceeded (HTTP 403)", CommandFailedError),
        ("gh: Bad Gateway (HTTP 502)", CommandFailedError),
    ],
)
def test_only_a_parent_that_is_hidden_is_called_unreadable(
    monkeypatch: pytest.MonkeyPatch, stderr: str, raised: type[Exception]
) -> None:
    up = named(5, repo=THERE)["url"]
    rest(monkeypatch, {f"{REPO}/issues/7": named(7, parent_issue_url=up), up: failed(stderr)})

    with pytest.raises(raised):
        GH.parent(7)


PEOPLE: dict[str, Any] = {"user": {"login": "ann"}, "author_association": "MEMBER", "labels": []}


@needs_jq
def test_the_open_issues_are_read_without_the_prs_among_them(monkeypatch: pytest.MonkeyPatch) -> None:
    up = named(5)["url"]
    found = [
        named(5, comments=0, **PEOPLE) | {"labels": [{"name": "ask"}, {"name": "phase"}]},
        named(7, comments=1, parent_issue_url=up, **PEOPLE),
        named(8, comments=0, parent_issue_url=named(5, repo=THERE)["url"], **PEOPLE),
        named(9, comments=3, pull_request={}, **PEOPLE),
    ]
    comment = {"id": 1, "body": "hello", **PEOPLE}
    calls = rest(
        monkeypatch,
        {f"{REPO}/issues?state=open&per_page=100": found, f"{REPO}/issues/7/comments": [comment]},
    )
    ann = Author("ann", "MEMBER")

    assert GH.open_issues_with_comments() == [
        (Issue(5, "OPEN", "issue 5"), []),
        (Issue(7, "OPEN", "issue 7"), [Comment(1, "hello", ann)]),
        (Issue(8, "OPEN", "issue 8"), []),
    ]
    assert all(call.startswith("--paginate ") for call in calls)
    assert GH.issues_to_plan() == [
        OpenIssue(Issue(5, "OPEN", "issue 5"), ann, is_phase=True),
        OpenIssue(Issue(7, "OPEN", "issue 7"), ann, parent=5),
        OpenIssue(Issue(8, "OPEN", "issue 8"), ann),
    ]


@pytest.fixture
def in_the_cloud(world: World, monkeypatch: pytest.MonkeyPatch) -> World:
    """The world as a cloud session has it: no project, and no way to delete a branch on GitHub."""
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    world.gh.no_status = cloud.NO_STATUS
    return world


def test_start_ready_and_draft_say_that_the_status_was_not_set(in_the_cloud: World) -> None:
    world = in_the_cloud
    replies = [world.run("start", "7", "work")]
    world.open_pr("7-work")
    replies += [world.run("ready", "7"), world.run("draft", "7")]

    assert [(r["ok"], r["status"], r["status_note"]) for r in replies] == [(True, None, cloud.NO_STATUS)] * 3
    assert world.gh.status == {}


def test_start_pushes_the_new_branch_from_main(in_the_cloud: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world = in_the_cloud
    monkeypatch.setattr(world.gh, "develop", cloud.GitHub(world.main, SETTINGS).develop)

    assert world.run("start", "7", "work")["ok"] is True
    assert git(world.origin, "rev-parse", "7-work") == git(world.origin, "rev-parse", "main")


def test_finish_closes_the_issue_when_the_remote_branch_cannot_be_deleted(in_the_cloud: World) -> None:
    world = in_the_cloud
    branch = started(world)
    world.open_pr(branch).state = "CLOSED"
    hook = world.origin / "hooks" / "update"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)

    result = world.run("finish", "7", "--not-planned")

    assert (result["ok"], result["state"]) == (True, "CLOSED")
    assert result["removed"][0]["remote"] == "kept: a cloud session may not delete it"
    assert result["removed"][0]["local"] == "deleted"


FOOTER = "\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_"


def test_the_footer_the_proxy_adds_is_no_part_of_a_letter(in_the_cloud: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world, mail = in_the_cloud, in_the_cloud.gh.mail
    add, edit = mail.add, mail.edit
    monkeypatch.setattr(mail, "add", lambda n, body: add(n, body + FOOTER))
    monkeypatch.setattr(mail, "edit", lambda comment, body: edit(comment, body + FOOTER))

    url = world.letter("send", "7", title="Hello", text="One")["letter"]
    again = world.letter("send", "7", title="Hello", text="One")
    replies = [world.letter("reply", url, text="Two") for _ in range(2)]
    closed = world.letter("close", url, "--as", "done", text="Three")

    assert again["error"] == "letter_exists"
    assert [r["changed"] for r in replies] == [True, False]
    assert (closed["text"], [a["text"] for a in closed["answers"]]) == ("One", ["Two", "Three"])
    assert world.gh.bodies(7)[0].count("Generated by") == 1


def test_start_refuses_the_name_of_a_branch_it_cannot_delete(in_the_cloud: World) -> None:
    world = in_the_cloud
    world.open_pr(started(world)).state = "CLOSED"

    result = world.run("start", "7", "work")

    assert (result["ok"], result["error"]) == (False, "branch_kept")
    assert world.worktree("7-work").exists()
    assert world.run("start", "7", "again")["ok"] is True


def test_next_is_refused_as_no_priority_can_be_read(in_the_cloud: World) -> None:
    result = in_the_cloud.run("next")

    assert (result["ok"], result["error"]) == (False, "not_in_cloud")
    assert "user's machine" in result["hint"]


PROXY = failed("gh: GitHub GraphQL is not available from Claude Code sessions; use the REST API (HTTP 403)")


def test_a_command_the_proxy_turns_down_says_where_it_works(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    def refuse(*_: Any) -> str:
        raise PROXY

    monkeypatch.setattr(core_github, "run", refuse)

    for reply in (
        project.execute(["sync"], world.main, project.GitHub(world.main, SETTINGS)),
        place.execute(["place", "7", "--phase", "1"], world.main, place.GitHub(world.main, SETTINGS)),
    ):
        assert (reply["ok"], reply["error"]) == (False, "not_in_cloud")


@pytest.mark.parametrize(("where", "kind"), [("true", cloud.GitHub), (None, issue.GitHub)])
def test_a_cloud_session_reaches_github_its_own_way(
    world: World, monkeypatch: pytest.MonkeyPatch, where: str | None, kind: type
) -> None:
    write_settings(world.main)
    used: list[tuple[type, str | None]] = []
    monkeypatch.setattr(
        issue, "dispatch", lambda _argv, _repo, connect: used.append((type(connect()), connect().no_status)) or {}
    )
    if where:
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", where)

    assert issue.execute(["next"], world.main)["ok"] is True
    assert used == [(kind, cloud.NO_STATUS if where else None)]
