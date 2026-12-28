import json
import shutil
from pathlib import Path

import pytest

from caliper import cli
from caliper.core import contract
from caliper.core.contract import execute
from tests.support import git, write_settings


def shipped() -> Path:
    return Path(contract.__file__).parents[1] / "files"


def test_write_fills_a_new_folder_with_the_index_and_the_contracts_as_shipped(tmp_path: Path) -> None:
    folder = tmp_path / "cache" / "caliper--v1.2.3"

    result = execute(["write", str(folder)], tmp_path, "1.2.3")

    assert result == {"ok": True, "version": "1.2.3", "folder": str(folder), "written": True}
    assert (folder / "CONTRACTS.md").read_text() == (shipped() / "caliper" / "CONTRACTS.md").read_text()
    names = {p.name for p in (shipped() / "contracts").iterdir()}
    assert {p.name for p in (folder / "contracts").iterdir()} == names
    for name in names:
        assert (folder / "contracts" / name).read_text() == (shipped() / "contracts" / name).read_text()
    assert [p.name for p in folder.parent.iterdir()] == [folder.name]  # nothing temporary is left


def test_write_leaves_a_complete_folder_and_repairs_one_that_is_not(tmp_path: Path) -> None:
    (tmp_path / "there").mkdir()

    assert execute(["write", "there"], tmp_path, "1.2.3")["written"] is True
    assert execute(["write", "there"], tmp_path, "1.2.3")["written"] is False
    (tmp_path / "there" / "contracts" / "core.md").unlink()
    assert execute(["write", "there"], tmp_path, "1.2.3")["written"] is True
    assert (tmp_path / "there" / "contracts" / "core.md").is_file()
    assert (tmp_path / "there").stat().st_mode & 0o055 == 0o055
    assert [p.name for p in tmp_path.iterdir()] == ["there"]


@pytest.mark.parametrize("name", ["CONTRACTS.md", "contracts/core.md"])
@pytest.mark.parametrize("damage", ["", "# half"])
def test_write_repairs_a_file_that_is_not_as_shipped(tmp_path: Path, name: str, damage: str) -> None:
    execute(["write", "there"], tmp_path, "1.2.3")
    file = tmp_path / "there" / name
    shipped_text = file.read_text()
    file.write_text(damage)

    assert execute(["write", "there"], tmp_path, "1.2.3")["written"] is True
    assert file.read_text() == shipped_text
    assert [p.name for p in tmp_path.iterdir()] == ["there"]


def test_write_refuses_a_folder_of_other_files(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "mine.md").write_text("mine")

    assert execute(["write", "docs"], tmp_path, "1.2.3")["error"] == "not_a_folder"
    assert (tmp_path / "docs" / "mine.md").read_text() == "mine"


def test_write_refuses_where_it_cannot_write(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")

    assert execute(["write", "file/there"], tmp_path, "1.2.3")["error"] == "not_writable"


def test_write_that_loses_the_race_leaves_the_winners_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "there"

    def rename(self: Path, _target: Path) -> Path:
        shutil.copytree(self, folder)
        raise OSError("not empty")

    monkeypatch.setattr(Path, "rename", rename)

    assert execute(["write", str(folder)], tmp_path, "1.2.3")["written"] is False
    assert (folder / "CONTRACTS.md").read_text() == contract.index()
    assert [p.name for p in tmp_path.iterdir()] == ["there"]


def test_write_refuses_a_file_where_the_folder_goes(tmp_path: Path) -> None:
    (tmp_path / "there").write_text("a file")

    assert execute(["write", "there"], tmp_path, "1.2.3")["error"] == "not_a_folder"


def test_show_replies_with_a_contract_s_text(tmp_path: Path) -> None:
    result = execute(["show", "issue-forms"], tmp_path, "1.2.3")

    text = (shipped() / "contracts" / "issue-forms.md").read_text()
    assert result == {"ok": True, "version": "1.2.3", "name": "issue-forms", "text": text}


def test_show_refuses_a_name_it_does_not_ship_and_lists_the_ones_it_does(tmp_path: Path) -> None:
    result = execute(["show", "../core"], tmp_path, "1.2.3")

    assert result["error"] == "unknown_contract"
    assert "core, gate, issue-forms, issues, releases" in result["hint"]


@pytest.mark.parametrize("argv", [["write"], ["write", ""], ["write", "a", "b"], ["show"]])
def test_other_arguments_are_refused(tmp_path: Path, argv: list[str]) -> None:
    assert execute(argv, tmp_path, "1.2.3")["error"] == "usage"


def test_the_index_imports_every_contract_but_the_ones_it_says_to_read_on_demand() -> None:
    text = contract.index()
    for name in contract.contracts():
        assert (f"@contracts/{name}.md\n" in text) != (f"`caliper contract show {name}`" in text), name


@pytest.mark.usefixtures("isolated_git", "isolated_claude")
def test_the_commands_obey_the_pin(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    write_settings(tmp_path)
    assert cli.execute(["contract", "show", "core"], tmp_path)["ok"] is True
    settings = tmp_path / ".workbench.toml"
    settings.write_text(settings.read_text() + "\n[caliper]\nversion = " + json.dumps("0.0.1") + "\n")

    assert cli.execute(["contract", "show", "core"], tmp_path)["error"] == "version_mismatch"
    assert cli.execute(["contract", "write", "there"], tmp_path)["error"] == "version_mismatch"
    assert not (tmp_path / "there").exists()
