import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from caliper.issues import project
from caliper.issues.project import (
    CREATE_FIELD,
    CREATE_VIEW,
    ITEMS_QUERY,
    MOVE,
    OPEN_ISSUES_QUERY,
    PHASES_QUERY,
    PROJECT_QUERY,
    SELECTS,
    STATUSES,
    SUB_ISSUES_QUERY,
    UPDATE_OPTIONS,
    UPDATE_VIEW,
    VIEWS,
    GitHub,
    execute,
    kept,
    moves,
)
from tests.support import MAY_WRITE, READ_ONLY, SETTINGS, KnownPeople, author, recorded_gh, write_settings

REPO = Path(__file__).parents[2]
NAME = "dima-lurie/blueprint"
FIELDS = sorted({f for v in VIEWS for f in v.fields} | set(SELECTS))


def live_view(v: project.View, n: int) -> dict[str, Any]:
    return {
        "id": f"V{n}",
        "name": v.name,
        "layout": v.layout,
        "filter": v.filter,
        "fields": list(reversed(v.fields)),  # GitHub reports them in an order of its own
        "group": [v.group_by] if v.group_by else [],
    }


@dataclass
class FakeBoard(KnownPeople, GitHub):
    """The project and the repo's issues as GitHub's GraphQL API answers for them, in memory."""

    fields: list[str] = field(default_factory=lambda: list(FIELDS))
    options: list[dict[str, str]] = field(
        default_factory=lambda: [
            {"id": f"O{k}", "name": s.name, "color": s.color, "description": s.description}
            for k, s in enumerate(STATUSES)
        ]
    )
    others: dict[str, list[dict[str, str]]] = field(  # the options of the single-select fields but Status
        default_factory=lambda: {
            name: [
                {"id": f"{name}{k}", "name": c.name, "color": c.color, "description": c.description}
                for k, c in enumerate(spec)
            ]
            for name, spec in SELECTS.items()
            if name != "Status"
        }
    )
    views: list[dict[str, Any]] = field(default_factory=lambda: [live_view(v, k) for k, v in enumerate(VIEWS)])
    items: list[dict[str, Any]] = field(default_factory=list)  # in the project's order
    phase_issues: list[dict[str, Any]] = field(default_factory=list)  # number, title, who filed it
    subs: dict[int, list[int]] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    off: set[int] = field(default_factory=set)  # open issues that are not on the project
    late: set[int] = field(default_factory=set)  # issues on the project that GitHub does not list yet
    foreign: set[int] = field(default_factory=set)  # sub-issues that are another repo's
    owner_known: bool = True  # False: GitHub has no account of the owner's name

    def __post_init__(self) -> None:
        super().__init__(Path(), SETTINGS)

    def add(self, *numbers: int, state: str = "OPEN", repo: str = NAME) -> None:
        for n in numbers:
            self.items.append({"id": f"I{n}" if repo == NAME else f"X{n}", "number": n, "state": state, "repo": repo})

    def add_other(self, item_id: str) -> None:
        """A pull request or a draft: an item with no issue behind it."""
        self.items.append({"id": item_id, "number": None, "state": None, "repo": None})

    def phase(self, n: int, title: str, subs: list[int], who: str = "OWNER") -> None:
        self.phase_issues.append({"number": n, "title": title, "who": who})
        self.subs[n] = subs

    def order(self) -> list[int | str]:
        return [i["number"] if i["repo"] == NAME else i["id"] for i in self.items]

    def repo_name(self) -> str:
        return NAME

    def _sub_nodes(self, n: int) -> dict[str, Any]:
        nodes = [
            {
                "number": s,
                "repository": {"nameWithOwner": "someone/else" if s in self.foreign else NAME},
                "subIssuesSummary": {"total": len(self.subs.get(s, []))},
            }
            for s in self.subs.get(n, [])
        ]
        return {"totalCount": len(nodes), "nodes": nodes}

    def _field_id(self, name: str) -> str:
        return f"F-{name}"

    def _pages(self, query: str, jq: str, **fields: str) -> list[Any]:
        if query is ITEMS_QUERY:
            return [
                {
                    "id": i["id"],
                    "content": None
                    if i["number"] is None
                    else {"number": i["number"], "state": i["state"], "repository": {"nameWithOwner": i["repo"]}},
                }
                for i in self.items
                if i["number"] not in self.late
            ]
        if query is OPEN_ISSUES_QUERY:
            on = {i["number"] for i in self.items if i["repo"] == NAME and i["state"] == "OPEN"}
            return [{"number": n} for n in sorted(on | self.off, reverse=True)]
        assert query is PHASES_QUERY
        return [
            {"number": p["number"], "title": p["title"], "authorAssociation": author(p["who"]).association}
            | {"author": {"login": author(p["who"]).login}, "subIssues": self._sub_nodes(p["number"])}
            for p in self.phase_issues
        ]

    def _graphql(self, query: str, variables: dict[str, Any]) -> Any:
        by_id = {self._field_id(f): f for f in self.fields}
        if query is PROJECT_QUERY and not self.owner_known:
            return {"repositoryOwner": None}
        if query is PROJECT_QUERY:
            fields: list[dict[str, Any]] = [{"id": self._field_id(f), "name": f} for f in self.fields]
            for f in fields:
                if f["name"] == "Status":
                    f["options"] = self.options
                elif f["name"] in self.others:
                    f["options"] = self.others[f["name"]]
            views = [
                {
                    "id": v["id"], "name": v["name"], "layout": v["layout"], "filter": v["filter"],
                    "fields": {"nodes": [{"name": f} for f in v["fields"]]},
                    "groupByFields": {"nodes": [{"name": g} for g in v["group"]]},
                }
                for v in self.views
            ]  # fmt: skip
            return {
                "repositoryOwner": {"projectV2": {"id": "P", "fields": {"nodes": fields}, "views": {"nodes": views}}}
            }
        if query is SUB_ISSUES_QUERY:
            return {"repository": {"issue": {"subIssues": self._sub_nodes(variables["number"])}}}
        if query is CREATE_VIEW:
            self.calls.append(f"create {variables['name']}")
            view = {"id": f"V{len(self.views) + 100}", "name": variables["name"], "filter": "", "group": []}
            view |= {"layout": variables["layout"], "fields": [by_id[f] for f in variables["fields"]]}
            self.views.append(view)
            return {"createProjectV2View": {"projectV2View": {"id": view["id"]}}}
        if query is UPDATE_VIEW:
            view = next(v for v in self.views if v["id"] == variables["view"])
            self.calls.append(f"update {view['name']}")
            view |= {"layout": variables["layout"], "filter": variables["filter"]}
            view["fields"] = [by_id[f] for f in variables["fields"]]
            return {}
        if query is UPDATE_OPTIONS:
            name = by_id[variables["field"]]
            self.calls.append(f"options {name}")
            live = self.options if name == "Status" else self.others[name]
            old = {o["id"] for o in live}
            assert all(o["id"] in old for o in variables["options"] if "id" in o)
            new = [o if "id" in o else o | {"id": f"new-{o['name']}"} for o in variables["options"]]
            if name == "Status":
                self.options = new
            else:
                self.others[name] = new
            return {}
        if query is CREATE_FIELD:
            self.calls.append(f"create field {variables['name']}")
            self.fields.append(variables["name"])
            self.others[variables["name"]] = [o | {"id": f"new-{o['name']}"} for o in variables["options"]]
            return {}
        assert query is MOVE
        self.calls.append("move")
        item = next(i for i in self.items if i["id"] == variables["item"])
        self.items.remove(item)
        at = (
            0
            if variables["after"] is None
            else 1 + next(k for k, i in enumerate(self.items) if i["id"] == variables["after"])
        )
        self.items.insert(at, item)
        return {}


