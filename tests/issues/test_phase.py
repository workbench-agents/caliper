import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from caliper.issues import phase
from caliper.core import github
from caliper.core.reply import CommandFailedError
from caliper.issues.phase import GitHub, Phase, execute
from tests.support import MAY_WRITE, READ_ONLY, SETTINGS, KnownPeople, author, caliper, fake_gh

GOAL = {"goal": "It works.", "done_when": ["Every sub-issue is closed."]}


@dataclass
class FakePhases(KnownPeople, GitHub):
    """The repo's issues labelled phase, as GitHub has them, in memory."""

    titles: dict[int, str] = field(default_factory=dict)
    closed: set[int] = field(default_factory=set)
    authors: dict[int, str] = field(default_factory=dict)  # who filed an issue, as author() takes it, when not OWNER
    blocked_by: dict[int, list[int]] = field(default_factory=dict)
    bodies: dict[int, str] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)  # every write
    last: int = 100  # the number of the issue filed last
    fails_after: int | None = None  # gh fails once this many writes landed
    stops: bool = False  # ... or the user interrupts it then
    doubled: list[list[int]] = field(default_factory=list)  # the open numbers after a write that left two alike
    reads_fail_after: int | None = None  # gh fails to list the phases once this many writes landed
    listed_late: bool = False  # GitHub does not list a new issue among the phases yet

    def __post_init__(self) -> None:
        super().__init__(Path(), SETTINGS)

    def add(self, number: int, title: str, *, closed: bool = False, who: str = "OWNER") -> None:
        self.titles[number] = title
        self.authors[number] = who
        if closed:
            self.closed.add(number)

    def phases(self) -> list[Phase]:
        if self.reads_fail_after is not None and len(self.calls) >= self.reads_fail_after:
            raise CommandFailedError(["gh", "api"], "boom")
        return [
            Phase(
                n,
                f"I{n}",
                title,
                n not in self.closed,
                author(self.authors[n]),
                tuple(f"I{b}" for b in self.blocked_by.get(n, [])),
            )
            for n, title in self.titles.items()
            if not (self.listed_late and n == self.last)
        ]

    def write(self, call: str) -> None:
        if self.fails_after is not None and len(self.calls) >= self.fails_after:
            if self.stops:
                raise KeyboardInterrupt
            raise CommandFailedError(["gh", "api"], "boom")
        self.calls.append(call)

    def numbers(self) -> list[int]:
        return sorted(int(t.split(":")[0].split()[1]) for n, t in self.titles.items() if n not in self.closed)

    def create(self, title: str, body: str) -> tuple[int, str]:
        self.last += 1
        self.write(f"create {self.last}")
        self.add(self.last, title)
        self.bodies[self.last] = body
        return self.last, f"https://github.com/octocat/repo/issues/{self.last}"

    def add_to_board(self, url: str) -> str:
        number = url.rsplit("/", 1)[-1]
        self.write(f"board {number}")
        return f"item {number}"

    def retitle(self, number: int, title: str) -> None:
        self.write(f"retitle {number}")
        self.titles[number] = title
        if len(set(self.numbers())) < len(self.numbers()):
            self.doubled.append(self.numbers())

    def block(self, phase: Phase, blocker: Phase) -> None:
        self.write(f"block {phase.number} by {blocker.number}")
        self.blocked_by.setdefault(phase.number, []).append(blocker.number)

    def unblock(self, phase: Phase, blocker: Phase) -> None:
        self.write(f"unblock {phase.number} by {blocker.number}")
        self.blocked_by[phase.number].remove(blocker.number)

    def chain(self) -> list[tuple[int, str, list[int]]]:
        """The open phases in the order of their titles, each with what blocks it."""
        return sorted(
            ((n, t, self.blocked_by.get(n, [])) for n, t in self.titles.items() if n not in self.closed),
            key=lambda found: int(found[1].split(":")[0].split()[1]),
        )


def three() -> FakePhases:
    """Three open phases, chained."""
    gh = FakePhases()
    gh.add(1, "Phase 1: First")
    gh.add(2, "Phase 2: Second")
    gh.add(3, "Phase 3: Third")
    gh.blocked_by = {2: [1], 3: [2]}
    return gh


def synced() -> dict[str, Any]:
    return {"ok": True, "moved": 2, "items": 9, "not_on_project": [], "manual": []}


