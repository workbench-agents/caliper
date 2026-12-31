import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from caliper.releases import release
from caliper.issues import worktrees
from caliper.issues.github import Issue
from caliper.releases.release import CommandFailedError, execute, release_notes
from tests import support
from tests.support import FILES, MANIFEST, FakeGitHub, FakePR, copy_repos, form_headings, headings, write_settings

REPO = Path(__file__).parents[2]
ZERO = "0" * 40

# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@dataclass
class FakeMerges(release.GitHub):
    """The merged PRs, as GitHub gives them."""

    merged: dict[str, release.MergedPR] = field(default_factory=dict)  # by the commit its merge made

    def merged_pr(self, sha: str) -> release.MergedPR | None:
        return self.merged.get(sha)


@dataclass
class World:
    tmp: Path
    origin: Path  # GitHub
    dev: Path  # where PRs are squash-merged into main: a worktree of origin, so a commit here is on its main
    runs: int = 0
    gh: FakeMerges = field(default_factory=FakeMerges)

    def land(
        self, title: str, version: str | None = None, description: str = "the plugin", path: str = "work.txt"
    ) -> str:
        if version is not None or description != "the plugin":
            manifest = self.dev / MANIFEST
            data = json.loads(manifest.read_text()) if manifest.exists() else {}
            data |= {"name": "blueprint", "description": description}
            if version is not None:
                data["version"] = version
            manifest.parent.mkdir(parents=True, exist_ok=True)
            manifest.write_text(json.dumps(data, indent=2) + "\n")
        else:
            (self.dev / path).parent.mkdir(parents=True, exist_ok=True)
            (self.dev / path).write_text(title)
        git(self.dev, "add", "-A")
        git(self.dev, "commit", "-q", "-m", title)
        return git(self.dev, "rev-parse", "HEAD")

    def checkout(self) -> Path:
        # A fresh clone for each run, as actions/checkout makes one for each workflow run.
        self.runs += 1
        clone = self.tmp / f"run-{self.runs}"
        git(self.tmp, "clone", "-q", str(self.origin), str(clone))
        write_settings(clone)  # untracked, so the titles on main are only the ones a test lands
        return clone

    def publish(self, commit: str, before: str, checkout: Path | None = None) -> dict:
        """`checkout` is one made earlier, so origin can have changed since."""
        return execute(["publish", commit, "--before", before], checkout or self.checkout(), self.gh)

    def tag_off_main(self, tag: str) -> str:
        """A tag on a commit no branch has, so that only a fetch of every tag brings it."""
        sha = git(self.origin, "commit-tree", "-m", "not on main", "main^{tree}")
        git(self.origin, "tag", tag, sha)
        return sha

    def ref(self, name: str) -> str | None:
        out = git(self.origin, "for-each-ref", "--format=%(objectname)", name)
        return out or None

    def tags(self) -> list[str]:
        return git(self.origin, "tag", "--list").split()

    def refuse_pushes_to(self, ref: str) -> None:
        # The hook `update` judges each ref on its own, so the others of the same push go through unless it is atomic.
        hooks = self.tmp / "origin-hooks"
        hooks.mkdir()
        hook = hooks / "update"
        hook.write_text(f'#!/bin/sh\n[ "$1" != {ref} ]\n')
        hook.chmod(0o755)
        git(self.origin, "config", "core.hooksPath", str(hooks))


def new_world(tmp: Path) -> World:
    origin, dev = tmp / "origin.git", tmp / "dev"
    git(tmp, "init", "-q", "--bare", "-b", "main", str(origin))
    # With main checked out in dev, origin refuses a push to main: a test lands on it with World.land.
    git(origin, "worktree", "add", "-q", "--orphan", "-b", "main", str(dev))
    return World(tmp, origin, dev)


@pytest.fixture(scope="module")
def repos(template: Path) -> Path:
    new_world(template).land("Add the plugin", version="0.1.0")
    return template


@pytest.fixture
def world(repos: Path, tmp_path: Path) -> World:
    copy_repos(repos, tmp_path)
    return World(tmp_path, tmp_path / "origin.git", tmp_path / "dev")


def test_a_first_release_tags_the_commit_creates_release_and_lists_every_title(world):
    world.land("feat(unit): create units (#1)")
    world.land("fix: refuse an empty name (#2)")
    before = world.land("Contract rule C5 (#3)")
    bump = world.land("chore(release): 0.2.0 (#4)", version="0.2.0")

    reply = world.publish(bump, before)

    assert reply["ok"] is True, reply
    assert reply["changed"] is True
    assert reply["tag"] == "blueprint--v0.2.0"
    assert reply["tag_action"] == "created"
    assert reply["branch_action"] == "created"
    assert reply["previous_tag"] is None
    assert reply["title"] == "blueprint 0.2.0"
    assert world.ref("refs/tags/blueprint--v0.2.0") == bump
    assert world.ref("refs/heads/release") == bump
    assert reply["notes"] == (
        "The first release: every change so far.\n\n"
        "## feat\n\n- unit: create units (#1)\n\n"
        "## fix\n\n- refuse an empty name (#2)\n\n"
        "## chore\n\n- release: 0.2.0 (#4)\n\n"
        "## other\n\n- Contract rule C5 (#3)\n- Add the plugin"
    )


def test_the_next_release_lists_the_titles_since_the_previous_tag_and_fast_forwards_release(world):
    first = world.land("chore(release): 0.2.0 (#4)", version="0.2.0")
    assert world.publish(first, ZERO)["ok"]
    world.land("docs: say how to install (#5)")
    before = world.land("feat(cli)!: drop the old reply field (#6)")
    bump = world.land("chore(release): 0.3.0 (#7)", version="0.3.0")
    world.gh.merged[bump] = release.MergedPR(7, "Closes #6.\r\n\r\n## Upgrading\r\n\r\nRead `new`.\r\n\r\n## feat\r\n")

    reply = world.publish(bump, before)

    assert reply["ok"] is True, reply
    assert reply["previous_tag"] == "blueprint--v0.2.0"
    assert reply["branch_action"] == "forwarded"
    assert world.ref("refs/heads/release") == bump
    assert world.ref("refs/tags/blueprint--v0.3.0") == bump
    assert reply["notes"] == (
        "Changes since blueprint--v0.2.0.\n\n"
        "## Upgrading\n\nRead `new`.\n\n"
        "## feat\n\n- **Breaking:** cli: drop the old reply field (#6)\n\n"
        "## docs\n\n- say how to install (#5)\n\n"
        "## chore\n\n- release: 0.3.0 (#7)"
    )


@pytest.mark.parametrize(
    "body",
    [
        "Closes #6.",
        "## Upgrading\n\n \n## feat\n\n- x",  # the heading alone
        "### Upgrading\n\nRead `new`.",
        "See ## Upgrading",
        "```\n## Upgrading\n\nRead `new`.\n```",
        "## Upgrading\n\n<!-- TODO -->",
        None,  # no PR made the commit
    ],
)
def test_a_breaking_release_that_does_not_say_how_to_upgrade_is_not_published_until_it_does(world, body):
    assert world.publish(world.land("chore(release): 0.2.0 (#4)", version="0.2.0"), ZERO)["ok"]
    before = world.land("feat(cli)!: drop the old reply field (#6)")
    bump = world.land("chore(release): 0.3.0 (#7)", version="0.3.0")
    if body is not None:
        world.gh.merged[bump] = release.MergedPR(7, body)

    refused = world.publish(bump, before)

    assert refused["error"] == "no_upgrading"
    assert "feat(cli)!: drop the old reply field (#6)" in refused["message"]
    assert ("gh pr edit 7" in refused["hint"]) == (body is not None)
    assert world.tags() == ["blueprint--v0.2.0"]
    assert world.ref("refs/heads/release") != bump

    world.gh.merged[bump] = release.MergedPR(7, "## Upgrading\n\nRead `new`.")
    reply = world.publish(bump, before)

    assert reply["tag_action"] == "created", reply
    assert "## Upgrading\n\nRead `new`." in reply["notes"]


