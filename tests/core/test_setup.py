import os
from pathlib import Path

import pytest

from caliper.core import cli, setup
from caliper.core.setup import MARK, execute
from tests.support import RELEASE, git, write_settings

pytestmark = pytest.mark.usefixtures("isolated_git", "isolated_claude", "tagged")

SHIPPED = {item.target for item in setup.shipped()}
REAL_RESOLVE = setup.resolve
COMMIT = "c" * 40


@pytest.fixture
def tagged(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every version has a tag, at COMMIT, without asking GitHub."""
    monkeypatch.setattr(setup, "resolve", lambda _version: COMMIT)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    write_settings(folder)
    return folder


def test_it_writes_every_shipped_file_with_the_mark(repo: Path) -> None:
    result = execute([], repo, "1.2.3")

    assert result["ok"] is True
    assert set(result["written"]) == SHIPPED
    for target in SHIPPED:
        assert f"caliper 1.2.3 {MARK}" in "".join((repo / target).read_text().splitlines(keepends=True)[:2]), target


def test_what_it_writes_covers_each_piece(repo: Path) -> None:
    execute([], repo, "1.2.3")

    for target in (
        ".githooks/pre-commit",
        ".githooks/commit-msg",
        ".githooks/pytest",
        ".githooks/isolate.sh",
        ".github/workflows/issue-link.yml",
        ".github/workflows/release.yml",
        ".github/workflows/tests.yml",
        ".github/ISSUE_TEMPLATE/ask.yml",
        ".github/pull_request_template.md",
    ):
        assert (repo / target).is_file(), target


def test_a_hook_keeps_its_shebang_first_and_is_executable(repo: Path) -> None:
    execute([], repo, "1.2.3")

    hook = repo / ".githooks" / "commit-msg"
    assert hook.read_text().startswith("#!/bin/sh\n# caliper 1.2.3 ")
    assert os.access(hook, os.X_OK)


def test_the_placeholders_are_filled_from_the_version_and_the_settings(repo: Path) -> None:
    execute([], repo, "1.2.3")

    release = (repo / ".github" / "workflows" / "release.yml").read_text()
    assert 'paths: ["plugin/.claude-plugin/plugin.json"]' in release
    assert f'uvx --from "git+https://github.com/workbench-agents/caliper@{COMMIT}" caliper release publish' in release
    for target in SHIPPED:
        assert "@caliper." not in (repo / target).read_text(), target


def test_it_pins_its_version_and_points_git_at_the_hooks(repo: Path) -> None:
    result = execute([], repo, "1.2.3")

    assert result["pinned"] is True
    assert '[caliper]\nversion = "1.2.3"' in (repo / ".workbench.toml").read_text().replace(
        "# The release of caliper the repo runs on; caliper repo setup writes it.\n", ""
    )
    assert git(repo, "config", "core.hooksPath") == ".githooks"


PIN_ADDED = '# The release of caliper the repo runs on; caliper repo setup writes it.\n[caliper]\nversion = "1.2.3"\n'
OTHERS = """# shared by the tools
[level]
version = "0.0.1"  # level's own

[caliper.release]
name = "lib"
paths = ["src"]
version = { file = "pyproject.toml", key = "project.version" }

[blueprint]
version = '0.0.2'
"""
NOTE = '# """ opens nothing here\nnote = """\n[caliper]\nversion = "9.9.9"\n"""\n'
REPO_TABLE = '[caliper.repo]\nowner = "octocat"\nproject = 7\n'


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # The pin's value alone changes, wherever the section stands, with the rest of its line.
        (
            f"[caliper]  # ours\nversion='1.0.0' # pin\n{REPO_TABLE}{OTHERS}",
            f'[caliper]  # ours\nversion="1.2.3" # pin\n{REPO_TABLE}{OTHERS}',
        ),
        (f'{OTHERS}{REPO_TABLE}["caliper"]\nversion = "1.0.0"', f'{OTHERS}{REPO_TABLE}["caliper"]\nversion = "1.2.3"'),
        (
            f'{OTHERS}[caliper]\nversion = "1.0.0"\n[caliper.repo]\nowner = "o"\nproject = 1\n',
            f'{OTHERS}[caliper]\nversion = "1.2.3"\n[caliper.repo]\nowner = "o"\nproject = 1\n',
        ),
        # The section is there without a version.
        (f"[caliper]\n{REPO_TABLE}{OTHERS}", f'[caliper]\nversion = "1.2.3"\n{REPO_TABLE}{OTHERS}'),
        # What looks like the section is inside a string.
        (f"{NOTE}{OTHERS}{REPO_TABLE}", f"{NOTE}{OTHERS}{REPO_TABLE}\n{PIN_ADDED}"),
        (
            f'{NOTE}{OTHERS}{REPO_TABLE}[caliper]\nversion = "1.0.0"\n',
            f'{NOTE}{OTHERS}{REPO_TABLE}[caliper]\nversion = "1.2.3"\n',
        ),
        # There is none yet: it goes last.
        (f"{REPO_TABLE}{OTHERS}", f"{REPO_TABLE}{OTHERS}\n{PIN_ADDED}"),
        (f"{OTHERS}{REPO_TABLE}".rstrip("\n"), f"{OTHERS}{REPO_TABLE}\n{PIN_ADDED}"),
    ],
)
@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_only_the_pin_changes_in_a_file_other_tools_share(repo: Path, before: str, after: str, end: str) -> None:
    path = repo / ".workbench.toml"
    path.write_bytes(before.replace("\n", end).encode())

    result = execute([], repo, "1.2.3")

    assert result["pinned"] is True
    # A file with no line ending in it to follow would get "\n"; each here has one.
    assert path.read_bytes() == after.replace("\n", end).encode()