def run(gh: FakePhases, *argv: str, stdin: dict[str, Any] | str | None = None) -> dict[str, Any]:
    text = stdin if isinstance(stdin, str) else json.dumps(stdin)
    return execute(list(argv), Path(), gh, stdin=text, sync=synced)


# phase new


def test_the_first_phase_is_number_one_with_the_forms_headings() -> None:
    gh = FakePhases()

    result = run(gh, "new", stdin={"name": "Foundations", **GOAL})

    assert result == {
        "ok": True,
        "phase": 101,
        "phases": [{"number": 101, "title": "Phase 1: Foundations"}],
        "renamed": [],
        "linked": [],
        "unlinked": [],
        "board": {"ok": True, "moved": 2},
    }
    assert gh.titles == {101: "Phase 1: Foundations"}
    assert gh.bodies[101] == "### Goal\n\nIt works.\n\n### Done when\n\n- Every sub-issue is closed.\n"


def test_a_new_phase_goes_last_blocked_by_the_one_before() -> None:
    gh = three()

    result = run(gh, "new", stdin={"name": "Fourth", **GOAL})

    assert gh.chain()[-1] == (101, "Phase 4: Fourth", [3])
    assert result["linked"] == [{"phase": 101, "blocked_by": 3}]
    assert gh.calls == ["create 101", "board 101", "block 101 by 3"]  # the phases before it are left as they are


def test_a_new_phase_before_another_renumbers_the_ones_after_and_relinks_the_chain() -> None:
    gh = three()

    result = run(gh, "new", "--before", "2", stdin={"name": "Wedge", **GOAL})

    assert gh.chain() == [
        (1, "Phase 1: First", []),
        (101, "Phase 2: Wedge", [1]),
        (2, "Phase 3: Second", [101]),
        (3, "Phase 4: Third", [2]),
    ]
    assert result["phases"] == [
        {"number": 1, "title": "Phase 1: First"},
        {"number": 101, "title": "Phase 2: Wedge"},
        {"number": 2, "title": "Phase 3: Second"},
        {"number": 3, "title": "Phase 4: Third"},
    ]
    assert [(r["number"], r["to"]) for r in result["renamed"]] == [
        (101, "Phase 5: Wedge"),  # aside, so no two phases share a number meanwhile
        (3, "Phase 4: Third"),
        (2, "Phase 3: Second"),
        (101, "Phase 2: Wedge"),
    ]
    assert gh.doubled == []
    assert result["unlinked"] == [{"phase": 2, "blocked_by": 1}]


def test_a_new_phase_before_the_first_takes_its_number() -> None:
    gh = three()

    run(gh, "new", "--before", "1", stdin={"name": "Zero", **GOAL})

    assert [(n, t) for n, t, _ in gh.chain()] == [
        (101, "Phase 1: Zero"),
        (1, "Phase 2: First"),
        (2, "Phase 3: Second"),
        (3, "Phase 4: Third"),
    ]
    assert gh.blocked_by[1] == [101]


def test_closed_phases_are_left_alone_and_a_link_to_one_is_kept() -> None:
    gh = FakePhases()
    gh.add(1, "Phase 1: Done", closed=True)
    gh.add(2, "Phase 2: Now")
    gh.blocked_by = {2: [1]}

    run(gh, "new", "--before", "2", stdin={"name": "Sooner", **GOAL})

    assert gh.titles == {1: "Phase 1: Done", 2: "Phase 3: Now", 101: "Phase 2: Sooner"}
    assert gh.blocked_by == {2: [1, 101]}  # its link to the closed phase blocks nothing


def test_a_closed_phase_numbered_among_the_open_ones_renames_none_of_them() -> None:
    gh = FakePhases()
    gh.add(1, "Phase 1: First")
    gh.add(2, "Phase 2: Dropped", closed=True)
    gh.add(3, "Phase 3: Third")
    gh.add(4, "Phase 9: Dropped late", closed=True)
    gh.blocked_by = {3: [1]}

    assert run(gh, "move", "3")["renamed"] == []
    result = run(gh, "new", stdin={"name": "Last", **GOAL})

    assert result["renamed"] == []
    assert gh.titles[101] == "Phase 10: Last"  # after every phase, closed ones too
    assert gh.calls == ["create 101", "board 101", "block 101 by 3"]


