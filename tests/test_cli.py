import json
import subprocess
import sys
import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest

from caliper import cli
from caliper.cli import COMMANDS, execute
from tests.support import git, write_settings

# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repo caliper acts on: .workbench.toml at its root."""
    folder = tmp_path / "repo"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    write_settings(folder)
    return folder


def recorder(monkeypatch: pytest.MonkeyPatch, module: Any, name: str = "execute") -> list[list[str]]:
    calls: list[list[str]] = []

    def execute(argv: list[str], *_args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(argv)
        return {"ok": True, "ran": argv, **kwargs}

    monkeypatch.setattr(module, name, execute)
    return calls


# the commands


def test_no_arguments_lists_every_command_and_the_version() -> None:
    result = execute([], Path())

    assert result["ok"] is True
    assert result["version"] == cli.version()
    assert "caliper issue start <n> <slug> [--blocked]" in result["commands"]
    assert "caliper repo setup" in result["commands"]
    assert len(result["commands"]) == sum(len(v) for v in COMMANDS.values())
    assert set(result["stdin"]) == {f"caliper {name}" for name in cli.STDIN}


def test_help_lists_every_command() -> None:
    assert execute(["--help"], Path()) == execute([], Path())


@pytest.mark.parametrize(
    ("words", "commands"),
    [
        (["phase"], ["caliper phase new [--before <phase>]", "caliper phase move <phase> [--before <phase>]"]),
        (["issue", "start"], ["caliper issue start <n> <slug> [--blocked]"]),
        (["issue", "start", "7", "work"], ["caliper issue start <n> <slug> [--blocked]"]),
        (["repo", "setup"], ["caliper repo setup"]),
        (["letter", "list"], ["caliper letter list <issue>", "caliper letter list --sent"]),
    ],
)
def test_help_after_a_command_gives_its_usage_in_any_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, words: list[str], commands: list[str]
) -> None:
    calls = recorder(monkeypatch, cli.issue)

    result = execute([*words, "--help"], tmp_path)

    assert (result["ok"], result["version"], result["commands"]) == (True, cli.version(), commands)
    assert calls == []


@pytest.mark.parametrize(
    ("words", "forms"),
    [
        (["repo", "setup"], None),
        (["phase", "new"], {"caliper phase new": cli.phase.INPUT}),
        (["phase"], {"caliper phase new": cli.phase.INPUT}),
        (
            ["letter"],
            {
                "caliper letter send": '{"title": "<a line>", "text": "<text>"}',
                "caliper letter reply": '{"text": "<text>"}',
                "caliper letter close": '{"text": "<text>"}',
            },
        ),
    ],
)
def test_help_gives_the_json_a_command_reads(tmp_path: Path, words: list[str], forms: dict[str, str] | None) -> None:
    assert execute([*words, "--help"], tmp_path).get("stdin") == forms


@pytest.mark.parametrize(
    ("argv", "module", "sent"),
    [
        (["issue", "start", "7", "work"], "issue", ["start", "7", "work"]),
        (["issue", "next"], "issue", ["next"]),
        (["issue", "finish", "7", "--not-planned"], "issue", ["finish", "7", "--not-planned"]),
        (["issue", "place", "7", "--phase", "2"], "place", ["place", "7", "--phase", "2"]),
        (["project", "sync"], "project", ["sync"]),
        (["project", "sync", "--dry-run"], "project", ["sync", "--dry-run"]),
        (["phase", "new", "--before", "7"], "phase", ["new", "--before", "7"]),
        (["phase", "move", "7"], "phase", ["move", "7"]),
        (["commit", "check", "MSG"], "commits", ["message", "MSG"]),
        (["pr", "check", "7"], "commits", ["pr", "7"]),
        (["release", "prepare"], "release", []),
        (["release", "prepare", "--level", "minor"], "release", ["--level", "minor"]),
        (["release", "prepare", "--upgrading", "up.md"], "release", ["--upgrading", "up.md"]),
        (
            ["release", "prepare", "--upgrading", "up.md", "--level", "minor"],
            "release",
            ["--upgrading", "up.md", "--level", "minor"],
        ),
        (
            ["release", "publish", "a" * 40, "--before", "b" * 40],
            "release",
            ["publish", "a" * 40, "--before", "b" * 40],
        ),
        (["gate", "uncovered", "c.json"], "uncovered", ["c.json"]),
        (["repo", "setup"], "setup", []),
        (["repo", "check"], "setup", []),
    ],
)
def test_a_command_goes_to_its_piece(
    monkeypatch: pytest.MonkeyPatch, repo: Path, argv: list[str], module: str, sent: list[str]
) -> None:
    calls = recorder(monkeypatch, getattr(cli, module))

    result = execute(argv, repo)

    assert {k: result[k] for k in ("ok", "ran")} == {"ok": True, "ran": sent}
    if module == "setup":
        assert result["check"] is (argv[1] == "check")  # check only reads
    assert calls == [sent]