def test_a_release_without_a_breaking_change_does_not_look_for_its_pr(world, monkeypatch):
    first = world.land("chore(release): 0.2.0 (#4)", version="0.2.0")
    assert world.publish(first, ZERO)["ok"]
    second = world.land("chore(release): 0.2.1 (#5)", version="0.2.1")

    def not_allowed(self: FakeMerges, sha: str) -> None:
        raise CommandFailedError(["gh", "api"], "HTTP 403")  # a workflow of the repo's own, without the permission

    monkeypatch.setattr(FakeMerges, "merged_pr", not_allowed)

    assert world.publish(second, first)["tag_action"] == "created"


def test_a_first_release_needs_no_word_on_upgrading(world):
    before = world.land("feat!: start over (#1)")

    assert world.publish(world.land("chore(release): 0.2.0 (#2)", version="0.2.0"), before)["ok"]


def test_the_merged_pr_of_a_commit_is_the_one_whose_merge_made_it(monkeypatch):
    def pr(number: int, sha: str, merged_at: str | None, body: str | None) -> dict:
        return {"number": number, "merge_commit_sha": sha, "merged_at": merged_at, "body": body}

    when = "2026-12-01T10:00:00Z"
    found = [pr(1, "a" * 40, None, "open"), pr(2, "b" * 40, when, "holds it"), pr(3, "a" * 40, when, None)]
    calls: list[list[str]] = []

    def gh(self: release.GitHub, *args: str, stdin: str | None = None) -> str:
        calls.append(list(args))
        return json.dumps(found)

    monkeypatch.setattr(release.GitHub, "_gh", gh)
    hub = release.GitHub(Path(), release.settings.RepoSettings("octocat", 7))

    assert hub.merged_pr("a" * 40) == release.MergedPR(3, "")
    assert hub.merged_pr("c" * 40) is None
    assert calls[0] == ["api", f"repos/{{owner}}/{{repo}}/commits/{'a' * 40}/pulls"]


@pytest.mark.parametrize(
    ("version", "flags"),
    [
        ("0.2.0", ["--prerelease", "--latest=false"]),
        ("0.10.3", ["--prerelease", "--latest=false"]),
        ("1.0.0", []),
        ("10.4.2", []),
    ],
)
def test_a_release_before_1_0_0_is_a_prerelease_and_never_latest(world, version, flags):
    before = world.land("feat: a feature (#1)")
    bump = world.land(f"chore(release): {version} (#2)", version=version)

    reply = world.publish(bump, before)

    assert reply["ok"] is True, reply
    assert reply["release_flags"] == flags


def test_the_notes_put_feat_and_fix_first_then_the_other_types_then_free_text():
    titles = [
        "chore: tidy (#9)",
        "Free text (#8)",
        "test: cover it (#7)",
        "fix(cli): a fix (#6)",
        "ci: a check (#5)",
        "refactor: move it (#4)",
        "docs: a page (#3)",
        "feat: a feature (#2)",
        "Merge pull request #1 from dima-lurie/1-start",
    ]
    notes = release_notes(titles, "blueprint--v0.1.0")
    headings = [line for line in notes.splitlines() if line.startswith("## ")]
    assert headings == ["## feat", "## fix", "## refactor", "## docs", "## test", "## ci", "## chore", "## other"]
    assert notes.endswith("## other\n\n- Free text (#8)\n- Merge pull request #1 from dima-lurie/1-start")


def test_notes_with_no_titles_say_so():
    assert release_notes([], "blueprint--v0.1.0") == "Changes since blueprint--v0.1.0.\n\nNo changes."


def test_a_manifest_change_that_keeps_the_version_releases_nothing(world):
    before = world.land("chore: a release before", version="0.2.0")
    commit = world.land("docs(plugin): a new description (#5)", description="a new description")

    reply = world.publish(commit, before)

    assert reply == {"ok": True, "version": "0.2.0", "changed": False}
    assert world.tags() == []
    assert world.ref("refs/heads/release") is None


def test_a_rerun_for_the_same_version_is_harmless(world):
    before = world.land("feat: a feature (#1)")
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    first = world.publish(bump, before)

    again = world.publish(bump, before)

    assert again["ok"] is True, again
    assert again["tag_action"] == "already_there"
    assert again["branch_action"] == "already_there"
    assert again["notes"] == first["notes"]
    assert world.ref("refs/tags/blueprint--v0.2.0") == bump
    assert world.ref("refs/heads/release") == bump


def test_a_rerun_after_a_later_release_leaves_release_where_it_is(world):
    v2 = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    assert world.publish(v2, ZERO)["ok"]
    world.land("fix: a fix (#3)")
    v3 = world.land("chore(release): 0.3.0 (#4)", version="0.3.0")
    assert world.publish(v3, v2)["ok"]
    # The 0.2.0 run lost its tag (deleted by hand) and is rerun now.
    git(world.origin, "tag", "-d", "blueprint--v0.2.0")

    reply = world.publish(v2, ZERO)

    assert reply["ok"] is True, reply
    assert reply["tag_action"] == "created"
    assert reply["branch_action"] == "already_there"
    assert world.ref("refs/heads/release") == v3
    assert world.ref("refs/tags/blueprint--v0.2.0") == v2


def test_a_push_that_created_the_branch_has_no_version_before(world):
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    reply = world.publish(bump, ZERO)
    assert reply["ok"] is True, reply
    assert reply["changed"] is True


def test_a_first_version_that_no_release_pr_brings_is_not_released(tmp_path):
    world = new_world(tmp_path)
    before = world.land("chore: a readme")
    commit = world.land("chore: set the repo up for caliper", version="0.1.0")

    # The first push of the repo, and a later one that adds the version file.
    for base in (ZERO, before):
        assert world.publish(commit, base) == {"ok": True, "version": "0.1.0", "changed": False}
    assert world.tags() == []
    assert world.ref("refs/heads/release") is None


def test_a_tag_at_another_commit_is_refused_and_nothing_is_pushed(world):
    old = world.land("feat: a feature (#1)")
    git(world.origin, "tag", "blueprint--v0.2.0", old)
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")

    reply = world.publish(bump, old)

    assert reply["ok"] is False
    assert reply["error"] == "tag_elsewhere"
    assert "blueprint--v0.2.0" in reply["message"]
    assert "Raise the version" in reply["hint"]
    assert world.ref("refs/tags/blueprint--v0.2.0") == old
    assert world.ref("refs/heads/release") is None


def test_a_tag_made_on_origin_since_the_checkout_is_seen(world):
    before = world.land("feat: a feature (#1)")
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    checkout = world.checkout()
    tagged = world.tag_off_main("blueprint--v0.2.0")

    reply = world.publish(bump, before, checkout)

    assert reply["error"] == "tag_elsewhere"
    assert world.ref("refs/tags/blueprint--v0.2.0") == tagged


def test_a_release_branch_deleted_on_origin_since_the_checkout_is_made_again(world):
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    assert world.publish(bump, ZERO)["ok"]
    checkout = world.checkout()
    git(world.origin, "branch", "-D", "release")

    reply = world.publish(bump, ZERO, checkout)

    assert reply["ok"] is True, reply
    assert reply["branch_action"] == "created"
    assert world.ref("refs/heads/release") == bump


def before_the_push(monkeypatch: pytest.MonkeyPatch, act: Callable[[], object]) -> None:
    """Has `act` change origin once publish has fetched and checked everything: the notes are made last."""
    notes = release.release_notes

    def act_first(titles: list[str], previous: str | None, upgrading: str | None) -> str:
        act()
        return notes(titles, previous, upgrading)

    monkeypatch.setattr(release, "release_notes", act_first)


def test_a_tag_made_during_the_run_is_never_moved(world, monkeypatch):
    before = world.land("feat: a feature (#1)")
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    made = []
    before_the_push(monkeypatch, lambda: made.append(world.tag_off_main("blueprint--v0.2.0")))

    reply = world.publish(bump, before)

    assert reply["error"] == "command_failed"
    assert "git push" in reply["message"]
    assert [world.ref("refs/tags/blueprint--v0.2.0")] == made
    assert world.ref("refs/heads/release") is None