def test_a_closed_issue_labelled_phase_under_another_title_is_passed_over() -> None:
    gh = three()
    gh.add(4, "Someday", closed=True)

    assert run(gh, "move", "1")["ok"] is True


def test_a_link_to_another_repos_issue_of_a_phases_number_is_not_taken_for_the_phase() -> None:
    gh = three()
    real = gh.phases

    def with_a_foreign_link() -> list[Phase]:  # phase 3 is blocked by other/repo#1, and no longer by phase 2
        return [Phase(p.number, p.id, p.title, p.is_open, p.author, ("X1",) if p.number == 3 else p.blockers)
                for p in real()]  # fmt: skip

    gh.phases = with_a_foreign_link

    result = run(gh, "move", "3")

    assert result["linked"] == [{"phase": 3, "blocked_by": 2}]
    assert result["unlinked"] == []


def test_a_link_to_an_issue_that_is_no_phase_is_kept() -> None:
    gh = three()
    gh.blocked_by[3] = [2, 50]

    run(gh, "move", "3", "--before", "1")

    assert gh.blocked_by == {1: [3], 2: [1], 3: [50]}


def test_a_phase_of_that_name_is_not_filed_twice() -> None:
    gh = three()

    result = run(gh, "new", "--before", "1", stdin={"name": "Second", **GOAL})

    assert result["error"] == "phase_exists"
    assert result["hint"] == "to put it in its place: caliper phase move 2 --before 1"
    assert gh.calls == []


def test_a_closed_phase_gives_up_its_name() -> None:
    gh = three()
    gh.closed.add(1)

    assert run(gh, "new", stdin={"name": "First", **GOAL})["ok"] is True


@pytest.mark.parametrize(
    ("stdin", "named"),
    [
        ("not json", None),
        ("[]", None),
        ({"name": "A", "goal": "g"}, None),
        ({"name": "A", **GOAL, "extra": 1}, None),
        ({"name": "", **GOAL}, "name"),
        ({"name": " A", **GOAL}, "name"),
        ({"name": "A\nB", **GOAL}, "name"),
        ({"name": "A\x85B", **GOAL}, "name"),
        ({"name": "A\u2028B", **GOAL}, "name"),
        ({"name": 7, **GOAL}, "name"),
        ({"name": "Phase 2: A", **GOAL}, "name"),
        ({"name": "A" * 201, **GOAL}, "name"),
        ({"name": "A", "goal": " ", "done_when": ["x"]}, "goal"),
        ({"name": "A", "goal": "g", "done_when": ["x\n### Goal"]}, "done_when"),
        ({"name": "A", "goal": "g", "done_when": []}, "done_when"),
        ({"name": "A", "goal": "g", "done_when": "x"}, "done_when"),
        ({"name": "A", "goal": "g", "done_when": ["x", ""]}, "done_when"),
    ],
)
def test_input_of_another_shape_is_refused_before_anything_is_filed(
    stdin: dict[str, Any] | str, named: str | None
) -> None:
    gh = three()

    result = run(gh, "new", stdin=stdin)

    assert result["error"] == "bad_input"
    assert result.get("field") == named
    assert gh.calls == []


def test_a_goal_is_taken_as_written() -> None:
    gh = three()
    goal = "Ship it.\n#104 is the parent.\n\n```\n# a comment\n\tindented\n```"

    assert run(gh, "new", stdin={"name": "A", "goal": goal, "done_when": ["x"]})["ok"] is True
    assert goal in gh.bodies[101]


def test_a_new_phase_that_cannot_be_read_back_is_named_with_the_move_that_places_it() -> None:
    gh = three()
    gh.reads_fail_after = 1

    result = run(gh, "new", "--before", "1", stdin={"name": "Zero", **GOAL})

    assert result["error"] == "command_failed"
    assert result["hint"] == "issue #101 was filed; finish with caliper phase move 101 --before 1"


def test_a_phase_github_does_not_list_yet_is_finished_by_move() -> None:
    gh = three()
    gh.listed_late = True

    result = run(gh, "new", "--before", "1", stdin={"name": "Zero", **GOAL})

    assert result["error"] == "command_failed"
    assert result["hint"] == "once gh issue view 101 shows it, finish with caliper phase move 101 --before 1"
    gh.listed_late = False
    assert run(gh, "move", "101", "--before", "1")["ok"] is True
    assert [n for n, _, _ in gh.chain()] == [101, 1, 2, 3]


