from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.support import isolate_git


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
