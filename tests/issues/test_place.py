import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from caliper.issues import place
from caliper.issues.issue import CommandFailedError
from caliper.issues.phase import Phase
from caliper.issues.place import GitHub, Placing, SubIssue, execute
from tests.support import author, caliper, fake_gh


@dataclass
class FakeIssues(GitHub):
    """The repo's issues and phases, as GitHub has them, in memory."""

    phase_titles: dict[int, str] = field(default_factory=lambda: {1: "Phase 1: First", 2: "Phase 2: Second"})
    outsiders: set[int] = field(default_factory=set)  # labelled phase, filed by someone without write access
    closed: set[int] = field(default_factory=set)
    subs: dict[int, list[int]] = field(default_factory=lambda: {1: [10, 11, 12], 2: [20], 30: [31]})
    calls: list[str] = field(default_factory=list)  # every write
    fails_after: int | None = None  # gh fails once this many writes landed
    meanwhile: int | None = None  # someone else adds this one to the phase right before
    adds_first: bool = False  # GitHub puts an added sub-issue first, not last

    def phases(self) -> list[Phase]:
        return [
            Phase(n, f"I{n}", title, n not in self.closed, author("NONE" if n in self.outsiders else "OWNER"), ())
            for n, title in self.phase_titles.items()
        ]

    def placing(self, number: int, phase_number: int) -> Placing:
        parent = next((p for p, subs in self.subs.items() if number in subs), None)
        return Placing(
            f"I{number}",
            self.phase_titles.get(number, f"issue {number}"),
            number not in self.closed,
            number in self.phase_titles,
            f"I{parent}" if parent else None,
            f"#{parent}" if parent else None,
            parent in self.phase_titles,
            tuple(SubIssue(f"I{s}", f"#{s}", s not in self.closed) for s in self.subs.get(phase_number, [])),
        )

    def write(self, call: str) -> None:
        if self.fails_after is not None and len(self.calls) >= self.fails_after:
            raise CommandFailedError(["gh", "api"], "boom")
        self.calls.append(call)

    def add(self, phase_id: str, issue_id: str) -> list[str]:
        self.write(f"add {issue_id} to {phase_id}")
        n = int(issue_id[1:])
        for subs in self.subs.values():
            if n in subs:
                subs.remove(n)
        subs = self.subs.setdefault(int(phase_id[1:]), [])
        if self.meanwhile:
            subs.append(self.meanwhile)
        subs.insert(0 if self.adds_first else len(subs), n)
        return [f"I{s}" for s in subs]

    def move(self, phase_id: str, issue_id: str, **beside: str) -> None:
        # As GitHub was seen to do on 2026-12-22: before puts it right before that one, after right after.
        ((side, other),) = beside.items()
        self.write(f"move {issue_id} {side} {other}")
        subs = self.subs[int(phase_id[1:])]
        subs.remove(int(issue_id[1:]))
        at = subs.index(int(other[1:])) + (side == "after")
        subs.insert(at, int(issue_id[1:]))


def synced() -> dict[str, Any]:
    return {"ok": True, "moved": 2, "items": 9, "not_on_project": [], "manual": []}


def run(gh: FakeIssues, *argv: str) -> dict[str, Any]:
    return execute(["place", *argv], Path(), gh, sync=synced)


# its place


def test_an_issue_goes_last_in_the_phase() -> None:
    gh = FakeIssues()

    result = run(gh, "7", "--phase", "1")

    assert result == {
        "ok": True,
        "issue": 7,
        "phase": {"number": 1, "title": "Phase 1: First"},
        "from": None,
        "changed": True,
        "sub_issues": ["#10", "#11", "#12", "#7"],
        "board": {"ok": True, "moved": 2},
    }
    assert gh.subs[1] == [10, 11, 12, 7]
    assert gh.calls == ["add I7 to I1"]  # GitHub adds it last already


