"""plugin/hooks/contracts.sh, run as Claude Code runs it: a command with its args, the hook's input on stdin."""

import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from caliper.core import contract

PLUGIN = Path(__file__).parents[3] / "plugin"
HOOK = PLUGIN / "hooks" / "contracts.sh"
MARK = (
    "<!-- caliper 0.9.0 wrote this file (caliper repo setup); to keep your own copy, edit it and delete this line. -->"
)


def run(
    project: Path,
    event: str = "SessionStart",
    slot: int = 1,
    slots: int = 5,
    env: dict[str, str] | None = None,
    hook: Path = HOOK,
) -> dict[str, Any] | None:
    result = subprocess.run(
        [str(hook), event, str(slot), str(slots)],
        input="{}",
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(project), "CLAUDE_PROJECT_DIR": str(project), **(env or {})},
    )
    return json.loads(result.stdout) if result.stdout else None


def context(reply: dict[str, Any] | None) -> str:
    assert reply is not None
    return reply["hookSpecificOutput"]["additionalContext"]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".caliper.toml").write_text('[caliper]\nversion = "1.2.3"\n')
    return tmp_path


def contracts(repo: Path, files: dict[str, bytes], index: str | None = None) -> None:
    """The contracts in the repo, as versions before 0.12.0 wrote them."""
    folder = repo / ".caliper" / "contracts"
    folder.mkdir(parents=True)
    index = index if index is not None else "# index\n\n" + "".join(f"@contracts/{n}\n" for n in files)
    (repo / ".caliper" / "CONTRACTS.md").write_text(f"{MARK}\n{index}")
    for name, data in files.items():
        (folder / name).write_bytes(f"{MARK}\n".encode() + data)


def rule(n: int, size: int) -> bytes:
    return f"## E{n}. Rule {n}\n\n- {'z' * size}\n\n".encode()


def test_outside_a_repo_that_uses_caliper_it_says_nothing(tmp_path: Path) -> None:
    assert run(tmp_path) is None
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert run(tmp_path) is None


def test_the_contracts_load_whole_and_without_marks(repo: Path) -> None:
    contracts(repo, {"a.md": rule(1, 10), "b.md": b'Say "hi" \\ there\n'})
    reply = run(repo, "SubagentStart")
    assert reply is not None
    assert reply["hookSpecificOutput"]["hookEventName"] == "SubagentStart"
    text = context(reply)
    assert text.startswith("caliper's contracts, part 1 of 1:")
    assert "wrote this file" not in text
    assert "@contracts" not in text
    assert "## E1. Rule 1" in text
    assert 'Say "hi" \\ there' in text
    assert run(repo, slot=2) is None


def test_large_contracts_are_cut_at_rule_boundaries_under_the_cap(repo: Path) -> None:
    contracts(repo, {"a.md": b"".join(rule(n, 3000) for n in range(1, 7))})
    texts = [context(r) for k in range(1, 6) if (r := run(repo, slot=k)) is not None]
    assert len(texts) == 3
    assert all(len(t) < 9500 for t in texts)
    assert all(f"## E{n}. Rule {n}" in "".join(texts) for n in range(1, 7))


def test_parts_beyond_the_slots_are_named(repo: Path) -> None:
    contracts(repo, {"a.md": b"".join(rule(n, 8000) for n in range(1, 4))})
    assert "Parts 3 to 3 of caliper's contracts did not fit" in context(run(repo, slot=2, slots=2))


def test_a_path_that_leaves_caliper_or_cannot_be_read_says_so(repo: Path) -> None:
    contracts(repo, {"a.md": rule(1, 10)}, index="@contracts/a.md\r\n@../../secret.md\n@contracts/missing.md\n")
    (repo / "secret.md").write_text("SECRET\n")
    text = context(run(repo))
    assert "## E1. Rule 1" in text
    assert "SECRET" not in text
    assert "../../secret.md, named in .caliper/CONTRACTS.md, leaves its folder" in text
    assert "contracts/missing.md, named in .caliper/CONTRACTS.md, could not be read" in text


def test_control_characters_and_long_non_ascii_rules_stay_valid(repo: Path) -> None:
    contracts(repo, {"a.md": b"## E1\n- a\x0cb\x07c\n", "b.md": ("## E2\n" + "↔" * 7000 + "\n").encode()})
    texts = [context(r) for k in range(1, 6) if (r := run(repo, slot=k)) is not None]
    assert "abc" in texts[0]
    assert "".join(texts).count("↔") == 7000


