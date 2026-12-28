import json
import os
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from caliper.gate import gate
from caliper.gate.gate import execute
from tests.support import EXAMPLE, FILES, caliper_on_path, user_home

REPO = Path(__file__).parents[2]
REPO_TABLE = '[caliper.repo]\nowner = "octocat"\nproject = 7\n'


def write(folder: Path, gate_table: str | None) -> Path:
    text = REPO_TABLE if gate_table is None else f"{REPO_TABLE}[caliper.gate]\n{gate_table}"
    (folder / ".workbench.toml").write_text(text)
    return folder


def test_unset_names_the_variables_of_the_table(tmp_path: Path) -> None:
    folder = write(tmp_path, 'unset = ["MY_LIVE", "_OTHER2"]\n')

    assert execute(["unset"], folder) == {"ok": True, "unset": ["MY_LIVE", "_OTHER2"]}


def test_an_empty_list_clears_nothing(tmp_path: Path) -> None:
    assert execute(["unset"], write(tmp_path, "unset = []\n")) == {"ok": True, "unset": []}


def test_a_missing_table_is_refused(tmp_path: Path) -> None:
    reply = execute(["unset"], write(tmp_path, None))

    assert reply["error"] == "bad_settings"
    assert reply["field"] == "caliper.gate"


@pytest.mark.parametrize(
    ("table", "field"),
    [
        ("", "caliper.gate.unset"),
        ('unset = []\nclear = ["X"]\n', "caliper.gate.clear"),
        ('unset = "MY_LIVE"\n', "caliper.gate.unset"),
        ('unset = ["MY LIVE"]\n', "caliper.gate.unset"),
        ('unset = ["1ST"]\n', "caliper.gate.unset"),
        ('unset = ["A=B"]\n', "caliper.gate.unset"),
        ("unset = [1]\n", "caliper.gate.unset"),
    ],
)
def test_a_bad_table_is_refused_naming_the_key(tmp_path: Path, table: str, field: str) -> None:
    reply = execute(["unset"], write(tmp_path, table))

    assert reply["ok"] is False
    assert reply["error"] == "bad_settings"
    assert reply["field"] == field


@pytest.mark.parametrize("argv", [[], ["unset", "extra"], ["clear"], ["--unset"]])
def test_anything_but_unset_is_refused(tmp_path: Path, argv: list[str]) -> None:
    reply = execute(argv, write(tmp_path, "unset = []\n"))

    assert reply["error"] == "usage"
    assert "caliper gate unset" in reply["hint"]


def test_a_crash_is_reported_as_internal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(values: dict[str, object]) -> list[str]:
        raise ValueError(values)

    monkeypatch.setattr(gate, "parse_gate", crash)
    reply = execute(["unset"], write(tmp_path, "unset = []\n"))

    assert reply["error"] == "internal"
    assert "caliper" in reply["hint"]


def test_the_repos_own_and_the_example_tables_are_valid() -> None:
    assert execute(["unset"], REPO)["ok"] is True
    example = tomllib.loads(EXAMPLE.read_text())
    assert gate.parse_gate(example["caliper"]["gate"]) == ["EXAMPLE_LIVE"]


# .githooks/pytest: the hook that runs the tests clears the variables `[caliper.gate] unset` names.

FAKE_UV = """#!/bin/sh
# In place of the tests, prints the variables they would see.
case "$*" in
  *"coverage json"*) eval "report=\\${{$#}}"; echo '{{"files": {{}}}}' > "$report" ;;
  *"import xdist"*) [ ! -e no-xdist ] || exit 1 ;;
  *"-m pytest"*) echo "$*" > pytest-args.txt
    echo "$XDG_CONFIG_HOME" > config-home.txt
    env | grep -E '^(MY_LIVE|MY_OTHER|KEPT|PYTEST_(ADDOPTS|DISABLE_PLUGIN_AUTOLOAD|XDIST_AUTO_NUM_WORKERS))=' \\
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
        "MY_LIVE": "1",
        "MY_OTHER": "1",
        "KEPT": "1",
        "PYTEST_ADDOPTS": "-x",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTEST_XDIST_AUTO_NUM_WORKERS": "1",
    }
    return subprocess.run(["sh", ".githooks/pytest"], cwd=repo, env=env, check=False, capture_output=True, text=True)


def test_the_hook_clears_the_variables_the_table_names_and_keeps_the_rest(hooked: Path) -> None:
    write(hooked, 'unset = ["MY_LIVE", "MY_OTHER"]\n')

    result = run_hook(hooked)

    assert result.returncode == 0, result.stderr
    assert (hooked / "seen.txt").read_text().split() == ["KEPT=1"]


def test_the_hook_runs_the_tests_in_parallel_where_the_repo_has_pytest_xdist(hooked: Path) -> None:
    write(hooked, "unset = []\n")

    assert run_hook(hooked).returncode == 0
    assert (hooked / "pytest-args.txt").read_text().endswith("-m pytest -n auto\n")


def test_the_hook_runs_the_tests_one_at_a_time_in_a_repo_without_pytest_xdist(hooked: Path) -> None:
    write(hooked, "unset = []\n")
    (hooked / "no-xdist").touch()

    assert run_hook(hooked).returncode == 0
    assert (hooked / "pytest-args.txt").read_text().endswith("-m pytest\n")


def test_the_hook_stops_before_the_tests_on_a_bad_table(hooked: Path) -> None:
    write(hooked, 'unset = ["NOT OK"]\n')

    result = run_hook(hooked)

    assert result.returncode == 1
    assert json.loads(result.stderr)["field"] == "caliper.gate.unset"
    assert not (hooked / "seen.txt").exists()


# What the hooks delete when they end (#220): only the folder isolate.sh made.

ISOLATE = (FILES / "githooks" / "isolate.sh").read_text().splitlines()


def test_the_hook_removes_its_config_home_and_keeps_the_users(hooked: Path) -> None:
    write(hooked, "unset = []\n")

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
    write(hooked, "unset = []\n")
    kept = [line for line in ISOLATE if line not in dropped]
    (hooked / ".githooks" / "isolate.sh").write_text("\n".join(kept) + "\n")

    run_hook(hooked)

    assert (hooked.parent / "home" / ".config" / "kept").exists()
