import json
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from caliper.releases import commits
from caliper.releases.commits import CommandFailedError, GitHub, Type, execute
from tests.support import (
    EXAMPLE,
    FILES,
    MANIFEST,
    caliper,
    caliper_on_path,
    copy_repos,
    fake_gh,
    step_script,
    user_home,
    write_settings,
)

REPO = Path(__file__).parents[2]


def check(tmp_path: Path, message: str) -> dict:
    file = tmp_path / "COMMIT_EDITMSG"
    file.write_text(message, encoding="utf-8")
    return execute(["message", str(file)], file.parent)


@pytest.mark.parametrize("commit_type", list(Type))
def test_each_type_is_accepted(tmp_path, commit_type):
    reply = check(tmp_path, f"{commit_type}: say what changed\n")
    assert reply == {
        "ok": True,
        "merge": False,
        "type": commit_type,
        "scope": None,
        "breaking": False,
        "subject": "say what changed",
    }


def test_there_are_seven_types():
    assert [str(t) for t in Type] == ["feat", "fix", "refactor", "docs", "test", "ci", "chore"]


@pytest.mark.parametrize("scope", ["cli", "issue.py", "agent-contracts", "plugin/bin", "e7", ".githooks"])
def test_a_scope_is_reported(tmp_path, scope):
    reply = check(tmp_path, f"fix({scope}): refuse an empty name\n")
    assert reply["ok"] is True
    assert reply["scope"] == scope


@pytest.mark.parametrize(
    ("message", "scope"),
    [("feat!: drop the old reply field\n", None), ("feat(cli)!: drop the old reply field\n", "cli")],
)
def test_a_breaking_change_is_reported(tmp_path, message, scope):
    reply = check(tmp_path, message)
    assert reply["ok"] is True
    assert reply["breaking"] is True
    assert reply["scope"] == scope


def test_only_the_subject_is_judged(tmp_path):
    reply = check(tmp_path, "docs: say how a release is made\n\nAny text: here, in any form.\n")
    assert reply["ok"] is True
    assert reply["subject"] == "say how a release is made"


def test_the_comment_lines_of_the_template_after_the_subject_are_not_judged(tmp_path):
    reply = check(tmp_path, "\nchore: tidy\n\n# Please enter the commit message\n")
    assert reply["ok"] is True
    assert reply["type"] == "chore"


def test_a_first_line_with_a_hash_is_the_subject_and_a_later_line_does_not_stand_in_for_it(tmp_path):
    # `git commit -m "#87 ..." -m "fix: ..."` keeps the first line as the subject.
    reply = check(tmp_path, "#87 hack the hook\n\nfix: this is the body\n")
    assert reply["error"] == "not_conventional"
    assert "#87 hack the hook" in reply["message"]


@pytest.mark.parametrize(
    "message",
    [
        "Merge remote-tracking branch 'origin/main' into 87-conventional-commits-rule\n",
        "Merge branch 'main' into 87-conventional-commits-rule\n",
        "Merge branches 'a' and 'b'\n",
        "Merge tag 'v1' into work\n",
        "Merge commit '17f43da' into work\n",
        "Merge tags 'v1' and 'v2'\n",
        "Merge commits '17f43da' and '53beb1f'\n",
        "Merge remote-tracking branches 'origin/a' and 'origin/b'\n",
    ],
)
def test_a_merge_commit_is_exempt(tmp_path, message):
    assert check(tmp_path, message) == {
        "ok": True,
        "merge": True,
        "type": None,
        "scope": None,
        "breaking": False,
        "subject": None,
    }


@pytest.mark.parametrize(
    "message",
    [
        "issue.py finish: a branch GitHub already deleted counts as removed\n",
        "Add the checker\n",
        "fix:no space after the colon\n",
        "fix : a space before the colon\n",
        "fix:\n",
        "fix: \n",
        "(cli): no type\n",
        "fix(cli) : a space after the scope\n",
        "fix!(cli): the mark before the scope\n",
        "Merge the two parsers into one\n",
        "Merge pull request #53 from dima-lurie/45-blueprint-command\n",
        'Revert "chore: tidy"\n',
        "fixup! chore: tidy\n",
    ],
)
def test_free_text_is_refused_with_the_form(tmp_path, message):
    reply = check(tmp_path, message)
    assert reply["ok"] is False
    assert reply["error"] == "not_conventional"
    assert "<type>(<scope>)!: <subject>" in reply["hint"]
    assert "feat, fix, refactor, docs, test, ci, chore" in reply["hint"]