@pytest.mark.parametrize(
    "text",
    [
        '[caliper]\n"version" = "1.0.0"\n' + REPO_TABLE + OTHERS,
        'caliper.version = "1.0.0"\n' + OTHERS + REPO_TABLE,
    ],
)
def test_a_file_whose_pin_it_cannot_place_is_refused_and_nothing_is_written(repo: Path, text: str) -> None:
    path = repo / ".workbench.toml"
    path.write_text(text)

    result = execute([], repo, "1.2.3")

    assert (result["error"], result["field"]) == ("bad_settings", "caliper.version")
    assert path.read_text() == text
    assert not (repo / ".githooks").exists()


def test_the_pin_it_writes_is_the_one_the_commands_accept(repo: Path) -> None:
    execute([], repo, cli.version())

    assert cli.pinned(repo) is None


def test_a_second_run_changes_nothing(repo: Path) -> None:
    execute([], repo, "1.2.3")

    result = execute([], repo, "1.2.3")

    assert set(result["unchanged"]) == SHIPPED
    assert result["written"] == result["updated"] == result["kept"] == []
    assert result["pinned"] is False


def test_another_version_updates_the_marked_files_and_the_pin(repo: Path) -> None:
    execute([], repo, "1.2.3")

    result = execute([], repo, "1.3.0")

    assert set(result["updated"]) == SHIPPED
    assert result["pinned"] is True
    assert 'version = "1.3.0"' in (repo / ".workbench.toml").read_text()


def test_a_file_without_the_mark_is_the_repos_own_and_is_kept(repo: Path) -> None:
    ask = repo / ".github" / "ISSUE_TEMPLATE" / "ask.yml"
    ask.parent.mkdir(parents=True)
    ask.write_text("name: Ask\n# my own\n")

    result = execute([], repo, "1.2.3")

    assert ".github/ISSUE_TEMPLATE/ask.yml" in result["kept"]
    assert ask.read_text() == "name: Ask\n# my own\n"


def test_arguments_are_refused(repo: Path) -> None:
    result = execute(["--force"], repo, "1.2.3")

    assert result["error"] == "usage"
    assert not (repo / ".githooks").exists()


def test_settings_without_a_release_table_are_refused_before_anything_is_written(repo: Path) -> None:
    (repo / ".workbench.toml").write_text('[caliper.repo]\nowner = "octocat"\nproject = 7\n')

    result = execute([], repo, "1.2.3")

    assert result["error"] == "bad_settings"
    assert result["field"] == "caliper.release"
    assert not (repo / ".githooks").exists()


