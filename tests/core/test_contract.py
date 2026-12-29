import json
from pathlib import Path

import pytest

from caliper import cli
from caliper.core import contract
from caliper.core.contract import execute
from tests.support import git, write_settings


def shipped() -> Path:
    return Path(contract.__file__).parents[1] / "files"


def texts() -> list[str]:
    return [execute(["part", str(k)], "1.2.3")["text"] for k in range(1, contract.PARTS + 1)]


def test_the_parts_hold_the_index_and_every_contract_it_imports_whole() -> None:
    whole = "".join(text.partition(":\n\n")[2] for text in texts())
    index = (shipped() / "CONTRACTS.md").read_text()
    for line in index.splitlines():
        if line.startswith("@contracts/"):
            assert (shipped() / line.removeprefix("@")).read_text() in whole
        else:
            assert line in whole
    assert "\n@contracts/" not in whole


def test_each_part_fits_a_hook_starts_at_a_rule_and_says_which_it_is() -> None:
    reply = execute(["part", "1"], "1.2.3")
    assert reply == {"ok": True, "version": "1.2.3", "parts": reply["parts"], "text": texts()[0]}
    used = [text for text in texts() if text]
    assert len(used) == reply["parts"] <= contract.PARTS
    for number, text in enumerate(used, start=1):
        head, _, body = text.partition(":\n\n")
        assert head == f"caliper's contracts, part {number} of {len(used)}"
        assert len(text) < 9500
        assert body.startswith("## " if number > 1 else "# caliper's contracts")


def test_a_part_past_the_last_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contract, "PART_SIZE", 10**6)
    assert execute(["part", "2"], "1.2.3") == {"ok": True, "version": "1.2.3", "parts": 1, "text": ""}


def test_show_replies_with_a_contract_s_text() -> None:
    result = execute(["show", "issue-forms"], "1.2.3")

    text = (shipped() / "contracts" / "issue-forms.md").read_text()
    assert result == {"ok": True, "version": "1.2.3", "name": "issue-forms", "text": text}


def test_show_refuses_a_name_it_does_not_ship_and_lists_the_ones_it_does() -> None:
    result = execute(["show", "../core"], "1.2.3")

    assert result["error"] == "unknown_contract"
    assert "core, gate, issue-forms, issues, releases, setup" in result["hint"]


@pytest.mark.parametrize("argv", [["part"], ["part", "0"], ["part", "6"], ["part", "x"], ["show"], ["write", "a"]])
def test_other_arguments_are_refused(argv: list[str]) -> None:
    assert execute(argv, "1.2.3")["error"] == "usage"


def test_the_index_imports_every_contract_but_the_ones_it_says_to_read_on_demand() -> None:
    text = contract.index()
    for name in contract.contracts():
        assert (f"@contracts/{name}.md\n" in text) != (f"`caliper contract show {name}`" in text), name


@pytest.mark.usefixtures("isolated_git", "isolated_claude")
def test_the_commands_obey_the_pin(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    write_settings(tmp_path)
    assert cli.execute(["contract", "part", "1"], tmp_path)["ok"] is True
    settings = tmp_path / ".workbench.toml"
    settings.write_text(settings.read_text() + "\n[caliper]\nversion = " + json.dumps("0.0.1") + "\n")

    assert cli.execute(["contract", "show", "core"], tmp_path)["error"] == "version_mismatch"
    assert cli.execute(["contract", "part", "1"], tmp_path)["error"] == "version_mismatch"
