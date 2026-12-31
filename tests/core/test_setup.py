import json
import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from caliper import cli
from caliper.core import setup
from caliper.core.setup import MARK, execute
from tests.support import git, write_settings

pytestmark = pytest.mark.usefixtures("isolated_git", "tagged")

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
        ".github/workflows/tests.yml",
        ".github/ISSUE_TEMPLATE/ask.yml",
        ".github/pull_request_template.md",
    ):
        assert (repo / target).is_file(), target


def test_the_forms_are_these_five_and_no_config(repo: Path) -> None:
    execute([], repo, "1.2.3")

    forms = {f.name: f.read_text() for f in (repo / ".github" / "ISSUE_TEMPLATE").iterdir()}
    assert {name: re.findall(r"^(?:name|labels): (.*)$", text, re.MULTILINE) for name, text in forms.items()} == {
        "ask.yml": ["Ask", "[ask]"],
        "bug.yml": ["Bug report", "[bug]"],
        "chore.yml": ["Chore", "[chore]"],
        "phase.yml": ["Phase", "[phase]"],
        "proposal.yml": ["Proposal", "[proposal]"],
    }


def test_a_hook_keeps_its_shebang_first_and_is_executable(repo: Path) -> None:
    execute([], repo, "1.2.3")

    hook = repo / ".githooks" / "commit-msg"
    assert hook.read_text().startswith("#!/bin/sh\n# caliper 1.2.3 ")
    assert os.access(hook, os.X_OK)


def test_a_file_with_no_shebang_has_the_mark_on_its_first_line(repo: Path) -> None:
    execute([], repo, "1.2.3")

    for target in (".github/workflows/tests.yml", ".github/pull_request_template.md"):
        assert MARK in (repo / target).read_text().splitlines()[0], target


def test_every_job_of_the_workflows_runs_on_linux(repo: Path) -> None:
    execute([], repo, "1.2.3")

    for workflow in (repo / ".github" / "workflows").iterdir():
        systems = re.findall(r"(?m)^ +runs-on: *(.+)$", workflow.read_text())
        assert set(systems) == {"ubuntu-latest"}, workflow.name


def test_the_placeholders_are_filled_from_the_version(repo: Path) -> None:
    execute([], repo, "1.2.3")

    tests = (repo / ".github" / "workflows" / "tests.yml").read_text()
    assert f'uvx --from "git+https://github.com/workbench-agents/caliper@{COMMIT}" caliper release publish' in tests
    for target in SHIPPED:
        assert "@caliper." not in (repo / target).read_text(), target


def test_every_hook_and_workflow_runs_caliper_by_the_commit_of_the_pin(repo: Path) -> None:
    execute([], repo, "1.2.3")

    runs = {}
    for target in SHIPPED:
        code = "\n".join(line.split("#")[0] for line in (repo / target).read_text().splitlines())
        if found := re.findall(r"\buvx\b.*? caliper\b", code):
            runs[target] = {run.removeprefix("uvx ").removeprefix("--quiet ") for run in found}

    by_commit = {f'--from "git+https://github.com/workbench-agents/caliper@{COMMIT}" caliper'}
    assert runs == {
        ".githooks/isolate.sh": by_commit,  # the other hooks run its function `caliper`
        ".github/workflows/commit-format.yml": by_commit,
        ".github/workflows/tests.yml": by_commit,
    }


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
            f'[caliper]  # ours\nversion = "1.0.0" # pin\n{REPO_TABLE}{OTHERS}',
            f'[caliper]  # ours\nversion = "1.2.3" # pin\n{REPO_TABLE}{OTHERS}',
        ),
        (f'{OTHERS}{REPO_TABLE}[caliper]\nversion = "1.0.0"', f'{OTHERS}{REPO_TABLE}[caliper]\nversion = "1.2.3"'),
        (
            f'{OTHERS}[caliper]\nversion = "1.0.0"\n[caliper.repo]\nowner = "o"\nproject = 1\n',
            f'{OTHERS}[caliper]\nversion = "1.2.3"\n[caliper.repo]\nowner = "o"\nproject = 1\n',
        ),
        # The section is there without a version.
        (f"[caliper]\n{REPO_TABLE}{OTHERS}", f'[caliper]\nversion = "1.2.3"\n{REPO_TABLE}{OTHERS}'),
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
        '["caliper"]\nversion = "1.0.0"\n' + REPO_TABLE + OTHERS,
        # What looks like the section is inside a string, with and without a pin elsewhere.
        NOTE + OTHERS + REPO_TABLE,
        NOTE + OTHERS + REPO_TABLE + '[caliper]\nversion = "1.0.0"\n',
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