def sync(board: FakeBoard, *flags: str) -> dict[str, Any]:
    return execute(["sync", *flags], Path(), board)


# the order


def test_items_go_in_build_order() -> None:
    board = FakeBoard()
    board.add(9, 3, 1, 4, 2, 6)
    board.add(5, state="CLOSED")
    board.add(8, 7)
    board.phase(2, "Phase 2: Later", [8, 4])
    board.phase(1, "Phase 1: First", [7, 3])

    result = sync(board)

    assert board.order() == [1, 7, 3, 2, 8, 4, 6, 9, 5]
    assert result["items"] == 9
    assert result["moved"] == board.calls.count("move")


def test_a_split_issue_is_followed_by_its_sub_issues_at_any_depth() -> None:
    board = FakeBoard()
    board.add(1, 2, 3, 4, 5, 6)
    board.phase(1, "Phase 1: First", [2, 6])
    board.subs[2] = [5, 3]
    board.subs[3] = [4]

    sync(board)

    assert board.order() == [1, 2, 5, 3, 4, 6]


def test_phases_go_by_the_number_in_their_title_and_closed_ones_keep_their_place() -> None:
    board = FakeBoard()
    board.add(30, 20, 31, 21)
    board.add(10, 11, state="CLOSED")
    board.phase(30, "Phase 3: Third", [31])
    board.phase(20, "Phase 2: Second", [21])
    board.phase(10, "Phase 1: Done", [11])

    sync(board)

    assert board.order() == [10, 11, 20, 21, 30, 31]