def test_a_crash_is_reported_as_internal(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash() -> list[setup.Shipped]:
        raise OSError("disk")

    monkeypatch.setattr(setup, "shipped", crash)

    result = execute([], repo, "1.2.3")

    assert result["error"] == "internal"
    assert "caliper" in result["hint"]


def test_a_version_file_any_path_reads_as_itself_in_the_workflow(repo: Path) -> None:
    version = '{ file = "my dir/v, #1].json", key = "v" }'
    write_settings(repo, f'[caliper.release]\nname = "x"\npaths = ["p"]\nversion = {version}\n')

    execute([], repo, "1.2.3")

    release = (repo / ".github" / "workflows" / "release.yml").read_text()
    assert 'paths: ["my dir/v, #1].json"]' in release


def test_outside_a_git_repo_it_refuses_before_it_writes(tmp_path: Path) -> None:
    write_settings(tmp_path)

    result = execute([], tmp_path, "1.2.3")

    assert result["error"] == "no_git"
    assert not (tmp_path / ".githooks").exists()
    assert "[caliper]" not in (tmp_path / ".workbench.toml").read_text()


def test_a_folder_where_a_file_goes_is_refused_before_it_writes(repo: Path) -> None:
    (repo / ".githooks" / "pytest").mkdir(parents=True)

    result = execute([], repo, "1.2.3")

    assert result["error"] == "not_a_file"
    assert ".githooks/pytest" in result["message"]
    assert not (repo / ".githooks" / "pre-commit").exists()


# repo check


def check(repo: Path, version: str = "1.2.3") -> dict:
    return execute([], repo, version, check=True)


def test_check_passes_right_after_setup(repo: Path) -> None:
    execute([], repo, "1.2.3")

    assert check(repo) == {"ok": True, "version": "1.2.3", "kept": []}


def test_check_names_a_missing_and_an_edited_marked_file(repo: Path) -> None:
    execute([], repo, "1.2.3")
    (repo / ".githooks" / "pytest").unlink()
    release = repo / ".github" / "workflows" / "release.yml"
    release.write_text(release.read_text().replace("plugin.json", "other.json"))

    result = check(repo)

    assert result["error"] == "drift"
    assert result["missing"] == [".githooks/pytest"]
    assert result["drifted"] == [".github/workflows/release.yml"]
    assert "caliper repo setup" in result["hint"]


def test_check_finds_a_setting_that_moved_since_setup(repo: Path) -> None:
    execute([], repo, "1.2.3")
    write_settings(repo, RELEASE.replace("plugin.json", "manifest.json"))

    assert check(repo)["drifted"] == [".github/workflows/release.yml"]


def test_check_leaves_the_repos_own_files_alone(repo: Path) -> None:
    execute([], repo, "1.2.3")
    ask = repo / ".github" / "ISSUE_TEMPLATE" / "ask.yml"
    ask.write_text("name: Ask\n# my own\n")

    assert check(repo)["kept"] == [".github/ISSUE_TEMPLATE/ask.yml"]


def test_check_against_another_version_finds_every_marked_file_drifted(repo: Path) -> None:
    execute([], repo, "1.2.3")

    assert set(check(repo, "1.3.0")["drifted"]) == SHIPPED


def test_check_takes_no_arguments(repo: Path) -> None:
    assert execute(["--fix"], repo, "1.2.3", check=True)["error"] == "usage"


def test_check_finds_a_hook_that_lost_its_executable_bit_and_setup_restores_it(repo: Path) -> None:
    execute([], repo, "1.2.3")
    hook = repo / ".githooks" / "pre-commit"
    hook.chmod(0o644)

    assert check(repo)["drifted"] == [".githooks/pre-commit"]
    assert ".githooks/pre-commit" in execute([], repo, "1.2.3")["unchanged"]
    assert os.access(hook, os.X_OK)


def test_a_version_without_a_tag_is_refused_before_it_writes(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup, "resolve", lambda _version: None)

    result = execute([], repo, "9.9.9")

    assert result["error"] == "no_release"
    assert "caliper--v9.9.9" in result["message"]
    assert not (repo / ".githooks").exists()


def test_resolve_reads_the_commit_of_the_versions_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = tmp_path / "caliper"
    upstream.mkdir()
    git(upstream, "init", "-q", "-b", "main")
    git(upstream, "commit", "-q", "--allow-empty", "-m", "chore: start")
    git(upstream, "tag", "caliper--v1.2.3")
    monkeypatch.setattr(setup, "REPO_URL", str(upstream))

    assert REAL_RESOLVE("1.2.3") == git(upstream, "rev-parse", "HEAD")
    assert REAL_RESOLVE("1.2.4") is None


def test_setup_removes_a_marked_file_this_version_no_longer_ships(repo: Path) -> None:
    execute([], repo, "1.2.3")
    old = repo / ".caliper.example.toml"
    old.write_text(f"# caliper 0.2.0 {MARK}\n[repo]\n")
    gone = repo / ".github" / "workflows" / "retired.yml"
    gone.write_text(f"# caliper 0.2.0 {MARK}\nname: Retired\n")
    own = repo / ".github" / "workflows" / "mine.yml"
    own.write_text("name: Mine\n")
    git(repo, "add", "-A")
    loose = repo / ".github" / "workflows" / "copy.yml"  # marked, but never committed
    loose.write_text(f"# caliper 0.2.0 {MARK}\nname: Copy\n")

    assert check(repo)["stale"] == [".caliper.example.toml", ".github/workflows/retired.yml"]
    result = execute([], repo, "1.2.3")

    assert result["removed"] == [".caliper.example.toml", ".github/workflows/retired.yml"]
    assert not old.exists()
    assert not gone.exists()
    assert own.exists()  # not marked: the repo's own
    assert loose.exists()  # not tracked: work in progress
    assert check(repo)["ok"] is True


def test_no_file_is_written_at_the_root(repo: Path) -> None:
    execute([], repo, "1.2.3")

    assert not (repo / ".caliper.example.toml").exists()


def test_a_marked_settings_file_is_never_removed(repo: Path) -> None:
    settings_file = repo / ".workbench.toml"
    settings_file.write_text(f"# caliper 0.2.0 {MARK}\n" + settings_file.read_text())
    git(repo, "add", "-A")

    result = execute([], repo, "1.2.3")

    assert result["ok"] is True
    assert result["removed"] == []
    assert settings_file.exists()


def test_a_file_that_is_not_text_is_left_alone(repo: Path) -> None:
    blob = repo / ".github" / "workflows" / "data.bin"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"\xff\xfe\x00")
    git(repo, "add", "-A")

    assert execute([], repo, "1.2.3")["removed"] == []
    assert blob.exists()