@pytest.mark.parametrize("memory", ["CLAUDE.md", "CLAUDE.local.md"])
def test_a_repo_that_still_imports_the_index_gets_nothing(repo: Path, memory: str) -> None:
    contracts(repo, {"a.md": rule(1, 10)})
    (repo / memory).write_text("# rules\n@.caliper/CONTRACTS.md\n")
    assert run(repo) is None


def test_the_hooks_run_every_slot_for_sessions_and_subagents() -> None:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    loaders = [e for e in hooks["SessionStart"] if e["hooks"][0]["command"].endswith("/contracts.sh")]
    assert [e["matcher"] for e in loaders] == ["startup|resume|clear|compact|fork"]
    for event, entry in (("SessionStart", loaders[0]), ("SubagentStart", hooks["SubagentStart"][0])):
        assert [h["args"] for h in entry["hooks"]] == [[event, str(k), "5"] for k in range(1, 6)]


def test_the_hook_is_executable() -> None:
    assert HOOK.stat().st_mode & 0o111


@pytest.mark.parametrize(
    ("memory", "line"),
    [
        ("CLAUDE.md", "  @.caliper/CONTRACTS.md  "),
        ("CLAUDE.md", "- rules: @./.caliper/CONTRACTS.md"),
        ("CLAUDE.md", "@.caliper/CONTRACTS.md\r"),
        (".claude/CLAUDE.md", "@../.caliper/CONTRACTS.md"),
    ],
)
def test_an_import_in_any_form_claude_code_reads_silences_the_hook(repo: Path, memory: str, line: str) -> None:
    contracts(repo, {"a.md": rule(1, 10)})
    (repo / memory).parent.mkdir(exist_ok=True)
    (repo / memory).write_text(f"# rules\n{line}\n")
    assert run(repo) is None


@pytest.mark.parametrize(
    ("memory", "text"),
    [
        (".claude/CLAUDE.md", "@.caliper/CONTRACTS.md\n"),  # read from .claude/, so it names no file
        ("CLAUDE.md", "```\n@.caliper/CONTRACTS.md\n```\n"),  # a code block is not imported
    ],
)
def test_a_line_that_imports_nothing_does_not_silence_the_hook(repo: Path, memory: str, text: str) -> None:
    contracts(repo, {"a.md": rule(1, 10)})
    (repo / memory).parent.mkdir(exist_ok=True)
    (repo / memory).write_text(text)
    assert "## E1. Rule 1" in context(run(repo))


# The contracts of the pinned version, from the user's cache

FAKE_CALIPER = """#!/bin/sh
echo "$PWD: $*" >>"$LOG"
[ -n "$FAIL" ] && { echo '{"ok": false, "error": "environment", "message": "no\\tuv"}'; exit 1; }
mkdir -p "$3/contracts"
printf '# index\\n\\n@contracts/a.md\\n' >"$3/CONTRACTS.md"
printf '## E1. Rule 1\\n' >"$3/contracts/a.md"
echo '{"ok": true, "written": true}'
"""