def test_a_release_branch_moved_during_the_run_is_never_overwritten(world, monkeypatch):
    first = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    assert world.publish(first, ZERO)["ok"]
    bump = world.land("chore(release): 0.3.0 (#3)", version="0.3.0")
    moved = git(world.origin, "commit-tree", "-p", first, "-m", "moved by hand", f"{first}^{{tree}}")
    before_the_push(monkeypatch, lambda: git(world.origin, "update-ref", "refs/heads/release", moved))

    reply = world.publish(bump, first)

    assert reply["error"] == "command_failed"
    assert "git push" in reply["message"]
    assert world.ref("refs/heads/release") == moved
    assert world.tags() == ["blueprint--v0.2.0"]


def test_the_notes_name_a_merge_and_not_the_commits_it_brings(world):
    git(world.dev, "switch", "-q", "-c", "side")
    git(world.dev, "commit", "-q", "--allow-empty", "-m", "feat: on the side")
    git(world.dev, "switch", "-q", "main")
    git(world.dev, "merge", "-q", "--no-ff", "-m", "fix: the merge (#1)", "side")
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")

    reply = world.publish(bump, ZERO)

    assert "the merge (#1)" in reply["notes"]
    assert "on the side" not in reply["notes"]


def test_a_release_branch_that_diverged_from_main_is_refused_and_nothing_is_pushed(world):
    base = world.land("feat: a feature (#1)")
    side = world.checkout()
    git(side, "switch", "-q", "-c", "release", base)
    git(side, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "not on main")
    git(side, "push", "-q", "origin", "release")
    stray = git(side, "rev-parse", "HEAD")
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")

    reply = world.publish(bump, base)

    assert reply["ok"] is False
    assert reply["error"] == "not_fast_forward"
    assert "protect-release" in reply["hint"]
    assert reply["hint"]
    assert world.ref("refs/heads/release") == stray
    assert world.tags() == []


def test_a_version_that_goes_down_is_refused(world):
    v2 = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    down = world.land("chore: lower it (#3)", version="0.1.9")

    reply = world.publish(down, v2)

    assert reply["ok"] is False
    assert reply["error"] == "version_down"
    assert "0.2.0" in reply["hint"]
    assert world.tags() == []


@pytest.mark.parametrize("version", ["0.2", "v0.2.0", "0.2.0-rc.1", "01.2.0", ""])
def test_a_version_that_is_not_major_minor_patch_is_refused(world, version):
    before = world.land("feat: a feature (#1)")
    bump = world.land("chore(release): x (#2)", version=version)

    reply = world.publish(bump, before)

    assert reply["ok"] is False
    assert reply["error"] == "bad_version"
    assert "0.2.0" in reply["hint"]
    assert world.tags() == []


def test_a_refused_push_writes_neither_the_tag_nor_the_branch(world):
    before = world.land("feat: a feature (#1)")
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    world.refuse_pushes_to("refs/heads/release")

    reply = world.publish(bump, before)

    assert reply["ok"] is False
    assert reply["error"] == "command_failed"
    assert "git push" in reply["message"]
    assert "harmless" in reply["hint"]
    assert world.tags() == []
    assert world.ref("refs/heads/release") is None


def test_a_commit_the_repository_does_not_have_is_refused(world):
    head = world.land("feat: a feature (#1)")
    reply = world.publish("f" * 40, head)
    assert reply["error"] == "usage"
    assert "not a commit" in reply["message"]


@pytest.mark.parametrize(
    "argv",
    [
        ["publish"],
        ["publish", "a" * 40],
        ["publish", "a" * 40, "--before"],
        ["publish", "HEAD", "--before", "a" * 40],
        ["publish", "a" * 40, "--before", "HEAD~1"],
        ["publish", "a" * 40, f"--before={'a' * 40}"],
        ["publish", "a" * 40, "--before", "a" * 40, "extra"],
        ["publish", "--before", "a" * 40, "a" * 40],
        ["notes", "a" * 40],
    ],
)
def test_other_arguments_are_refused(tmp_path, argv):
    reply = execute(argv, tmp_path)
    assert reply["error"] == "usage"
    assert "caliper release publish <commit> --before <sha>" in reply["hint"]
    assert "--level patch|minor|major" in reply["hint"]


def test_a_crash_is_reported_as_internal(world, monkeypatch):
    def crash(*_: object) -> None:
        raise ValueError

    monkeypatch.setattr(release, "publish", crash)
    reply = world.publish("a" * 40, ZERO)
    assert reply["ok"] is False
    assert reply["error"] == "internal"
    assert reply["hint"]