# phase move


def test_a_phase_moves_before_another() -> None:
    gh = three()

    result = run(gh, "move", "3", "--before", "1")

    assert gh.chain() == [(3, "Phase 1: Third", []), (1, "Phase 2: First", [3]), (2, "Phase 3: Second", [1])]
    assert result["phase"] == 3
    assert result["unlinked"] == [{"phase": 3, "blocked_by": 2}]
    assert result["linked"] == [{"phase": 1, "blocked_by": 3}]


def test_a_phase_moves_last() -> None:
    gh = three()

    run(gh, "move", "1")

    assert gh.chain() == [(2, "Phase 1: Second", []), (3, "Phase 2: Third", [2]), (1, "Phase 3: First", [3])]


def test_a_move_to_where_it_is_changes_nothing() -> None:
    gh = three()

    result = run(gh, "move", "2", "--before", "3")

    assert (result["renamed"], result["linked"], result["unlinked"]) == ([], [], [])
    assert gh.calls == []


CASES = [
    (["move", "1"], [2, 3, 1]),
    (["move", "3", "--before", "1"], [3, 1, 2]),
    (["move", "2", "--before", "1"], [2, 1, 3]),
    (["new", "--before", "1"], [101, 1, 2, 3]),
    (["new", "--before", "3"], [1, 2, 101, 3]),
    (["new"], [1, 2, 3, 101]),
]


@pytest.mark.parametrize(("argv", "order"), CASES)
@pytest.mark.parametrize("stops", [False, True])
def test_a_run_cut_short_anywhere_leaves_a_valid_plan_and_names_the_move_that_finishes_it(
    argv: list[str], order: list[int], stops: bool
) -> None:
    whole = three()
    run(whole, *argv, stdin={"name": "New", **GOAL})
    assert [n for n, _, _ in whole.chain()] == order
    assert whole.doubled == []
    for cut in range(len(whole.calls)):
        gh = three()
        gh.fails_after, gh.stops = cut, stops

        result = run(gh, *argv, stdin={"name": "New", **GOAL})

        assert result["error"] == ("interrupted" if stops else "command_failed")
        assert len(set(gh.numbers())) == len(gh.numbers())  # next reads no two phases of one number
        gh.fails_after = None
        if (argv[0], cut) == ("new", 0):  # gh may have filed the phase before it failed
            assert "rerun the same command" in result["hint"]
            continue
        # The plan reads as before or as asked for, or as before with the phase being placed last.
        moved = int(argv[1]) if argv[0] == "move" else 101
        rest = [n for n, _, _ in gh.chain() if n != moved]
        assert rest == [n for n in order if n != moved]
        finish = result["hint"].rpartition("finish with caliper phase ")[2].split()
        assert finish[0] == "move"
        assert run(gh, *finish)["ok"] is True
        assert [n for n, _, _ in gh.chain()] == order
        assert [blockers for _, _, blockers in gh.chain()] == [[], *([n] for n in order[:-1])]


def test_a_cut_may_leave_a_number_out_and_the_order_holds() -> None:
    gh = three()
    gh.fails_after = 1
    run(gh, "move", "3", "--before", "1")
    gh.fails_after = None

    run(gh, "move", "3", "--before", "1")

    assert [(n, t) for n, t, _ in gh.chain()] == [(3, "Phase 1: Third"), (1, "Phase 2: First"), (2, "Phase 4: Second")]


def test_a_gap_in_the_numbers_is_kept() -> None:
    gh = FakePhases()
    gh.add(1, "Phase 2: First")
    gh.add(2, "Phase 5: Second")

    result = run(gh, "move", "1")

    assert gh.titles == {2: "Phase 2: Second", 1: "Phase 5: First"}
    assert result["renamed"][0] == {"number": 1, "from": "Phase 2: First", "to": "Phase 6: First"}
    assert gh.blocked_by == {1: [2]}


def test_two_open_phases_of_one_number_are_refused_as_next_refuses_them() -> None:
    gh = three()
    gh.titles[3] = "Phase 2: Third"  # by hand

    result = run(gh, "move", "1")

    assert result["error"] == "bad_phase_title"
    assert result["message"] == "phases #2 and #3 are both numbered 2"
    assert gh.calls == []


