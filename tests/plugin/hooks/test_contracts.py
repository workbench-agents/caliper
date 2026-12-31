"""plugin/hooks/contracts.sh, run as Claude Code runs it: a command with its args, the hook's input on stdin."""

import json
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from caliper import cli
from caliper.core import contract
from tests.support import write_settings

PLUGIN = Path(__file__).parents[3] / "plugin"
HOOK = PLUGIN / "hooks" / "contracts.sh"

# This version of caliper, as uvx runs it, with a warning of uv's on standard error.
CALIPER = f"""#!{sys.executable}
import os, sys
from caliper import cli
with open(os.environ["LOG"], "a") as log:
    print(os.getcwd(), *sys.argv[1:], file=log)
print('warning: a "quoted" \\\\ path', file=sys.stderr, flush=True)
sys.exit(cli.main())
"""


def run(
    project: Path,
    event: str = "SessionStart",
    part: int = 1,
    env: dict[str, str] | None = None,
    hook: Path = HOOK,
    started: Path | None = None,
    agent: str | None = None,
    session: str = "abc-1",
) -> dict[str, Any] | None:
    """The hook's reply in this folder, in a session that started there or in the folder `started`."""
    event_input = {"session_id": session, "cwd": str(project)} | ({"agent_id": agent} if agent else {})
    start = started or project
    result = subprocess.run(
        [str(hook), event, str(part)],
        cwd=project,
        input=json.dumps(event_input),
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(start), "CLAUDE_PROJECT_DIR": str(start), **(env or {})},
    )
    return json.loads(result.stdout) if result.stdout else None


def context(reply: dict[str, Any] | None) -> str:
    assert reply is not None
    return reply["hookSpecificOutput"]["additionalContext"]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".workbench.toml").write_text('[caliper]\nversion = "1.2.3"\n')
    return tmp_path


@pytest.fixture
def tools(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("tools")


def caliper(tools: Path, script: str = CALIPER) -> dict[str, str]:
    """The environment that names a caliper which is this script."""
    (tools / "caliper").write_text(script, encoding="utf-8")
    (tools / "caliper").chmod(0o755)
    return {"CALIPER_IN_TESTS": str(tools / "caliper"), "LOG": str(tools / "log")}


def test_outside_a_repo_that_uses_caliper_it_says_nothing(tmp_path: Path) -> None:
    assert run(tmp_path) is None
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert run(tmp_path) is None
    (tmp_path / ".workbench.toml").write_text('[level]\nversion = "2.0.0"\n[calipers]\nx = 1\n')
    assert run(tmp_path) is None


@pytest.mark.parametrize("event", ["SessionStart", "SubagentStart"])
def test_each_part_is_what_the_pinned_caliper_prints_run_in_the_repo(repo: Path, tools: Path, event: str) -> None:
    env = caliper(tools)
    write_settings(repo)
    with (repo / ".workbench.toml").open("a") as file:
        file.write(f'[caliper]\nversion = "{cli.version()}"\n')
    for number in range(1, contract.PARTS + 1):
        reply = run(repo, event, number, env)
        text = contract.execute(["part", str(number)], cli.version())["text"]
        assert reply == ({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}} if text else None)
    calls = (tools / "log").read_text().splitlines()
    assert calls == [f"{repo.resolve()} contract part {k}" for k in range(1, contract.PARTS + 1)]


def test_there_is_a_hook_for_each_part_for_sessions_and_subagents() -> None:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    loaders = [e for e in hooks["SessionStart"] if e["hooks"][0]["command"].endswith("/contracts.sh")]
    assert [e["matcher"] for e in loaders] == ["startup|resume|clear|compact|fork"]
    for event, entry in (("SessionStart", loaders[0]), ("SubagentStart", hooks["SubagentStart"][0])):
        assert [h["args"] for h in entry["hooks"]] == [[event, str(k)] for k in range(1, contract.PARTS + 1)]
        assert {h["command"] for h in entry["hooks"]} == {"${CLAUDE_PLUGIN_ROOT}/hooks/contracts.sh"}
        assert {h["timeout"] for h in entry["hooks"]} == {60}