def old_contracts(repo: Path) -> None:
    """The contracts as versions before 0.12.0 wrote them into the repo, committed."""
    (repo / ".caliper" / "contracts").mkdir(parents=True)
    for target in ("CONTRACTS.md", "contracts/core.md", "contracts/issues.md"):
        (repo / ".caliper" / target).write_text(f"<!-- caliper 0.11.1 {MARK} -->\n# rules\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "chore: all", "--no-verify")


def test_it_writes_no_contracts_and_removes_the_ones_an_earlier_version_wrote(repo: Path) -> None:
    execute([], repo, "1.2.3")
    assert not (repo / ".caliper").exists()
    old_contracts(repo)
    old = [".caliper/contracts/core.md", ".caliper/contracts/issues.md", ".caliper/CONTRACTS.md"]

    assert check(repo)["stale"] == old
    assert execute([], repo, "1.2.3")["removed"] == old
    assert not (repo / ".caliper").exists()
    assert check(repo)["ok"] is True


def test_a_contract_the_repo_made_its_own_is_kept(repo: Path) -> None:
    old_contracts(repo)
    own = repo / ".caliper" / "contracts" / "issues.md"
    own.write_text("# my own\n")

    assert execute([], repo, "1.2.3")["kept"] == [".caliper/contracts/issues.md"]
    assert check(repo) == {"ok": True, "version": "1.2.3", "kept": [".caliper/contracts/issues.md"]}
    assert own.read_text() == "# my own\n"


def test_a_contract_with_uncommitted_changes_or_behind_a_link_is_never_removed(repo: Path, tmp_path: Path) -> None:
    execute([], repo, "1.2.3")
    old_contracts(repo)
    core, issues = (repo / ".caliper" / "contracts" / name for name in ("core.md", "issues.md"))
    core.write_text(core.read_text() + "edited\n")
    outside = tmp_path / "outside.md"
    outside.write_text(issues.read_text())
    issues.unlink()
    issues.symlink_to(outside)

    result = execute([], repo, "1.2.3")

    assert result["removed"] == [".caliper/CONTRACTS.md"]
    assert result["kept"] == [".caliper/contracts/issues.md", ".caliper/contracts/core.md"]
    assert core.read_text().endswith("edited\n")
    assert issues.is_symlink()
    assert check(repo)["stale"] == [".caliper/contracts/core.md"]


def test_removing_the_contracts_says_to_update_the_plugin_first(repo: Path) -> None:
    assert "note" not in execute([], repo, "1.2.3")
    old_contracts(repo)
    assert "Update the plugin before" in execute([], repo, "1.2.3")["note"]


def test_a_move_down_links_the_older_version_first() -> None:
    link = "compare/caliper--v0.9.0...caliper--v0.10.0"
    assert setup.changes("0.10.0", "0.9.0").endswith(link)
    assert setup.changes("0.9.0", "0.10.0").endswith(link)


def test_a_move_to_another_version_says_where_to_read_what_changed(repo: Path) -> None:
    assert "changes" not in execute([], repo, "1.2.3")
    assert "changes" not in execute([], repo, "1.2.3")

    result = execute([], repo, "1.3.0")

    assert result["changes"] == (
        "https://github.com/workbench-agents/caliper/compare/caliper--v1.2.3...caliper--v1.3.0"
    )


def test_the_repos_own_rules_are_never_touched_wherever_it_keeps_them(repo: Path) -> None:
    execute([], repo, "1.2.3")
    own = {
        repo / ".claude" / "rules" / "mine.md": "# Mine\n",
        repo / "agent-contracts" / "core.md": f"<!-- caliper 0.5.0 {MARK} -->\n# an earlier version's copy\n",
        repo / "agent-contracts" / "code.md": "# the repo's own\n",
    }
    for path, text in own.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")

    assert check(repo)["ok"] is True
    result = execute([], repo, "1.2.3")

    assert result["removed"] == []
    for path, text in own.items():
        assert path.read_text() == text, path