@pytest.mark.parametrize(("before", "order"), [("10", [7, 10, 11, 12]), ("12", [10, 11, 7, 12])])
def test_an_issue_goes_before_the_one_named(before: str, order: list[int]) -> None:
    gh = FakeIssues()

    result = run(gh, "7", "--phase", "1", "--before", before)

    assert gh.subs[1] == order
    assert result["sub_issues"] == [f"#{n}" for n in order]


def test_the_flags_go_in_either_order() -> None:
    gh = FakeIssues()

    assert run(gh, "7", "--before", "10", "--phase", "1")["ok"] is True
    assert gh.subs[1] == [7, 10, 11, 12]


def test_an_issue_leaves_the_phase_it_was_in() -> None:
    gh = FakeIssues()

    result = run(gh, "11", "--phase", "2", "--before", "20")

    assert result["from"] == "#1"
    assert (gh.subs[1], gh.subs[2]) == ([10, 12], [11, 20])


@pytest.mark.parametrize(
    ("argv", "order"),
    [
        (["12", "--phase", "1", "--before", "10"], [12, 10, 11]),
        (["10", "--phase", "1", "--before", "12"], [11, 10, 12]),
        (["10", "--phase", "1"], [11, 12, 10]),
    ],
)
def test_an_issue_moves_within_its_phase(argv: list[str], order: list[int]) -> None:
    gh = FakeIssues()

    run(gh, *argv)

    assert gh.subs[1] == order
    assert [c.split()[0] for c in gh.calls] == ["move"]


@pytest.mark.parametrize("argv", [["12", "--phase", "1"], ["10", "--phase", "1", "--before", "11"]])
def test_an_issue_in_its_place_is_left_there(argv: list[str]) -> None:
    gh = FakeIssues()

    assert run(gh, *argv)["changed"] is False
    assert gh.calls == []


def test_the_first_issue_of_a_phase() -> None:
    gh = FakeIssues()
    gh.subs[2] = []

    assert run(gh, "7", "--phase", "2")["sub_issues"] == ["#7"]


def test_an_issue_github_does_not_add_last_is_moved_last() -> None:
    gh = FakeIssues(adds_first=True)

    run(gh, "7", "--phase", "1")

    assert gh.subs[1] == [10, 11, 12, 7]


def test_an_issue_someone_else_adds_meanwhile_does_not_stop_it() -> None:
    gh = FakeIssues(meanwhile=99)
    gh.subs[2] = []

    assert run(gh, "7", "--phase", "2")["ok"] is True
    assert gh.subs[2] == [99, 7]


def test_an_issue_may_go_before_a_closed_one() -> None:
    gh = FakeIssues(closed={11})

    run(gh, "7", "--phase", "1", "--before", "11")

    assert gh.subs[1] == [10, 7, 11, 12]


def test_a_split_issue_is_placed_with_its_pieces() -> None:
    gh = FakeIssues()

    run(gh, "30", "--phase", "2")

    assert (gh.subs[2], gh.subs[30]) == ([20, 30], [31])


@pytest.mark.parametrize("cut", [0, 1])
def test_a_run_cut_short_is_finished_by_running_it_again(cut: int) -> None:
    gh = FakeIssues(fails_after=cut)

    result = run(gh, "20", "--phase", "1", "--before", "10")

    assert result["error"] == "command_failed"
    assert result["hint"] == "rerun the same command, which does what is left"
    gh.fails_after = None
    assert run(gh, "20", "--phase", "1", "--before", "10")["changed"] is True
    assert (gh.subs[1], gh.subs[2]) == ([20, 10, 11, 12], [])


# refusals