@pytest.mark.parametrize("message", ["feature: add a command\n", "Fix: a capital\n", "perf: faster\n"])
def test_an_unknown_type_is_refused_with_the_list(tmp_path, message):
    reply = check(tmp_path, message)
    assert reply["error"] == "unknown_type"
    assert "feat, fix, refactor, docs, test, ci, chore" in reply["hint"]


@pytest.mark.parametrize("scope", ["CLI", "", "two words", "cli,store"])
def test_a_bad_scope_is_refused(tmp_path, scope):
    reply = check(tmp_path, f"fix({scope}): refuse an empty name\n")
    assert reply["error"] == "bad_scope"
    assert "lowercase" in reply["hint"]


@pytest.mark.parametrize("message", ["", "\n\n", "# only a comment\n", "\n# Please enter the commit message\n#\n"])
def test_an_empty_message_is_refused(tmp_path, message):
    reply = check(tmp_path, message)
    assert reply["error"] == "no_message"
    assert reply["hint"]


def test_a_missing_file_is_refused(tmp_path):
    reply = execute(["message", str(tmp_path / "absent")], tmp_path)
    assert reply["error"] == "no_file"
    assert reply["hint"]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["message"],
        ["message", "a", "b"],
        ["check", "a"],
        ["--message", "a"],
        ["pr"],
        ["pr", "1", "2"],
        ["pr", "0"],
        ["pr", "-1"],
        ["pr", "#1"],
        ["pr", "x"],
        ["pr", "--number", "1"],
    ],
)
def test_other_arguments_are_refused(argv):
    reply = execute(argv, Path())
    assert reply["error"] == "usage"
    assert "caliper commit check <file>" in reply["hint"]
    assert "caliper pr check <number>" in reply["hint"]


def test_a_message_that_is_not_utf8_is_still_judged(tmp_path):
    file = tmp_path / "COMMIT_EDITMSG"
    file.write_bytes(b"fix: caf\xe9\n")
    assert execute(["message", str(file)], tmp_path)["ok"] is True