def fake_gh(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A gh on PATH that answers every call with an empty list, and logs its arguments one call a line."""
    bin_dir, log = tmp / "fake-bin", tmp / "gh.log"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print([])\n"
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def run_as_the_workflow(world: World, commit: str, before: str) -> subprocess.CompletedProcess[str]:
    argv = [sys.executable, "-m", "caliper", "release", "publish", commit, "--before", before]
    checkout = world.checkout()
    return subprocess.run(argv, cwd=checkout, capture_output=True, text=True, check=False)


def test_publish_runs_as_the_workflow_runs_it(world, monkeypatch):
    before = world.land("feat: a feature (#1)")
    bump = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    log = fake_gh(world.tmp, monkeypatch)

    proc = run_as_the_workflow(world, bump, before)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout)["tag"] == "blueprint--v0.2.0"
    assert not log.exists()  # a release with no breaking change asks GitHub nothing


def test_in_a_repo_that_releases_nothing_the_workflows_publish_passes_and_does_nothing(world):
    before = world.land("feat: a feature (#1)")
    commit = world.land("chore: a version of the repo's own (#2)", version="0.2.0")
    checkout = world.checkout()
    write_settings(checkout, "")

    assert world.publish(commit, before, checkout) == {"ok": True, "version": None, "changed": False}
    assert world.tags() == []
    assert world.ref("refs/heads/release") is None


def test_publish_refuses_a_bad_settings_file(tmp_path: Path) -> None:
    (tmp_path / ".workbench.toml").write_text("[caliper.repo]\nproject = 7\n")

    reply = execute(["publish", "a" * 40, "--before", "b" * 40], tmp_path)

    assert reply["ok"] is False
    assert reply["error"] == "bad_settings"
    assert reply["field"] == "caliper.repo.owner"


# The release PR: `caliper release prepare [--level patch|minor|major]`


@dataclass
class FakeHub(FakeGitHub, release.GitHub):
    """GitHub as release.py sees it: the fake of `caliper issue`, plus filing issues and opening PRs."""

    issue_bodies: dict[int, str] = field(default_factory=dict)
    fail_pr: int = 0  # how many PRs to refuse before one is opened

    def open_issues(self) -> list[Issue]:
        return [self.issue(n) for n, (state, _) in self.issues.items() if state == "OPEN"]

    def open_prs(self) -> list[tuple[int, str]]:
        return [(p.number, p.title) for p in self.prs if p.state == "OPEN"]

    def create_issue(self, title: str, body: str) -> int:
        n = max([*self.issues, 100]) + 1
        self.calls.append(f"create issue {n}")
        self.issues[n] = ("OPEN", "")
        self.titles[n] = title
        self.issue_bodies[n] = body
        return n

    def create_pr(self, branch: str, title: str, body: str) -> int:
        if self.fail_pr:
            self.fail_pr -= 1
            raise CommandFailedError(["gh", "pr", "create"], "HTTP 502")
        n = max([p.number for p in self.prs] + [*self.issues, 100]) + 1
        self.calls.append(f"create pr {n}")
        closes = re.match(r"Closes #([0-9]+)\.", body)
        head = git(self.origin, "rev-parse", branch)
        self.prs.append(FakePR(n, branch, "OPEN", head, int(closes[1]) if closes else 0, title, body))
        return n


@pytest.fixture
def hub(world: World, monkeypatch: pytest.MonkeyPatch) -> FakeHub:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)  # set when CI runs these tests
    world.land("chore: the CLI", path="plugin/cli/run.py")
    return FakeHub(origin=world.origin)


def user_checkout(world: World) -> Path:
    main = world.tmp / "blueprint"
    if not main.exists():
        git(world.tmp, "clone", "-q", str(world.origin), str(main))
        write_settings(main)
    return main


def prepare(world: World, hub: FakeHub, *argv: str) -> dict:
    return execute(list(argv), user_checkout(world), hub)


def test_in_a_repo_that_releases_nothing_prepare_refuses_and_files_nothing(world, hub):
    write_settings(user_checkout(world), "")

    reply = prepare(world, hub)

    assert reply["error"] == "no_releases"
    assert "[caliper.release]" in reply["hint"]
    assert ".workbench.example.toml" in reply["hint"]
    assert hub.calls == []


def released(world: World, version: str, n: int = 50) -> str:
    sha = world.land(f"chore(release): {version} (#{n})", version=version)
    git(world.origin, "tag", f"blueprint--v{version}", sha)
    return sha


def change_plugin(world: World, title: str) -> str:
    return world.land(title, path=f"plugin/cli/{len(world.tags())}-{abs(hash(title))}.py")


def upgrading(world: World, titles: list[str]) -> list[str]:
    """The arguments a release of the titles needs: the text for who upgrades, when one is breaking."""
    if not any("!:" in title for title in titles):
        return []
    (world.tmp / "upgrading.md").write_text("Read `new`, not `old`.\n")
    return ["--upgrading", str(world.tmp / "upgrading.md")]


def test_a_breaking_release_is_refused_until_it_says_how_to_upgrade(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    change_plugin(world, "refactor(store)!: move the store (#6)")

    refused = prepare(world, hub)

    assert refused["error"] == "no_upgrading"
    assert "refactor(store)!: move the store (#6)" in refused["message"]
    assert "fix: a" not in refused["message"]
    assert "--upgrading <file>" in refused["hint"]
    assert hub.calls == []

    (world.tmp / "blueprint" / "up.md").write_text(
        "### Move the store\n\nThis closes #12.\n\n```\n# once\nmv a b\n```\n"
    )
    reply = prepare(world, hub, "--upgrading", "up.md", "--level", "minor")

    assert reply["ok"] is True, reply
    body = hub.prs[0].body
    text = "### Move the store\n\nThis closes `#12`.\n\n```\n# once\nmv a b\n```"
    assert f"## Upgrading\n\n{text}\n\n## fix" in body
    # What publish will read from the body once it is merged.
    assert release.upgrading_in(body) == text


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        " \n",
        "Do this.\n\n## Then\n\nThat.",
        "# Upgrading\n\nDo this.",
        "```\na\n```\n## b",
        "```sh\nmv a b",
        "<!-- TODO -->",
        b"\xff",
    ],
)
def test_an_upgrading_file_that_cannot_be_the_section_is_refused(world, hub, text):
    released(world, "0.2.0")
    change_plugin(world, "feat!: a (#5)")
    file = world.tmp / "up.md"
    if text is not None:
        file.write_bytes(text if isinstance(text, bytes) else text.encode())

    reply = prepare(world, hub, "--upgrading", str(file))

    assert reply["error"] == "bad_upgrading"
    assert str(file) in reply["message"]
    assert "###" in reply["hint"]
    assert hub.calls == []


@pytest.mark.parametrize(
    "text",
    [
        "```mv a b``` moves it.",
        "- ```sh\n  # once\n  mv a b\n  ```\n- then `c`",
        "````md\n```\n# x\n```\n````",
        "```\n```sh\n# c\n```",
        "~~~\n```\n# c\n~~~",
        "Commit it:\n\n```\ngit commit -m 'fixes #12'\n```\n\nor `fixes #12`.",
        "a\x0cb\u2028c",
    ],
)
def test_the_text_on_upgrading_reaches_the_notes_as_it_was_written(world, hub, text):
    released(world, "0.2.0")
    change_plugin(world, "feat!: a (#5)")
    (world.tmp / "up.md").write_text(text, encoding="utf-8")

    reply = prepare(world, hub, "--upgrading", str(world.tmp / "up.md"))

    assert reply["ok"] is True, reply
    assert release.upgrading_in(hub.prs[0].body.replace("\n", "\r\n")) == text


def test_a_text_on_upgrading_is_refused_when_nothing_breaks(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    (world.tmp / "up.md").write_text("Nothing.")

    reply = prepare(world, hub, "--upgrading", str(world.tmp / "up.md"))

    assert reply["error"] == "bad_upgrading"
    assert "without `--upgrading`" in reply["hint"]
    assert hub.calls == []


def test_the_first_release_needs_a_level_and_the_hint_says_so(world, hub):
    world.land("feat(unit): create units (#92)")

    reply = prepare(world, hub)

    assert reply["ok"] is False
    assert reply["error"] == "level_needed"
    assert "no release yet" in reply["message"]
    assert "--level" in reply["hint"]
    assert "first release" in reply["hint"]
    assert hub.calls == []


def test_a_breaking_title_before_the_first_release_asks_for_no_text_on_upgrading(world, hub):
    change_plugin(world, "feat!: start over (#5)")

    reply = prepare(world, hub, "--level", "minor")

    assert reply["ok"] is True, reply
    assert "## Upgrading" not in hub.prs[0].body


def test_the_first_release_with_a_level_files_the_issue_starts_it_and_opens_the_draft_pr(world, hub):
    world.land("feat(unit): create units (#92)")
    world.land("Contract rule C5 (#72)")

    reply = prepare(world, hub, "--level", "minor")

    assert reply["ok"] is True, reply
    n = reply["issue"]
    branch = f"{n}-release-0-2-0"
    worktree = world.tmp / "blueprint-worktrees" / f"blueprint-{branch}"
    assert reply == {
        "ok": True,
        "version": "0.2.0",
        "from": "0.1.0",
        "level": "minor",
        "computed": None,
        "previous_tag": None,
        "issue": n,
        "branch": branch,
        "worktree": str(worktree),
        "pr": reply["pr"],
        "resumed": False,
    }
    # The chore issue, started as `caliper issue start` does.
    assert hub.titles[n] == "Release 0.2.0"
    assert hub.issue_bodies[n].startswith("### What and why\n\nRelease 0.2.0 of blueprint, from 0.1.0: a minor step")
    assert hub.calls == [f"create issue {n}", f"develop {n} {branch}", f"create pr {reply['pr']}"]
    assert hub.status == {n: "In Progress"}
    assert '"session": "s-1"' in hub.bodies(n)[0]
    assert git(worktree, "branch", "--show-current") == branch
    # One commit on the branch, pushed, that changes the version line alone.
    assert git(world.origin, "log", "--format=%s", f"main..{branch}").splitlines() == ["chore(release): 0.2.0"]
    diff = git(world.origin, "diff", "--unified=0", "main", branch)
    assert [line for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in {"+++", "---"}] == [
        '-  "version": "0.1.0"',
        '+  "version": "0.2.0"',
    ]
    # The draft PR, linked to the issue, listing the changes.
    [pr] = hub.prs
    assert (pr.number, pr.branch, pr.title, pr.closes) == (reply["pr"], branch, "chore(release): 0.2.0", n)
    assert pr.body.startswith(f"Closes #{n}.\n\nRelease 0.2.0 of blueprint, from 0.1.0: a minor step, chosen with")
    assert "blueprint--v0.2.0" in pr.body
    assert "## feat\n\n- unit: create units (#92)" in pr.body
    assert "## other\n\n- Contract rule C5 (#72)" in pr.body


@pytest.mark.parametrize(
    ("titles", "version", "computed"),
    [
        (["fix: refuse an empty name (#5)"], "0.2.1", "patch"),
        (["fix: a (#5)", "feat: b (#6)", "fix: c (#7)"], "0.3.0", "minor"),
        (["feat(cli)!: drop a field (#5)"], "0.3.0", "minor"),
        (["fix: a (#5)", "refactor!: move the store (#6)"], "0.3.0", "minor"),
        (["fix: a (#5)", "docs: b (#6)", "Free text (#7)", "Merge branch 'main' into 5-a"], "0.2.1", "patch"),
    ],
)
def test_the_step_before_1_0_0(world, hub, titles, version, computed):
    released(world, "0.2.0")
    for title in titles:
        change_plugin(world, title)

    reply = prepare(world, hub, *upgrading(world, titles))

    assert reply["ok"] is True, reply
    assert (reply["version"], reply["computed"], reply["level"]) == (version, computed, computed)
    assert reply["previous_tag"] == "blueprint--v0.2.0"
    assert f"a {computed} step, as the titles since blueprint--v0.2.0 give it" in hub.prs[0].body


@pytest.mark.parametrize(
    ("titles", "version", "computed"),
    [
        (["fix: a (#5)"], "1.0.1", "patch"),
        (["fix: a (#5)", "feat: b (#6)"], "1.1.0", "minor"),
        (["feat!: drop a field (#5)", "fix: a (#6)"], "2.0.0", "major"),
        (["fix(cli)!: a reply that changes shape (#5)"], "2.0.0", "major"),
    ],
)
def test_the_step_from_1_0_0(world, hub, titles, version, computed):
    released(world, "1.0.0")
    for title in titles:
        change_plugin(world, title)

    reply = prepare(world, hub, *upgrading(world, titles))

    assert (reply["version"], reply["computed"]) == (version, computed), reply


@pytest.mark.parametrize(("level", "version"), [("patch", "0.2.1"), ("minor", "0.3.0"), ("major", "1.0.0")])
def test_the_level_overrides_the_step_the_titles_give(world, hub, level, version):
    released(world, "0.2.0")
    change_plugin(world, "feat: a command (#5)")

    reply = prepare(world, hub, "--level", level)

    assert reply["ok"] is True, reply
    assert (reply["version"], reply["computed"], reply["level"]) == (version, "minor", level)
    how = (
        "as the titles since blueprint--v0.2.0 give it"
        if level == "minor"
        else "chosen with `--level` (the titles give minor)"
    )
    assert f"a {level} step, {how}" in hub.prs[0].body


def test_the_last_release_is_the_highest_of_several_and_a_minor_step_starts_its_patches_at_0(world, hub):
    released(world, "0.9.0")
    change_plugin(world, "feat: a (#5)")
    released(world, "0.10.1")
    change_plugin(world, "feat: b (#6)")

    reply = prepare(world, hub)

    assert (reply["previous_tag"], reply["version"]) == ("blueprint--v0.10.1", "0.11.0"), reply
    assert "a (#5)" not in hub.prs[0].body


def test_a_level_given_before_the_text_on_upgrading_is_the_step(world, hub):
    released(world, "0.2.1")
    change_plugin(world, "feat!: a (#5)")

    reply = prepare(world, hub, "--level", "major", *upgrading(world, ["feat!: a"]))

    assert reply["version"] == "1.0.0", reply


def test_a_release_of_refactors_alone_needs_a_level(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "refactor(store): one file per unit (#5)")

    reply = prepare(world, hub)
    assert reply["error"] == "level_needed"
    assert "since blueprint--v0.2.0" in reply["message"]
    assert "--level" in reply["hint"]
    assert hub.calls == []

    reply = prepare(world, hub, "--level", "patch")
    assert (reply["version"], reply["computed"]) == ("0.2.1", None), reply


def test_a_run_outside_a_claude_code_session_is_refused_before_it_files_the_issue(world, hub, monkeypatch):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")

    reply = prepare(world, hub)

    assert reply["error"] == "no_session"
    assert reply["hint"]
    assert hub.calls == []


def test_nothing_changed_under_the_paths_is_refused_whatever_the_level(world, hub):
    released(world, "0.2.0")
    world.land("feat: a script (#5)", path="scripts/x.py")
    world.land("docs: a page (#6)", path="notes/x.md")

    for argv in ([], ["--level", "patch"]):
        reply = prepare(world, hub, *argv)
        assert reply["error"] == "nothing_to_release", reply
        assert "blueprint--v0.2.0" in reply["message"]
        assert reply["hint"]
    assert hub.calls == []


def test_an_open_release_pr_is_refused(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    hub.prs.append(FakePR(60, "60-release-0-2-1", "OPEN", "0" * 40, 60, "chore(release): 0.2.1"))
    hub.prs.append(FakePR(61, "61-other", "OPEN", "0" * 40, 61, "chore(releases): 0.2.1"))

    reply = prepare(world, hub)

    assert reply["error"] == "release_pr_open"
    assert "#60" in reply["message"]
    assert "#61" not in reply["message"]
    assert reply["hint"]
    assert hub.calls == []


def test_a_second_run_is_refused_while_the_first_ones_pr_is_open(world, hub):
    change_plugin(world, "feat: a (#5)")
    first = prepare(world, hub, "--level", "minor")
    assert first["ok"] is True, first
    calls = list(hub.calls)

    again = prepare(world, hub, "--level", "minor")

    assert again["error"] == "release_pr_open"
    assert f"#{first['pr']}" in again["message"]
    assert hub.calls == calls


def test_a_run_that_stopped_before_its_pr_is_finished_by_the_next_run(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    hub.fail_pr = 1

    failed = prepare(world, hub)
    assert failed["error"] == "command_failed"
    assert "HTTP 502" in failed["message"]
    assert "again finishes" in failed["hint"]

    reply = prepare(world, hub)

    assert reply["ok"] is True, reply
    assert reply["resumed"] is True
    n = reply["issue"]
    assert [t for t in hub.titles.values() if t.startswith("Release")] == ["Release 0.2.1"]
    assert hub.calls == [f"create issue {n}", f"develop {n} {n}-release-0-2-1", f"create pr {reply['pr']}"]
    assert git(world.origin, "log", "--format=%s", f"main..{n}-release-0-2-1").splitlines() == ["chore(release): 0.2.1"]
    assert len(hub.bodies(n)) == 1  # one claim


def test_an_interrupted_run_says_that_the_next_run_finishes_it(world, hub, monkeypatch):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")

    def stop(*_: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as interrupted:
        interrupted.setattr(FakeHub, "set_status", stop)
        failed = prepare(world, hub)

    assert failed["error"] == "interrupted"
    assert "again finishes" in failed["hint"]
    assert prepare(world, hub)["resumed"] is True


def test_a_run_that_stopped_inside_start_is_finished_by_the_next_run(world, hub, monkeypatch):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    set_status = FakeHub.set_status

    def down(self: FakeHub, n: int, status: str) -> None:
        raise CommandFailedError(["gh", "project", "item-edit"], "HTTP 502")

    monkeypatch.setattr(FakeHub, "set_status", down)
    failed = prepare(world, hub)
    assert failed["error"] == "command_failed"
    assert "again finishes" in failed["hint"]
    monkeypatch.setattr(FakeHub, "set_status", set_status)

    reply = prepare(world, hub)

    assert reply["ok"] is True, reply
    assert hub.status == {reply["issue"]: "In Progress"}
    assert git(world.origin, "log", "--format=%s", f"main..{reply['branch']}").splitlines() == ["chore(release): 0.2.1"]


# owner.name fails on its first call, before or after doing its work.
def stop_once(monkeypatch: pytest.MonkeyPatch, owner: type, name: str, *, before: bool = True) -> None:
    real = getattr(owner, name)
    calls = []

    def once(self: object, *args: object) -> object:
        calls.append(args)
        if len(calls) > 1:
            return real(self, *args)
        if not before:
            real(self, *args)
        raise CommandFailedError([name], "HTTP 502")

    monkeypatch.setattr(owner, name, once)


def stop_at_worktree_add(monkeypatch: pytest.MonkeyPatch) -> None:
    real = worktrees.Repo.git
    stopped = []

    def git_(self: worktrees.Repo, *args: str) -> str:
        if args[:2] == ("worktree", "add") and not stopped:
            stopped.append(args)
            raise CommandFailedError(["git", *args], "fatal: could not create the worktree")
        return real(self, *args)

    monkeypatch.setattr(worktrees.Repo, "git", git_)


@pytest.mark.parametrize(
    "point",
    [
        "before develop",  # the issue is filed, no branch yet
        "after develop",  # the branch is on GitHub, not fetched
        "at worktree add",  # the branch is fetched, no worktree
        "before the claim",  # the worktree is there, no claim yet
    ],
)
def test_a_run_stopped_while_starting_its_issue_is_finished_by_the_next_run(world, hub, monkeypatch, point):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    with monkeypatch.context() as m:
        if point == "before develop":
            stop_once(m, FakeHub, "develop")
        elif point == "after develop":
            stop_once(m, FakeHub, "develop", before=False)
        elif point == "at worktree add":
            stop_at_worktree_add(m)
        else:
            stop_once(m, FakeHub, "add_comment")
        failed = prepare(world, hub)
    assert failed["error"] == "command_failed", failed

    reply = prepare(world, hub)

    assert reply["ok"] is True, reply
    n = reply["issue"]
    assert [t for t in hub.titles.values() if t.startswith("Release")] == ["Release 0.2.1"]
    assert (
        git(world.origin, "for-each-ref", "--format=%(refname:lstrip=2)", f"refs/heads/{n}-*") == f"{n}-release-0-2-1"
    )
    assert git(world.origin, "log", "--format=%s", f"main..{n}-release-0-2-1").splitlines() == ["chore(release): 0.2.1"]
    assert [(p.number, p.closes) for p in hub.prs] == [(reply["pr"], n)]
    assert len(hub.bodies(n)) == 1  # one claim
    assert '"session": "s-1"' in hub.bodies(n)[0]
    assert hub.status == {n: "In Progress"}
    worktree = Path(reply["worktree"])
    assert git(worktree, "branch", "--show-current") == f"{n}-release-0-2-1"
    assert git(worktree, "config", "core.hooksPath") == ".githooks"


def test_a_stopped_run_whose_worktree_path_is_taken_is_refused(world, hub, monkeypatch):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    with monkeypatch.context() as m:
        stop_at_worktree_add(m)
        assert prepare(world, hub)["error"] == "command_failed"
    [n] = [n for n, t in hub.titles.items() if t == "Release 0.2.1"]
    (world.tmp / "blueprint-worktrees" / f"blueprint-{n}-release-0-2-1").mkdir(parents=True)

    reply = prepare(world, hub)

    assert reply["error"] == "path_exists"
    assert reply["hint"]
    assert hub.prs == []


def test_a_stopped_run_held_by_another_session_is_refused(world, hub, monkeypatch):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    hub.fail_pr = 1
    assert prepare(world, hub)["error"] == "command_failed"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-2")

    reply = prepare(world, hub)

    assert reply["error"] == "claimed"
    assert "s-1" in reply["message"]
    assert "caliper issue claim" in reply["hint"]
    assert hub.prs == []


def test_a_stopped_run_whose_worktree_has_changes_is_refused(world, hub, monkeypatch):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")

    def down(self: FakeHub, n: int, status: str) -> None:
        raise CommandFailedError(["gh", "project", "item-edit"], "HTTP 502")

    # A context of its own: undoing the test's monkeypatch would also undo what the hub fixture set.
    with monkeypatch.context() as broken:
        broken.setattr(FakeHub, "set_status", down)
        failed = prepare(world, hub)
    assert failed["error"] == "command_failed"
    [n] = [n for n, t in hub.titles.items() if t == "Release 0.2.1"]
    worktree = world.tmp / "blueprint-worktrees" / f"blueprint-{n}-release-0-2-1"
    (worktree / "stray.txt").write_text("left behind\n")

    reply = prepare(world, hub)

    assert reply["error"] == "dirty_worktree"
    assert str(worktree) in reply["message"]
    assert reply["hint"]
    assert hub.prs == []


def test_an_open_release_issue_for_another_version_is_refused(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    hub.issues[70] = ("OPEN", "")
    hub.titles[70] = "Release 0.3.0"

    reply = prepare(world, hub)

    assert reply["error"] == "release_issue_open"
    assert "#70 (Release 0.3.0)" in reply["message"]
    assert "--level" in reply["hint"]
    assert "not planned" in reply["hint"]
    assert hub.calls == []


def test_a_version_merged_but_not_published_is_refused(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    world.land("chore(release): 0.2.1 (#6)", version="0.2.1")  # its job release did not tag it

    reply = prepare(world, hub)

    assert reply["error"] == "unreleased_version"
    assert "chore(release): 0.2.1 (#6)" in reply["message"]
    assert "blueprint--v0.2.1" in reply["message"]
    assert "tests.yml" in reply["hint"]
    # The two ways out: rerun the tests, or skip the version.
    assert "`gh run rerun <id> --failed`" in reply["hint"]
    assert "`chore(release): <next version>`" in reply["hint"]
    assert hub.calls == []


def test_a_version_not_published_is_found_after_a_later_change_of_its_file(world, hub):
    released(world, "0.2.0")
    world.land("chore(release): 0.2.1 (#6)", version="0.2.1")  # its job release did not tag it
    world.land("fix(plugin): a new description (#7)", description="a new description")

    reply = prepare(world, hub)

    assert reply["error"] == "unreleased_version", reply
    assert "chore(release): 0.2.1 (#6)" in reply["message"]


def test_a_first_release_merged_but_not_published_is_refused(world, hub):
    change_plugin(world, "feat: a (#5)")
    world.land("chore(release): 0.2.0 (#6)", version="0.2.0")  # its job release failed: no tag at all
    change_plugin(world, "fix: b (#7)")

    reply = prepare(world, hub, "--level", "minor")

    assert reply["error"] == "unreleased_version"
    assert "chore(release): 0.2.0 (#6)" in reply["message"]
    assert "blueprint--v0.2.0" in reply["message"]
    assert "tests.yml" in reply["hint"]
    assert hub.calls == []


def test_a_version_set_by_an_ordinary_commit_with_no_tag_is_never_released(world, hub):
    # A later commit that touches the manifest but keeps the version did not set it.
    world.land("docs(plugin): a new description", description="a new description")
    change_plugin(world, "feat: a (#5)")

    reply = prepare(world, hub, "--level", "minor")

    assert (reply["ok"], reply["version"]) == (True, "0.2.0"), reply


def test_a_tag_off_main_for_the_next_version_is_refused(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    side = world.checkout()
    git(side, "switch", "-q", "-c", "side")
    git(side, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "not on main")
    git(side, "push", "-q", "origin", "side")
    git(world.origin, "tag", "blueprint--v0.2.1", "side")

    reply = prepare(world, hub)

    assert reply["error"] == "tag_exists"
    assert "blueprint--v0.2.1" in reply["message"]
    assert "--level" in reply["hint"]
    assert hub.calls == []


def test_a_tag_made_on_origin_since_the_last_fetch_is_seen(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    user_checkout(world)
    world.tag_off_main("blueprint--v0.2.1")

    assert prepare(world, hub)["error"] == "tag_exists"
    assert hub.calls == []


def test_what_landed_on_main_since_the_last_fetch_is_released(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: a (#5)")
    user_checkout(world)
    change_plugin(world, "feat: b (#6)")

    assert prepare(world, hub)["version"] == "0.3.0"


@pytest.mark.parametrize("version", ["0.2", "v0.2.0"])
def test_a_version_on_main_that_is_not_major_minor_patch_is_refused(world, hub, version):
    world.land("chore: a broken version (#5)", version=version)

    reply = prepare(world, hub, "--level", "patch")

    assert reply["error"] == "bad_version"
    assert "chore(release)" in reply["hint"]
    assert hub.calls == []


def test_a_run_in_a_github_workflow_is_refused(world, hub, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    reply = prepare(world, hub, "--level", "patch")

    assert reply["error"] == "in_workflow"
    assert "user's machine" in reply["hint"]
    assert hub.calls == []


def test_a_closing_keyword_in_a_title_does_not_close_that_issue(world, hub):
    released(world, "0.2.0")
    change_plugin(world, "fix: closes #12 when the store is empty (#5)")
    change_plugin(world, "fix(cli): Resolves: dima-lurie/other#3 too (#6)")
    change_plugin(world, "fix: b fixes https://github.com/o/r/issues/9 (#7)")

    reply = prepare(world, hub)

    body = hub.prs[0].body
    assert reply["ok"] is True, reply
    assert "closes `#12` when" in body
    assert "Resolves: `dima-lurie/other#3` too" in body
    assert "fixes `https://github.com/o/r/issues/9`" in body
    assert re.findall(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+[\w./-]*#\d+", body) == [
        f"Closes #{reply['issue']}"
    ]


@pytest.mark.parametrize(
    "argv",
    [
        ["--level"],
        ["--level", "huge"],
        ["--level", "Minor"],
        ["--level=minor"],
        ["--level", "minor", "--level", "patch"],
        ["--level", "minor", "extra"],
        ["extra"],
        ["-l", "minor"],
        ["--lev", "minor"],
        ["--upgrading"],
        ["--upgrading", "a.md", "--level", "huge"],
    ],
)
def test_other_arguments_of_the_release_pr_are_refused(world, hub, argv):
    reply = prepare(world, hub, *argv)
    assert reply["error"] == "usage"
    assert "--level patch|minor|major" in reply["hint"]
    assert hub.calls == []


# The version file and the project as [caliper.release] names them.

TOML_RELEASE = (
    '[caliper.release]\nname = "lib"\npaths = ["src"]\nversion = { file = "pyproject.toml", key = "project.version" }\n'
)
PYPROJECT = '# the package\n[project]\nname = "lib"  # its name on PyPI\nversion = "0.1.0"\n\n[tool.x]\ny = 1\n'


@pytest.fixture
def toml_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """A Python package: its version in pyproject.toml, its project in src/, released as `lib`."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    w = new_world(tmp_path)
    (w.dev / "pyproject.toml").write_text(PYPROJECT)
    w.land("Start", path="src/lib.py")
    return w


def toml_checkout(world: World) -> Path:
    main = world.tmp / "lib"
    if not main.exists():
        git(world.tmp, "clone", "-q", str(world.origin), str(main))
        write_settings(main, TOML_RELEASE)
    return main


def test_a_release_of_a_toml_version_keeps_the_files_comments_and_layout(toml_world):
    hub = FakeHub(origin=toml_world.origin)
    toml_world.land("feat: a function (#2)", path="src/more.py")

    reply = execute(["--level", "minor"], toml_checkout(toml_world), hub)

    assert reply["ok"] is True, reply
    branch = reply["branch"]
    assert git(toml_world.origin, "show", f"{branch}:pyproject.toml") == PYPROJECT.replace("0.1.0", "0.2.0").strip()
    assert hub.issue_bodies[reply["issue"]].startswith("### What and why\n\nRelease 0.2.0 of lib, from 0.1.0")
    assert "`lib--v0.2.0`" in hub.prs[0].body


def test_a_release_of_a_uv_project_moves_its_lock_with_the_version(toml_world):
    hub = FakeHub(origin=toml_world.origin)
    (toml_world.dev / "pyproject.toml").write_text(
        PYPROJECT.replace("[tool.x]", 'requires-python = ">=3.12"\n\n[tool.x]')
    )
    subprocess.run(["uv", "lock", "--quiet"], cwd=toml_world.dev, check=True)
    toml_world.land("feat: a function (#2)", path="src/more.py")

    reply = execute(["--level", "minor"], toml_checkout(toml_world), hub)

    assert reply["ok"] is True, reply
    lock = git(toml_world.origin, "show", f"{reply['branch']}:uv.lock")
    assert 'name = "lib"\nversion = "0.2.0"' in lock
    assert git(toml_world.origin, "log", "-1", "--format=%s", reply["branch"]) == "chore(release): 0.2.0"


def test_a_change_outside_the_paths_is_nothing_to_release(toml_world):
    hub = FakeHub(origin=toml_world.origin)
    git(toml_world.origin, "tag", "lib--v0.1.0", toml_world.land("chore(release): 0.1.0 (#1)", path="src/x.py"))
    toml_world.land("feat: a script (#2)", path="plugin/x.py")

    reply = execute(["--level", "patch"], toml_checkout(toml_world), hub)

    assert reply["error"] == "nothing_to_release"
    assert "under src" in reply["message"]


def test_a_first_release_with_nothing_under_the_paths_is_refused(toml_world):
    hub = FakeHub(origin=toml_world.origin)
    checkout = toml_checkout(toml_world)
    write_settings(checkout, TOML_RELEASE.replace('"src"', '"lib"'))

    reply = execute(["--level", "minor"], checkout, hub)

    assert reply["error"] == "nothing_to_release", reply
    assert "Nothing under lib is on main" in reply["message"]


def test_publish_reads_a_toml_version_and_tags_with_the_name(toml_world):
    before = toml_world.land("feat: a function (#2)", path="src/more.py")
    (toml_world.dev / "pyproject.toml").write_text(PYPROJECT.replace("0.1.0", "0.2.0"))
    bump = toml_world.land("chore(release): 0.2.0 (#3)", path="src/more.py")
    checkout = toml_world.checkout()
    write_settings(checkout, TOML_RELEASE)

    reply = execute(["publish", bump, "--before", before], checkout, toml_world.gh)

    assert reply["ok"] is True, reply
    assert (reply["tag"], reply["title"]) == ("lib--v0.2.0", "lib 0.2.0")
    assert toml_world.ref("refs/tags/lib--v0.2.0") == bump


@pytest.mark.parametrize(
    "text",
    [
        '{"name":"blueprint","version":"0.1.0"}\n',
        '{\n    "name": "blueprint",\n    "keywords": ["a", "b"],\n    "version" : "0.1.0"\n}\n',
        '{"min": "0.1.0", "version": "0.1.0", "about": "since \\"0.1.0\\""}\n',  # the same text elsewhere
    ],
)
def test_a_release_changes_the_version_alone_however_the_file_is_laid_out(world, hub, text):
    (world.dev / MANIFEST).write_text(text)
    world.land("chore: lay it out (#5)", path="plugin/x.py")

    reply = prepare(world, hub, "--level", "patch")

    assert reply["ok"] is True, reply
    shown = git(world.origin, "show", f"{reply['branch']}:{MANIFEST}")
    before, _, after = text.strip().rpartition('"version"')
    assert shown == before + '"version"' + after.replace("0.1.0", "0.1.1", 1)


def test_a_version_that_is_not_written_plainly_is_refused_before_anything_is_written(world, hub):
    (world.dev / MANIFEST).write_text('{"version": "\\u0030.1.0"}\n')
    world.land("chore: escape it (#5)", path="plugin/x.py")

    reply = prepare(world, hub, "--level", "patch")

    assert reply["error"] == "version_rewrite", reply
    assert MANIFEST in reply["message"]
    assert hub.calls == []


def test_the_release_issue_is_filed_on_the_board_by_its_own_title(monkeypatch):
    calls: list[list[str]] = []

    def gh(self: release.GitHub, *args: str, stdin: str | None = None) -> str:
        calls.append(list(args))
        return '{"title": "The board"}' if stdin is None else "https://github.com/o/r/issues/12\n"

    monkeypatch.setattr(release.GitHub, "_gh", gh)
    hub = release.GitHub(Path(), release.settings.RepoSettings("octocat", 7))

    assert hub.create_issue("Release 0.2.0", "body") == 12
    assert calls[0] == ["project", "view", "7", "--owner", "octocat", "--format", "json"]
    assert calls[1][calls[1].index("--project") + 1] == "The board"


def test_the_release_issue_is_a_chore_with_the_headings_of_its_form(world, hub, monkeypatch):
    calls: list[tuple[str, ...]] = []

    def gh(self: release.GitHub, *args: str, stdin: str | None = None) -> str:
        calls.append(args)
        return '{"title": "The board"}' if stdin is None else "https://github.com/o/r/issues/12\n"

    monkeypatch.setattr(release.GitHub, "_gh", gh)
    release.GitHub(Path(), release.settings.RepoSettings("octocat", 7)).create_issue("Release 0.2.0", "body")
    assert calls[1][calls[1].index("--label") + 1] == "chore"

    world.land("feat(unit): create units (#92)")
    n = prepare(world, hub, "--level", "minor")["issue"]
    assert headings(hub.issue_bodies[n]) == form_headings("chore.yml")


def test_a_release_is_filed_as_a_chore_and_its_pr_opened_as_a_draft_into_main(monkeypatch):
    calls: list[tuple[str, str | None]] = []

    def gh(self: release.GitHub, *args: str, stdin: str | None = None) -> str:
        calls.append((" ".join(args), stdin))
        return '{"title": "The board"}' if args[0] == "project" else "https://github.com/o/r/pull/13\n"

    monkeypatch.setattr(release.GitHub, "_gh", gh)
    hub = release.GitHub(Path(), release.settings.RepoSettings("octocat", 7))

    hub.create_issue("Release 0.2.0", "Why.")
    assert hub.create_pr("12-release-0-2-0", "chore(release): 0.2.0", "Closes #12.") == 13

    assert calls[1:] == [
        ("issue create --title Release 0.2.0 --label chore --project The board --body-file -", "Why."),
        (
            "pr create --draft --base main --head 12-release-0-2-0 --title chore(release): 0.2.0 --body-file -",
            "Closes #12.",
        ),
    ]


def release_job() -> str:
    """The job that releases, the last of tests.yml."""
    _, _, job = (FILES / "workflows" / "tests.yml").read_text().partition("\n  release:\n")
    return job


def test_a_release_is_made_only_after_the_tests_of_a_push_to_main():
    job = release_job()

    assert job.startswith("    needs: tests\n    if: github.event_name == 'push' && github.ref == 'refs/heads/main'\n")
    assert 'caliper release publish "$AFTER" --before "$BEFORE"' in job
    assert "\n      BEFORE: ${{ github.event.before }}\n      AFTER: ${{ github.event.after }}\n" in job
    assert "\n        shell: bash" in job  # which sets pipefail, so a refusal piped through tee fails the step


def create_the_github_release(world: World, monkeypatch: pytest.MonkeyPatch, reply: dict) -> list[list[str]]:
    """Run the job's last step on what publish replied, where no such release exists; the calls of gh."""
    log = support.fake_gh(world.tmp, monkeypatch, {"release create": ""})
    (world.tmp / "release.json").write_text(json.dumps(reply))
    monkeypatch.setenv("RUNNER_TEMP", str(world.tmp))
    script = support.step_script("tests.yml", "create the GitHub release")
    argv = ["bash", "-eo", "pipefail", "-c", script]
    proc = subprocess.run(argv, input="", check=False, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return [json.loads(line)[0] for line in log.read_text().splitlines()] if log.exists() else []


needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="the step reads the reply with jq")


@needs_jq
@pytest.mark.parametrize(("version", "flags"), [("0.2.0", ["--prerelease", "--latest=false"]), ("1.0.0", [])])
def test_the_job_creates_the_github_release_with_the_notes_and_the_flags_publish_gives(
    world, monkeypatch, version, flags
):
    reply = world.publish(world.land(f"chore(release): {version} (#2)", version=version), ZERO)

    calls = create_the_github_release(world, monkeypatch, reply)

    tag, notes = f"blueprint--v{version}", world.tmp / "notes.md"
    made = ["release", "create", tag, "--verify-tag", "--title", f"blueprint {version}", "--notes-file", str(notes)]
    assert calls[-1] == [*made, *flags]
    assert notes.read_text() == f"{reply['notes']}\n"


@needs_jq
def test_the_job_passes_and_creates_no_github_release_when_publish_finds_nothing_changed(world, monkeypatch):
    before = world.land("feat: a feature (#1)")
    checkout = world.checkout()
    write_settings(checkout, "")  # it releases nothing
    reply = world.publish(world.land("fix: b (#2)"), before, checkout)

    assert create_the_github_release(world, monkeypatch, reply) == []


def test_the_job_hands_the_step_that_makes_the_github_release_what_publish_replied(world, monkeypatch):
    before = world.land("feat: a feature (#1)")
    commit = world.land("chore(release): 0.2.0 (#2)", version="0.2.0")
    monkeypatch.setenv("PATH", support.caliper_on_path(world.tmp / "bin"))
    for name, value in (("RUNNER_TEMP", str(world.tmp)), ("BEFORE", before), ("AFTER", commit)):
        monkeypatch.setenv(name, value)
    _, _, step = release_job().partition("      - name: check, tag, fast-forward release\n")
    found = re.search(r"^        run: (.*)$", step, re.MULTILINE)
    assert found

    argv = ["bash", "-eo", "pipefail", "-c", found[1]]
    proc = subprocess.run(argv, cwd=world.checkout(), check=False, capture_output=True, text=True)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads((world.tmp / "release.json").read_text())["tag"] == "blueprint--v0.2.0"
    assert "reply=$RUNNER_TEMP/release.json\n" in support.step_script("tests.yml", "create the GitHub release")


def test_the_step_that_publishes_has_a_token_to_read_the_release_pr_with():
    # Only a breaking release reads the PR, so a lost token would show on the first of those alone.
    _, _, step = release_job().partition("      - name: check, tag, fast-forward release\n")
    assert step.startswith("        env:\n          GH_TOKEN: ${{ github.token }}\n        run: ")


def test_the_release_job_may_read_the_release_pr():
    # Without it GitHub hides a private repo's PR, and publish would find no section Upgrading.
    assert "\n      pull-requests: read" in release_job()


def test_the_release_job_may_push_has_all_of_mains_history_and_lets_gh_create_the_release():
    head, _, step = release_job().partition("      - name: create the GitHub release\n")

    assert "\n    permissions:\n      contents: write\n" in head
    assert re.search(r"\n      - uses: actions/checkout@.*\n        with:\n          fetch-depth: 0 ", head)
    assert step.startswith("        env:\n          GH_TOKEN: ${{ github.token }}\n        run: ")


def test_a_toml_version_whose_old_value_comes_earlier_on_its_line_is_told_from_it(toml_world):
    (toml_world.dev / "pyproject.toml").write_text("project = { min = '0.1.0', version = '0.1.0' }  # not \"0.1.0\"\n")
    toml_world.land("chore: an inline table (#2)", path="src/more.py")
    hub = FakeHub(origin=toml_world.origin)

    reply = execute(["--level", "patch"], toml_checkout(toml_world), hub)

    assert reply["ok"] is True, reply
    shown = git(toml_world.origin, "show", f"{reply['branch']}:pyproject.toml")
    assert shown == "project = { min = '0.1.0', version = '0.1.1' }  # not \"0.1.0\""


def test_a_release_keeps_the_line_endings_and_takes_a_file_that_holds_a_nan(toml_world):
    text = PYPROJECT.replace("[tool.x]", "[tool.y]\nz = nan\n\n[tool.x]").replace("\n", "\r\n")
    (toml_world.dev / "pyproject.toml").write_bytes(text.encode())
    toml_world.land("feat: a function (#2)", path="src/more.py")
    hub = FakeHub(origin=toml_world.origin)

    reply = execute(["--level", "minor"], toml_checkout(toml_world), hub)

    assert reply["ok"] is True, reply
    written = (Path(reply["worktree"]) / "pyproject.toml").read_bytes()
    assert written == text.replace("0.1.0", "0.2.0").encode()


def test_every_name_the_settings_take_is_a_tag_git_takes():
    for name in ("a", "a.b", "a-b_c", "A9", "x.lock"):
        found = release.commits.parse_release(
            {"name": name, "paths": ["p"], "version": {"file": "p/v.json", "key": "version"}}
        )
        ref = f"refs/tags/{found.tag_prefix}1.2.3"
        assert subprocess.run(["git", "check-ref-format", ref], check=False).returncode == 0, ref
