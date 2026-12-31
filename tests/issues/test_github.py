import json


from pathlib import Path


from typing import Any


import pytest


from caliper.core import settings


from caliper.core.github import Author


from caliper.core.reply import RefusalError


from caliper.issues import github


from caliper.issues.github import PR, Comment, GitHub, Issue, OpenIssue


from tests.support import (
    SETTINGS,
    World,
    recorded_gh,
    started,
)


# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")


def test_github_marks_a_pr_ready_and_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {"pr view": '{"headRefName": "12-work"}'})
    gh = GitHub(Path(), SETTINGS)

    assert gh.pr_branch(12) == "12-work"
    gh.set_draft(12, draft=False)
    gh.set_draft(12, draft=True)
    assert calls == [
        ["gh", "pr", "view", "12", "--json", "headRefName"],
        ["gh", "pr", "ready", "12"],
        ["gh", "pr", "ready", "12", "--undo"],
    ]


def ref(n: int, repo: str = "octocat/repo") -> str:
    return f'{{"id": "I_{n}", "number": {n}, "url": "{url(n, repo)}"}}'


PULL = "https://github.com/octocat/repo/pull"


def test_github_reads_issue_and_pr_state(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_gh(
        monkeypatch,
        {
            "issue view": '{"state": "OPEN", "stateReason": ""}',
            "pr list": f"""[
              {{"number": 27, "url": "{PULL}/27", "closingIssuesReferences": [{ref(10)}]}},
              {{"number": 26, "url": "{PULL}/26", "closingIssuesReferences": [{ref(24)}, {ref(10)}]}},
              {{"number": 25, "url": "{PULL}/25", "closingIssuesReferences": [{ref(24, "octocat/other")}]}}
            ]""",
        },
    )
    gh = GitHub(Path(), SETTINGS)

    assert gh.issue_state(10) == ("OPEN", "")
    assert gh.open_prs_linked(10) == [27, 26]
    assert gh.open_prs_linked(24) == [26]


def test_github_reads_prs_of_a_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(
        monkeypatch,
        {"pr list": '[{"headRefOid": "f39d0b8", "isCrossRepository": false, "number": 12, "state": "MERGED"}]'},
    )

    assert GitHub(Path(), SETTINGS).prs_of_branch("5-x") == [PR(12, "MERGED", "f39d0b8")]
    # Without --state, gh lists the open ones alone.
    assert calls == [
        ["gh", "pr", "list", "--head", "5-x", "--state", "all", "--json", "number,state,headRefOid,isCrossRepository"],
    ]


def test_a_forks_pr_from_a_branch_of_the_same_name_is_not_the_branchs(monkeypatch: pytest.MonkeyPatch) -> None:
    prs = [
        {"headRefOid": "f39d0b8", "isCrossRepository": True, "number": 13, "state": "OPEN"},
        {"headRefOid": "f39d0b8", "isCrossRepository": False, "number": 12, "state": "CLOSED"},
    ]
    recorded_gh(monkeypatch, {"pr list": json.dumps(prs)})

    assert GitHub(Path(), SETTINGS).prs_of_branch("5-x") == [PR(12, "CLOSED", "f39d0b8")]


def test_github_makes_an_issues_linked_branch_and_closes_and_reopens_it(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {})
    gh = GitHub(Path(), SETTINGS)

    gh.develop(5, "5-x")
    gh.close(5, "not planned")
    gh.reopen(5)
    assert calls == [
        ["gh", "issue", "develop", "5", "--name", "5-x", "--base", "main"],
        ["gh", "issue", "close", "5", "--reason", "not planned"],
        ["gh", "issue", "reopen", "5"],
    ]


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


NO_OWNER = '{"data": {"repository": {"issue": {"projectItems": {"nodes": []}}}, "repositoryOwner": null}}'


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


def test_github_set_status_asks_for_the_items_of_that_issue_and_the_status_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = recorded_gh(monkeypatch, PROJECT_OUTPUTS)

    GitHub(Path(), SETTINGS).set_status(10, "In Progress")

    query = next(a for a in calls[0] if a.startswith("query="))
    assert "issue(number: $number) { projectItems(" in query
    assert "projectV2(number: $project)" in query
    assert 'field(name: "Status")' in query


def test_github_set_status_refuses_an_issue_not_on_the_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On another project only, and on one the token cannot read, which GitHub answers as null.
    recorded_gh(monkeypatch, {"api graphql": status_target([("I_other", "P_9")]).replace("[", "[null, ", 1)})

    with pytest.raises(RefusalError) as e:
        GitHub(Path(), SETTINGS).set_status(99, "In Progress")
    assert e.value.code == "not_on_project"


def test_github_set_status_says_how_to_put_an_issue_on_the_project(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_gh(monkeypatch, {"api graphql": status_target([])})

    with pytest.raises(RefusalError) as e:
        GitHub(Path(), SETTINGS).set_status(99, "Todo")
    assert "gh project item-add 7 --owner octocat --url" in (e.value.hint or "")


def test_github_set_status_refuses_an_owner_github_does_not_know(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {"api graphql": NO_OWNER})

    with pytest.raises(settings.SettingsError) as e:
        GitHub(Path(), SETTINGS).set_status(10, "Todo")
    assert e.value.field == "caliper.repo.owner"
    assert len(calls) == 1  # nothing written


def test_github_set_status_reads_the_project_through_its_owner_be_it_a_user_or_an_organization() -> None:
    assert "repositoryOwner(login: $login)" in github.STATUS_TARGET
    assert "... on ProjectV2Owner" in github.STATUS_TARGET
    assert "user(" not in github.STATUS_TARGET


@pytest.mark.parametrize(
    ("answer", "error", "hint"),
    [
        (status_target([("I_7", "P_1")]), "no_status_option", "run caliper project sync"),  # it has no In Review
        (status_target([("I_7", "P_1")], status_field=False), "no_status_field", "check caliper.repo.project"),
        (
            status_target([("I_7", "P_9")]).replace("In Progress", "In Review"),
            "not_on_project",
            "gh project item-add 7",
        ),
        (NO_OWNER, "bad_settings", "Write the user or organization"),
    ],
)
def test_ready_refuses_a_project_that_cannot_take_the_status(
    world: World, monkeypatch: pytest.MonkeyPatch, answer: str, error: str, hint: str
) -> None:
    world.open_pr(started(world))
    calls = recorded_gh(monkeypatch, {"api graphql": answer})
    monkeypatch.setattr(world.gh, "set_status", GitHub(world.main, SETTINGS).set_status)

    result = world.run("ready", "7")

    assert (result["ok"], result["error"]) == (False, error)
    assert hint in result["hint"]
    assert len(calls) == 1  # the status is not written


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


def test_github_asks_for_every_open_issue_next_plans_from_page_by_page(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {})

    GitHub(Path(), SETTINGS).issues_to_plan()

    query = next(a for a in calls[0] if a.startswith("query="))
    assert "issues(states: OPEN, first: 100, after: $endCursor)" in query
    assert "pageInfo { hasNextPage endCursor }" in query  # gh --paginate stops at the first page without it


def test_github_is_asked_for_each_thing_next_reads_of_an_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {})

    GitHub(Path(), SETTINGS).issues_to_plan()

    query = " ".join(next(a for a in calls[0] if a.startswith("query=")).split())
    for asked in (
        "nodes { number title authorAssociation author { login } repository { nameWithOwner }",
        "labels(first: 100) { nodes { name } }",
        "parent { number repository { nameWithOwner } }",
        "project { number owner { ... on Organization { login } ... on User { login } } }",
    ):
        assert asked in query


def test_a_priority_is_read_when_the_settings_write_the_owner_in_capitals(monkeypatch: pytest.MonkeyPatch) -> None:
    items = {"nodes": [on_project(7, "octocat", "P0")]}
    recorded_gh(monkeypatch, {"api graphql": plan_node(61, projectItems=items)})

    [found] = GitHub(Path(), settings.RepoSettings("Octocat", 7)).issues_to_plan()
    assert found.priority == "P0"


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


def test_github_asks_for_every_open_issue_page_by_page_with_100_comments_each(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {})

    GitHub(Path(), SETTINGS).open_issues_with_comments()

    query = next(a for a in calls[0] if a.startswith("query="))
    assert "issues(states: OPEN, first: 100, after: $endCursor)" in query
    assert "pageInfo { hasNextPage endCursor }" in query  # gh --paginate stops at the first page without it
    assert "comments(last: 100) { totalCount" in query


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


def test_the_letters_are_read_in_the_same_repo() -> None:
    mail = GitHub(Path("repo"), SETTINGS).mail

    assert (mail.repo_dir, mail.path) == (Path("repo"), "repos/{owner}/{repo}")


def test_a_comment_holding_a_line_separator_is_read_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    comment = '{"id": 301, "body": "one\u0085two\u2028three", "author_association": "OWNER", "login": "octocat"}\n'
    recorded_gh(monkeypatch, {"api --paginate": comment})

    assert GitHub(Path(), SETTINGS).comments(51) == [Comment(301, "one\u0085two\u2028three", OCTOCAT)]


def url(n: int, repo: str = "octocat/repo") -> str:
    return f"https://github.com/{repo}/issues/{n}"


def node(n: int, state: str, title: str, repo: str = "octocat/repo") -> str:
    return f'{{"id": "I_{n}", "number": {n}, "state": "{state}", "title": "{title}", "url": "{url(n, repo)}"}}'


def blocked_by(blocker: str, total: int) -> str:
    return f'{{"blockedBy": {{"nodes": [{blocker}], "totalCount": {total}}}, "url": "{url(47)}"}}'


def test_github_reads_sub_issues_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(
        monkeypatch,
        {
            "issue view": f"""{{"subIssues": {{"nodes": [
                {node(45, "CLOSED", "Record core 1")}, {node(46, "OPEN", "Record core 2")},
                {node(45, "OPEN", "Theirs", "octocat/other")}
            ], "totalCount": 3}}, "url": "{url(61)}"}}"""
        },
    )

    assert GitHub(Path(), SETTINGS).sub_issues(61) == [
        Issue(45, "CLOSED", "Record core 1"),
        Issue(46, "OPEN", "Record core 2"),
        Issue(45, "OPEN", "Theirs", "octocat/other"),
    ]
    assert calls[0] == ["gh", "issue", "view", "61", "--json", "subIssues,url"]


def test_github_reads_the_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(
        monkeypatch, {"issue view": f'{{"parent": {node(61, "OPEN", "Phase 1: Record core")}, "url": "{url(47)}"}}'}
    )

    assert GitHub(Path(), SETTINGS).parent(47) == Issue(61, "OPEN", "Phase 1: Record core")
    assert calls[0] == ["gh", "issue", "view", "47", "--json", "parent,url"]


def test_github_names_the_repo_of_a_parent_in_another_one(monkeypatch: pytest.MonkeyPatch) -> None:
    parent = node(61, "OPEN", "Theirs", "other/repo")
    recorded_gh(monkeypatch, {"issue view": f'{{"parent": {parent}, "url": "{url(47)}"}}'})

    assert GitHub(Path(), SETTINGS).parent(47) == Issue(61, "OPEN", "Theirs", "other/repo")


def test_github_reads_the_state_of_an_issue_of_another_repo_there(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {"issue view": '{"state": "CLOSED", "stateReason": "COMPLETED"}'})

    assert GitHub(Path(), SETTINGS).issue_state(61, "other/repo") == ("CLOSED", "COMPLETED")
    assert calls == [["gh", "issue", "view", "61", "--repo", "other/repo", "--json", "state,stateReason"]]


def test_github_reads_no_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_gh(monkeypatch, {"issue view": f'{{"parent": null, "url": "{url(47)}"}}'})

    assert GitHub(Path(), SETTINGS).parent(47) is None


def test_github_reads_blockers(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(
        monkeypatch,
        {"issue view": blocked_by(node(46, "OPEN", "Record core 2"), 1)},
    )

    assert GitHub(Path(), SETTINGS).blockers(47) == [Issue(46, "OPEN", "Record core 2")]
    assert calls[0] == ["gh", "issue", "view", "47", "--json", "blockedBy,url"]


HIDDEN = '{"id": "", "number": 0, "state": "", "title": "", "url": ""}'


@pytest.mark.parametrize(
    ("answer", "error", "message"),
    [
        (blocked_by(HIDDEN, 1), "unreadable_link", "cannot be read with this gh login"),
        (blocked_by(node(46, "OPEN", "x"), 51), "too_many_links", "51 blockedBy, more than gh returned"),
    ],
)
def test_next_refuses_blockers_it_cannot_read_in_full(
    world: World, monkeypatch: pytest.MonkeyPatch, answer: str, error: str, message: str
) -> None:
    recorded_gh(monkeypatch, {"issue view": answer})
    monkeypatch.setattr(world.gh, "blockers", GitHub(world.main, SETTINGS).blockers)

    result = world.run("next")

    assert (result["ok"], result["error"]) == (False, error)
    assert message in result["message"]
    assert result["hint"]