def test_from_a_folder_below_the_root_setup_and_check_act_on_the_root(repo: Path) -> None:
    (repo / "sub").mkdir()

    assert set(execute([], repo / "sub", "1.2.3")["written"]) == SHIPPED
    assert all((repo / target).is_file() for target in SHIPPED)
    assert list((repo / "sub").iterdir()) == []
    assert execute([], repo / "sub", "1.2.3", check=True)["ok"] is True


def test_arguments_are_refused(repo: Path) -> None:
    result = execute(["--force"], repo, "1.2.3")

    assert result["error"] == "usage"
    assert not (repo / ".githooks").exists()


def test_a_crash_is_reported_as_internal(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash() -> list[setup.Shipped]:
        raise OSError("disk")

    monkeypatch.setattr(setup, "shipped", crash)

    result = execute([], repo, "1.2.3")

    assert result["error"] == "internal"
    assert "caliper" in result["hint"]


def test_a_folder_where_a_file_goes_is_answered_as_internal(repo: Path) -> None:
    (repo / ".githooks" / "pre-commit").mkdir(parents=True)

    for result in (execute([], repo, "1.2.3"), check(repo)):
        assert result["error"] == "internal"


def test_a_file_where_a_folder_goes_is_answered_as_internal_by_setup(repo: Path) -> None:
    (repo / ".github").write_text("")

    assert execute([], repo, "1.2.3")["error"] == "internal"


def test_outside_a_git_repo_it_refuses_before_it_writes(tmp_path: Path) -> None:
    write_settings(tmp_path)

    result = execute([], tmp_path, "1.2.3")

    assert result["error"] == "no_git"
    assert not (tmp_path / ".githooks").exists()
    assert "[caliper]" not in (tmp_path / ".workbench.toml").read_text()


# repo check


def check(repo: Path, version: str = "1.2.3") -> dict:
    return execute([], repo, version, check=True)


def test_check_passes_right_after_setup(repo: Path) -> None:
    execute([], repo, "1.2.3")

    assert check(repo) == {"ok": True, "version": "1.2.3", "kept": []}


def test_check_names_a_missing_and_an_edited_marked_file(repo: Path) -> None:
    execute([], repo, "1.2.3")
    (repo / ".githooks" / "pytest").unlink()
    link = repo / ".github" / "workflows" / "issue-link.yml"
    link.write_text(link.read_text().replace("ubuntu-latest", "macos-latest"))

    result = check(repo)

    assert result["error"] == "drift"
    assert result["missing"] == [".githooks/pytest"]
    assert result["drifted"] == [".github/workflows/issue-link.yml"]
    assert "caliper repo setup" in result["hint"]


def test_check_refuses_a_missing_file_alone(repo: Path) -> None:
    execute([], repo, "1.2.3")
    (repo / ".githooks" / "pytest").unlink()

    result = check(repo)

    assert result["error"] == "drift"
    assert (result["missing"], result["drifted"], result["stale"]) == ([".githooks/pytest"], [], [])


@pytest.mark.parametrize("edit", [lambda b: b.replace(b"\n", b"\r\n"), lambda b: b + b"# \xff\n"])
def test_a_hook_whose_bytes_differ_is_drift_and_setup_restores_it(repo: Path, edit: Callable[[bytes], bytes]) -> None:
    execute([], repo, "1.2.3")
    hook = repo / ".githooks" / "pre-commit"
    written = hook.read_bytes()
    hook.write_bytes(edit(written))

    assert check(repo)["drifted"] == [".githooks/pre-commit"]
    assert execute([], repo, "1.2.3")["updated"] == [".githooks/pre-commit"]
    assert hook.read_bytes() == written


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


def test_a_refusal_for_a_missing_tag_leaves_the_settings_and_gits_config(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = (repo / ".workbench.toml").read_bytes(), (repo / ".git" / "config").read_bytes()
    monkeypatch.setattr(setup, "resolve", lambda _version: None)

    assert execute([], repo, "9.9.9")["error"] == "no_release"
    assert ((repo / ".workbench.toml").read_bytes(), (repo / ".git" / "config").read_bytes()) == before


class Installed:
    """caliper's metadata, as an install leaves it."""

    def __init__(self, recorded: str | None) -> None:
        self.recorded = recorded

    def read_text(self, name: str) -> str | None:
        return self.recorded if name == "direct_url.json" else None


def test_check_takes_the_commit_from_its_own_install_and_asks_no_network(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute([], repo, "1.2.3")
    monkeypatch.setattr(setup, "resolve", lambda _version: None)  # GitHub cannot be reached
    recorded = json.dumps({"vcs_info": {"vcs": "git", "commit_id": COMMIT}})
    monkeypatch.setattr(setup, "distribution", lambda _name: Installed(recorded))

    assert check(repo)["ok"] is True

    other = recorded.replace(COMMIT, "d" * 40)
    monkeypatch.setattr(setup, "distribution", lambda _name: Installed(other))
    assert ".githooks/isolate.sh" in check(repo)["drifted"]


def test_check_asks_for_no_tag_when_its_install_recorded_the_commit(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute([], repo, "1.2.3")
    asked: list[str] = []
    monkeypatch.setattr(setup, "resolve", asked.append)
    recorded = json.dumps({"vcs_info": {"vcs": "git", "commit_id": COMMIT}})
    monkeypatch.setattr(setup, "distribution", lambda _name: Installed(recorded))

    assert check(repo)["ok"] is True
    assert asked == []


def test_a_move_writes_the_commit_of_the_new_versions_tag_whatever_the_install_recorded(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tags = {"1.2.3": "a" * 40, "1.3.0": "b" * 40}
    monkeypatch.setattr(setup, "resolve", tags.get)
    recorded = json.dumps({"vcs_info": {"vcs": "git", "commit_id": "d" * 40}})
    monkeypatch.setattr(setup, "distribution", lambda _name: Installed(recorded))
    execute([], repo, "1.2.3")

    execute([], repo, "1.3.0")

    assert f"caliper@{tags['1.3.0']}" in (repo / ".githooks" / "isolate.sh").read_text()


@pytest.mark.parametrize("recorded", [None, '{"url": "file:///caliper", "dir_info": {"editable": true}}'])
def test_check_of_a_caliper_installed_from_a_folder_looks_the_tag_up(
    repo: Path, monkeypatch: pytest.MonkeyPatch, recorded: str | None
) -> None:
    execute([], repo, "1.2.3")
    monkeypatch.setattr(setup, "distribution", lambda _name: Installed(recorded))

    assert check(repo)["ok"] is True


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
    gone = repo / ".github" / "workflows" / "retired.yml"
    gone.write_text(f"# caliper 0.2.0 {MARK}\nname: Retired\n")
    own = repo / ".github" / "workflows" / "mine.yml"
    own.write_text("name: Mine\n")
    git(repo, "add", "-A")
    loose = repo / ".github" / "workflows" / "copy.yml"  # marked, but never committed
    loose.write_text(f"# caliper 0.2.0 {MARK}\nname: Copy\n")

    assert check(repo)["stale"] == [".github/workflows/retired.yml"]
    result = execute([], repo, "1.2.3")

    assert result["removed"] == [".github/workflows/retired.yml"]
    assert not gone.exists()
    assert own.exists()  # not marked: the repo's own
    assert loose.exists()  # not tracked: work in progress
    assert check(repo)["ok"] is True


def test_a_retired_hook_is_found_by_the_mark_below_its_shebang(repo: Path) -> None:
    execute([], repo, "1.2.3")
    (repo / ".githooks" / "retired").write_text(f"#!/bin/sh\n# caliper 0.2.0 {MARK}\n")
    git(repo, "add", "-A")

    assert check(repo)["stale"] == [".githooks/retired"]
    assert execute([], repo, "1.2.3")["removed"] == [".githooks/retired"]


def test_setup_removes_every_file_this_version_no_longer_ships(repo: Path) -> None:
    execute([], repo, "1.2.3")
    retired = [".githooks/retired", ".github/workflows/retired.yml"]
    for target in retired:
        (repo / target).write_text(f"# caliper 0.2.0 {MARK}\n")
    git(repo, "add", "-A")

    assert execute([], repo, "1.2.3")["removed"] == retired
    assert not [target for target in retired if (repo / target).exists()]


def test_no_file_is_written_at_the_root(repo: Path) -> None:
    execute([], repo, "1.2.3")

    assert {p.name for p in repo.iterdir()} == {".git", ".github", ".githooks", ".workbench.toml"}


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
