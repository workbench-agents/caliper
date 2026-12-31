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
COMMIT = "0c1d2e3f4a" * 4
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


def test_a_new_pin_is_looked_up_though_the_one_before_it_is_cached(tmp_path: Path, uvx: Path) -> None:
    for pin in ("1.2.3", "1.2.4"):
        (tmp_path / ".workbench.toml").write_text(f'[caliper]\nversion = "{pin}"\n')
        called(run(tmp_path, uvx))

    assert "refs/tags/caliper--v1.2.4" in (tmp_path / "git.log").read_text()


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
        '[caliper]  # ours\nversion = "1.9.0"  # the pin\n',
        '[caliper.gate]\nunset = [\n  "A",\n]\n\n[caliper]\nversion = "1.9.0"\n',  # after a multi-line array
        # Among the other tools' sections, and before and after a version key that is not the pin.
        '[caliper.release]\nversion = "1.0.0"\n[level]\nversion = "2.0.0"\n[caliper]\nversion = "1.9.0"\n',
        '[blueprint]\nversion = "3.0.0"\n[caliper]\nversion = "1.9.0"\n[caliper.release]\nversion = "1.0.0"\n',
        '[caliper]\nversion = "1.9.0"\n[level]\nversion = "2.0.0"\n[blueprint]\nversion = "3.0.0"\n',
    ],
)
def test_it_reads_the_pin_wherever_the_section_stands(tmp_path: Path, uvx: Path, text: str) -> None:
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


def test_the_nearest_settings_file_gives_the_pin_whose_tag_is_looked_up_in_calipers_repo(
    tmp_path: Path, uvx: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / ".workbench.toml").write_text('[caliper]\nversion = "2.0.0"\n')
    (repo / ".workbench.toml").write_text('[caliper]\nversion = "1.9.0"\n')

    called(run(repo, uvx))

    asked = "ls-remote https://github.com/workbench-agents/caliper refs/tags/caliper--v1.9.0\n"
    assert (repo / "git.log").read_text() == asked


@pytest.mark.parametrize(
    "text",
    [
        None,  # no .workbench.toml: a repo before its first setup
        '[caliper.repo]\nowner = "o"\n',  # no [caliper] table
        '[caliper.release]\nversion = { file = "x.json", key = "version" }\n',  # a version key in another table
        '[caliper.release]\nversion = "1.0.0"\n[level]\nversion = "2.0.0"\n',  # nor that of another tool
        '[caliper]\n[level]\nversion = "2.0.0"\n',  # a [caliper] with no version, before one that has it
        '[caliper.x]\nversion = "1.0.0"\n',  # a table whose name only starts with caliper
    ],
)
def test_without_a_pin_it_runs_the_latest_release(tmp_path: Path, uvx: Path, text: str | None) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    if text is not None:
        (repo / ".workbench.toml").write_text(text)

    assert "git+https://github.com/workbench-agents/caliper@release" in called(run(repo, uvx))


def test_a_settings_file_without_a_pin_is_not_passed_over_for_one_above_it(tmp_path: Path, uvx: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / ".workbench.toml").write_text('[caliper]\nversion = "2.0.0"\n')
    (repo / ".workbench.toml").write_text('[level]\nversion = "1.0.0"\n')

    assert "git+https://github.com/workbench-agents/caliper@release" in called(run(repo, uvx))


def test_in_a_folder_that_is_gone_it_still_ends(tmp_path: Path, uvx: Path) -> None:
    # There pwd prints nothing.
    result = subprocess.run(
        ["sh", "-c", 'pwd() { :; }; . "$0"', str(LAUNCHER)],
        env={"PATH": f"{uvx}{os.pathsep}/usr/bin:/bin", "HOME": str(tmp_path)}, cwd=tmp_path,
        capture_output=True, text=True, check=False, timeout=10,
    )  # fmt: skip

    assert "git+https://github.com/workbench-agents/caliper@release" in called(result)


PIN = Path(__file__).parents[3] / "plugin" / "lib" / "pin.sh"
REPO_TABLE = '[caliper.repo]\nowner = "o"\nproject = 1\n'


def read_by_the_shell(path: Path) -> list[str]:
    script = f'. "{PIN}"; pin_of caliper <"$1"; has_section caliper <"$1" && echo section'
    return subprocess.run(["sh", "-c", script, "sh", path], capture_output=True, text=True, check=False).stdout.split()


@pytest.mark.parametrize(
    "text",
    [
        '[other]\nx = \'say """hi\'  # see """\n[caliper]\nversion = "9.9.9"\n',
        '[other]\nx = """\na [caliper] b\n"""\n[caliper]\nversion = "9.9.9"\n',
        '[other]\nx = [\n["caliper"],\n]\nversion = "8.8.8"\n[caliper]\nversion = "9.9.9"\n',
        '[[other]]\nx = [[1], [2]]\n[caliper]\nversion = "9.9.9"\n',
        '[caliper]\n# version = "8.8.8"\nversion = "9.9.9"  # "8.8.8"\n',
        '  [caliper]\nversion = "9.9.9"\n',
    ],
)
def test_the_shell_and_the_python_read_the_same_pin(tmp_path: Path, text: str) -> None:
    path = tmp_path / ".workbench.toml"
    path.write_text(text + REPO_TABLE)

    assert read_by_the_shell(path) == ["9.9.9", "section"]
    assert settings.load(tmp_path).pin == "9.9.9"