def test_phase_10_goes_after_phase_2() -> None:
    board = FakeBoard()
    board.add(4, 9)
    board.phase(4, "Phase 10: Later", [])
    board.phase(9, "Phase 2: First", [])

    sync(board)

    assert board.order() == [9, 4]


def test_a_phase_with_a_title_of_another_form_goes_after_the_numbered_ones() -> None:
    board = FakeBoard()
    board.add(5, 6, 7, 8)
    board.phase(7, "Someday", [])
    board.phase(8, "Old Phase 0: x", [])
    board.phase(6, "Phase 1: First", [])

    sync(board)

    assert board.order() == [6, 7, 8, 5]


@pytest.mark.parametrize("who", ["NONE", *READ_ONLY])
def test_an_outsiders_phase_is_not_a_phase(who: str) -> None:
    board = FakeBoard()
    board.add(3, 2, 1)
    board.phase(2, "Phase 1: Proposed", [3], who=who)

    result = sync(board)

    assert board.order() == [1, 2, 3]
    assert result["not_on_project"] == []


@pytest.mark.parametrize("who", MAY_WRITE)
def test_a_phase_of_a_member_or_collaborator_with_write_access_is_a_phase(who: str) -> None:
    board = FakeBoard()
    board.add(3, 2, 1)
    board.phase(2, "Phase 1: First", [3], who=who)

    sync(board)

    assert board.order() == [2, 3, 1]


def test_pull_requests_drafts_and_other_repos_issues_go_last_as_they_were() -> None:
    board = FakeBoard()
    board.add_other("PR1")
    board.add(2)
    board.add(1, repo="someone/else")
    board.add_other("D1")
    board.add(1)

    sync(board)

    assert board.order() == [1, 2, "PR1", "X1", "D1"]


def test_only_the_items_out_of_order_move() -> None:
    board = FakeBoard()
    board.add(1, 2, 9, 3, 4, 5)

    result = sync(board)

    assert board.order() == [1, 2, 3, 4, 5, 9]
    assert result["moved"] == 1


def test_a_repeated_sync_changes_nothing() -> None:
    board = FakeBoard()
    board.views = []
    board.options = board.options[:1]
    board.add(3, 1, 2)
    board.phase(2, "Phase 1: First", [3])
    sync(board)
    board.calls.clear()

    result = sync(board)

    assert board.calls == []
    assert result["moved"] == 0
    assert result["views_created"] == result["views_updated"] == result["fields_created"] == []
    assert result["options_added"] == {}


