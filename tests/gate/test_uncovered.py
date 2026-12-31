import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from caliper.gate.uncovered import execute
from tests.support import FILES, REPO, caliper_on_path, git, user_home, write_settings


def report(tmp_path: Path, files: dict[str, tuple[int, int]]) -> str:
    path = tmp_path / "coverage.json"
    entries = {
        name: {"summary": {"num_statements": statements, "covered_lines": covered}}
        for name, (statements, covered) in files.items()
    }
    path.write_text(json.dumps({"meta": {}, "files": entries}), encoding="utf-8")
    return str(path)


def test_a_report_where_every_file_ran_passes(tmp_path):
    assert execute([report(tmp_path, {"a.py": (10, 1), "b.py": (4, 4)})]) == {"ok": True, "files": 2}


def test_a_file_without_statements_is_not_uncovered(tmp_path):
    assert execute([report(tmp_path, {"__init__.py": (0, 0)})])["ok"] is True


def test_every_file_at_zero_is_named(tmp_path):
    reply = execute([report(tmp_path, {"b.py": (3, 0), "a.py": (5, 5), "c.py": (1, 0)})])
    assert reply["ok"] is False
    assert reply["error"] == "uncovered"
    assert reply["uncovered"] == ["b.py", "c.py"]
    assert "Add a test" in reply["hint"]


@pytest.mark.parametrize("argv", [[], ["a.json", "b.json"], ["--report", "a.json"]])
def test_anything_but_one_report_is_refused(argv):
    assert execute(argv)["error"] == "usage"


def test_a_missing_report_is_refused(tmp_path):
    assert execute([str(tmp_path / "none.json")])["error"] == "no_file"


@pytest.mark.parametrize("content", ["not json", "[]", '{"files": []}', '{"files": {"a.py": {}}}'])
def test_a_report_not_in_coverage_form_is_refused(tmp_path, content):
    path = tmp_path / "coverage.json"
    path.write_text(content, encoding="utf-8")
    assert execute([str(path)])["error"] == "unreadable"


def test_a_crash_is_an_internal_error(tmp_path):
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps({"files": {"a.py": {"summary": {"num_statements": "x", "covered_lines": 0}}}}))
    reply = execute([str(path)])
    assert reply["error"] == "internal"
    assert "caliper" in reply["hint"]


def test_the_script_prints_the_reply_and_exits_1_on_a_refusal(tmp_path):
    # A repo of its own: caliper's own pins its last release, which the code under test need not be.
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    write_settings(repo)
    done = subprocess.run(
        [sys.executable, "-m", "caliper", "gate", "uncovered", report(tmp_path, {"a.py": (2, 0)})],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert json.loads(done.stdout)["uncovered"] == ["a.py"]


# .githooks/pytest, the script that runs the tests and then `caliper gate uncovered`, and .githooks/pre-commit.

FAKE_UV = """#!/bin/sh
# In place of the tools: notes each call and what the tool would see, and fails on the call that the file `fails` names.
echo "${{0##*/}} $*" >> calls.txt
case "$*" in
  *"coverage json"*) eval "report=\\${{$#}}"; cp report.json "$report"; echo "$report" > report-path.txt ;;
  # -S: this Python without its packages, so without pytest-xdist.
  *"import xdist"*) shift 3; [ ! -e no-xdist ] || exec "{python}" -S "$@" ;;
  *"-m pytest"*|*"ty check"*|*"commit check"*) echo "$*" > pytest-args.txt
    echo "$XDG_CONFIG_HOME" > config-home.txt
    ls -A "$XDG_CONFIG_HOME" > config-files.txt 2>&1
    env | grep -E -e '^(KEPT|TY_CONFIG_FILE|UV_CONFIG_FILE)=' -e '^(GIT|COVERAGE)_' \\
      -e '^PYTEST_(ADDOPTS|PLUGINS|DISABLE_PLUGIN_AUTOLOAD|XDIST_AUTO_NUM_WORKERS)=' > seen.txt
    [ ! -e signal ] || kill -s "$(cat signal)" "$PPID" ;;
esac
if [ -e fails ]; then case "$*" in *"$(cat fails)"*) echo "failed: $*"; exit 1 ;; esac; fi
exit 0
"""


@pytest.fixture
def hooked(tmp_path: Path) -> Path:
    """A git repo with the .githooks/pytest, pre-commit and commit-msg caliper ships, caliper on the PATH, and a uv
    that stands in for the tools; the report the stand-in leaves is empty, so the coverage check passes."""
    repo = tmp_path / "repo"
    (repo / ".githooks").mkdir(parents=True)
    for name in ("pytest", "pre-commit", "commit-msg", "isolate.sh"):
        shutil.copy(FILES / "githooks" / name, repo / ".githooks" / name)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "report.json").write_text('{"files": {}}')
    (repo / ".workbench.toml").write_text('[caliper.repo]\nowner = "octocat"\nproject = 7\n')
    bin_dir = tmp_path / "bin"
    caliper_on_path(bin_dir)
    uv = bin_dir / "uv"
    uv.write_text(FAKE_UV.format(python=sys.executable))
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    return repo