@pytest.mark.parametrize(
    ("argv", "error", "named"),
    [
        (["x", "--phase", "1"], "usage", "n"),
        (["7", "--phase", "x"], "usage", "phase"),
        (["7", "--phase", "1", "--before", "x"], "usage", "before"),
        (["7", "--phase", "7"], "usage", "phase"),
        (["7", "--phase", "1", "--before", "07"], "usage", "before"),
        (["7", "--phase", "10"], "not_a_phase", "phase"),
        (["7", "--phase", "3"], "not_a_phase", "phase"),  # filed by an outsider
        (["7", "--phase", "4"], "not_a_phase", "phase"),  # closed
        (["2", "--phase", "1"], "is_a_phase", "n"),
        (["3", "--phase", "1"], "is_a_phase", "n"),
        (["31", "--phase", "1"], "piece_of_an_issue", "n"),
        (["8", "--phase", "1"], "issue_not_open", "n"),
        (["4", "--phase", "1"], "issue_not_open", "n"),
        (["7", "--phase", "1", "--before", "20"], "not_in_phase", "before"),
    ],
)
def test_what_cannot_be_placed_is_refused_and_changes_nothing(argv: list[str], error: str, named: str) -> None:
    gh = FakeIssues(outsiders={3}, closed={4, 8})
    gh.phase_titles |= {3: "Phase 3: Proposed", 4: "Phase 4: Done"}

    result = run(gh, *argv)

    assert (result["ok"], result["error"], result["field"]) == (False, error, named)
    assert gh.calls == []


def test_the_refusals_say_what_to_do_instead() -> None:
    gh = FakeIssues(closed={11}, outsiders={3})
    gh.phase_titles[3] = "Phase 3: Proposed"

    assert "gh issue edit 3 --remove-label phase" in run(gh, "3", "--phase", "1")["hint"]
    assert "caliper phase move 2" in run(gh, "2", "--phase", "1")["hint"]
    assert "gh issue edit 31 --remove-parent" in run(gh, "31", "--phase", "1")["hint"]
    assert run(gh, "7", "--phase", "1", "--before", "20")["hint"] == "its open sub-issues, in order: #10, #12"
    assert run(gh, "20", "--phase", "2", "--before", "9")["hint"] == "its open sub-issues, in order: none"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["place"],
        ["place", "7"],
        ["place", "7", "1"],
        ["place", "7", "--phase"],
        ["place", "7", "--phase", "1", "--after", "2"],
        ["place", "7", "--before", "10"],
    ],
)
def test_other_arguments_are_refused(argv: list[str]) -> None:
    gh = FakeIssues()

    assert execute(argv, Path(), gh) == {"ok": False, "error": "usage", "message": f"usage: {place.USAGE}"}
    assert gh.calls == []


# gh itself


def named(number: int, repo: str = "octocat/repo", **more: Any) -> dict[str, Any]:
    return {"id": f"I{number}", "number": number, "repository": {"nameWithOwner": repo}, **more}


def answers(subs: list[dict[str, Any] | None], parent: dict[str, Any] | None = None) -> dict[str, Any]:
    first = {
        "number": 1, "id": "I1", "title": "Phase 1: First", "state": "OPEN",
        "authorAssociation": "OWNER", "author": {"login": "octocat"},
        "blockedBy": {"totalCount": 0, "nodes": []},
    }  # fmt: skip
    repo = {
        "nameWithOwner": "octocat/repo",
        "issue": {"id": "I7", "title": "Seven", "state": "OPEN", "labels": {"nodes": []}, "parent": parent},
        "phase": {"subIssues": {"totalCount": len(subs), "nodes": subs}},
    }
    added = {"nodes": [*({"id": s["id"]} for s in subs if s), {"id": "I7"}]}
    return {
        "addSubIssue": {"data": {"addSubIssue": {"issue": {"subIssues": added}}}},
        "reprioritizeSubIssue": {"data": {"reprioritizeSubIssue": {}}},
        "phase: issue(": {"data": {"repository": repo}},
        "blockedBy(first": json.dumps(first),
    }


