import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from caliper.core import settings

LAUNCHER = Path(__file__).parents[3] / "plugin" / "bin" / "caliper"

# A uvx that prints how it was called, as caliper's JSON reply, and exits with $FAKE_STATUS.
FAKE_UVX = """#!/bin/sh
python3 -c 'import json, sys; print(json.dumps({"ok": True, "argv": sys.argv[1:]}))' "$@"
exit "${FAKE_STATUS:-0}"
"""
SILENT_UVX = "#!/bin/sh\necho 'error: failed to fetch' >&2\nexit 2\n"
COMMIT = "c" * 40
# A git whose ls-remote finds every tag at COMMIT, and logs each call; FAKE_NO_TAG makes it find none.
FAKE_GIT = f"""#!/bin/sh
echo "$*" >> "$HOME/git.log"
[ -n "$FAKE_NO_TAG" ] && exit 2
printf '%s\\t%s\\n' {COMMIT} "$3"
"""


def tool(folder: Path, name: str, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)
    (folder / name).chmod((folder / name).stat().st_mode | stat.S_IEXEC)


def run(cwd: Path, bin_dir: Path | None, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    path = "/usr/bin:/bin" if bin_dir is None else f"{bin_dir}{os.pathsep}/usr/bin:/bin"
    env.setdefault("XDG_CACHE_HOME", "")
    return subprocess.run(
        ["sh", str(LAUNCHER), *args],
        cwd=cwd,
        env={"PATH": path, "HOME": str(cwd), **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def uvx(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    tool(bin_dir, "uvx", FAKE_UVX)
    tool(bin_dir, "git", FAKE_GIT)
    return bin_dir


def called(result: subprocess.CompletedProcess[str]) -> list[str]:
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["argv"]


def test_it_runs_the_release_the_repo_pins_by_its_commit_with_the_arguments(tmp_path: Path, uvx: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".workbench.toml").write_text('[caliper.repo]\nowner = "o"\n\n[caliper]\n# the pin\nversion = "1.2.3"\n')

    argv = called(run(repo, uvx, "issue", "start", "7", "a b"))

    assert argv == [
        "--quiet", "--from", f"git+https://github.com/workbench-agents/caliper@{COMMIT}", "caliper",
        "issue", "start", "7", "a b",
    ]  # fmt: skip
    assert "refs/tags/caliper--v1.2.3" in (repo / "git.log").read_text()


def test_the_commit_is_looked_up_once_per_version(tmp_path: Path, uvx: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".workbench.toml").write_text('[caliper]\nversion = "1.2.3"\n')

    for _ in range(3):
        assert f"git+https://github.com/workbench-agents/caliper@{COMMIT}" in called(run(repo, uvx))

    assert len((repo / "git.log").read_text().splitlines()) == 1


def test_when_the_commit_cannot_be_found_it_runs_the_tag(tmp_path: Path, uvx: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".workbench.toml").write_text('[caliper]\nversion = "1.2.3"\n')

    argv = called(run(repo, uvx, FAKE_NO_TAG="1"))

    assert "git+https://github.com/workbench-agents/caliper@caliper--v1.2.3" in argv
    assert not (repo / ".cache" / "caliper" / "caliper--v1.2.3").exists()  # a miss is not kept


@pytest.mark.parametrize(
    "text",
    [
        '[caliper]\r\nversion = "1.9.0"\r\n',  # CRLF
        "[caliper]\nversion = '1.9.0'\n",  # a literal string
        '[ caliper ]  # spaced\nversion="1.9.0"\n',
        '["caliper"]\n\tversion = "1.9.0"  # quoted name, a tab\n',
        '[caliper.gate]\nunset = [\n  "A",\n]\n\n[caliper]\nversion = "1.9.0"\n',  # after a multi-line array
        # A header and a version inside another tool's multi-line string, and quotes in a comment, are neither.
        '# """\n[level]\nnote = """\n[caliper]\nversion = "9.9.9"\n"""\n[caliper]\nversion = "1.9.0"\n',
        "['caliper']\nversion = \"1.9.0\"\n",  # a literal name
        # Among the other tools' sections, and before and after a version key that is not the pin.
        '[caliper.release]\nversion = "1.0.0"\n[level]\nversion = "2.0.0"\n[caliper]\nversion = "1.9.0"\n',
        '[blueprint]\nversion = "3.0.0"\n[caliper]\nversion = "1.9.0"\n[caliper.release]\nversion = "1.0.0"\n',
        '[caliper]\nversion = "1.9.0"\n[level]\nversion = "2.0.0"\n[blueprint]\nversion = "3.0.0"\n',
    ],
)
def test_it_reads_the_pin_however_the_table_is_written(tmp_path: Path, uvx: Path, text: str) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".workbench.toml").write_bytes(text.encode())

    called(run(repo, uvx))

    assert "refs/tags/caliper--v1.9.0" in (repo / "git.log").read_text()


def test_it_reads_the_pin_from_a_folder_below_the_root(tmp_path: Path, uvx: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "a" / "b").mkdir(parents=True)
    (repo / ".workbench.toml").write_text('[caliper]\nversion = "1.9.0"\n')

    called(run(repo / "a" / "b", uvx))

    assert "refs/tags/caliper--v1.9.0" in (repo / "a" / "b" / "git.log").read_text()


@pytest.mark.parametrize(
    "text",
    [
        None,  # no .workbench.toml: a repo before its first setup
        '[caliper.repo]\nowner = "o"\n',  # no [caliper] table
        '[caliper.release]\nversion = { file = "x.json", key = "version" }\n',  # a version key in another table
        '[caliper.release]\nversion = "1.0.0"\n[level]\nversion = "2.0.0"\n',  # nor that of another tool
        '[caliper.x]\nversion = "1.0.0"\n',  # a table whose name only starts with caliper
    ],
)
def test_without_a_pin_it_runs_the_latest_release(tmp_path: Path, uvx: Path, text: str | None) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    if text is not None:
        (repo / ".workbench.toml").write_text(text)

    assert "git+https://github.com/workbench-agents/caliper@release" in called(run(repo, uvx))


def test_a_pin_from_before_the_shared_file_gives_way_to_the_latest(tmp_path: Path, uvx: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".workbench.toml").write_text('[caliper]\nversion = "0.12.2"\n')

    assert "git+https://github.com/workbench-agents/caliper@release" in called(run(repo, uvx))


def test_the_first_version_that_reads_the_shared_file_runs(tmp_path: Path, uvx: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".workbench.toml").write_text('[caliper]\nversion = "0.13.0"\n')

    called(run(repo, uvx))

    assert "refs/tags/caliper--v0.13.0" in (repo / "git.log").read_text()


def test_the_old_settings_file_pins_nothing(tmp_path: Path, uvx: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".caliper.toml").write_text('[caliper]\nversion = "1.9.0"\n')

    assert "git+https://github.com/workbench-agents/caliper@release" in called(run(repo, uvx))


# What the shell and the Python read of the same text: the pin, or None for no section, or for one Python refuses.
READ_ALIKE = {
    "a comment that ends with quotes": (
        '[other]\nversion = "8.8.8"  # see """\n[caliper]\nversion = "9.9.9"\n',
        "9.9.9",
    ),
    "quotes in a literal string": ('[other]\nx = \'say """hi\'\n[caliper]\nversion = "9.9.9"\n', "9.9.9"),
    "quotes in a basic string": ('[other]\nx = "it\'\'\'s # \\" ["\n[caliper]\nversion = "9.9.9"\n', "9.9.9"),
    "the other quotes in a long string": ('[other]\nx = """\n\'\'\'\n"""\n[caliper]\nversion = "9.9.9"\n', "9.9.9"),
    "an escaped quote in a long string": ('[other]\nx = """a \\""" b"""\n[caliper]\nversion = "9.9.9"\n', "9.9.9"),
    "a long string that ends in a quote": ('[other]\nx = ["""a"""", 1] # "[\n[caliper]\nversion = "9.9.9"\n', "9.9.9"),
    "a literal one that ends in two": ("[other]\nx = ['''a''''', 1]\n[caliper]\nversion = \"9.9.9\"\n", "9.9.9"),
    "a backslash after a long string": ('[other]\nx = ["""a""", \'c:\\\']\n[caliper]\nversion = "9.9.9"\n', "9.9.9"),
    "a header in a long string": ("[other]\nx = '''\n[caliper]\nversion = \"8.8.8\"\n'''\n", None),
    "a header in an array": ('[other]\nx = [\n["caliper"]\n]\nversion = "8.8.8"\n', None),
    "a header in an array, then one": ('[other]\nx = [ # [\n["caliper"],\n]\n[caliper]\nversion = "9.9.9"\n', "9.9.9"),
    "an array of tables before it": ('[[other]]\nx = [[1], [2]]\n[caliper]\nversion = "9.9.9"\n', "9.9.9"),
    "a version in a comment": ('[caliper]\n# version = "8.8.8"\nversion = "9.9.9"  # "8.8.8"\n', "9.9.9"),
}
PIN = Path(__file__).parents[3] / "plugin" / "lib" / "pin.sh"
REPO_TABLE = '[caliper.repo]\nowner = "o"\nproject = 1\n'


@pytest.mark.parametrize(("text", "pin"), READ_ALIKE.values(), ids=READ_ALIKE.keys())
def test_the_shell_and_the_python_read_the_same_pin(tmp_path: Path, text: str, pin: str | None) -> None:
    path = tmp_path / ".workbench.toml"
    path.write_text(text)

    script = f'. "{PIN}"; read_pin "$1"; has_section "$1" && echo section'
    told = subprocess.run(["sh", "-c", script, "sh", path], capture_output=True, text=True, check=False).stdout.split()

    assert told == ([] if pin is None else [pin, "section"])
    if pin is None:
        with pytest.raises(settings.SettingsError):
            settings.load(tmp_path)
    else:
        path.write_text(text + REPO_TABLE)
        assert settings.load(tmp_path).pin == pin


def test_the_exit_status_of_caliper_comes_back(tmp_path: Path, uvx: Path) -> None:
    result = run(tmp_path, uvx, FAKE_STATUS="1")

    assert result.returncode == 1
    assert json.loads(result.stdout)["ok"] is True  # the reply is passed on as it is


def test_without_uv_it_answers_in_the_envelope(tmp_path: Path) -> None:
    result = run(tmp_path, None)

    assert result.returncode == 1
    reply = json.loads(result.stdout)
    assert reply["error"] == "environment"
    assert "uv" in reply["hint"]


def test_when_uvx_gives_no_reply_it_answers_in_the_envelope(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    tool(bin_dir, "uvx", SILENT_UVX)

    result = run(tmp_path, bin_dir, "issue", "next")

    assert result.returncode == 1
    reply = json.loads(result.stdout)
    assert reply["error"] == "environment"
    assert "exit status 2" in reply["message"]
    assert "failed to fetch" in result.stderr


def test_the_launcher_is_executable() -> None:
    assert os.access(LAUNCHER, os.X_OK)


@pytest.mark.parametrize("name", ["LICENSE", "NOTICE"])
def test_the_plugin_carries_the_repos_license_files(name: str) -> None:
    root = LAUNCHER.parents[2]
    assert (root / "plugin" / name).read_bytes() == (root / name).read_bytes()