def test_a_crash_is_reported_as_internal(tmp_path, monkeypatch):
    def crash(line: str) -> None:
        raise ValueError(line)

    monkeypatch.setattr(commits, "parse", crash)
    reply = check(tmp_path, "fix: anything\n")
    assert reply["ok"] is False
    assert reply["error"] == "internal"
    assert reply["hint"]


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=False, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repo whose commits pass through the commit-msg hook caliper ships, with caliper on the PATH."""
    tmp_path = tmp_path / "repo"
    (tmp_path / ".githooks").mkdir(parents=True)
    for name in ("commit-msg", "isolate.sh"):
        shutil.copy(FILES / "githooks" / name, tmp_path / ".githooks" / name)
        (tmp_path / ".githooks" / name).chmod(0o755)
    write_settings(tmp_path)
    monkeypatch.setenv("PATH", caliper_on_path(tmp_path.parent / "bin"))
    for name, value in user_home(tmp_path.parent).items():
        monkeypatch.setenv(name, value)
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.name", "test"],
        ["config", "user.email", "test@example.com"],
        ["config", "core.hooksPath", ".githooks"],
    ):
        assert git(tmp_path, *args).returncode == 0
    return tmp_path


def subjects(repo: Path) -> list[str]:
    return git(repo, "log", "--format=%s").stdout.splitlines()


def test_git_refuses_a_commit_with_free_text_and_shows_what_to_write(repo):
    result = git(repo, "commit", "--allow-empty", "-m", "Add the checker")
    assert result.returncode == 1
    reply = json.loads(result.stderr)
    assert reply["error"] == "not_conventional"
    assert "<type>(<scope>)!: <subject>" in reply["hint"]
    assert subjects(repo) == []


def test_git_takes_a_conventional_commit_and_the_hook_says_nothing(repo):
    result = git(repo, "commit", "--allow-empty", "-m", "test(commits): cover the hook")
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    assert subjects(repo) == ["test(commits): cover the hook"]


def test_git_takes_a_commit_made_from_a_subfolder(repo):
    (repo / "deep" / "er").mkdir(parents=True)
    result = git(repo / "deep" / "er", "commit", "--allow-empty", "-m", "chore: from below")
    assert result.returncode == 0, result.stderr
    assert git(repo / "deep" / "er", "commit", "--allow-empty", "-m", "From below").returncode == 1


def test_git_takes_the_merge_commit_it_writes(repo):
    assert git(repo, "commit", "--allow-empty", "-m", "chore: start").returncode == 0
    assert git(repo, "switch", "-q", "-c", "side").returncode == 0
    assert git(repo, "commit", "--allow-empty", "-m", "chore: on the side").returncode == 0
    assert git(repo, "switch", "-q", "main").returncode == 0
    result = git(repo, "merge", "--no-ff", "--no-edit", "side")
    assert result.returncode == 0, result.stderr
    assert subjects(repo)[0] == "Merge branch 'side'"


# pr: the check .github/workflows/commit-format.yml runs


@dataclass
class FakeGitHub(GitHub):
    """PR 1 as commits.py sees it on GitHub: the branch `work` of a local repo, opened against `main`."""

    repo: Path
    pr_title: str = "chore: tidy"
    read: list[str] = field(default_factory=list)

    def title(self, n: int) -> str:
        assert n == 1
        return self.pr_title

    def files(self, n: int) -> list[str]:
        return git(self.repo, "diff", "--name-only", "--no-renames", "main...work").stdout.splitlines()

    def ends(self, n: int) -> tuple[str, str]:
        assert n == 1
        return git(self.repo, "merge-base", "main", "work").stdout.strip(), git(
            self.repo, "rev-parse", "work"
        ).stdout.strip()

    def blob(self, sha: str, path: str) -> tuple[bool, str | None]:
        self.read.append(f"{sha}:{path}")
        shown = git(self.repo, "show", f"{sha}:{path}")
        return shown.returncode == 0, shown.stdout if shown.returncode == 0 else None


class World:
    def __init__(self, root: Path) -> None:
        self.repo = root
        self.gh = FakeGitHub(root)

    def set_manifest(self, message: str, text: str) -> str:
        path = self.repo / MANIFEST
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        assert git(self.repo, "add", MANIFEST).returncode == 0
        assert git(self.repo, "commit", "-q", "-m", message).returncode == 0
        return git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def set_version(self, message: str, version: str, description: str = "the plugin") -> str:
        data = {"name": "blueprint", "version": version, "description": description}
        return self.set_manifest(message, json.dumps(data, indent=2) + "\n")

    def commit(self, message: str, *files: str) -> str:
        for name in files or ("work.txt",):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{path.read_text() if path.exists() else ''}more\n")
            assert git(self.repo, "add", name).returncode == 0
        assert git(self.repo, "commit", "-q", "--allow-empty-message", "-m", message).returncode == 0
        return git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def switch(self, branch: str, *, new: bool = False) -> None:
        assert git(self.repo, "switch", "-q", *(["-c"] if new else []), branch).returncode == 0

    def check(self, title: str | None = None) -> dict:
        if title is not None:
            self.gh.pr_title = title
        return execute(["pr", "1"], self.repo, self.gh)


def new_world(root: Path) -> World:
    write_settings(root)  # untracked: read from the checkout, as commit-format.yml reads main's
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", "test"], ["config", "user.email", "t@x"]):
        assert git(root, *args).returncode == 0
    return World(root)


@pytest.fixture(scope="module")
def world_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    w = new_world(tmp_path_factory.mktemp("world"))
    w.commit("chore: start", "README")
    w.switch("work", new=True)
    return w.repo


@pytest.fixture
def world(world_repo: Path, tmp_path: Path) -> World:
    """`work` branches off main."""
    copy_repos(world_repo, tmp_path)
    return World(tmp_path)


def test_a_pr_whose_title_is_conventional_passes_whatever_its_commits_say(world):
    world.commit("wip")  # the squash drops it
    world.commit("Merge branch of anything, with one parent")

    assert world.check("chore(commits.py): the pr mode") == {
        "ok": True,
        "pr": 1,
        "title": {"merge": False, "type": "chore", "scope": "commits.py", "breaking": False, "subject": "the pr mode"},
        "version": None,
    }


def test_a_free_text_title_fails_and_passes_once_the_title_is_edited_with_no_push(world):
    head = world.commit("chore: one")

    reply = world.check("Add the pr mode")
    assert reply["ok"] is False
    assert reply["error"] == "not_conventional"
    assert "The PR title" in reply["message"]
    assert "gh pr edit 1 --title" in reply["hint"]
    assert "no push" in reply["hint"]

    assert world.check("chore: add the pr mode")["ok"] is True
    assert git(world.repo, "rev-parse", "HEAD").stdout.strip() == head


@pytest.mark.parametrize(
    ("title", "error"),
    [
        ("Add the pr mode", "not_conventional"),
        ("feature: the pr mode", "unknown_type"),
        ("chore(Commits): the pr mode", "bad_scope"),
    ],
)
def test_a_bad_title_is_refused_with_the_code_of_what_is_wrong(world, title, error):
    world.commit("chore: one")

    reply = world.check(title)

    assert reply["error"] == error
    assert [p["error"] for p in reply["problems"]] == [error]
    assert "gh pr edit 1 --title" in reply["hint"]


def test_a_title_that_reads_like_a_merge_is_not_exempt(world):
    world.commit("chore: one")

    reply = world.check("Merge branch 'main' into work")

    assert reply["error"] == "not_conventional"
    assert "never exempt as a merge" in reply["message"]
    assert "<type>(<scope>)!: <subject>" in reply["hint"]


@pytest.mark.parametrize("title", ["feat: a command", "fix: a crash", "feat(cli)!: a new reply", "fix(unit): x"])
def test_a_feat_or_fix_pr_that_changes_nothing_under_the_paths_fails(world, title):
    world.commit("chore: one", "scripts/x.py", "plugins.md", "docs/plugin/x.md")

    reply = world.check(title)

    assert reply["error"] == "no_project_change"
    assert "under plugin." in reply["message"]
    assert "chore" in reply["hint"]
    assert "gh pr edit 1 --title" in reply["hint"]


@pytest.mark.parametrize("title", ["feat: a command", "fix: a crash"])
def test_a_feat_or_fix_pr_that_changes_the_paths_passes(world, title):
    world.commit("feat: one", "plugin/cli/x.py")

    assert world.check(title)["ok"] is True


def test_deleting_a_file_under_the_paths_changes_them(world):
    world.switch("main")
    world.commit("chore: a file", "plugin/old.py")
    world.switch("work")
    assert git(world.repo, "merge", "-q", "main").returncode == 0
    assert git(world.repo, "rm", "-q", "plugin/old.py").returncode == 0
    assert git(world.repo, "commit", "-q", "-m", "fix: drop the old file").returncode == 0

    assert world.check("fix: drop the old file")["ok"] is True


def test_a_failed_read_of_github_is_command_failed(world):
    class Down(FakeGitHub):
        def title(self, n: int) -> str:
            raise CommandFailedError(["gh", "api", "repos/o/r/pulls/1"], "HTTP 502\n")

    reply = execute(["pr", "1"], world.repo, Down(world.repo))

    assert reply["ok"] is False
    assert reply["error"] == "command_failed"
    assert "HTTP 502" in reply["message"]
    assert reply["hint"]


# The PR as gh reads it, and the check commit-format, which runs the command.

PULL = "api repos/{owner}/{repo}/pulls/1 --jq"
CHANGED = "api --paginate repos/{owner}/{repo}/pulls/1/files?per_page=100 --jq .[] | {filename, previous_filename}"


def test_a_file_moved_out_of_the_project_changes_it(tmp_path, monkeypatch):
    moved = [{"filename": "docs/x.md"}, {"filename": "old/x.py", "previous_filename": "plugin/x.py"}]
    fake_gh(
        tmp_path,
        monkeypatch,
        {f"{PULL} {{title}}": {"title": "fix: move x"}, CHANGED: "\n".join(json.dumps(f) for f in moved)},
    )

    reply = json.loads(caliper(tmp_path, "pr", "check", "1").stdout)

    assert reply["ok"] is True, reply
    assert reply["title"]["subject"] == "move x"


def test_a_pr_with_a_number_of_several_digits_is_checked(tmp_path, monkeypatch):
    fake_gh(tmp_path, monkeypatch, {"pulls/120 --jq": {"title": "chore: tidy"}, "pulls/120/files": ""})

    reply = json.loads(caliper(tmp_path, "pr", "check", "120").stdout)

    assert (reply["ok"], reply.get("pr")) == (True, 120), reply


def test_the_version_is_read_at_the_merge_base_and_the_head_of_the_pr(tmp_path, monkeypatch):
    def at(version: str) -> dict:
        blob = {"text": json.dumps({"version": version}), "isTruncated": False}
        return {"data": {"repository": {"object": blob}}}

    fake_gh(
        tmp_path,
        monkeypatch,
        {
            f"{PULL} {{title}}": {"title": "chore(release): 0.2.0"},
            CHANGED: {"filename": MANIFEST},
            f"{PULL} {{base: .base.sha, head: .head.sha}}": {"base": "b1", "head": "h1"},
            "compare/b1...h1?per_page=1 --jq {sha: .merge_base_commit.sha}": {"sha": "m1"},
            f"expression=m1:{MANIFEST}": at("0.1.0"),
            f"expression=h1:{MANIFEST}": at("0.2.0"),
        },
    )

    reply = json.loads(caliper(tmp_path, "pr", "check", "1").stdout)

    assert reply["version"] == {"from": "0.1.0", "to": "0.2.0"}, reply


@pytest.mark.skipif(shutil.which("jq") is None, reason="the step reads the reply with jq")
@pytest.mark.parametrize(("title", "error"), [("chore: tidy", None), ("Tidy", "not_conventional")])
def test_the_check_commit_format_fails_on_a_refusal_and_says_why(tmp_path, monkeypatch, title, error):
    fake_gh(tmp_path, monkeypatch, {f"{PULL} {{title}}": {"title": title}, CHANGED: {"filename": "README"}})
    monkeypatch.setenv("PATH", caliper_on_path(tmp_path / "bin"))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("PR", "1")
    script = step_script("commit-format.yml", "title, feat or fix changes the project, version only in a release PR")

    proc = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, check=False, capture_output=True, text=True)

    assert (proc.returncode == 0) == (error is None), proc.stdout + proc.stderr
    assert (f"::error::{error}: The PR title" in proc.stdout) == (error is not None)


def test_the_check_commit_format_runs_again_on_an_edited_title_under_the_name_the_ruleset_requires():
    workflow = (FILES / "workflows" / "commit-format.yml").read_text()

    assert "\n    types: [opened, reopened, synchronize, edited]\n" in workflow
    assert "\njobs:\n  commit-format:\n" in workflow


# Only a release PR changes the version (E8).


@pytest.fixture(scope="module")
def released_world_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    w = new_world(tmp_path_factory.mktemp("released_world"))
    w.commit("chore: start", "README")
    w.set_version("chore: the plugin", "0.1.0")
    w.switch("work", new=True)
    return w.repo


@pytest.fixture
def released_world(released_world_repo: Path, tmp_path: Path) -> World:
    """main has the plugin at 0.1.0; `work` branches off it."""
    copy_repos(released_world_repo, tmp_path)
    return World(tmp_path)


def test_a_release_pr_that_changes_the_version_to_the_one_its_title_names_passes(released_world):
    released_world.set_version("chore(release): 0.2.0", "0.2.0")

    reply = released_world.check("chore(release): 0.2.0")

    assert reply["ok"] is True, reply
    assert reply["version"] == {"from": "0.1.0", "to": "0.2.0"}


@pytest.mark.parametrize(
    "title",
    [
        "chore: bump the version",
        "feat: a command",
        "Bump to 0.2.0",
        "chore(release)!: 0.2.0",
        "chore(plugin): 0.2.0",
        "fix(release): 0.2.0",
    ],
)
def test_a_version_change_outside_a_release_pr_fails(released_world, title):
    released_world.set_version("chore: bump", "0.2.0")
    released_world.commit("feat: one", "plugin/cli/x.py")

    reply = released_world.check(title)

    assert reply["ok"] is False
    errors = [p["error"] for p in reply["problems"]]
    assert errors[-1] == "version_change"
    problem = reply["problems"][-1]
    assert '"0.1.0" to "0.2.0"' in problem["message"]
    assert "only a release PR" in problem["message"]
    assert "caliper release prepare" in problem["hint"]
    assert "E8" in problem["hint"]


def test_every_problem_is_listed_and_the_first_is_the_reply(released_world):
    released_world.set_version("chore: bump", "0.2.0")

    reply = released_world.check("feature: the pr mode")

    assert reply["error"] == "unknown_type"
    assert [p["error"] for p in reply["problems"]] == ["unknown_type", "version_change"]
    assert all(set(p) == {"error", "message", "hint"} for p in reply["problems"])


def test_a_release_pr_that_changes_the_version_to_another_one_fails(released_world):
    released_world.set_version("chore(release): 0.3.0", "0.2.0")

    reply = released_world.check("chore(release): 0.3.0")

    assert reply["error"] == "version_change"
    assert "titled for release 0.3.0" in reply["message"]
    assert '"0.2.0"' in reply["message"]


def test_a_release_title_with_a_version_that_is_not_major_minor_patch_fails(released_world):
    released_world.set_version("chore(release): 0.2", "0.2")

    assert released_world.check("chore(release): 0.2")["error"] == "version_change"


def test_a_manifest_change_that_keeps_the_version_passes(released_world):
    released_world.set_version("docs(plugin): a new description", "0.1.0", description="a new description")

    reply = released_world.check("docs(plugin): a new description")

    assert reply["ok"] is True, reply
    assert reply["version"] is None


def test_a_pr_that_does_not_touch_the_manifest_reads_no_manifest(released_world):
    released_world.commit("chore: one", "scripts/x.py")
    released_world.commit("fix: one", "plugin/cli/x.py")

    assert released_world.check("fix: a crash")["ok"] is True
    assert released_world.gh.read == []


def test_removing_the_manifest_changes_the_version(released_world):
    assert git(released_world.repo, "rm", "-q", MANIFEST).returncode == 0
    assert git(released_world.repo, "commit", "-q", "-m", "chore: drop it").returncode == 0

    reply = released_world.check("chore: drop it")

    assert reply["error"] == "version_change"
    assert '"0.1.0" to none' in reply["message"]


@pytest.mark.parametrize("text", ["{not json", '["a list"]', '{"version": 2}'])
def test_a_manifest_whose_version_cannot_be_read_fails(released_world, text):
    released_world.set_manifest("chore: break it", text)

    reply = released_world.check("chore: break it")

    assert reply["error"] == "version_unreadable"
    assert MANIFEST in reply["message"]
    assert "valid again" in reply["hint"]


def test_a_manifest_that_is_not_text_cannot_be_read(released_world):
    class Binary(FakeGitHub):
        def blob(self, sha: str, path: str) -> tuple[bool, str | None]:
            exists, text = super().blob(sha, path)
            return exists, text if sha == self.ends(1)[0] else None

    released_world.set_version("chore: one", "0.1.0", description="other")

    reply = execute(["pr", "1"], released_world.repo, Binary(released_world.repo, pr_title="chore: one"))

    assert reply["error"] == "version_unreadable"


def test_a_toml_file_github_gives_no_text_for_cannot_be_read(toml_world):
    class NoText(FakeGitHub):
        def blob(self, sha: str, path: str) -> tuple[bool, str | None]:
            return True, None  # as for one too large, at both ends of the PR

    set_pyproject(toml_world, "chore: bump it", "0.2.0")

    reply = execute(["pr", "1"], toml_world.repo, NoText(toml_world.repo, pr_title="chore: bump it"))

    assert reply["error"] == "version_unreadable"
    assert "no text" in reply["message"]


def test_a_branch_behind_a_release_on_main_is_judged_from_its_merge_base(released_world):
    released_world.commit("chore: one", "scripts/x.py")
    released_world.set_version("docs(plugin): a new description", "0.1.0", description="a new description")
    released_world.switch("main")
    released_world.set_version("chore(release): 0.2.0", "0.2.0")
    released_world.switch("work")

    reply = released_world.check("docs(plugin): a new description")

    assert reply["ok"] is True, reply
    assert reply["version"] is None


# What ships and where its version is: [caliper.release] in .workbench.toml.


def test_the_example_files_release_table_is_valid():
    example = tomllib.loads(EXAMPLE.read_text())

    found = commits.parse_release(example["caliper"]["release"])

    assert found.version == commits.VersionSpec("pyproject.toml", "project.version")
    assert found.tag_prefix == "example--v"


def test_the_repos_own_release_table_names_its_version_file():
    # The table alone: the caliper the repo pins reads the whole file, on every commit.
    found = commits.parse_release(tomllib.loads((REPO / ".workbench.toml").read_text())["caliper"]["release"])

    assert (REPO / found.version.file).is_file()
    assert found.paths == ("src", "plugin")


VERSION_TABLE = '{ file = "plugin/v.json", key = "version" }'


@pytest.mark.parametrize(
    ("table", "field"),
    [
        (f'name = "x"\npaths = ["plugin"]\nversion = {VERSION_TABLE}\ntag = "v"\n', "caliper.release.tag"),
        (f'paths = ["plugin"]\nversion = {VERSION_TABLE}\n', "caliper.release.name"),
        (f'name = "a b"\npaths = ["plugin"]\nversion = {VERSION_TABLE}\n', "caliper.release.name"),
        (f'name = "-x"\npaths = ["plugin"]\nversion = {VERSION_TABLE}\n', "caliper.release.name"),
        (f'name = 3\npaths = ["plugin"]\nversion = {VERSION_TABLE}\n', "caliper.release.name"),
        (f'name = "x"\npaths = "plugin"\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = []\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = ["/plugin"]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = ["../plugin"]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = ["a//b"]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = ["a\\\\b"]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = [""]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = ["."]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = ["src/./x"]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = [":!plugin"]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = ["plugin/*"]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = ["plugin?"]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "x"\npaths = ["[p]lugin"]\nversion = {VERSION_TABLE}\n', "caliper.release.paths"),
        (f'name = "a..b"\npaths = ["plugin"]\nversion = {VERSION_TABLE}\n', "caliper.release.name"),
        ('name = "x"\npaths = ["plugin"]\nversion = { file = 3, key = "version" }\n', "caliper.release.version.file"),
        ('name = "x"\npaths = ["plugin"]\nversion = "plugin/v.json"\n', "caliper.release.version"),
        ('name = "x"\npaths = ["plugin"]\nversion = { file = "plugin/v.json" }\n', "caliper.release.version.key"),
        (
            'name = "x"\npaths = ["plugin"]\nversion = { file = "v.yaml", key = "version" }\n',
            "caliper.release.version.file",
        ),
        (
            'name = "x"\npaths = ["plugin"]\nversion = { file = "./v.json", key = "version" }\n',
            "caliper.release.version.file",
        ),
        (
            'name = "x"\npaths = ["plugin"]\nversion = { file = "v.json", key = "a..b" }\n',
            "caliper.release.version.key",
        ),
        ('name = "x"\npaths = ["plugin"]\nversion = { file = "v.json", key = 1 }\n', "caliper.release.version.key"),
    ],
)
def test_a_bad_release_table_is_refused_naming_its_key(world, table, field):
    write_settings(world.repo, f"[caliper.release]\n{table}")
    world.commit("feat: one", "plugin/x.py")

    reply = world.check("feat: one")

    assert reply["error"] == "bad_settings"
    assert reply["field"] == field
    assert reply["hint"]


@pytest.mark.parametrize(
    ("key", "value", "hint"),
    [
        ("name", "3", 'name = "blueprint"'),
        ("paths", "[]", 'paths = ["plugin"]'),
        ("version", '"1.2.3"', 'version = { file = "...", key = "..." }'),
        ("version", '{ file = "v.yaml", key = "version" }', "Name the file that holds the version."),
        ("version", '{ file = "v.json", key = "a..b" }', 'key = "project.version"'),
    ],
)
def test_a_refused_release_table_says_what_to_write_and_where_an_example_is(world, key, value, hint):
    table = {"name": '"x"', "paths": '["plugin"]', "version": VERSION_TABLE, key: value}
    write_settings(world.repo, "[caliper.release]\n" + "".join(f"{k} = {v}\n" for k, v in table.items()))

    said = world.check("feat: one")["hint"]

    assert hint in said
    assert "https://github.com/workbench-agents/caliper/blob/main/.workbench.example.toml" in said


def test_an_empty_release_table_is_refused_and_not_read_as_no_releases(world):
    write_settings(world.repo, "[caliper.release]\n")

    assert world.check("feat: one")["error"] == "bad_settings"


@pytest.mark.parametrize("title", ["feat: one", "fix(cli)!: two", "chore: bump the version"])
def test_in_a_repo_that_releases_nothing_the_title_alone_is_judged(released_world, title):
    write_settings(released_world.repo, "")
    released_world.set_version("chore: a version of the repo's own", "0.2.0")

    reply = released_world.check(title)

    assert reply["ok"] is True, reply
    assert reply["version"] is None
    assert released_world.check("Free text")["error"] == "not_conventional"


def test_the_paths_decide_what_a_feat_must_change(world):
    write_settings(world.repo, f'[caliper.release]\nname = "x"\npaths = ["src", "LICENSE"]\nversion = {PYPROJECT}\n')
    world.commit("feat: one", "plugin/x.py")
    assert world.check("feat: one")["error"] == "no_project_change"

    world.commit("feat: two", "LICENSE")
    assert world.check("feat: two")["ok"] is True


def test_a_path_is_matched_whole_not_as_a_prefix(world):
    world.commit("feat: one", "plugins/x.py")

    assert world.check("feat: one")["error"] == "no_project_change"


PYPROJECT = '{ file = "pyproject.toml", key = "project.version" }'


def set_pyproject(world: World, message: str, version: object) -> str:
    text = f'# the package\n[project]\nname = "x"\nversion = {json.dumps(version)}\n'
    (world.repo / "pyproject.toml").write_text(text)
    assert git(world.repo, "add", "pyproject.toml").returncode == 0
    assert git(world.repo, "commit", "-q", "-m", message).returncode == 0
    return text


@pytest.fixture
def toml_world(tmp_path: Path) -> World:
    """As released_world, with the version in pyproject.toml under [project]."""
    w = new_world(tmp_path)
    write_settings(tmp_path, f'[caliper.release]\nname = "x"\npaths = ["src"]\nversion = {PYPROJECT}\n')
    w.commit("chore: start", "README")
    set_pyproject(w, "chore: the package", "0.1.0")
    w.switch("work", new=True)
    return w


def test_a_version_in_a_toml_file_is_guarded_like_one_in_json(toml_world):
    set_pyproject(toml_world, "chore: bump it", "0.2.0")

    assert toml_world.check("chore: bump it")["error"] == "version_change"
    assert toml_world.check("chore(release): 0.2.0")["version"] == {"from": "0.1.0", "to": "0.2.0"}


@pytest.mark.parametrize("version", [2, {"a": 1}])
def test_a_toml_version_that_is_not_a_string_cannot_be_read(toml_world, version):
    set_pyproject(toml_world, "chore: break it", version)

    reply = toml_world.check("chore: break it")

    assert reply["error"] == "version_unreadable"
    assert "pyproject.toml" in reply["message"]


def test_a_toml_file_that_is_not_toml_cannot_be_read(toml_world):
    (toml_world.repo / "pyproject.toml").write_text("[project\n")
    assert git(toml_world.repo, "commit", "-q", "-am", "chore: break it").returncode == 0

    assert toml_world.check("chore: break it")["error"] == "version_unreadable"


def test_a_key_through_a_value_that_is_not_a_table_cannot_be_read(toml_world):
    (toml_world.repo / "pyproject.toml").write_text('project = "x"\n')
    assert git(toml_world.repo, "commit", "-q", "-am", "chore: break it").returncode == 0

    assert toml_world.check("chore: break it")["error"] == "version_unreadable"