def test_a_number_written_another_way_is_rewritten() -> None:
    gh = three()
    gh.titles[2] = "Phase 02: Second"

    assert run(gh, "move", "3")["renamed"] == [{"number": 2, "from": "Phase 02: Second", "to": "Phase 2: Second"}]


def test_a_rate_limit_on_the_way_says_when_to_rerun_and_what_finishes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    gh = three()
    gh.fails_after = 1
    monkeypatch.setattr(
        github, "rate_limited", lambda *_: {"ok": False, "error": "rate_limited", "message": "m", "hint": "wait"}
    )

    result = run(gh, "move", "1")

    assert result["hint"] == "wait; finish with caliper phase move 1"


@pytest.mark.parametrize(
    ("argv", "error", "named"),
    [
        (["move", "9"], "not_a_phase", "phase"),
        (["move", "x"], "usage", "phase"),
        (["move", "1", "--before", "x"], "usage", "before"),
        (["new", "--before", "x"], "usage", "before"),
        (["move", "1", "--before", "9"], "not_a_phase", "before"),
        (["move", "1", "--before", "1"], "usage", "before"),
    ],
)
def test_a_move_of_or_before_what_is_no_open_phase_is_refused(argv: list[str], error: str, named: str) -> None:
    gh = three()

    result = run(gh, *argv)

    assert (result["error"], result["field"]) == (error, named)
    assert gh.calls == []


def test_a_closed_phase_is_not_moved_and_the_refusal_names_the_open_ones() -> None:
    gh = three()
    gh.closed.add(1)

    result = run(gh, "move", "1")

    assert result["error"] == "not_a_phase"
    assert result["hint"] == "the open phases: #2 (Phase 2: Second), #3 (Phase 3: Third)"


# who counts


@pytest.mark.parametrize("who", ["NONE", *READ_ONLY])
def test_an_outsiders_phase_is_not_a_phase(who: str) -> None:
    gh = three()
    gh.add(7, "Phase 1: Mine first", who=who)

    assert run(gh, "move", "7")["error"] == "not_a_phase"
    assert run(gh, "move", "3", "--before", "7")["error"] == "not_a_phase"
    run(gh, "new", "--before", "1", stdin={"name": "Zero", **GOAL})
    assert gh.titles[7] == "Phase 1: Mine first"  # never renamed, and no phase is linked to it
    assert all(7 not in blockers for blockers in gh.blocked_by.values())


@pytest.mark.parametrize("who", MAY_WRITE)
def test_a_phase_of_a_member_or_collaborator_with_write_access_is_a_phase(who: str) -> None:
    gh = three()
    gh.authors[3] = who

    assert run(gh, "move", "3", "--before", "1")["ok"]
    assert gh.titles[3] == "Phase 1: Third"


def test_a_phase_with_a_title_of_another_form_is_refused() -> None:
    gh = three()
    gh.add(4, "Later: someday")

    result = run(gh, "move", "3")

    assert result["error"] == "bad_phase_title"
    assert "gh issue edit 4 --title" in result["hint"]
    assert gh.calls == []


# the board


def test_a_board_that_does_not_sync_leaves_the_phases_as_set() -> None:
    gh = three()

    def refuse() -> dict[str, Any]:
        return {"ok": False, "error": "command_failed", "message": "no board"}

    result = execute(["move", "3", "--before", "1"], Path(), gh, sync=refuse)

    assert result["ok"] is True
    assert result["board"] == {
        "ok": False,
        "error": "command_failed",
        "message": "no board",
        "hint": "rerun caliper project sync",
    }
    assert gh.titles[3] == "Phase 1: Third"


def test_what_the_sync_could_not_do_is_passed_on() -> None:
    def partly() -> dict[str, Any]:
        return {"ok": True, "moved": 0, "items": 3, "not_on_project": [7], "manual": ["add each to the project"]}

    result = execute(["move", "3"], Path(), three(), sync=partly)

    assert result["board"] == {"ok": True, "not_on_project": [7], "manual": ["add each to the project"]}


def test_a_boards_own_hint_is_kept() -> None:
    def refuse() -> dict[str, Any]:
        return {"ok": False, "error": "rate_limited", "message": "m", "hint": "rerun in a minute"}

    assert execute(["move", "3"], Path(), three(), sync=refuse)["board"]["hint"] == (
        "rerun caliper project sync; rerun in a minute"
    )


