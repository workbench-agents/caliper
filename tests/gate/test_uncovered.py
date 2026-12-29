import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from caliper.gate.uncovered import execute
from tests.support import FILES, caliper_on_path, git, user_home, write_settings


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


# .githooks/pytest, the script that runs the tests and then `caliper gate uncovered`.

FAKE_UV = """#!/bin/sh
# In place of the tests, prints the variables they would see.
case "$*" in
  *"coverage json"*) eval "report=\\${{$#}}"; cp report.json "$report" ;;
  *"import xdist"*) [ ! -e no-xdist ] || exit 1 ;;
  *"-m pytest"*) echo "$*" > pytest-args.txt
    echo "$XDG_CONFIG_HOME" > config-home.txt
    env | grep -E '^(KEPT|PYTEST_(ADDOPTS|DISABLE_PLUGIN_AUTOLOAD|XDIST_AUTO_NUM_WORKERS))=' \\
      > seen.txt ;;
esac
exit 0
"""


@pytest.fixture
def hooked(tmp_path: Path) -> Path:
    """A git repo with the .githooks/pytest caliper ships, caliper on the PATH, and a uv that stands in for the
    tools; the report the stand-in leaves is empty, so the coverage check passes."""
    repo = tmp_path / "repo"
    (repo / ".githooks").mkdir(parents=True)
    for name in ("pytest", "isolate.sh"):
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


def run_hook(repo: Path) -> subprocess.CompletedProcess[str]:
    home = user_home(repo.parent)
    env = {
        **os.environ,
        **home,
        "caliper_scratch": home["XDG_CONFIG_HOME"],  # the name of the folder the hook removes, set by someone else
        "PATH": f"{repo.parent / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "KEPT": "1",
        "PYTEST_ADDOPTS": "-x",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTEST_XDIST_AUTO_NUM_WORKERS": "1",
    }
    return subprocess.run(["sh", ".githooks/pytest"], cwd=repo, env=env, check=False, capture_output=True, text=True)


def test_the_hook_clears_pytests_variables_and_keeps_the_rest(hooked: Path) -> None:
    result = run_hook(hooked)

    assert result.returncode == 0, result.stderr
    assert (hooked / "seen.txt").read_text().split() == ["KEPT=1"]


def test_the_hook_runs_the_tests_in_parallel_where_the_repo_has_pytest_xdist(hooked: Path) -> None:
    assert run_hook(hooked).returncode == 0
    assert (hooked / "pytest-args.txt").read_text().endswith("-m pytest -n auto\n")


def test_the_hook_runs_the_tests_one_at_a_time_in_a_repo_without_pytest_xdist(hooked: Path) -> None:
    (hooked / "no-xdist").touch()

    assert run_hook(hooked).returncode == 0
    assert (hooked / "pytest-args.txt").read_text().endswith("-m pytest\n")


def test_the_hook_fails_when_a_source_file_was_never_run(hooked: Path) -> None:
    files = {"new.py": {"summary": {"num_statements": 4, "covered_lines": 0}}}
    (hooked / "report.json").write_text(json.dumps({"files": files}))

    result = run_hook(hooked)

    assert result.returncode == 1
    assert json.loads(result.stdout[result.stdout.index("{") :])["uncovered"] == ["new.py"]


# What the hooks delete when they end (#220): only the folder isolate.sh made.

ISOLATE = (FILES / "githooks" / "isolate.sh").read_text().splitlines()


def test_the_hook_removes_its_config_home_and_keeps_the_users(hooked: Path) -> None:
    assert run_hook(hooked).returncode == 0
    config_home = Path((hooked / "config-home.txt").read_text().strip())
    assert config_home != hooked.parent / "home" / ".config"
    assert not config_home.exists()
    assert (hooked.parent / "home" / ".config" / "kept").exists()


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