@pytest.mark.parametrize(
    "argv",
    [
        ["issue", "status", "7"],
        ["issue", "claim", "7", "--force"],
        ["issue", "list"],
        ["issue", "ready", "7"],
        ["issue", "draft", "7"],
        ["letter", "send", "7"],
        ["letter", "reply", "URL"],
        ["letter", "close", "URL", "--as", "done"],
        ["letter", "list", "7"],
    ],
)
def test_the_other_issue_and_letter_commands_go_to_their_piece(
    monkeypatch: pytest.MonkeyPatch, repo: Path, argv: list[str]
) -> None:
    calls = recorder(monkeypatch, getattr(cli, argv[0]))

    assert execute(argv, repo)["ok"] is True
    assert calls == [argv[1:]]


@pytest.mark.parametrize(
    "argv",
    [
        ["nope"],
        ["nope", "start"],
        ["issue"],
        ["issue", "begin", "7"],
        ["env", "setup"],
        ["release", "prepare", "publish", "a" * 40],
    ],
)
def test_other_arguments_are_refused_with_the_list(
    monkeypatch: pytest.MonkeyPatch, repo: Path, argv: list[str]
) -> None:
    calls = recorder(monkeypatch, cli.release)

    result = execute(argv, repo)

    assert result["ok"] is False
    assert result["error"] == "usage"
    assert result["hint"]
    assert result["commands"] == execute([], repo)["commands"]
    assert calls == []


def test_the_refusal_of_an_unknown_command_names_it(repo: Path) -> None:
    assert "caliper nope start" in execute(["nope", "start"], repo)["message"]
    assert "caliper issue" in execute(["issue", "begin"], repo)["message"]


@pytest.mark.parametrize("words", [["nope"], ["nope", "start"], ["issue", "begin"]])
def test_help_after_an_unknown_command_is_refused_with_the_list(words: list[str]) -> None:
    result = execute([*words, "--help"], Path())

    assert result["error"] == "usage"
    assert result["commands"] == execute([], Path())["commands"]


# the repo it acts on