def run_hook(repo: Path, script: str = "pytest", *, without: str = "") -> subprocess.CompletedProcess[str]:
    """Run the script as a user with variables of every kind set but `without`."""
    home = user_home(repo.parent)
    if script != "pytest":  # what caliper answers these hooks is tested in tests/core and tests/releases
        shutil.copy(repo.parent / "bin" / "uv", repo.parent / "bin" / "uvx")
    env = {
        **os.environ,
        **home,
        "caliper_scratch": home["XDG_CONFIG_HOME"],  # the name of the folder the hook removes, set by someone else
        "parallel": "-n 3",
        "PATH": f"{repo.parent / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "KEPT": "1",
        "GIT_DIR": ".git",
        "GIT_INDEX_FILE": ".git/index",
        "GIT_CONFIG_KEY_0": "user.name",
        "COVERAGE_FILE": "theirs",
        "COVERAGE_RCFILE": "theirs.toml",
        "TY_CONFIG_FILE": "ty.toml",
        "UV_CONFIG_FILE": "uv.toml",
        "PYTEST_ADDOPTS": "-x",
        "PYTEST_PLUGINS": "theirs",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTEST_XDIST_AUTO_NUM_WORKERS": "1",
    }
    env.pop(without, None)
    return subprocess.run(["sh", f".githooks/{script}"], cwd=repo, env=env, check=False, capture_output=True, text=True)


@pytest.mark.parametrize("script", ["pytest", "pre-commit"])
def test_the_hook_clears_the_tools_variables_and_keeps_the_rest(hooked: Path, script: str) -> None:
    result = run_hook(hooked, script)

    assert result.returncode == 0, result.stderr
    assert (hooked / "seen.txt").read_text().split() == ["KEPT=1"]


def test_commit_msg_clears_the_tools_variables_and_hides_the_users_config_too(hooked: Path) -> None:
    result = run_hook(hooked, "commit-msg")

    assert result.returncode == 0, result.stderr
    assert (hooked / "seen.txt").read_text().split() == ["KEPT=1"]
    assert not (hooked / "config-files.txt").read_text()


def test_the_hook_runs_the_tests_in_parallel_where_the_repo_has_pytest_xdist(hooked: Path) -> None:
    assert run_hook(hooked).returncode == 0
    assert (hooked / "pytest-args.txt").read_text().endswith("-m pytest -n auto\n")


def test_the_hook_runs_the_tests_one_at_a_time_in_a_repo_without_pytest_xdist(hooked: Path) -> None:
    (hooked / "no-xdist").touch()

    assert run_hook(hooked).returncode == 0
    assert (hooked / "pytest-args.txt").read_text().endswith("-m pytest\n")


def test_a_module_of_the_repos_own_named_xdist_is_not_taken_for_pytest_xdist(hooked: Path) -> None:
    (hooked / "no-xdist").touch()
    (hooked / "xdist.py").touch()

    assert run_hook(hooked).returncode == 0
    assert (hooked / "pytest-args.txt").read_text().endswith("-m pytest\n")


def test_pre_commit_runs_the_short_checks(hooked: Path) -> None:
    assert run_hook(hooked, "pre-commit").returncode == 0
    assert (hooked / "calls.txt").read_text().splitlines() == [
        "uv run --locked ruff format --check .",
        "uv run --locked ruff check .",
        "uv run --locked ty check",
        "uvx --quiet --from @caliper.source@ caliper repo check",
    ]


@pytest.mark.parametrize(
    ("script", "check"),
    [
        ("pre-commit", "ruff format"),
        ("pre-commit", "ruff check"),
        ("pre-commit", "ty check"),
        ("pre-commit", "caliper repo check"),
        ("pytest", "-m pytest"),
        ("pytest", "coverage report"),  # a total under fail_under
    ],
)
def test_a_check_that_fails_is_shown_and_fails_the_script(hooked: Path, script: str, check: str) -> None:
    (hooked / "fails").write_text(check)

    result = run_hook(hooked, script)

    assert result.returncode == 1
    assert "failed: " in result.stdout + result.stderr


def test_the_hook_fails_when_a_source_file_was_never_run(hooked: Path) -> None:
    files = {"new.py": {"summary": {"num_statements": 4, "covered_lines": 0}}}
    (hooked / "report.json").write_text(json.dumps({"files": files}))

    result = run_hook(hooked)

    assert result.returncode == 1
    assert json.loads(result.stdout[result.stdout.index("{") :])["uncovered"] == ["new.py"]


