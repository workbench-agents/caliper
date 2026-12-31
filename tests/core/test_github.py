import json
import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

from caliper.core import github as core_github
from caliper.core.github import Author
from caliper.core.reply import CommandFailedError
from caliper.issues import claims, letter
from caliper.issues.github import GitHub
from caliper.issues.issue import execute
from tests.support import (
    FILES,
    SETTINGS,
    FakeGitHub,
    World,
    recorded_gh,
)


# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")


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

    real = core_github.run

    def fake_run(argv: list[str], cwd: Path, _stdin: str | None = None) -> str:
        if argv[0] != "gh":
            return real(argv, cwd)
        if argv[1:3] == ["api", "rate_limit"] and answer is not None:
            return answer
        raise CommandFailedError(argv, said)

    monkeypatch.setattr(core_github, "run", fake_run)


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


def test_a_rate_limited_letter_command_is_refused_the_same_way(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    rate_limited_gh(monkeypatch, PRIMARY, limits(0))

    result = letter.execute(["list", "7"], world.main, letter.GitHub(world.main, SETTINGS))

    assert result["error"] == "rate_limited"


def test_another_failure_of_gh_is_not_read_as_a_rate_limit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    rate_limited_gh(monkeypatch, "HTTP 404: Not Found", limits(0))
    assert execute(["next"], world.main, GitHub(world.main, SETTINGS))["error"] == "command_failed"


def test_a_failed_look_up_of_a_permission_stops_the_command(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: FakeGitHub, login: str) -> str:
        raise CommandFailedError(["gh", "api"], "boom")

    monkeypatch.setattr(FakeGitHub, "permission", fail)
    world.gh.add_comment(7, claims.Claim("s-9", "2026-12-01T00:00:00Z").render(), "writer")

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
        f'"issue edit "*) echo "$*" >>"{log}" ;;\n*) echo "$1 $2 $3" >>"{log}" ;;\nesac\n'
    )
    gh.chmod(0o755)
    [variables] = re.findall(r"^    env:\n((?:      .*\n)+)", workflow, re.MULTILINE)
    issue = "github.event.issue"
    github_gives = {
        "github.token": "t", "github.repository": "o/r", f"{issue}.number": "7", f"{issue}.user.login": author,
        f"{issue}.author_association": association, f"toJSON({issue}.labels.*.name)": '["ask", "ours"]',
    }  # fmt: skip
    env = {
        "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}",
        **{  # of the values joined by ||, that of an issue comes first
            name: github_gives[value.split(" || ")[0]]
            for name, value in re.findall(r"^ +([A-Z_]+): \$\{\{ (.+) \}\}$", variables, re.MULTILINE)
        },
    }
    proc = subprocess.run(["bash", "-e", "-c", textwrap.dedent(script)], env=env, capture_output=True, check=False)
    return proc.returncode, log.read_text().splitlines()


CLOSED_AS_A_PROPOSAL = [
    "issue edit 7 --add-label proposal --remove-label ask,ours",
    "issue close 7",
    "issue comment 7",
]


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
        assert forms == (0, [] if ours else CLOSED_AS_A_PROPOSAL)


def test_the_outsider_forms_job_leaves_out_the_owner_the_open_forms_and_an_issue_with_no_form() -> None:
    # GitHub evaluates the job's condition, which no test here can, so its text is held.
    workflow = (FILES / "workflows" / "outsider-forms.yml").read_text()
    [condition] = re.findall(r"^    if: >-\n((?:      .*\n)+)", workflow, re.MULTILINE)
    assert " ".join(condition.replace("github.event.issue.", "").split()).split(" && ") == [
        "author_association != 'OWNER'",
        "toJSON(labels) != '[]'",
        "!contains(labels.*.name, 'proposal')",
        "!contains(labels.*.name, 'bug')",
    ]


def test_the_outsider_forms_run_when_an_issue_is_opened_and_may_write_to_it() -> None:
    workflow = (FILES / "workflows" / "outsider-forms.yml").read_text()
    assert "\non:\n  issues:\n    types: [opened]\n\n" in workflow
    assert "\n    permissions:\n      issues: write\n    env:" in workflow


def test_the_workflows_close_an_outsiders_form_and_lock_dependabots_pr(tmp_path: Path) -> None:
    forms = run_workflow(tmp_path, "outsider-forms.yml", "ann", "NONE", None)
    assert forms == (0, CLOSED_AS_A_PROPOSAL)
    assert run_workflow(tmp_path, "lock-own-threads.yml", "dependabot[bot]", "NONE", None) == (0, ["api -X PUT"])


@pytest.mark.parametrize("name", ["lock-own-threads.yml", "outsider-forms.yml"])
def test_a_workflow_that_cannot_read_a_members_permission_fails_and_does_nothing(tmp_path: Path, name: str) -> None:
    assert run_workflow(tmp_path, name, "ann", "MEMBER", None) == (1, [])
