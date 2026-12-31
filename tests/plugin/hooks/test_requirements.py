import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

HOOK = Path(__file__).parents[3] / "plugin" / "hooks" / "requirements.sh"
# The system tools the hook uses, and nothing else: each test adds the fakes it needs, so a tool the machine
# happens to have (gh is in /usr/bin on GitHub's runners) never reaches the hook.
SYSTEM_TOOLS = (
    "sh", "sed", "awk", "tr", "head", "tail", "sort", "uname", "dirname", "pwd", "find", "mkdir", "touch", "rm",
    "sleep", "ps", "env",
)  # fmt: skip

GOOD = {
    "uvx": "#!/bin/sh\nexit 0\n",
    "git": """#!/bin/sh
case "$*" in
  *core.hooksPath*) echo "${FAKE_HOOKS-.githooks}" ;;
  "var GIT_AUTHOR_IDENT" | "var GIT_COMMITTER_IDENT")
    [ "$FAKE_NO_IDENT" != "$2" ] && echo "Ada <ada@example.com> 0 +0000" || exit 128 ;;
  "ls-remote --tags https://github.com/workbench-agents/caliper caliper--v*")
    echo call >> "$HOME/ls-remote.log"
    [ "$GIT_TERMINAL_PROMPT" = 0 ] || exit 128  # a git that may prompt would wait for an answer
    [ -n "$FAKE_OFFLINE" ] && exit 128
    [ -n "$FAKE_HANG" ] && exec sleep 30
    printf 'f00\trefs/tags/other--v9.9.9\n'
    for v in ${FAKE_TAGS-}; do printf 'a1\trefs/tags/caliper--v%s\nb2\trefs/tags/caliper--v%s^{}\n' "$v" "$v"; done ;;
esac
""",
    "gh": """#!/bin/sh
case "$*" in
  "auth token") [ -z "$FAKE_LOGGED_OUT" ] && echo tok || exit 1 ;;
  "api -i user")
    echo call >> "$HOME/gh-api.log"
    [ -n "$FAKE_GH_HANG" ] && { sleep 30; exit 1; }
    printf 'HTTP/2.0 200 OK\\r\\nX-Oauth-Scopes: %s\\r\\n\\r\\n' "${FAKE_SCOPES-gist, project, repo}" ;;
esac
""",
}