def test_the_board_is_synced_by_project_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], Path, dict[int, str] | None]] = []

    def record(argv: list[str], cwd: Path, *, added: dict[int, str] | None) -> dict[str, Any]:
        calls.append((argv, cwd, added))
        return synced()

    monkeypatch.setattr(phase.project, "execute", record)

    assert execute(["move", "3"], Path("here"), three())["board"] == {"ok": True, "moved": 2}
    assert calls == [(["sync"], Path("here"), {})]


def test_the_sync_is_told_of_the_item_a_new_phase_got(monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[dict[int, str] | None] = []

    def record(argv: list[str], cwd: Path, *, added: dict[int, str] | None) -> dict[str, Any]:
        told.append(added)
        return synced()

    monkeypatch.setattr(phase.project, "execute", record)

    execute(["new"], Path(), three(), stdin=json.dumps({"name": "Fourth", **GOAL}))

    assert told == [{101: "item 101"}]


def test_a_phase_that_could_not_be_put_on_the_board_is_named_with_the_step_to_add_it() -> None:
    gh = three()
    gh.fails_after = 1

    result = run(gh, "new", stdin={"name": "Fourth", **GOAL})

    assert result["error"] == "command_failed"
    assert result["hint"] == (
        "issue #101 was filed, but may not be on the project: run gh project item-add 7 --owner octocat "
        "--url https://github.com/octocat/repo/issues/101, then finish with caliper phase move 101"
    )


def test_a_refusal_does_not_sync_the_board() -> None:
    def never() -> dict[str, Any]:
        raise AssertionError

    assert execute(["move", "9"], Path(), three(), sync=never)["error"] == "not_a_phase"


# the command line


@pytest.mark.parametrize(
    "argv",
    [[], ["new", "extra"], ["new", "--before"], ["move"], ["move", "1", "--after", "2"], ["move", "1", "2"], ["list"]],
)
def test_other_arguments_are_refused(argv: list[str]) -> None:
    gh = three()

    result = run(gh, *argv, stdin={"name": "A", **GOAL})

    assert result == {"ok": False, "error": "usage", "message": f"usage: {phase.USAGE}"}
    assert gh.calls == []


def test_a_bad_argument_is_refused_before_the_settings_are_read(tmp_path: Path) -> None:
    (tmp_path / ".workbench.toml").write_text("")

    assert execute(["move", "1", "--force"], tmp_path)["error"] == "usage"


def test_a_bad_settings_file_is_refused_naming_its_key(tmp_path: Path) -> None:
    (tmp_path / ".workbench.toml").write_text('[caliper.repo]\nowner = "octocat"\nproject = 0\n')

    reply = execute(["move", "1"], tmp_path)

    assert (reply["error"], reply["field"]) == ("bad_settings", "caliper.repo.project")


def test_a_crash_is_reported_as_internal(monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(*_: object, **__: object) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(phase, "move", crash)

    assert run(three(), "move", "1") == {"ok": False, "error": "internal", "message": "ValueError: boom"}


def test_an_interrupt_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def stop(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(phase, "move", stop)

    assert run(three(), "move", "1")["error"] == "interrupted"


# gh itself


def node(number: int, title: str, blockers: list[int], **more: Any) -> dict[str, Any]:
    blocked_by = {"totalCount": len(blockers), "nodes": [{"id": f"I{b}"} for b in blockers]}
    return {
        "number": number, "id": f"I{number}", "title": title, "state": "OPEN",
        "authorAssociation": "OWNER", "author": {"login": "octocat"},
        "blockedBy": blocked_by, **more,
    }  # fmt: skip


def test_the_command_runs_against_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = [node(1, "Phase 1: First", []), node(2, "Phase 2: Second", [1])]
    after = [*before, node(9, "Phase 3: Wedge", []), node(5, "Old", []) | {"state": "CLOSED"}]
    log = fake_gh(
        tmp_path,
        monkeypatch,
        {
            "addBlockedBy": {"data": {}},
            "removeBlockedBy": {"data": {}},
            "blockedBy(first": ["\n".join(map(json.dumps, before)), "\n".join(map(json.dumps, after))],
            "project item-add": {"id": "PVTI_9"},
            "issue create": "https://github.com/octocat/repo/issues/9\n",
            "issue edit": "",
        },
    )

    proc = caliper(tmp_path, "phase", "new", "--before", "2", stdin=json.dumps({"name": "Wedge", **GOAL}))

    reply = json.loads(proc.stdout)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert reply["phases"] == [
        {"number": 1, "title": "Phase 1: First"},
        {"number": 9, "title": "Phase 2: Wedge"},
        {"number": 2, "title": "Phase 3: Second"},
    ]
    assert reply["board"]["error"] == "command_failed"  # this gh has no board: the phases stay as set
    calls = [(argv, stdin) for argv, stdin, _ in map(json.loads, log.read_text().splitlines())]
    created = next((argv, stdin) for argv, stdin in calls if argv[:2] == ["issue", "create"])
    assert created[0][2:] == ["--title", "Phase 3: Wedge", "--label", "phase", "--body-file", "-"]
    assert created[1].startswith("### Goal\n\nIt works.")
    assert next(argv for argv, _ in calls if argv[:2] == ["project", "item-add"])[2:] == [
        "7", "--owner", "octocat", "--url", "https://github.com/octocat/repo/issues/9", "--format", "json",
    ]  # fmt: skip
    assert [argv[2:] for argv, _ in calls if argv[:2] == ["issue", "edit"]] == [
        ["9", "--title", "Phase 4: Wedge"],
        ["2", "--title", "Phase 3: Second"],
        ["9", "--title", "Phase 2: Wedge"],
    ]
    mutations = [json.loads(stdin) for _, stdin in calls if "BlockedBy(input" in stdin]
    assert [("removeBlockedBy" in m["query"], m["variables"]) for m in mutations] == [
        (False, {"issue": "I9", "blocker": "I1"}),
        (True, {"issue": "I2", "blocker": "I1"}),
        (False, {"issue": "I2", "blocker": "I9"}),
    ]
    # GitHub's issueId is the issue that is blocked.
    assert all("{issueId: $issue, blockingIssueId: $blocker}" in m["query"] for m in mutations)
    read = next(argv for argv, _ in calls if "blockedBy(first" in " ".join(argv))
    assert "--paginate" in read
    assert {"owner={owner}", "name={repo}"} <= set(read)  # gh fills in the repo it runs in
    assert "states:" not in " ".join(read)  # closed phases too


def test_more_blockers_than_one_page_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cut = node(1, "Phase 1: First", []) | {"blockedBy": {"totalCount": 101, "nodes": []}}
    fake_gh(tmp_path, monkeypatch, {"blockedBy(first": json.dumps(cut)})

    reply = json.loads(caliper(tmp_path, "phase", "move", "1").stdout)

    assert reply["error"] == "too_many_blockers"
    assert "101 issues" in reply["message"]


def test_a_blocker_the_token_cannot_read_is_passed_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hidden = node(1, "Phase 1: First", []) | {"blockedBy": {"totalCount": 1, "nodes": [None]}}
    fake_gh(tmp_path, monkeypatch, {"blockedBy(first": json.dumps(hidden)})

    assert json.loads(caliper(tmp_path, "phase", "move", "1").stdout)["ok"] is True


def test_a_closed_standard_input_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gh(tmp_path, monkeypatch, {})

    proc = subprocess.run(
        f"{sys.executable} -m caliper phase new <&-", shell=True, cwd=tmp_path, capture_output=True, text=True,
        check=False,
    )  # fmt: skip

    assert json.loads(proc.stdout)["error"] == "bad_input"


def test_a_failing_gh_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gh(tmp_path, monkeypatch, {})

    proc = caliper(tmp_path, "phase", "move", "1")

    assert proc.returncode == 1
    reply = json.loads(proc.stdout)
    assert reply["error"] == "command_failed"
    assert "unexpected call" in reply["message"]


def test_a_rate_limited_gh_is_refused_with_when_to_rerun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gh(tmp_path, monkeypatch, {})
    (tmp_path / "fake-bin" / "gh").write_text(
        (tmp_path / "fake-bin" / "gh").read_text().replace("'unexpected call'", "'secondary rate limit'")
    )

    reply = json.loads(caliper(tmp_path, "phase", "move", "1").stdout)

    assert reply["error"] == "rate_limited"
    assert reply["hint"].startswith("rerun in a minute")