def test_a_command_runs_from_any_folder_of_the_repo(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    calls = recorder(monkeypatch, cli.issue)
    below = repo / "a" / "b"
    below.mkdir(parents=True)

    assert execute(["issue", "next"], below)["ok"] is True
    assert calls == [["next"]]


def test_before_main_has_pulled_the_pr_that_added_caliper_the_hint_says_to_pull(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = recorder(monkeypatch, cli.issue)
    origin, checkout = tmp_path / "origin", tmp_path / "checkout"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    git(origin, "commit", "-q", "--allow-empty", "-m", "before caliper")
    git(tmp_path, "clone", "-q", str(origin), str(checkout))
    write_settings(origin)
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "add caliper")

    result = execute(["issue", "finish", "7"], checkout)

    assert result["error"] == "no_repo"
    assert calls == []
    assert "in the main checkout, on main, run git pull --ff-only, then rerun there" in result["hint"]
    git(checkout, "pull", "-q", "--ff-only")
    assert execute(["issue", "finish", "7"], checkout)["ok"] is True
    assert calls == [["finish", "7"]]


def test_outside_any_git_repo_the_hint_names_no_pull(tmp_path: Path) -> None:
    result = execute(["issue", "next"], tmp_path)

    assert result["error"] == "no_repo"
    assert "pull" not in result["hint"]


def test_with_no_git_on_the_path_it_refuses_the_same_way(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    assert execute(["issue", "next"], tmp_path)["error"] == "no_repo"


def test_outside_a_repo_that_uses_caliper_it_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = recorder(monkeypatch, cli.issue)
    git(tmp_path, "init", "-q")

    result = execute(["issue", "next"], tmp_path)

    assert result["error"] == "no_repo"
    assert ".workbench.toml" in result["hint"]
    assert calls == []


def test_contract_show_runs_where_no_repo_uses_caliper_and_says_its_version(tmp_path: Path) -> None:
    result = execute(["contract", "show", "setup"], tmp_path)

    assert (result["ok"], result["version"], result["name"]) == (True, cli.version(), "setup")
    assert "## E10." in result["text"]


@pytest.mark.parametrize("argv", [["contract", "part", "1"], ["repo", "setup"], ["repo", "check"]])
def test_every_other_command_refuses_where_no_repo_uses_caliper(tmp_path: Path, argv: list[str]) -> None:
    assert execute(argv, tmp_path)["error"] == "no_repo"


def test_a_git_repo_inside_a_marked_repo_is_refused(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    calls = recorder(monkeypatch, cli.issue)
    inner = repo / "inner"
    inner.mkdir()
    git(inner, "init", "-q")

    result = execute(["issue", "next"], inner)

    assert result["error"] == "nested_repo"
    assert calls == []


def test_a_repo_inside_another_that_uses_caliper_is_the_one_acted_on(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    calls = recorder(monkeypatch, cli.issue)
    inner = repo / "worktrees" / "inner"
    inner.mkdir(parents=True)
    git(inner, "init", "-q")
    write_settings(inner)

    assert execute(["issue", "next"], inner)["ok"] is True
    assert calls == [["next"]]


@pytest.mark.parametrize("argv", [["issue", "next"], ["contract", "show", "core"]])
def test_a_settings_file_below_the_root_of_the_git_repo_is_refused(tmp_path: Path, argv: list[str]) -> None:
    git(tmp_path, "init", "-q")
    below = tmp_path / "below"
    below.mkdir()
    write_settings(below)

    result = execute(argv, below)

    assert result["error"] == "nested_repo"
    assert f".workbench.toml is in {below}, but the root of the git repo here is {tmp_path};" in result["message"]


def test_a_git_dir_in_the_environment_does_not_change_the_repo(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    calls = recorder(monkeypatch, cli.issue)
    below = repo / "a"
    below.mkdir()
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))  # as git sets it for a hook

    assert execute(["issue", "next"], below)["ok"] is True
    assert calls == [["next"]]


@pytest.mark.parametrize("name", ["GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"])
def test_a_git_variable_of_the_caller_does_not_hide_a_repo_inside_a_marked_one(
    monkeypatch: pytest.MonkeyPatch, repo: Path, name: str
) -> None:
    calls = recorder(monkeypatch, cli.issue)
    inner = repo / "inner"
    inner.mkdir()
    git(inner, "init", "-q")
    monkeypatch.setenv(name, str(repo))

    assert execute(["issue", "next"], inner)["error"] == "nested_repo"
    assert calls == []


def test_a_piece_s_own_git_calls_act_on_the_repo_it_is_run_in(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    monkeypatch.setattr(cli.setup, "resolve", lambda _version: "c" * 40)
    other = repo.parent / "other"
    git(repo.parent, "init", "-q", str(other))
    with monkeypatch.context() as hook:  # as in a git hook of the other repo
        hook.setenv("GIT_DIR", str(other / ".git"))
        assert execute(["repo", "setup"], repo)["ok"] is True

    assert "hookspath = .githooks" in (repo / ".git" / "config").read_text().lower()
    assert "hookspath" not in (other / ".git" / "config").read_text().lower()


# the pinned version


def pin(repo: Path, version: str) -> None:
    path = repo / ".workbench.toml"
    path.write_text(path.read_text() + f'\n[caliper]\nversion = "{version}"\n')


def test_the_pinned_version_runs(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    calls = recorder(monkeypatch, cli.issue)
    pin(repo, cli.version())

    assert execute(["issue", "next"], repo)["ok"] is True
    assert calls == [["next"]]


def test_another_version_is_refused_with_how_to_install_the_pinned_one(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    calls = recorder(monkeypatch, cli.issue)
    pin(repo, "99.0.0")

    result = execute(["issue", "next"], repo)

    assert result["error"] == "version_mismatch"
    assert "uvx --from git+https://github.com/workbench-agents/caliper@caliper--v99.0.0 caliper" in result["hint"]
    assert calls == []


def test_the_hint_at_another_version_says_that_a_move_is_a_pr_of_its_own(repo: Path) -> None:
    pin(repo, "99.0.0")

    assert "Moving the repo to another version is a PR of its own" in execute(["issue", "next"], repo)["hint"]


def test_repo_setup_runs_whatever_the_pin(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    calls = recorder(monkeypatch, cli.setup)
    pin(repo, "99.0.0")

    assert execute(["repo", "setup"], repo)["ok"] is True
    assert calls == [[]]


def test_repo_check_runs_only_as_the_pinned_version(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    calls = recorder(monkeypatch, cli.setup)
    pin(repo, "99.0.0")

    assert execute(["repo", "check"], repo)["error"] == "version_mismatch"
    assert calls == []


def test_a_bad_settings_file_is_refused_before_the_command(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    calls = recorder(monkeypatch, cli.issue)
    pin(repo, "latest")

    result = execute(["issue", "next"], repo)

    assert result["error"] == "bad_settings"
    assert result["field"] == "caliper.version"
    assert calls == []


# the process


def test_the_package_s_script_caliper_starts_the_cli() -> None:
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]

    assert EntryPoint("caliper", project["scripts"]["caliper"], "console_scripts").load() is cli.main


def test_the_module_prints_one_json_object_and_exits_by_its_status(repo: Path) -> None:
    for argv, code in (([], 0), (["nope"], 1), (["gate", "uncovered"], 1)):
        result = subprocess.run(
            [sys.executable, "-m", "caliper", *argv], cwd=repo, check=False, capture_output=True, text=True
        )
        assert result.returncode == code, result.stderr
        assert json.loads(result.stdout)["ok"] is (code == 0)


@pytest.mark.parametrize("verb", ["setup", "check"])
def test_what_git_prints_for_a_repo_command_stays_out_of_its_reply(repo: Path, verb: str) -> None:
    # GitHub is out of reach, so the command ends right after it asked git where the repo is.
    git(repo, "config", "--global", f"url.{repo.parent}/none/.insteadOf", "https://github.com/")

    result = subprocess.run(
        [sys.executable, "-m", "caliper", "repo", verb], cwd=repo, check=False, capture_output=True, text=True
    )

    assert json.loads(result.stdout)["error"] == "no_release"


def test_the_path_git_prints_for_a_file_no_longer_shipped_stays_out_of_the_reply(repo: Path) -> None:
    upstream = repo.parent / "upstream"
    git(repo.parent, "init", "-q", str(upstream))
    git(upstream, "commit", "-q", "--allow-empty", "-m", "chore: start")
    git(upstream, "tag", f"caliper--v{cli.version()}")
    git(repo, "config", "--global", f"url.{upstream}.insteadOf", cli.setup.REPO_URL)
    retired = repo / ".githooks" / "retired"
    retired.parent.mkdir()
    retired.write_text(f"#!/bin/sh\n# caliper 0.2.0 {cli.setup.MARK}\n")
    git(repo, "add", "-A")

    result = subprocess.run(
        [sys.executable, "-m", "caliper", "repo", "setup"], cwd=repo, check=False, capture_output=True, text=True
    )

    assert json.loads(result.stdout)["removed"] == [".githooks/retired"]


def test_a_crash_outside_the_pieces_is_answered_as_internal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def crash(_argv: list[str], _cwd: Path) -> dict[str, Any]:
        raise OSError("disk")

    monkeypatch.setattr(cli, "execute", crash)

    assert cli.main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "internal"


def test_a_crash_while_the_sent_letters_are_looked_up_fails_no_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path
) -> None:
    monkeypatch.setattr(cli.issue, "dispatch", lambda *_: {"next": 7})
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
    kept = tmp_path / "state" / "caliper" / "letters" / "s-1"
    kept.mkdir(parents=True)
    for name, sent in (("a", "2026-01-01"), ("b", 5)):  # damaged: the two times cannot be put in order
        (kept / f"{name}.json").write_text(json.dumps({"letter": name, "title": name, "sent": sent}))

    result = execute(["issue", "next"], repo)

    assert (result["ok"], result["next"]) == (True, 7)
    assert "TypeError" in result["sent_letters_errors"][0]


@pytest.mark.parametrize(
    ("argv", "piece", "step"),
    [
        (["issue", "next"], cli.issue, "dispatch"),
        (["commit", "check", "MSG"], cli.commits, "dispatch"),
        (["release", "prepare"], cli.release, "dispatch"),
        (["gate", "uncovered", "c.json"], cli.uncovered, "dispatch"),
        (["contract", "show", "setup"], cli.contract, "show"),
        (["repo", "setup"], cli.setup, "run"),
    ],
)
def test_an_interrupted_command_still_prints_its_reply(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    argv: list[str],
    piece: Any,
    step: str,
) -> None:
    def stop(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(piece, step, stop)
    monkeypatch.setattr(sys, "argv", ["caliper", *argv])
    monkeypatch.chdir(repo)

    assert cli.main() == 1
    reply = json.loads(capsys.readouterr().out)
    assert (reply["ok"], reply["error"], reply["message"]) == (False, "interrupted", "interrupted")