def test_claude_code_runs_every_hook_as_a_command_and_for_every_subagent() -> None:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    assert {h.get("type") for entries in hooks.values() for e in entries for h in e["hooks"]} == {"command"}
    assert [e.get("matcher") for e in hooks["SubagentStart"]] == [None]  # a matcher would leave some kinds out


def test_there_is_a_hook_for_each_part_after_each_tool_that_can_move_a_session() -> None:
    [move] = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"]
    assert move["matcher"] == "Bash|EnterWorktree"
    assert [h["args"] for h in move["hooks"]] == [["PostToolUse", str(k)] for k in range(1, contract.PARTS + 1)]
    assert {h["timeout"] for h in move["hooks"]} == {60}


def test_the_hooks_after_a_tool_call_run_the_same_script() -> None:
    [move] = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"]
    assert {h["command"] for h in move["hooks"]} == {"${CLAUDE_PLUGIN_ROOT}/hooks/contracts.sh"}


def test_the_hook_is_executable() -> None:
    assert HOOK.stat().st_mode & 0o111


@pytest.mark.parametrize(
    ("script", "told"),
    [
        ("""echo '{"ok": false, "error": "usage", "message": "no\\tpart"}'; exit 1""", '"error": "usage"'),
        ("printf 'bad \\377 byte'", "It printed: bad  byte."),
        ("exit 3", "It printed: nothing."),
        ("""echo '{"ok": true, "text": "on one line"}'""", '"ok": true'),
        ("""echo 'error: "text": ""'; exit 2""", "It printed: error:"),
        # caliper's own refusals have a field on each line, and escape what they quote.
        (
            r"""printf '%s\n' '{' '  "ok": false,' '  "message": "no \"part\""' '}'; exit 1""",
            'It printed: {\n  "ok": false,\n  "message": "no \\"part\\""\n}.',
        ),
    ],
)
def test_a_part_caliper_does_not_print_is_told_with_the_reason(repo: Path, tools: Path, script: str, told: str) -> None:
    env = caliper(tools, f"#!/bin/sh\n{script}\n")
    for part in (1, 3):
        text = context(run(repo, "SubagentStart", part, env))
        assert text.startswith(
            f"Part {part} of caliper's contracts, the rules of this repo's tooling, if there is one, was"
        )
        assert "not loaded into this session: caliper 1.2.3 did not print it." in text
        assert told in text
        assert text.endswith("Tell the user.")