def test_a_dry_run_reports_and_changes_nothing() -> None:
    board = FakeBoard()
    board.views = board.views[1:]
    board.options = board.options[1:]
    board.add(2, 1)

    result = sync(board, "--dry-run")

    assert board.calls == []
    assert board.order() == [2, 1]
    assert result["dry_run"] is True
    assert result["moved"] == 1
    assert result["views_created"] == ["Build order"]
    assert result["options_added"] == {"Status": ["Todo"]}


def test_an_item_just_added_is_placed_before_the_project_lists_it() -> None:
    board = FakeBoard()
    board.add(1, 2, 3, 9)
    board.phase(1, "Phase 1: First", [2])
    board.phase(9, "Phase 2: New", [4])
    board.late = {9}

    result = execute(["sync"], Path(), board, added={9: "I9"})

    assert board.order() == [1, 2, 9, 3]
    assert result["items"] == 4
    assert result["not_on_project"] == [4]  # one that really is off it is still named


def test_an_item_just_added_that_the_project_lists_is_not_counted_twice() -> None:
    board = FakeBoard()
    board.add(1, 9)
    board.phase(1, "Phase 1: First", [])
    board.phase(9, "Phase 2: New", [])

    result = execute(["sync"], Path(), board, added={9: "I9"})

    assert (result["items"], result["moved"], result["not_on_project"]) == (2, 0, [])


def test_a_sub_issue_not_on_the_project_is_named() -> None:
    board = FakeBoard()
    board.add(1, 3)
    board.phase(1, "Phase 1: First", [2, 3])

    result = sync(board)

    assert result["not_on_project"] == [2]
    assert board.order() == [1, 3]
    assert any("item-add" in step for step in result["manual"])


def test_an_open_issue_in_no_phase_that_is_not_on_the_project_is_named() -> None:
    board = FakeBoard()
    board.add(1, 3)
    board.add(4, state="CLOSED")
    board.phase(1, "Phase 1: First", [6, 3])
    board.off = {5, 2, 6}

    result = sync(board)

    assert result["not_on_project"] == [6, 2, 5]  # those of a phase first, each once
    assert any("rerun caliper project sync" in step and "item-add" in step for step in result["manual"])


def test_an_issue_off_the_project_is_added_by_hand_only_when_a_rerun_still_names_it() -> None:
    board = FakeBoard()
    board.off = {5}

    [step] = sync(board)["manual"]

    rerun, _, then = step.partition("; ")
    assert rerun.startswith("rerun caliper project sync")
    assert then.startswith("add each issue still in not_on_project")


def test_an_issue_the_project_lists_late_is_named_until_it_does() -> None:
    board = FakeBoard()
    board.add(1, 2)
    board.late = {1, 2}

    result = sync(board)

    assert (result["items"], result["not_on_project"]) == (0, [1, 2])
    board.late = set()
    again = sync(board)
    assert (again["items"], again["not_on_project"]) == (2, [])
    assert not any("item-add" in step for step in again["manual"])


def test_another_repos_issue_of_the_same_number_does_not_stand_in_for_one_off_the_project() -> None:
    board = FakeBoard()
    board.add(2, repo="someone/else")
    board.off = {2}

    assert sync(board)["not_on_project"] == [2]


@pytest.mark.parametrize(
    ("current", "target", "stay"),
    [
        ([], [], set()),
        (["a", "b", "c"], ["a", "b", "c"], {"a", "b", "c"}),
        (["c", "b", "a"], ["a", "b", "c"], {"a"}),
        (["b", "d", "a", "c"], ["a", "b", "c", "d"], {"b", "c"}),
    ],
)
def test_the_longest_run_in_order_stays(current: list[str], target: list[str], stay: set[str]) -> None:
    assert len(kept(current, target)) == len(stay)
    placed = list(current)
    for item, after in moves(current, target):
        placed.remove(item)
        placed.insert(0 if after is None else placed.index(after) + 1, item)
    assert placed == target


# the statuses