@pytest.fixture
def cached(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    """The folder of version 1.2.3 in a cache of its own, and the environment that names it and a fake caliper."""
    tools = tmp_path_factory.mktemp("tools")
    (tools / "caliper").write_text(FAKE_CALIPER)
    (tools / "caliper").chmod(0o755)
    env = {"XDG_CACHE_HOME": str(tools / "cache"), "CALIPER": str(tools / "caliper"), "LOG": str(tools / "log")}
    return tools / "cache" / "caliper" / "contracts" / "caliper--v1.2.3", env


def test_the_pinned_contracts_are_written_once_and_loaded_from_the_cache(
    repo: Path, cached: tuple[Path, dict[str, str]]
) -> None:
    folder, env = cached
    for _ in range(2):
        assert "## E1. Rule 1" in context(run(repo, env=env))
    assert Path(env["LOG"]).read_text(encoding="utf-8") == f"{repo.resolve()}: contract write {folder}\n"
    assert not (repo / ".caliper").exists()


def test_with_no_absolute_xdg_cache_home_the_cache_is_under_home(
    repo: Path, cached: tuple[Path, dict[str, str]]
) -> None:
    run(repo, env={**cached[1], "XDG_CACHE_HOME": "relative"})
    assert (repo / ".cache" / "caliper" / "contracts" / "caliper--v1.2.3" / "CONTRACTS.md").is_file()


def test_contracts_a_repo_still_holds_win_over_the_cache(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    contracts(repo, {"b.md": rule(2, 10)})
    text = context(run(repo, env=cached[1]))
    assert "## E2. Rule 2" in text
    assert "## E1." not in text
    assert not Path(cached[1]["LOG"]).exists()


def test_an_import_left_behind_with_no_index_does_not_silence_the_hook(
    repo: Path, cached: tuple[Path, dict[str, str]]
) -> None:
    (repo / "CLAUDE.md").write_text("@.caliper/CONTRACTS.md\n")
    assert "## E1. Rule 1" in context(run(repo, env=cached[1]))


def test_when_caliper_cannot_write_them_the_first_slot_alone_says_so(
    repo: Path, cached: tuple[Path, dict[str, str]]
) -> None:
    env = {**cached[1], "FAIL": "1"}
    text = context(run(repo, "SubagentStart", env=env))
    assert "were not loaded into this session" in text
    assert '"error": "environment"' in text
    assert "Tell the user." in text
    assert run(repo, slot=2, env=env) is None


def with_uv(env: dict[str, str]) -> dict[str, str]:
    """The environment with a uvx on the PATH, so a failure to write the contracts is one of fetching them."""
    uvx = Path(env["CALIPER"]).with_name("uvx")
    uvx.write_text("#!/bin/sh\nexit 1\n")
    uvx.chmod(0o755)
    return {**env, "PATH": f"{uvx.parent}:/usr/bin:/bin"}


def tries(env: dict[str, str]) -> int:
    return len(Path(env["LOG"]).read_text(encoding="utf-8").splitlines())


@pytest.mark.parametrize("minutes", [6, -60])  # a time still to come, from a clock set back, is no recent failure
def test_a_failed_fetch_is_told_to_every_start_and_tried_again_only_minutes_later(
    repo: Path, cached: tuple[Path, dict[str, str]], minutes: int
) -> None:
    folder, env = cached[0], with_uv(cached[1])
    failed = folder.with_name(f"{folder.name}.failed")
    assert run(repo, slot=2, env={**env, "FAIL": "1"}) is None  # any slot's failure counts for all
    for event in ("SessionStart", "SubagentStart"):
        text = context(run(repo, event, env=env))
        assert '"error": "environment"' in text
        assert f"not tried again for 5 minutes from then; to try sooner, delete {failed}" in text
    assert tries(env) == 1
    assert [f.name for f in folder.parent.iterdir()] == [failed.name]

    failed.write_text(f"{int(time.time()) - minutes * 60}\nwhy\n")
    assert "## E1. Rule 1" in context(run(repo, env=env))
    assert tries(env) == 2
    assert not failed.exists()


def test_a_slot_whose_fetch_fails_loads_what_another_fetched(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    env = with_uv(cached[1])
    caliper = Path(env["CALIPER"])
    # The other slot, a moment behind: it writes the files after this one's fetch has failed.
    behind = f"(sleep 0.3; FAIL= LOG=/dev/null {caliper}.good contract write $3) >/dev/null 2>&1 &"
    caliper.with_name("caliper.good").write_text(FAKE_CALIPER, encoding="utf-8")
    caliper.with_name("caliper.good").chmod(0o755)
    caliper.write_text(f"#!/bin/sh\n{behind}\nexit 1\n", encoding="utf-8")
    assert "## E1. Rule 1" in context(run(repo, env=env))


def test_contracts_in_the_cache_load_whatever_failed_before(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    folder, env = cached
    run(repo, env=env)
    failed = folder.with_name(f"{folder.name}.failed")
    failed.write_text(f"{int(time.time())}\nwhy\n")
    assert "## E1. Rule 1" in context(run(repo, env=env))
    assert not failed.exists()


def test_a_refusal_about_one_repo_is_not_told_to_the_others(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    env = with_uv(cached[1])
    caliper = Path(env["CALIPER"])
    caliper.write_text("""#!/bin/sh\necho '{"ok": false, "error": "bad_settings"}'\n""", encoding="utf-8")
    assert "bad_settings" in context(run(repo, env=env))
    caliper.write_text(FAKE_CALIPER, encoding="utf-8")
    assert "## E1. Rule 1" in context(run(repo, env=env))


@pytest.mark.parametrize("damaged", ["", "why\n", "0179\nwhy\n"])
def test_a_damaged_note_of_a_failure_is_passed_over(
    repo: Path, cached: tuple[Path, dict[str, str]], damaged: str
) -> None:
    folder, env = cached
    folder.parent.mkdir(parents=True)
    folder.with_name(f"{folder.name}.failed").write_text(damaged)
    assert "## E1. Rule 1" in context(run(repo, env=env))


def test_without_uv_the_next_start_tries_again(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    run(repo, env={**cached[1], "FAIL": "1"})
    assert "## E1. Rule 1" in context(run(repo, env=cached[1]))


def test_a_cache_that_cannot_be_written_still_says_why(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    env = with_uv(cached[1])
    Path(env["XDG_CACHE_HOME"]).write_text("a file, so no folder can be made in it\n", encoding="utf-8")
    text = context(run(repo, env={**env, "FAIL": "1"}))
    assert '"error": "environment"' in text
    assert "not tried again" not in text


def test_a_launcher_that_never_answers_is_given_up_on_before_the_hook_s_time_is_up(
    repo: Path, cached: tuple[Path, dict[str, str]], tmp_path_factory: pytest.TempPathFactory
) -> None:
    # The hook as shipped, but with a limit of 1 second, so the test need not wait it out.
    text = HOOK.read_text()
    [limit] = re.findall(r"^FETCH_SECONDS=(\d+)$", text, re.MULTILINE)
    assert int(limit) <= 50  # of the 60 that hooks.json gives
    plugin = tmp_path_factory.mktemp("plugin")
    shutil.copytree(PLUGIN, plugin, dirs_exist_ok=True)
    hook = plugin / "hooks" / "contracts.sh"
    hook.write_text(text.replace(f"FETCH_SECONDS={limit}", "FETCH_SECONDS=1"))
    env = with_uv(cached[1])
    Path(env["CALIPER"]).write_text(
        '#!/bin/sh\necho "$*" >>"$LOG"\necho fetching >&2\nsleep 30\nsleep 30\n', encoding="utf-8"
    )

    started = time.monotonic()
    told = context(run(repo, env=env, hook=hook))
    assert time.monotonic() - started < 10
    assert "within 1 seconds and was stopped, as on a network that hangs. It printed: fetching" in told
    assert "Tell the user." in told
    assert told.partition("at 20")[2] in context(run(repo, "SubagentStart", env=env, hook=hook))
    assert tries(env) == 1


def test_an_index_without_the_mark_is_the_repo_s_own_and_is_not_loaded(
    repo: Path, cached: tuple[Path, dict[str, str]]
) -> None:
    contracts(repo, {"b.md": rule(2, 10)})
    (repo / ".caliper" / "CONTRACTS.md").write_text("# ours\n@contracts/b.md\n")
    text = context(run(repo, env=cached[1]))
    assert "## E1. Rule 1" in text
    assert "ours" not in text


def test_a_cache_with_a_missing_file_is_written_again(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    folder, env = cached
    folder.mkdir(parents=True)
    (folder / "CONTRACTS.md").write_text("# half\n@contracts/gone.md\n")
    text = context(run(repo, env=env))
    assert "## E1. Rule 1" in text
    assert "half" not in text


def test_a_pin_too_old_to_give_its_contracts_says_so(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    caliper = Path(cached[1]["CALIPER"])
    caliper.write_text('#!/bin/sh\nprintf \'{"ok": false, "error": "usage"} \\377\'\n', encoding="utf-8")
    text = context(run(repo, env=cached[1]))
    assert "1.2.3 is older than 0.12.0" in text
    caliper.write_text("#!/bin/sh\nprintf 'bad \\377 byte'\n", encoding="utf-8")
    assert "It printed: bad  byte" in context(run(repo, env=cached[1]))


def test_the_hook_runs_the_plugin_s_own_launcher(repo: Path) -> None:
    assert "uv is not installed" in context(run(repo))


def test_with_no_pin_the_first_slot_alone_says_so(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    (repo / ".caliper.toml").write_text('[repo]\nowner = "octocat"\n')
    assert "pins no version of caliper" in context(run(repo, env=cached[1]))
    assert run(repo, slot=2, env=cached[1]) is None


def test_parts_beyond_the_slots_name_the_folder_they_are_in(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    folder, env = cached
    (folder / "contracts").mkdir(parents=True)
    (folder / "CONTRACTS.md").write_text("@contracts/a.md\n")
    (folder / "contracts" / "a.md").write_bytes(b"".join(rule(n, 8000) for n in range(1, 4)))
    assert f"read {folder}/CONTRACTS.md and the files it names" in context(run(repo, slot=2, slots=2, env=env))


def test_the_contracts_caliper_ships_fit_the_slots(repo: Path, cached: tuple[Path, dict[str, str]]) -> None:
    folder, env = cached
    assert contract.execute(["write", str(folder)], repo, "1.2.3")["written"] is True
    texts = [context(r) for k in range(1, 6) if (r := run(repo, slot=k, env=env)) is not None]
    assert 1 <= len(texts) < 5
    assert all(len(t) < 9500 for t in texts)
    assert "did not fit" not in "".join(texts)


def test_every_slot_waits_for_the_first_fetch_of_a_version() -> None:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    entries = [h for event in hooks.values() for entry in event for h in entry["hooks"]]
    assert {h["timeout"] for h in entries if h["command"].endswith("/contracts.sh")} == {60}