def test_the_command_runs_against_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    parent = named(2, labels={"nodes": [{"name": "phase"}]})
    log = fake_gh(
        tmp_path, monkeypatch, answers([named(10, state="OPEN"), named(10, "other/repo", id="X", state="OPEN")], parent)
    )

    proc = caliper(tmp_path, "issue", "place", "7", "--phase", "1", "--before", "10")

    reply = json.loads(proc.stdout)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert reply["sub_issues"] == ["#7", "#10", "other/repo#10"]
    assert reply["from"] == "#2"
    assert reply["board"]["error"] == "command_failed"  # this gh has no board: the issue stays placed
    calls = [json.loads(line)[:2] for line in log.read_text().splitlines()]
    read = next(argv for argv, _ in calls if any("phase: issue(" in a for a in argv))
    assert {"owner={owner}", "name={repo}", "issue=7", "phase=1"} <= set(read)
    writes = [json.loads(stdin) for _, stdin in calls if "SubIssue(input" in stdin]
    assert [w["variables"] for w in writes] == [
        {"phase": "I1", "issue": "I7"},
        {"phase": "I1", "issue": "I7", "before": "I10"},
    ]
    assert "{issueId: $phase, subIssueId: $issue, replaceParent: true}" in writes[0]["query"]
    assert "{issueId: $phase, subIssueId: $issue, beforeId: $before, afterId: $after}" in writes[1]["query"]


def test_an_issue_moved_last_goes_after_the_last(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    here = named(1, labels={"nodes": [{"name": "phase"}]})
    log = fake_gh(tmp_path, monkeypatch, answers([named(7, state="OPEN"), named(10, state="OPEN")], here))

    assert json.loads(caliper(tmp_path, "issue", "place", "7", "--phase", "1").stdout)["ok"] is True

    writes = [json.loads(stdin) for _, stdin, _ in map(json.loads, log.read_text().splitlines()) if "Issue(in" in stdin]
    assert [w["variables"] for w in writes] == [{"phase": "I1", "issue": "I7", "after": "I10"}]


def test_a_sub_issue_github_does_not_list_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gh(tmp_path, monkeypatch, answers([named(10, state="OPEN"), None]))

    reply = json.loads(caliper(tmp_path, "issue", "place", "7", "--phase", "1").stdout)

    assert (reply["error"], reply["field"]) == ("too_many_sub_issues", "phase")


@pytest.mark.parametrize(
    ("said", "error"),
    [({"state": "CLOSED"}, "issue_not_open"), ({"labels": {"nodes": [{"name": "phase"}]}}, "is_a_phase")],
)
def test_the_issues_state_and_labels_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: dict[str, Any], error: str
) -> None:
    reply = answers([])
    reply["phase: issue("]["data"]["repository"]["issue"] |= said
    fake_gh(tmp_path, monkeypatch, reply)

    assert json.loads(caliper(tmp_path, "issue", "place", "7", "--phase", "1").stdout)["error"] == error


def test_a_sub_issues_state_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gh(tmp_path, monkeypatch, answers([named(10, state="CLOSED"), named(11, state="OPEN")]))

    reply = json.loads(caliper(tmp_path, "issue", "place", "7", "--phase", "1", "--before", "9").stdout)

    assert reply["hint"] == "its open sub-issues, in order: #11"


@pytest.mark.parametrize(("missing", "error"), [(7, "no_such_issue"), (8, "command_failed")])
def test_a_number_that_is_no_issue_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: int, error: str
) -> None:
    given = answers([])
    del given["phase: issue("]  # so that gh fails there, saying what GitHub says of a pull request too
    fake_gh(tmp_path, monkeypatch, given)
    gh = tmp_path / "fake-bin" / "gh"
    said = f"gh: Could not resolve to an Issue with the number of {missing}."
    gh.write_text(gh.read_text().replace("unexpected call", said))

    assert json.loads(caliper(tmp_path, "issue", "place", "7", "--phase", "1").stdout)["error"] == error


def test_a_parent_in_another_repo_is_named_with_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gh(tmp_path, monkeypatch, answers([], named(3, "other/repo", labels={"nodes": []})))

    reply = json.loads(caliper(tmp_path, "issue", "place", "7", "--phase", "1").stdout)

    assert reply["error"] == "piece_of_an_issue"
    assert "sub-issue of other/repo#3" in reply["message"]