# TOML the shell reads otherwise, or not at all: the shell still finds the section, and Python refuses the file.
@pytest.mark.parametrize(
    ("text", "shell"),
    [
        ('["caliper"]\nversion = "9.9.9"\n', None),
        ('[ caliper ]\nversion = "9.9.9"\n', None),
        ("[caliper]\nversion = '9.9.9'\n", None),
        ('[caliper]\nversion="9.9.9"\n', None),
        ('[caliper]\n  version = "9.9.9"\n', None),
        ('[caliper]# ours\nversion = "9.9.9"\n', None),
        ('[other]\nx = """\n[caliper]\nversion = "8.8.8"\n"""\n[caliper]\nversion = "9.9.9"\n', "8.8.8"),
        ('[other]\nx = """\n[caliper]\n"""\n[caliper]\nversion = "9.9.9"\n', "9.9.9"),
    ],
)
def test_a_pin_in_a_form_the_shell_does_not_follow_is_refused(tmp_path: Path, text: str, shell: str | None) -> None:
    path = tmp_path / ".workbench.toml"
    path.write_text(text + REPO_TABLE)

    assert read_by_the_shell(path) == [*([shell] if shell else []), "section"]
    with pytest.raises(settings.SettingsError) as e:
        settings.load(tmp_path)
    assert e.value.field == "caliper.version"
    assert 'version = "9.9.9"' in str(e.value.hint)


@pytest.mark.parametrize("version", ["10.11.12", "0.2.10"])
def test_the_shell_reads_a_number_of_two_digits(tmp_path: Path, version: str) -> None:
    path = tmp_path / ".workbench.toml"
    path.write_text(f'[caliper]\nversion = "{version}"\n{REPO_TABLE}')

    assert read_by_the_shell(path) == [version, "section"]
    assert settings.load(tmp_path).pin == version


def test_the_shell_finds_the_section_and_the_pin_in_a_file_with_crlf(tmp_path: Path) -> None:
    path = tmp_path / ".workbench.toml"
    path.write_bytes(b'[caliper]\r\nversion = "1.2.3"\r\n')

    assert read_by_the_shell(path) == ["1.2.3", "section"]


@pytest.mark.parametrize("version", ["latest", "1.2", "1.2.3-rc1"])
def test_the_shell_reads_no_pin_that_is_not_three_numbers(tmp_path: Path, version: str) -> None:
    path = tmp_path / ".workbench.toml"
    path.write_text(f'[caliper]\nversion = "{version}"\n')

    assert read_by_the_shell(path) == ["section"]


def test_a_list_that_names_the_tool_is_not_its_section(tmp_path: Path) -> None:
    path = tmp_path / ".workbench.toml"
    path.write_text('[other]\nx = [\n["caliper"],\n]\nversion = "8.8.8"\n')

    assert read_by_the_shell(path) == []


def test_the_exit_status_of_caliper_comes_back(tmp_path: Path, uvx: Path) -> None:
    result = run(tmp_path, uvx, FAKE_STATUS="1")

    assert result.returncode == 1
    assert json.loads(result.stdout)["ok"] is True  # the reply is passed on as it is


def test_without_uv_it_answers_in_the_envelope(tmp_path: Path) -> None:
    result = run(tmp_path, None)

    assert result.returncode == 1
    reply = json.loads(result.stdout)
    assert reply["ok"] is False
    assert reply["error"] == "environment"
    assert "uv" in reply["hint"]


def test_when_uvx_gives_no_reply_it_answers_in_the_envelope(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    tool(bin_dir, "uvx", SILENT_UVX)

    result = run(tmp_path, bin_dir, "issue", "next")

    assert result.returncode == 1
    reply = json.loads(result.stdout)
    assert reply["ok"] is False
    assert reply["error"] == "environment"
    assert "exit status 2" in reply["message"]
    assert "failed to fetch" in result.stderr


def test_the_launcher_is_executable() -> None:
    assert os.access(LAUNCHER, os.X_OK)


def test_every_script_is_run_by_plain_sh() -> None:
    plugin = LAUNCHER.parents[1]
    for script in (LAUNCHER, *(plugin / "hooks").glob("*.sh")):
        assert script.read_text().startswith("#!/bin/sh\n"), script


def test_the_manifest_names_the_plugin_and_sets_no_version() -> None:
    manifest = json.loads((LAUNCHER.parents[1] / ".claude-plugin" / "plugin.json").read_text())

    assert manifest["name"] == "caliper"
    assert "version" not in manifest  # Claude Code would keep the old plugin until it changed


@pytest.mark.parametrize("name", ["LICENSE", "NOTICE"])
def test_the_plugin_carries_the_repos_license_files(name: str) -> None:
    root = LAUNCHER.parents[2]
    assert (root / "plugin" / name).read_bytes() == (root / name).read_bytes()
