from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.support import FakeGitHub, World, copy_repos, git, isolate_git


@pytest.fixture
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_git(monkeypatch, tmp_path / "gitconfig")


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """An empty folder for the repos a file's tests start from: built once, then copied for each test (copy_repos)."""
    folder = tmp_path_factory.mktemp("template")
    with pytest.MonkeyPatch.context() as monkeypatch:
        isolate_git(monkeypatch, tmp_path_factory.mktemp("config") / "gitconfig")
        yield folder


@pytest.fixture
def isolated_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty Claude Code folder: no session runs, and none has a transcript, unless a test writes one."""
    folder = tmp_path / "claude"
    (folder / "sessions").mkdir(parents=True)
    (folder / "projects").mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder))
    return folder


@pytest.fixture(scope="module")
def repos(template: Path) -> Path:
    """GitHub's repo, the user's checkout, and the clone GitHub merges in."""
    origin, main = template / "origin.git", template / "blueprint"
    git(template, "init", "-q", "--bare", "-b", "main", str(origin))
    git(template, "clone", "-q", str(origin), str(main))
    (main / "README").write_text("blueprint\n")
    git(main, "add", "README")
    git(main, "commit", "-q", "-m", "init")
    git(main, "push", "-q", "origin", "main")
    git(template, "clone", "-q", str(origin), str(template / "hub"))
    return template


@pytest.fixture
def world(repos: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    copy_repos(repos, tmp_path)
    origin, main = tmp_path / "origin.git", tmp_path / "blueprint"
    gh = FakeGitHub(origin=origin, issues={7: ("OPEN", ""), 8: ("OPEN", "")})
    return World(main, origin, tmp_path / "hub", gh)