def test_this_repos_coverage_counts_started_processes_and_files_no_test_runs(hooked: Path) -> None:
    # The real coverage, with this repo's own settings.
    uv = hooked.parent / "bin" / "uv"
    uv.write_text(f'#!/bin/sh\nshift 2\n[ "$1" != python ] || exit 1\nexec "{sys.executable}" -m "$@"\n')
    shutil.copy(REPO / "pyproject.toml", hooked)
    for name, text in {
        "src/pkg/started.py": "import sys\nif len(sys.argv) > 1:\n    print(1)\n",
        "src/pkg/never.py": "a = 1\n",
        "tests/test_it.py": "import subprocess, sys\n\n\ndef test_it():\n"
        "    subprocess.run([sys.executable, 'src/pkg/started.py'], check=True)\n",
    }.items():
        (hooked / name).parent.mkdir(parents=True, exist_ok=True)
        (hooked / name).write_text(text)

    result = run_hook(hooked)

    assert result.returncode == 1
    assert "1 passed" in result.stdout
    assert "less than fail-under" in result.stdout + result.stderr
    assert json.loads(result.stdout[result.stdout.index("{") :])["uncovered"] == ["src/pkg/never.py"]


# What the hooks delete when they end (#220): only the folder isolate.sh made.

ISOLATE = (FILES / "githooks" / "isolate.sh").read_text().splitlines()


def test_the_hook_removes_its_config_home_and_keeps_the_users(hooked: Path) -> None:
    assert run_hook(hooked).returncode == 0
    config_home = Path((hooked / "config-home.txt").read_text().strip())
    assert config_home != hooked.parent / "home" / ".config"
    assert not config_home.exists()
    assert (hooked.parent / "home" / ".config" / "kept").exists()


def test_the_config_home_is_empty_and_goes_with_the_report_in_the_one_folder_removed(hooked: Path) -> None:
    # Most users set no XDG_CONFIG_HOME: the tools must be given one all the same.
    assert run_hook(hooked, without="XDG_CONFIG_HOME").returncode == 0
    folder = Path((hooked / "config-home.txt").read_text().strip()).parent
    assert not (hooked / "config-files.txt").read_text()
    assert Path((hooked / "report-path.txt").read_text().strip()).parent == folder
    assert not folder.exists()


@pytest.mark.parametrize("signal", ["HUP", "INT", "TERM"])
def test_a_hook_that_is_stopped_removes_its_folder(hooked: Path, signal: str) -> None:
    (hooked / "signal").write_text(signal)

    assert run_hook(hooked).returncode != 0
    assert not Path((hooked / "config-home.txt").read_text().strip()).parent.exists()
    assert "coverage report" not in (hooked / "calls.txt").read_text()


@pytest.mark.parametrize(
    "dropped",
    [
        pytest.param([line for line in ISOLATE if "XDG" in line], id="every line that names XDG"),
        *(pytest.param([line], id=line[:40]) for line in ISOLATE if not line.startswith("#")),
    ],
)
def test_the_hook_keeps_the_users_config_whatever_line_of_isolate_is_gone(hooked: Path, dropped: list[str]) -> None:
    kept = [line for line in ISOLATE if line not in dropped]
    (hooked / ".githooks" / "isolate.sh").write_text("\n".join(kept) + "\n")

    run_hook(hooked)

    assert (hooked.parent / "home" / ".config" / "kept").exists()


# The check `tests`: what GitHub reads in tests.yml, and the versions it runs on.


def test_the_check_runs_the_same_two_scripts_on_each_pr_and_on_main_where_the_badge_looks() -> None:
    workflow = (FILES / "workflows" / "tests.yml").read_text()
    on, job = re.findall(r"^(?:on|  tests):\n(?:(?: .*)?\n)+?(?=\n)", workflow, re.MULTILINE)

    assert on == "on:\n  pull_request:\n  push:\n    branches: [main]\n"
    assert re.findall(r"^      - run: (.*?)(?:  #.*)?$", job, re.MULTILINE) == [
        ".githooks/pre-commit",
        ".githooks/pytest",
    ]
    assert "/actions/workflows/tests.yml/badge.svg?branch=main&event=push)" in (REPO / "README.md").read_text()


def test_the_check_is_never_skipped_nor_passed_over_a_failure() -> None:
    workflow = (FILES / "workflows" / "tests.yml").read_text()
    [job] = re.findall(r"^  tests:\n(?:(?: .*)?\n)+?(?=\n)", workflow, re.MULTILINE)

    assert not re.findall(r"^    if:.*|^ +(?:- )?continue-on-error:.*", job, re.MULTILINE)


def test_every_workflow_runs_on_linux() -> None:
    for path in (FILES / "workflows").iterdir():
        assert set(re.findall(r"runs-on: (.*)", path.read_text())) == {"ubuntu-latest"}, path.name


def test_the_tests_run_on_the_oldest_python_supported() -> None:
    project = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]
    assert project["requires-python"] == f">={(REPO / '.python-version').read_text().strip()}"
