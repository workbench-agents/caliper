import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from operator import itemgetter
from pathlib import Path
from typing import Any

import pytest

from caliper.issues import phase
from caliper.issues.phase import GitHub, Phase, execute
from tests.support import write_settings

GOAL = {"goal": "It works.", "done_when": ["Every sub-issue is closed."]}


@dataclass
class FakePhases(GitHub):
    """The repo's issues labelled phase, as GitHub has them, in memory."""

    titles: dict[int, str] = field(default_factory=dict)
    closed: set[int] = field(default_factory=set)
    authors: dict[int, str] = field(default_factory=dict)  # an issue's author association, when not OWNER
    blocked_by: dict[int, list[int]] = field(default_factory=dict)
    bodies: dict[int, str] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)  # every write
    last: int = 100  # the number of the issue filed last
    listed_late: bool = False  # GitHub does not list a new issue among the phases yet

    def add(self, number: int, title: str, *, closed: bool = False, association: str = "OWNER") -> None:
        self.titles[number] = title
        self.authors[number] = association
        if closed:
            self.closed.add(number)

    def phases(self) -> list[Phase]:
        return [
            Phase(n, f"I{n}", title, n not in self.closed, self.authors[n], tuple(self.blocked_by.get(n, [])))
            for n, title in self.titles.items()
            if not (self.listed_late and n == self.last)
        ]

    def create(self, title: str, body: str) -> int:
        self.last += 1
        self.calls.append(f"create {self.last}")
        self.add(self.last, title)
        self.bodies[self.last] = body
        return self.last

    def retitle(self, number: int, title: str) -> None:
        self.calls.append(f"retitle {number}")
        self.titles[number] = title

    def block(self, phase: Phase, blocker: Phase) -> None:
        self.calls.append(f"block {phase.number} by {blocker.number}")
        self.blocked_by.setdefault(phase.number, []).append(blocker.number)

    def unblock(self, phase: Phase, blocker: Phase) -> None:
        self.calls.append(f"unblock {phase.number} by {blocker.number}")
        self.blocked_by[phase.number].remove(blocker.number)

    def chain(self) -> list[tuple[int, str, list[int]]]:
        """The open phases in the order of their titles, each with what blocks it."""
        return sorted(
            ((n, t, self.blocked_by.get(n, [])) for n, t in self.titles.items() if n not in self.closed),
            key=itemgetter(1),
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
    return {"ok": True, "moved": 2, "items": 9}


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
    assert gh.calls == ["create 101", "block 101 by 3"]  # the phases before it are left as they are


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
    assert [r["number"] for r in result["renamed"]] == [3, 2, 101]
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


def test_open_phases_are_numbered_after_the_closed_ones_which_are_left_alone() -> None:
    gh = FakePhases()
    gh.add(1, "Phase 1: Done", closed=True)
    gh.add(2, "Phase 2: Now")
    gh.blocked_by = {2: [1]}

    run(gh, "new", "--before", "2", stdin={"name": "Sooner", **GOAL})

    assert gh.titles == {1: "Phase 1: Done", 2: "Phase 3: Now", 101: "Phase 2: Sooner"}
    assert gh.blocked_by == {2: [1, 101]}  # its link to the closed phase blocks nothing, and is kept


def test_a_link_to_an_issue_that_is_no_phase_is_kept() -> None:
    gh = three()
    gh.blocked_by[3] = [2, 50]

    run(gh, "move", "3", "--before", "1")

    assert gh.blocked_by == {1: [3], 2: [1], 3: [50]}


def test_a_phase_of_that_name_is_not_filed_twice() -> None:
    gh = three()

    result = run(gh, "new", "--before", "1", stdin={"name": "Second", **GOAL})

    assert result["error"] == "phase_exists"
    assert result["hint"] == "to put it in its place: caliper phase move 2 [--before <phase>]"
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
        ({"name": 7, **GOAL}, "name"),
        ({"name": "Phase 2: A", **GOAL}, "name"),
        ({"name": "A", "goal": " ", "done_when": ["x"]}, "goal"),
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


def test_a_phase_github_does_not_list_yet_is_finished_by_move() -> None:
    gh = three()
    gh.listed_late = True

    result = run(gh, "new", "--before", "1", stdin={"name": "Zero", **GOAL})

    assert result["error"] == "command_failed"
    assert result["hint"] == "rerun as caliper phase move 101 [--before <phase>]"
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


def test_a_move_cut_short_is_finished_by_running_it_again() -> None:
    gh = three()
    gh.titles[3] = "Phase 1: Third"  # the first rename landed: two phases are numbered 1, and the chain is the old one

    result = run(gh, "move", "3", "--before", "1")

    assert result["ok"] is True
    assert gh.chain() == [(3, "Phase 1: Third", []), (1, "Phase 2: First", [3]), (2, "Phase 3: Second", [1])]


def test_a_gap_in_the_numbers_is_closed() -> None:
    gh = FakePhases()
    gh.add(1, "Phase 2: First")
    gh.add(2, "Phase 5: Second")

    run(gh, "move", "2")

    assert gh.titles == {1: "Phase 2: First", 2: "Phase 3: Second"}
    assert gh.blocked_by == {2: [1]}


@pytest.mark.parametrize(
    ("argv", "error", "named"),
    [
        (["move", "9"], "not_a_phase", "phase"),
        (["move", "x"], "usage", "phase"),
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


def test_an_outsiders_phase_is_not_a_phase() -> None:
    gh = three()
    gh.add(7, "Phase 1: Mine first", association="NONE")

    assert run(gh, "move", "7")["error"] == "not_a_phase"
    assert run(gh, "move", "3", "--before", "7")["error"] == "not_a_phase"
    run(gh, "new", "--before", "1", stdin={"name": "Zero", **GOAL})
    assert gh.titles[7] == "Phase 1: Mine first"  # never renamed, and no phase is linked to it
    assert all(7 not in blockers for blockers in gh.blocked_by.values())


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
    (tmp_path / ".caliper.toml").write_text("")

    assert execute(["move", "1", "--force"], tmp_path)["error"] == "usage"


def test_a_bad_settings_file_is_refused_naming_its_key(tmp_path: Path) -> None:
    (tmp_path / ".caliper.toml").write_text('[repo]\nowner = "octocat"\nproject = 0\n')

    reply = execute(["move", "1"], tmp_path)

    assert (reply["error"], reply["field"]) == ("bad_settings", "repo.project")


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
    blocked_by = {"totalCount": len(blockers), "nodes": [{"number": b} for b in blockers]}
    return {
        "number": number, "id": f"I{number}", "title": title, "state": "OPEN", "authorAssociation": "OWNER",
        "blockedBy": blocked_by, **more,
    }  # fmt: skip


def fake_gh(tmp: Path, monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> Path:
    """A gh on PATH that answers by the first answer key found in its arguments or its input, and logs each call.

    An answer that is a list is given one item a call, the last one from then on. tmp is the repo the command
    runs in, with its .caliper.toml."""
    write_settings(tmp)
    bin_dir, log = tmp / "fake-bin", tmp / "gh.log"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"answers = json.loads({json.dumps(answers)!r})\n"
        "stdin = sys.stdin.read()\n"
        f"log = {str(log)!r}\n"
        "said = ' '.join(sys.argv[1:]) + stdin\n"
        "seen = [json.loads(line)[2] for line in open(log)] if __import__('os').path.exists(log) else []\n"
        "key = next((k for k in answers if k in said), None)\n"
        "open(log, 'a').write(json.dumps([sys.argv[1:], stdin, key]) + '\\n')\n"
        "if key is None:\n"
        "    print('unexpected call', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "answer = answers[key]\n"
        "if isinstance(answer, list):\n"
        "    answer = answer[min(seen.count(key), len(answer) - 1)]\n"
        "print(answer if isinstance(answer, str) else json.dumps(answer))\n"
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def caliper(tmp: Path, *argv: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "caliper", *argv], cwd=tmp, input=stdin, capture_output=True, text=True, check=False
    )


def test_the_command_runs_against_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = [node(1, "Phase 1: First", []), node(2, "Phase 2: Second", [1])]
    after = [*before, node(9, "Phase 3: Wedge", [])]
    log = fake_gh(
        tmp_path,
        monkeypatch,
        {
            "addBlockedBy": {"data": {}},
            "removeBlockedBy": {"data": {}},
            "blockedBy(first": ["\n".join(map(json.dumps, before)), "\n".join(map(json.dumps, after))],
            "project view": {"title": "Board"},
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
    assert created[0][2:] == ["--title", "Phase 3: Wedge", "--label", "phase", "--project", "Board", "--body-file", "-"]
    assert created[1].startswith("### Goal\n\nIt works.")
    assert [argv[2:] for argv, _ in calls if argv[:2] == ["issue", "edit"]] == [
        ["2", "--title", "Phase 3: Second"],
        ["9", "--title", "Phase 2: Wedge"],
    ]
    mutations = [json.loads(stdin) for argv, stdin in calls if "BlockedBy(input" in stdin]
    assert [("removeBlockedBy" in m["query"], m["variables"]) for m in mutations] == [
        (False, {"issue": "I9", "blocker": "I1"}),
        (True, {"issue": "I2", "blocker": "I1"}),
        (False, {"issue": "I2", "blocker": "I9"}),
    ]


def test_more_blockers_than_one_page_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cut = node(1, "Phase 1: First", []) | {"blockedBy": {"totalCount": 101, "nodes": []}}
    fake_gh(tmp_path, monkeypatch, {"blockedBy(first": json.dumps(cut)})

    reply = json.loads(caliper(tmp_path, "phase", "move", "1").stdout)

    assert reply["error"] == "internal"
    assert "101 blockers" in reply["message"]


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