def tool(folder: Path, name: str, text: str) -> None:
    (folder / name).unlink(missing_ok=True)  # a link to a system tool is replaced, never written through
    (folder / name).write_text(text)
    (folder / name).chmod((folder / name).stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in SYSTEM_TOOLS:
        found = shutil.which(name)
        assert found, name
        (folder / name).symlink_to(found)
    return folder


def run(bin_dir: Path, cwd: Path, fakes: dict[str, str] | None = None, /, **env: str) -> dict | None:
    for name, text in (GOOD if fakes is None else fakes).items():
        tool(bin_dir, name, text)
    result = subprocess.run(
        ["sh", str(HOOK)],
        input=json.dumps({"session_id": "s", "cwd": str(cwd), "hook_event_name": "SessionStart"}),
        env={"PATH": str(bin_dir), "CLAUDE_PLUGIN_ROOT": "/plugin", "HOME": str(bin_dir.parent), **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=15,  # what hooks.json gives the hook
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    return json.loads(result.stdout) if result.stdout else None


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    (folder / "sub").mkdir(parents=True)
    (folder / ".workbench.toml").write_text('[caliper]\nversion = "0.2.0"\n')
    return folder


def note(reply: dict | None) -> str:
    assert reply is not None
    assert reply["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    for line in reply["systemMessage"].splitlines():  # the user's note is the agent's too
        assert line in reply["hookSpecificOutput"]["additionalContext"]
    return reply["systemMessage"]


def test_all_well_in_a_caliper_repo_says_nothing(bin_dir: Path, repo: Path) -> None:
    assert run(bin_dir, repo / "sub") is None


def test_all_well_outside_a_caliper_repo_says_nothing_and_asks_no_scopes(bin_dir: Path, tmp_path: Path) -> None:
    assert run(bin_dir, tmp_path, FAKE_SCOPES="repo") is None
    (tmp_path / ".workbench.toml").write_text('[level]\nversion = "0.2.0"\n')
    assert run(bin_dir, tmp_path, FAKE_SCOPES="repo") is None


@pytest.mark.parametrize(
    ("missing", "says", "fix"),
    [
        ("uvx", "uv is not installed", "install it from https://docs.astral.sh/uv/"),
        ("git", "git is not installed", "install it"),
        ("gh", "gh, is not installed", "install it from https://cli.github.com"),
    ],
)
def test_a_missing_tool_is_named_with_its_fix(bin_dir: Path, tmp_path: Path, missing: str, says: str, fix: str) -> None:
    message = note(run(bin_dir, tmp_path, {k: v for k, v in GOOD.items() if k != missing}))

    assert says in message
    assert fix in message
    assert message.count("\n- ") == 1


@pytest.mark.parametrize(
    ("env", "says"),
    [
        ({"FAKE_LOGGED_OUT": "1"}, "gh auth login"),
        ({"FAKE_NO_IDENT": "GIT_AUTHOR_IDENT"}, "git config --global user.name and user.email"),
        ({"FAKE_NO_IDENT": "GIT_COMMITTER_IDENT"}, "git config --global user.name and user.email"),
    ],
)
def test_a_setup_gap_is_named_with_its_fix(bin_dir: Path, tmp_path: Path, env: dict[str, str], says: str) -> None:
    assert says in note(run(bin_dir, tmp_path, None, **env))


@pytest.mark.parametrize(
    ("env", "says"),
    [
        ({"FAKE_HOOKS": ""}, "git config core.hooksPath .githooks"),
        ({"FAKE_HOOKS": ".husky"}, "git config core.hooksPath .githooks"),
        ({"FAKE_SCOPES": "gist, repo"}, "gh auth refresh -s project"),
    ],
)
def test_in_a_caliper_repo_its_own_needs_are_checked(bin_dir: Path, repo: Path, env: dict[str, str], says: str) -> None:
    assert says in note(run(bin_dir, repo / "sub", None, **env))


def test_the_settings_are_found_from_any_folder_below_them(bin_dir: Path, repo: Path) -> None:
    (repo / "sub" / "a" / "b").mkdir(parents=True)

    assert "core.hooksPath" in note(run(bin_dir, repo / "sub" / "a" / "b", FAKE_HOOKS=""))


@pytest.mark.parametrize("name", ["GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"])
def test_git_is_asked_about_the_session_s_repo_not_one_its_variables_name(bin_dir: Path, repo: Path, name: str) -> None:
    elsewhere = GOOD["git"].replace("#!/bin/sh\n", f'#!/bin/sh\n[ -z "${name}" ] || exit 128\n')

    assert run(bin_dir, repo, {**GOOD, "git": elsewhere}, **{name: "/other"}) is None


def test_git_is_asked_in_the_session_s_folder_not_the_hook_s_own(bin_dir: Path, repo: Path) -> None:
    only_there = f"""#!/bin/sh
[ "$1" = -C ] && cd "$2"
case "$1 $(pwd -P)" in "ls-remote "* | *" {repo.resolve()}") ;; *) exit 128 ;; esac
"""

    assert run(bin_dir, repo, {**GOOD, "git": GOOD["git"].replace("#!/bin/sh\n", only_there)}) is None


@pytest.mark.parametrize("scopes", ["", "project", "repo, project, gist"])
def test_a_token_with_the_project_scope_or_no_list_of_scopes_passes(bin_dir: Path, repo: Path, scopes: str) -> None:
    assert run(bin_dir, repo, FAKE_SCOPES=scopes) is None


def test_a_token_that_may_only_read_projects_is_named(bin_dir: Path, repo: Path) -> None:
    assert "gh auth refresh -s project" in note(run(bin_dir, repo, FAKE_SCOPES="read:project, repo"))


def test_a_good_scope_is_asked_at_most_once_a_day_and_a_bad_one_each_time(bin_dir: Path, repo: Path) -> None:
    log = bin_dir.parent / "gh-api.log"
    for _ in range(2):
        assert run(bin_dir, repo) is None
    assert len(log.read_text().splitlines()) == 1

    (bin_dir.parent / ".cache" / "caliper" / "scope-ok").unlink()
    for _ in range(2):
        assert "project scope" in note(run(bin_dir, repo, FAKE_SCOPES="repo"))
    assert len(log.read_text().splitlines()) == 3


def caliper_at(folder: Path, version: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tool(folder, "caliper", f'#!/bin/sh\nprintf \'{{\\n  "ok": true,\\n  "version": "{version}"\\n}}\\n\'\n')


def test_a_caliper_ahead_of_the_plugins_at_another_version_is_named(bin_dir: Path, repo: Path) -> None:
    caliper_at(bin_dir, "0.1.0")

    message = note(run(bin_dir, repo))

    assert f"({bin_dir}/caliper) is 0.1.0, and this repo pins 0.2.0" in message
    assert "uv tool uninstall caliper" in message


def test_a_caliper_ahead_of_the_plugins_at_the_pin_passes(bin_dir: Path, repo: Path) -> None:
    caliper_at(bin_dir, "0.2.0")

    assert run(bin_dir, repo) is None


def test_the_plugins_own_caliper_passes(bin_dir: Path, repo: Path, tmp_path: Path) -> None:
    plugin = tmp_path / "plugin"
    caliper_at(plugin / "bin", "9.9.9")

    assert run(bin_dir, repo, PATH=f"{bin_dir}:{plugin / 'bin'}", CLAUDE_PLUGIN_ROOT=str(plugin)) is None


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
def test_macos_and_linux_pass(bin_dir: Path, tmp_path: Path, system: str) -> None:
    tool(bin_dir, "uname", f"#!/bin/sh\necho {system}\n")

    assert run(bin_dir, tmp_path) is None


@pytest.mark.parametrize("system", ["MINGW64_NT-10.0", "FreeBSD"])
def test_another_system_is_named(bin_dir: Path, tmp_path: Path, system: str) -> None:
    tool(bin_dir, "uname", f"#!/bin/sh\necho {system}\n")

    assert f"this system is {system}; caliper runs on macOS and Linux only" in note(run(bin_dir, tmp_path))


def test_without_git_the_repo_checks_that_need_it_are_skipped(bin_dir: Path, repo: Path) -> None:
    message = note(run(bin_dir, repo, {k: v for k, v in GOOD.items() if k != "git"}))

    assert "git is not installed" in message
    assert "hooks" not in message


def test_several_problems_make_one_note(bin_dir: Path, repo: Path) -> None:
    message = note(run(bin_dir, repo, {"git": GOOD["git"]}, FAKE_HOOKS=""))

    assert message.startswith("caliper: some of what it needs is missing.")
    assert message.count("\n- ") == 3  # uv, gh and the hooks path


def test_a_quote_a_tab_or_a_backslash_in_a_path_keeps_the_reply_json(bin_dir: Path, repo: Path) -> None:
    odd = bin_dir.parent / 'odd"\t\\dir'
    caliper_at(odd, "0.1.0")

    reply = run(bin_dir, repo, PATH=f"{odd}:{bin_dir}")

    assert 'odd"\t\\dir/caliper' in note(reply)


def test_the_hook_is_registered_in_exec_form_and_executable() -> None:
    hooks = json.loads((HOOK.parent / "hooks.json").read_text())["hooks"]
    [group] = [g for g in hooks["SessionStart"] if g["hooks"][0]["command"].endswith("/requirements.sh")]
    [hook] = group["hooks"]
    assert hook["command"] == "${CLAUDE_PLUGIN_ROOT}/hooks/requirements.sh"
    assert hook["args"] == []
    assert group["matcher"] == "startup|resume|clear|fork"
    assert os.access(HOOK, os.X_OK)


def test_the_hook_has_15_seconds() -> None:
    hooks = json.loads((HOOK.parent / "hooks.json").read_text())["hooks"]
    assert [h["timeout"] for g in hooks["SessionStart"] for h in g["hooks"] if "requirements" in h["command"]] == [15]


def test_without_a_cwd_it_checks_its_own_folder(bin_dir: Path, tmp_path: Path) -> None:
    for name, text in GOOD.items():
        tool(bin_dir, name, text)
    result = subprocess.run(
        ["sh", str(HOOK)], input="{}", env={"PATH": str(bin_dir)}, cwd=tmp_path,
        capture_output=True, text=True, check=False, timeout=10,
    )  # fmt: skip

    assert result.returncode == 0
    assert not result.stdout


def test_in_a_folder_that_is_gone_it_ends(bin_dir: Path) -> None:
    for name, text in GOOD.items():
        tool(bin_dir, name, text)
    # There pwd prints nothing.
    result = subprocess.run(
        ["sh", "-c", 'pwd() { :; }; . "$0"', str(HOOK)], input="{}", env={"PATH": str(bin_dir)}, cwd=bin_dir,
        capture_output=True, text=True, check=False, timeout=10,
    )  # fmt: skip

    assert result.returncode == 0


MOVE = "ask Claude to move the repo to it, in a PR of its own."


def asks(bin_dir: Path) -> int:
    log = bin_dir.parent / "ls-remote.log"
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_a_repo_behind_the_newest_release_is_told_and_the_agent_is_told_how_to_move(bin_dir: Path, repo: Path) -> None:
    reply = run(bin_dir, repo / "sub", None, FAKE_TAGS="0.1.0 0.2.0 0.10.0 0.3.0")

    message = note(reply)
    assert message == f"caliper: 0.10.0 is out, and this repo pins 0.2.0: {MOVE}"
    assert reply is not None
    context = reply["hookSpecificOutput"]["additionalContext"]
    assert "do not set aside the task this session was started for, nor start the move unasked" in context
    assert "caliper issue start <n> <slug>" in context
    assert "uvx --from git+https://github.com/workbench-agents/caliper@caliper--v0.10.0 caliper repo setup" in context
    assert "chore: runs on caliper 0.10.0" in context


def test_the_agent_is_pointed_at_what_changed_from_the_pin_to_the_newest_release(bin_dir: Path, repo: Path) -> None:
    reply = run(bin_dir, repo, None, FAKE_TAGS="0.3.0 0.4.0")

    assert reply is not None
    link = "https://github.com/workbench-agents/caliper/compare/caliper--v0.2.0...caliper--v0.4.0 "
    assert link in reply["hookSpecificOutput"]["additionalContext"]


def test_the_agent_is_told_to_read_the_notes_of_each_release_past_the_pin_before_the_move(
    bin_dir: Path, repo: Path
) -> None:
    reply = run(bin_dir, repo, None, FAKE_TAGS="0.10.0 0.1.0 0.2.1 0.2.0 0.3.0")

    assert reply is not None
    context = reply["hookSpecificOutput"]["additionalContext"]
    assert "each release the repo moves past, in this order: 0.2.1, 0.3.0, 0.10.0. " in context
    assert "gh release view caliper--v<version> --repo workbench-agents/caliper" in context
    assert 'A section "Upgrading" says what the repo must change by hand' in context
    assert context.index("gh release view") < context.index("caliper repo setup")


@pytest.mark.parametrize(
    ("tags", "past"), [("1.0.0", "1.0.0"), ("0.1.9 0.2.0 0.2.10 0.2.9 1.0.0", "0.2.9, 0.2.10, 1.0.0")]
)
def test_the_releases_past_the_pin_are_compared_as_numbers(bin_dir: Path, repo: Path, tags: str, past: str) -> None:
    reply = run(bin_dir, repo, None, FAKE_TAGS=tags)

    assert reply is not None
    assert f"in this order: {past}. " in reply["hookSpecificOutput"]["additionalContext"]


def test_a_release_of_an_earlier_major_is_not_past_the_pin(bin_dir: Path, repo: Path) -> None:
    (repo / ".workbench.toml").write_text('[caliper]\nversion = "1.2.0"\n')

    reply = run(bin_dir, repo, None, FAKE_TAGS="0.9.0 1.3.0")

    assert reply is not None
    assert "in this order: 1.3.0. " in reply["hookSpecificOutput"]["additionalContext"]


def test_a_caliper_repo_with_no_pin_is_held_to_no_version(bin_dir: Path, repo: Path) -> None:
    (repo / ".workbench.toml").write_text('[caliper.repo]\nowner = "o"\n')
    caliper_at(bin_dir, "0.1.0")

    assert run(bin_dir, repo, FAKE_TAGS="0.3.0") is None


@pytest.mark.parametrize("tags", ["", "0.1.0 0.2.0", "0.1.9"])
def test_a_repo_at_or_ahead_of_the_newest_release_is_not_told(bin_dir: Path, repo: Path, tags: str) -> None:
    assert run(bin_dir, repo, FAKE_TAGS=tags) is None


def test_the_newest_release_is_asked_at_most_once_a_day(bin_dir: Path, repo: Path) -> None:
    for _ in range(2):
        assert "caliper: 0.3.0 is out" in note(run(bin_dir, repo, FAKE_TAGS="0.3.0"))
    assert asks(bin_dir) == 1


def test_an_answer_is_kept_for_a_day_and_then_asked_again(bin_dir: Path, repo: Path) -> None:
    for hours, times in ((0, 1), (23, 1), (25, 2)):
        then = time.time() - hours * 3600
        for file in (bin_dir.parent / ".cache" / "caliper").glob("*"):
            os.utime(file, (then, then))
        run(bin_dir, repo)

        assert asks(bin_dir) == times
        assert len((bin_dir.parent / "gh-api.log").read_text().splitlines()) == times


def test_the_answers_are_kept_in_the_cache_folder_the_user_chose(bin_dir: Path, repo: Path, tmp_path: Path) -> None:
    run(bin_dir, repo, XDG_CACHE_HOME=str(tmp_path / "xdg"))

    assert sorted(f.name for f in (tmp_path / "xdg" / "caliper").iterdir()) == ["releases", "scope-ok"]


def test_offline_it_says_nothing_and_asks_again_only_the_next_day(bin_dir: Path, repo: Path) -> None:
    for _ in range(2):
        assert run(bin_dir, repo, FAKE_OFFLINE="1") is None
    assert asks(bin_dir) == 1


def test_a_failed_ask_keeps_the_version_known_before_it(bin_dir: Path, repo: Path) -> None:
    run(bin_dir, repo, FAKE_TAGS="0.3.0")
    os.utime(bin_dir.parent / ".cache" / "caliper" / "releases", (0, 0))

    assert "caliper: 0.3.0 is out" in note(run(bin_dir, repo, FAKE_OFFLINE="1"))
    assert "caliper: 0.3.0 is out" in note(run(bin_dir, repo, FAKE_OFFLINE="1"))
    assert asks(bin_dir) == 2  # the failed ask counts as the day's


def cached(bin_dir: Path) -> list[str]:
    return sorted(f.name for f in (bin_dir.parent / ".cache" / "caliper").iterdir())


def test_a_hanging_network_is_given_up_on_and_holds_the_session_seconds_only(bin_dir: Path, repo: Path) -> None:
    started = time.monotonic()

    assert run(bin_dir, repo, FAKE_HANG="1") is None
    assert time.monotonic() - started < 8
    assert cached(bin_dir) == ["releases", "scope-ok"]  # as below, checked here so only one test waits


def test_with_every_ask_hanging_the_hook_still_prints_its_other_notes(bin_dir: Path, repo: Path) -> None:
    env = {"FAKE_HANG": "1", "FAKE_GH_HANG": "1", "FAKE_HOOKS": ""}  # run() gives the hook its 15 seconds

    message = note(run(bin_dir, repo, None, **env))

    assert "git config core.hooksPath .githooks" in message
    assert "project scope" not in message  # no answer is not a missing scope
    assert asks(bin_dir) == 0  # a network that hung once is not asked again in the same start


def test_a_caliper_on_the_path_that_hangs_is_given_up_on_and_named(bin_dir: Path, repo: Path) -> None:
    tool(bin_dir, "caliper", "#!/bin/sh\nsleep 30\nexit 1\n")

    message = note(run(bin_dir, repo, None, FAKE_HOOKS="", FAKE_HANG="1", FAKE_GH_HANG="1"))

    assert "git config core.hooksPath .githooks" in message
    assert f"({bin_dir}/caliper) gave no answer in 4 seconds" in message
    assert "remove it (uv tool uninstall caliper)" in message
    assert "unknown version" not in message
    assert not (bin_dir.parent / "gh-api.log").exists()


def test_outside_a_caliper_repo_the_newest_release_is_not_asked(bin_dir: Path, tmp_path: Path) -> None:
    assert run(bin_dir, tmp_path, FAKE_TAGS="9.0.0") is None
    assert asks(bin_dir) == 0


def test_a_problem_and_a_newer_release_make_one_note(bin_dir: Path, repo: Path) -> None:
    reply = run(bin_dir, repo, None, FAKE_HOOKS="", FAKE_TAGS="0.3.0")

    message = note(reply)
    assert message.startswith("caliper: some of what it needs is missing.\n- git does not run the repo's hooks")
    assert message.endswith(f"\ncaliper: 0.3.0 is out, and this repo pins 0.2.0: {MOVE}")
    assert reply is not None
    context = reply["hookSpecificOutput"]["additionalContext"]
    assert "help them fix it before work that needs caliper" in context
    assert "caliper repo setup" in context


@pytest.mark.parametrize("env", [{"FAKE_TAGS": "0.3.0"}, {"FAKE_OFFLINE": "1"}])
def test_the_ask_leaves_only_its_answer_in_the_cache(bin_dir: Path, repo: Path, env: dict[str, str]) -> None:
    run(bin_dir, repo, None, **env)

    assert cached(bin_dir) == ["releases", "scope-ok"]


@pytest.mark.parametrize("tags", ["1..", "..", "1.2", "v1.2.3"])
def test_a_tag_that_is_not_a_version_is_passed_over(bin_dir: Path, repo: Path, tags: str) -> None:
    assert run(bin_dir, repo, FAKE_TAGS=tags) is None


def test_a_cached_line_that_is_not_a_version_is_not_shown(bin_dir: Path, repo: Path) -> None:
    cache = bin_dir.parent / ".cache" / "caliper"
    cache.mkdir(parents=True)
    (cache / "releases").write_text('9.9.9" evil\n')

    assert run(bin_dir, repo) is None
    assert asks(bin_dir) == 0


def test_a_cache_that_cannot_be_written_never_silences_the_hook(bin_dir: Path, repo: Path) -> None:
    cache = bin_dir.parent / ".cache" / "caliper"
    cache.mkdir(parents=True)
    cache.chmod(0o555)
    try:
        message = note(run(bin_dir, repo, None, FAKE_HOOKS="", FAKE_TAGS="0.3.0"))
    finally:
        cache.chmod(0o755)

    assert "git config core.hooksPath .githooks" in message
    assert "is out" not in message  # with no cache to keep the day's ask, none is made
    assert asks(bin_dir) == 0