def test_a_missing_status_is_added_in_its_place_and_the_others_keep_their_ids() -> None:
    board = FakeBoard()
    board.options = [o for o in board.options if o["name"] != "In Review"]
    board.options.append({"id": "O9", "name": "Blocked", "color": "RED", "description": "Waits"})

    result = sync(board)

    assert result["options_added"] == {"Status": ["In Review"]}
    assert [o["name"] for o in board.options] == ["Todo", "In Progress", "In Review", "Done", "Blocked"]
    assert [o["id"] for o in board.options] == ["O0", "O1", "new-In Review", "O3", "O9"]


def test_when_a_status_is_added_the_others_keep_their_color_and_description() -> None:
    board = FakeBoard()
    todo = board.options[0] | {"color": "PINK", "description": "Not started"}
    board.options = [todo]

    sync(board)

    assert board.options[0] == todo


def test_an_owner_github_does_not_know_is_refused_naming_the_setting(tmp_path: Path) -> None:
    board = FakeBoard(owner_known=False)

    reply = execute(["sync"], tmp_path, board)

    assert reply["ok"] is False
    assert reply["error"] == "bad_settings"
    assert reply["field"] == "caliper.repo.owner"
    assert board.calls == []


def test_the_board_is_read_through_its_owner_be_it_a_user_or_an_organization() -> None:
    # repositoryOwner, read as a ProjectV2Owner, answers for users and organizations alike; user(login:) did not.
    for query in (PROJECT_QUERY, ITEMS_QUERY):
        assert "repositoryOwner(login: $owner)" in query
        assert "... on ProjectV2Owner" in query
        assert "user(" not in query


def test_a_project_without_a_status_field_is_refused() -> None:
    board = FakeBoard()
    board.fields.remove("Status")

    result = sync(board)

    assert result["error"] == "no_status_field"
    assert result["hint"]


# the views


def test_missing_views_are_created_with_their_filter() -> None:
    board = FakeBoard()
    board.views = []

    result = sync(board)

    assert result["views_created"] == [v.name for v in VIEWS]
    assert [(v["name"], v["layout"], v["filter"], tuple(v["fields"])) for v in board.views] == [
        (v.name, v.layout, v.filter, v.fields) for v in VIEWS
    ]


def test_a_view_that_differs_is_updated() -> None:
    board = FakeBoard()
    board.views[1]["filter"] = "label:phase is:open"
    board.views[2]["fields"] = ["Title"]
    board.views[3]["layout"] = "BOARD_LAYOUT"

    result = sync(board)

    assert result["views_updated"] == ["Phases", "Board", "Not planned"]
    assert result["views_created"] == []
    assert board.calls == ["update Phases", "update Board", "update Not planned"]


def test_a_view_put_right_is_as_it_should_be_and_stays_so() -> None:
    board = FakeBoard()
    board.views[2] |= {"layout": "TABLE_LAYOUT", "filter": "label:phase", "fields": ["Title"]}

    assert sync(board)["views_updated"] == [VIEWS[2].name]

    view = board.views[2]
    assert (view["layout"], view["filter"], tuple(view["fields"])) == (
        VIEWS[2].layout,
        VIEWS[2].filter,
        VIEWS[2].fields,
    )
    assert sync(board)["views_updated"] == []


def test_other_views_are_kept_and_named() -> None:
    board = FakeBoard()
    board.views.append(
        {"id": "V9", "name": "View 1", "layout": "TABLE_LAYOUT", "filter": "", "fields": [], "group": []}
    )

    result = sync(board)

    assert result["other_views"] == ["View 1"]
    assert "View 1" in [v["name"] for v in board.views]


def test_a_grouping_the_api_cannot_set_is_a_manual_step_until_it_is_set() -> None:
    board = FakeBoard()
    board.views[0]["group"] = []

    assert sync(board)["manual"] == ["group the view 'Build order' by 'Parent issue': open it, View options > Group by"]
    board.views[0]["group"] = ["Parent issue"]
    assert sync(board)["manual"] == []