def test_a_caliper_that_never_answers_is_given_up_on_before_the_hook_s_time_is_up(
    repo: Path, tools: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # The hook as shipped, but with a limit of 1 second, so the test need not wait it out.
    text = HOOK.read_text()
    [limit] = re.findall(r"^SECONDS_TO_ANSWER=(\d+)", text, re.MULTILINE)
    assert int(limit) == 45  # of the 60 that hooks.json gives; a first download needs most of them
    plugin = tmp_path_factory.mktemp("plugin")
    shutil.copytree(PLUGIN, plugin, dirs_exist_ok=True)
    hook = plugin / "hooks" / "contracts.sh"
    hook.write_text(text.replace(f"SECONDS_TO_ANSWER={limit}", "SECONDS_TO_ANSWER=1"))
    env = caliper(tools, "#!/bin/sh\necho fetching >&2\nsleep 30\nsleep 30\n")

    started = time.monotonic()
    told = context(run(repo, env=env, hook=hook))
    assert time.monotonic() - started < 10
    assert "within 1 seconds and was stopped, as on a network that hangs. It printed: fetching." in told


def test_the_hook_runs_the_plugin_s_own_launcher(repo: Path) -> None:
    assert "uv is not installed" in context(run(repo))
    assert "uv is not installed" in context(run(repo, env={"CALIPER": "/bin/true"}))  # a user's own variable


@pytest.mark.parametrize("name", ["GIT_DIR", "GIT_WORK_TREE"])
def test_a_session_started_inside_a_git_hook_still_gets_the_contracts(repo: Path, tools: Path, name: str) -> None:
    (repo / "sub").mkdir()
    env = caliper(tools, "#!/bin/sh\npwd\n") | {name: str(repo / ".git")}

    assert f"It printed: {repo.resolve()}." in context(run(repo / "sub", env=env))


def test_with_no_pin_the_first_part_alone_says_so(repo: Path) -> None:
    (repo / ".workbench.toml").write_text('[caliper.repo]\nowner = "octocat"\n[level]\nversion = "2.0.0"\n')
    text = context(run(repo))
    assert text.startswith("caliper's contracts, the rules of this repo's tooling, were not loaded")
    assert "pins no version of caliper" in text
    assert run(repo, part=2) is None


@pytest.mark.parametrize("header", ["[ caliper ]", '["caliper"]'])
def test_a_section_whose_pin_the_shell_cannot_read_is_told_too(repo: Path, header: str) -> None:
    (repo / ".workbench.toml").write_text(f'{header}\nversion = "1.2.3"\n')

    assert "pins no version of caliper" in context(run(repo))


# A caliper that prints the version the repo it runs in pins.
PRINTS_ITS_PIN = r"""#!/bin/sh
printf '{\n  "ok": true,\n  "text": "rules of %s"\n}\n' "$(sed -n 's/^version = "\(.*\)"/\1/p' .workbench.toml)"
"""


def pinned(folder: Path, version: str) -> Path:
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    (folder / ".workbench.toml").write_text(f'[caliper]\nversion = "{version}"\n')
    return folder


def test_a_session_that_moves_into_a_repo_gets_its_contracts_once(tmp_path: Path, tools: Path) -> None:
    env, repo = caliper(tools, PRINTS_ITS_PIN), pinned(tmp_path / "repo", "1.2.3")
    assert run(tmp_path, env=env) is None
    assert run(tmp_path, "PostToolUse", env=env) is None

    reply = run(repo, "PostToolUse", env=env, started=tmp_path)
    assert reply is not None
    assert reply["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert context(reply).startswith("This session is now in a repo that pins caliper 1.2.3. In it, these")
    assert context(reply).endswith("\n\nrules of 1.2.3")
    assert run(repo, "PostToolUse", env=env, started=tmp_path) is None
    assert run(repo, "PostToolUse", 2, env, started=tmp_path) is not None  # each part is loaded on its own


def test_a_move_loads_contracts_only_for_a_version_the_session_does_not_have(tmp_path: Path, tools: Path) -> None:
    env = caliper(tools, PRINTS_ITS_PIN)
    first, same, other = (pinned(tmp_path / name, v) for name, v in (("a", "1.2.3"), ("b", "1.2.3"), ("c", "2.0.0")))
    assert context(run(first, env=env)) == "rules of 1.2.3"
    assert run(first, "PostToolUse", env=env) is None
    assert run(same, "PostToolUse", env=env, started=first) is None
    assert "rules of 2.0.0" in context(run(other, "PostToolUse", env=env, started=first))
    assert run(first, "PostToolUse", env=env) is None


def test_a_move_after_a_start_of_several_parts_loads_none_of_them_again(repo: Path, tools: Path) -> None:
    env = caliper(tools, PRINTS_ITS_PIN)
    for part in (1, 2, 3):
        assert run(repo, part=part, env=env) is not None
    assert [run(repo, "PostToolUse", part, env) for part in (1, 2, 3)] == [None, None, None]


def test_a_compaction_and_a_subagent_load_the_contracts_of_the_repo_the_session_moved_to(
    tmp_path: Path, tools: Path
) -> None:
    env = caliper(tools, PRINTS_ITS_PIN)
    first, other = pinned(tmp_path / "a", "1.2.3"), pinned(tmp_path / "b", "2.0.0")
    run(first, env=env)
    assert context(run(other, "SubagentStart", env=env, started=first)) == "rules of 2.0.0"
    # What the subagent loaded, the session does not have.
    assert "rules of 2.0.0" in context(run(other, "PostToolUse", env=env, started=first))
    assert context(run(other, env=env, started=first)) == "rules of 2.0.0"
    # The compaction dropped the first repo's.
    assert "rules of 1.2.3" in context(run(first, "PostToolUse", env=env))


def test_sessions_are_told_apart_in_an_input_with_no_spaces(
    tmp_path: Path, tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, repo = caliper(tools, PRINTS_ITS_PIN), pinned(tmp_path / "repo", "1.2.3")
    monkeypatch.setattr(json, "dumps", partial(json.dumps, separators=(",", ":")))
    for session in ("abc-1", "abc-2"):
        assert run(repo, "PostToolUse", env=env, started=tmp_path, session=session) is not None


def test_what_one_session_has_loaded_another_does_not_have(tmp_path: Path, tools: Path) -> None:
    env, repo = caliper(tools, PRINTS_ITS_PIN), pinned(tmp_path / "repo", "1.2.3")
    for session in ("abc-1", "abc-2"):
        assert run(repo, "PostToolUse", env=env, started=tmp_path, session=session) is not None
    run(repo, env=env, started=tmp_path, session="abc-1")  # a compaction of the one
    assert run(repo, "PostToolUse", env=env, started=tmp_path, session="abc-2") is None


@pytest.mark.parametrize("in_git", [False, True])
def test_outside_a_repo_that_uses_caliper_the_session_keeps_the_contracts_it_started_with(
    tmp_path: Path, tools: Path, in_git: bool
) -> None:
    env, repo = caliper(tools, PRINTS_ITS_PIN), pinned(tmp_path / "repo", "1.2.3")
    if in_git:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert context(run(tmp_path, env=env, started=repo)) == "rules of 1.2.3"
    assert run(tmp_path, "PostToolUse", env=env, started=repo) is None


def test_a_subagent_which_has_an_id_gets_the_contracts_at_its_start(repo: Path, tools: Path) -> None:
    assert context(run(repo, "SubagentStart", env=caliper(tools, PRINTS_ITS_PIN), agent="a1")) == "rules of 1.2.3"


def test_a_subagent_s_command_loads_nothing(repo: Path, tools: Path) -> None:
    assert run(repo, "PostToolUse", env=caliper(tools, PRINTS_ITS_PIN), agent="a1") is None


@pytest.mark.parametrize("event", ["SessionStart", "PostToolUse"])
def test_contracts_that_fail_to_load_are_told_once_until_the_next_start(repo: Path, tools: Path, event: str) -> None:
    env = caliper(tools, "#!/bin/sh\nexit 3\n")
    assert "not loaded into this session" in context(run(repo, event, env=env))
    assert run(repo, "PostToolUse", env=env) is None
    assert "not loaded into this session" in context(run(repo, env=env))


def test_with_no_cache_to_write_a_move_loads_nothing_and_a_start_still_does(repo: Path, tools: Path) -> None:
    env = caliper(tools, PRINTS_ITS_PIN) | {"XDG_CACHE_HOME": "/dev/null"}
    assert context(run(repo, env=env)) == "rules of 1.2.3"
    assert run(repo, "PostToolUse", env=env) is None
    assert run(repo, "PostToolUse", env=env, session="abc-2") is None  # one that no start loaded into


def test_with_no_cache_to_write_a_move_into_a_repo_with_no_valid_pin_says_nothing(repo: Path) -> None:
    (repo / ".workbench.toml").write_text('[caliper]\nversion = "1.2"\n')
    assert run(repo, "PostToolUse", env={"XDG_CACHE_HOME": "/dev/null"}) is None


def test_of_calls_side_by_side_one_loads_the_contracts(tmp_path: Path, tools: Path) -> None:
    env, repo = caliper(tools, PRINTS_ITS_PIN), pinned(tmp_path / "repo", "1.2.3")
    run(tmp_path, "SessionStart", env=env)
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: run(repo, "PostToolUse", env=env, started=tmp_path), range(8)))
    assert sum(reply is not None for reply in replies) == 1