def test_a_view_of_a_field_the_project_lacks_is_refused() -> None:
    board = FakeBoard()
    board.fields.remove("Sub-issues progress")

    result = sync(board)

    assert result["error"] == "unknown_field"
    assert "Sub-issues progress" in result["message"]
    assert result["hint"]


# the command line


@pytest.mark.parametrize("argv", [[], ["sync", "extra"], ["sync", "--dry-run", "--dry-run"], ["order"]])
def test_other_arguments_are_refused(argv: list[str]) -> None:
    result = execute(argv, Path(), FakeBoard())

    assert result == {"ok": False, "error": "usage", "message": f"usage: {project.USAGE}"}


def test_more_sub_issues_than_one_page_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    board = FakeBoard()
    board.phase(1, "Phase 1: First", [2])
    real = board._sub_nodes

    def cut(n: int) -> dict[str, Any]:
        return real(n) | {"totalCount": 101}

    monkeypatch.setattr(board, "_sub_nodes", cut)

    result = sync(board)

    assert result["error"] == "too_many_sub_issues"


def test_a_crash_is_reported_as_internal(monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(*_: object, **__: object) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(project, "sync", crash)

    assert execute(["sync"], Path(), FakeBoard()) == {
        "ok": False,
        "error": "internal",
        "message": "ValueError: boom",
        "hint": "This is a bug in caliper.",
    }


def test_an_interrupt_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def stop(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(project, "sync", stop)

    assert execute(["sync"], Path(), FakeBoard())["error"] == "interrupted"


# gh itself


def fake_gh(tmp: Path, monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> Path:
    """A gh on PATH that answers by the first answer key found in its arguments or its input, and logs each call.

    tmp is the repo the script runs in, with its .workbench.toml."""
    write_settings(tmp)
    bin_dir, log = tmp / "fake-bin", tmp / "gh.log"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"answers = {json.dumps(answers)!r}\n"
        "stdin = sys.stdin.read() if '--input' in sys.argv else ''\n"
        f"open({str(log)!r}, 'a').write(json.dumps([sys.argv[1:], stdin]) + '\\n')\n"
        "said = ' '.join(sys.argv[1:]) + stdin\n"
        "for key, answer in json.loads(answers).items():\n"
        "    if key in said:\n"
        "        print(answer if isinstance(answer, str) else json.dumps(answer))\n"
        "        sys.exit(0)\n"
        "print('unexpected call', file=sys.stderr)\n"
        "sys.exit(1)\n"
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def test_the_script_runs_as_a_file_against_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    board = FakeBoard()
    board.add(2, 1)
    board.phase(1, "Phase 1: First", [2])
    board.subs[2] = [3]
    board.add(3)
    pages = {"items(first": board._pages(ITEMS_QUERY, ""), "labels:": board._pages(PHASES_QUERY, "")}
    log = fake_gh(
        tmp_path,
        monkeypatch,
        {
            "repo view": NAME,
            "items(first": "\n".join(json.dumps(n) for n in pages["items(first"]),
            "labels:": "\n".join(json.dumps(n) for n in pages["labels:"]),
            "issues(states": "\n".join(json.dumps({"number": n}) for n in (3, 2, 1)),
            "viewId": {"data": {}},
            "updateProjectV2ItemPosition": {"data": {}},
            "issue(number": {"data": board._graphql(SUB_ISSUES_QUERY, {"number": 2})},
            "projectV2(number": {"data": board._graphql(PROJECT_QUERY, {})},
        },
    )

    proc = subprocess.run(
        [sys.executable, "-m", "caliper", "project", "sync"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )  # fmt: skip

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout)["moved"] == 1
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    moved = [json.loads(stdin)["variables"] for argv, stdin in calls if "updateProjectV2ItemPosition" in stdin]
    assert len(moved) == 1
    assert moved[0]["project"] == "P"
    read = next(json.loads(stdin)["variables"] for argv, stdin in calls if "projectV2(number" in stdin)
    assert read == {"owner": SETTINGS.owner, "number": SETTINGS.project}  # the repo's settings


def test_the_items_are_those_of_the_project_the_settings_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = {"data": FakeBoard()._graphql(PROJECT_QUERY, {})}
    log = fake_gh(tmp_path, monkeypatch, {"repo view": NAME, "items(first": "", "projectV2(number": found})

    assert GitHub(tmp_path, SETTINGS).board().items == []

    calls = [json.loads(line)[0] for line in log.read_text().splitlines()]
    asked = next(argv for argv in calls if f"query={ITEMS_QUERY}" in argv)
    assert {f"owner={SETTINGS.owner}", f"number={SETTINGS.project}"} <= set(asked)


def test_the_issues_looked_for_on_the_board_are_the_open_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recorded_gh(monkeypatch, {"repo view": NAME, "api graphql": '{"number": 3}\n{"number": 1}\n'})

    assert GitHub(Path(), SETTINGS).open_issues() == [3, 1]
    assert "issues(states: OPEN," in next(a for a in calls[-1] if a.startswith("query="))


@pytest.mark.parametrize("query", [ITEMS_QUERY, PHASES_QUERY, OPEN_ISSUES_QUERY])
def test_the_items_the_phases_and_the_open_issues_are_read_to_the_last_page(query: str) -> None:
    assert "first: 100, after: $endCursor" in query
    assert "pageInfo { hasNextPage endCursor }" in query  # gh --paginate stops at the first page without it


def test_github_is_asked_who_filed_a_phase_and_for_its_title_and_sub_issues() -> None:
    assert "nodes { number title authorAssociation author { login } subIssues(first: 100) {" in PHASES_QUERY


def test_a_failing_gh_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gh(tmp_path, monkeypatch, {})

    proc = subprocess.run(
        [sys.executable, "-m", "caliper", "project", "sync"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )  # fmt: skip

    assert proc.returncode == 1
    reply = json.loads(proc.stdout)
    assert reply["error"] == "command_failed"
    assert "unexpected call" in reply["message"]


def test_a_rate_limited_gh_is_refused_with_when_to_rerun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    limits = {"core": {"limit": 5000, "remaining": 4000, "reset": 1796898000}}
    limits["graphql"] = {"limit": 5000, "remaining": 0, "reset": 1796895153}
    fake_gh(
        tmp_path, monkeypatch, {"rate_limit": {"resources": limits}}
    )  # every other call fails, as GitHub turns it down
    (tmp_path / "fake-bin" / "gh").write_text(
        (tmp_path / "fake-bin" / "gh").read_text().replace("'unexpected call'", "'API rate limit exceeded'")
    )

    proc = subprocess.run(
        [sys.executable, "-m", "caliper", "project", "sync"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )  # fmt: skip

    assert proc.returncode == 1
    reply = json.loads(proc.stdout)
    assert reply["error"] == "rate_limited"
    assert reply["hint"].startswith("rerun after 2026-12-10T09:32:33Z")


def test_a_bad_settings_file_is_refused_naming_its_key(tmp_path: Path) -> None:
    (tmp_path / ".workbench.toml").write_text('[caliper.repo]\nowner = "octocat"\nproject = 0\n')

    reply = execute(["sync"], tmp_path)

    assert reply["ok"] is False
    assert reply["error"] == "bad_settings"
    assert reply["field"] == "caliper.repo.project"


def test_a_bad_argument_is_refused_before_the_settings_are_read(tmp_path: Path) -> None:
    (tmp_path / ".workbench.toml").write_text("")

    assert execute(["sync", "--force"], tmp_path)["error"] == "usage"


# from the review


def test_phases_go_by_their_title_not_their_issue_number() -> None:
    board = FakeBoard()
    board.add(3, 9, 5, 4)
    board.phase(9, "Phase 1: First", [3])
    board.phase(4, "Phase 2: Second", [5])

    sync(board)

    assert board.order() == [9, 3, 4, 5]


def test_statuses_out_of_order_are_put_in_order_with_their_ids() -> None:
    board = FakeBoard()
    board.options = [board.options[k] for k in (0, 1, 3, 2)]  # Done before In Review

    result = sync(board)

    assert result["options_added"] == {}
    assert result["options_reordered"] == ["Status"]
    assert [o["name"] for o in board.options] == ["Todo", "In Progress", "In Review", "Done"]
    assert [o["id"] for o in board.options] == ["O0", "O1", "O2", "O3"]
    board.calls.clear()
    assert sync(board)["options_reordered"] == []
    assert board.calls == []


def test_another_repos_sub_issue_is_not_taken_for_this_repos_issue() -> None:
    board = FakeBoard()
    board.add(1, 2, 7)
    board.phase(2, "Phase 1: First", [7])
    board.foreign = {7}

    result = sync(board)

    assert board.order() == [2, 1, 7]
    assert result["not_on_project"] == []


def test_another_repos_sub_issue_missing_here_is_not_named() -> None:
    board = FakeBoard()
    board.add(2)
    board.phase(2, "Phase 1: First", [7])
    board.foreign = {7}

    assert sync(board)["not_on_project"] == []


def test_a_view_of_an_unknown_field_is_refused_before_anything_is_written() -> None:
    board = FakeBoard()
    board.options = board.options[1:]
    board.views = []
    board.fields.remove("Created")  # shown by the last views
    board.add(2, 1)

    result = sync(board)

    assert result["error"] == "unknown_field"
    assert board.calls == []


def test_an_outsiders_phase_off_the_project_is_named_as_an_open_issue_and_its_sub_issues_are_not_followed() -> None:
    board = FakeBoard()
    board.add(1)
    board.phase(2, "Phase 1: Proposed", [3], who="NONE")
    board.off = {2}  # 3 is closed

    assert sync(board)["not_on_project"] == [2]


# priority and size


@pytest.mark.parametrize("name", ["Priority", "Size"])
def test_a_missing_select_field_is_created_with_its_options(name: str) -> None:
    board = FakeBoard()
    board.fields.remove(name)
    del board.others[name]

    result = sync(board)

    assert result["fields_created"] == [name]
    assert [o["name"] for o in board.others[name]] == [c.name for c in SELECTS[name]]
    board.calls.clear()
    assert sync(board)["fields_created"] == []
    assert board.calls == []


def test_a_new_project_gets_every_field_and_view_and_the_steps_left_to_do_by_hand() -> None:
    board = FakeBoard(fields=[f for f in FakeBoard().fields if f not in {"Priority", "Size"}], others={}, views=[])

    result = sync(board)

    assert result["fields_created"] == list(board.others) == ["Priority", "Size"]
    assert result["views_created"] == [v.name for v in VIEWS]
    assert result["manual"] == ["group the view 'Build order' by 'Parent issue': open it, View options > Group by"]


def test_the_priorities_are_p0_p1_and_p2() -> None:
    board = FakeBoard()
    board.others["Priority"] = []

    assert sync(board)["options_added"] == {"Priority": ["P0", "P1", "P2"]}


def test_a_dry_run_creates_no_field() -> None:
    board = FakeBoard()
    board.fields.remove("Size")
    del board.others["Size"]

    result = sync(board, "--dry-run")

    assert result["fields_created"] == ["Size"]
    assert "Size" not in board.fields
    assert board.calls == []


def test_a_size_added_by_hand_is_kept_after_the_sizes() -> None:
    board = FakeBoard()
    board.others["Size"] = [o for o in board.others["Size"] if o["name"] != "M"]
    board.others["Size"].insert(0, {"id": "Size9", "name": "XXL", "color": "RED", "description": "Huge"})

    result = sync(board)

    assert result["options_added"] == {"Size": ["M"]}
    assert [o["name"] for o in board.others["Size"]] == ["XS", "S", "M", "L", "XL", "XXL"]
    assert board.calls == ["options Size"]
