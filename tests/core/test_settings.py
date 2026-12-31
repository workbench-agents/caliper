from pathlib import Path

import pytest

from caliper.core import settings
from tests.support import EXAMPLE
from caliper.core.settings import RepoSettings, Settings, SettingsError, load

GOOD = '[caliper.repo]\nowner = "octocat"\nproject = 7\n'


def write(folder: Path, text: str) -> Path:
    (folder / ".workbench.toml").write_text(text)
    return folder


def refusal(folder: Path) -> SettingsError:
    with pytest.raises(SettingsError) as e:
        load(folder)
    return e.value


def test_the_repo_table_is_read(tmp_path: Path) -> None:
    assert load(write(tmp_path, GOOD)) == Settings(repo=RepoSettings("octocat", 7))


def test_a_pieces_table_is_handed_over_as_it_is(tmp_path: Path) -> None:
    loaded = load(write(tmp_path, GOOD + '[caliper.release]\nname = "x"\n'))

    assert loaded.tables == {"release": {"name": "x"}}


def test_the_file_is_found_from_a_folder_below_it(tmp_path: Path) -> None:
    below = write(tmp_path, GOOD) / "a" / "b"
    below.mkdir(parents=True)

    assert load(below).repo == RepoSettings("octocat", 7)


def test_the_nearest_file_wins(tmp_path: Path) -> None:
    write(tmp_path, '[caliper.repo]\nowner = "outer"\nproject = 1\n')
    inner = tmp_path / "inner"
    inner.mkdir()
    write(inner, GOOD)

    assert load(inner).repo.owner == "octocat"


def test_no_file_is_refused(tmp_path: Path) -> None:
    e = refusal(tmp_path)

    assert ".workbench.toml" in e.message
    assert e.field is None


def test_a_file_that_is_not_toml_is_refused(tmp_path: Path) -> None:
    e = refusal(write(tmp_path, "[repo\n"))

    assert "not valid TOML" in e.message
    assert e.field is None


def test_a_line_that_ends_in_a_lone_carriage_return_is_refused(tmp_path: Path) -> None:
    # Not TOML, and the plugin's shell reads another pin in it, or none.
    (tmp_path / ".workbench.toml").write_bytes(b'[caliper]\n# note\rversion = "9.9.9"\n' + GOOD.encode())

    assert "not valid TOML" in refusal(tmp_path).message


@pytest.mark.parametrize(
    ("text", "field"),
    [
        (GOOD + "[caliper.tool]\nx = 1\n", "caliper.tool"),  # a table no piece owns
        ('[caliper]\nowner = "octocat"\n' + GOOD, "caliper.owner"),
        ("[caliper]\nversion = 1\n" + GOOD, "caliper.version"),
        ('[caliper]\nversion = "latest"\n' + GOOD, "caliper.version"),
        ('caliper.version = "1.2.3"\n' + GOOD, "caliper.version"),  # valid, but the plugin's shell cannot read these
        ('[caliper]\n"version" = "1.2.3"\n' + GOOD, "caliper.version"),
        ("", "caliper"),
        ('[calliper.repo]\nowner = "octocat"\nproject = 7\n', "caliper"),  # a misspelled section is another tool's
        ("caliper = 3\n", "caliper"),
        ('[caliper]\nversion = "1.2.3"\n', "caliper.repo"),
        ('[caliper.repo]\nowner = "octocat"\n', "caliper.repo.project"),
        ("[caliper.repo]\nproject = 7\n", "caliper.repo.owner"),
        (GOOD + "board = 3\n", "caliper.repo.board"),  # a key [caliper.repo] does not know
        ('[caliper.repo]\nowner = ""\nproject = 7\n', "caliper.repo.owner"),
        ("[caliper.repo]\nowner = 3\nproject = 7\n", "caliper.repo.owner"),
        ('[caliper.repo]\nowner = "octocat"\nproject = "7"\n', "caliper.repo.project"),
        ('[caliper.repo]\nowner = "octocat"\nproject = 0\n', "caliper.repo.project"),
        ('[caliper.repo]\nowner = "octocat"\nproject = true\n', "caliper.repo.project"),
        ('[caliper.repo]\nowner = "octocat"\nproject = 2147483648\n', "caliper.repo.project"),  # past GraphQL's Int
        ('[caliper.repo]\nowner = " "\nproject = 7\n', "caliper.repo.owner"),
        ('[caliper.repo]\nowner = "--foo"\nproject = 7\n', "caliper.repo.owner"),  # would be read by gh as a flag
        ("caliper.repo = 3\n", "caliper.repo"),  # a known name, but not a table
        ('[[caliper.repo]]\nowner = "octocat"\nproject = 7\n', "caliper.repo"),
    ],
)
def test_a_bad_setting_is_refused_naming_its_key(tmp_path: Path, text: str, field: str) -> None:
    e = refusal(write(tmp_path, text))

    assert e.field == field
    assert e.hint


@pytest.mark.parametrize(
    ("text", "hint"),
    [
        (GOOD + "[caliper.tool]\nx = 1\n", "takes version and the tables [caliper.repo], [caliper.release]."),
        (GOOD + "board = 3\n", "[caliper.repo] takes owner, project."),
        ('[caliper.repo]\nowner = "octocat"\n', "Add it to [caliper.repo]."),
        ("[caliper.repo]\nowner = 3\nproject = 7\n", 'owner = "octocat"'),
        ('[caliper.repo]\nowner = "octocat"\nproject = "7"\n', "project = 3"),
        ("caliper.repo = 3\n", "Write [caliper.repo] on a line of its own"),
        ("[caliper]\n", "Add [caliper.repo] with owner and project."),
        ('[caliper]\nversion = "latest"\n' + GOOD, "Write the release the repo runs on"),
        ("", "https://github.com/workbench-agents/caliper/blob/main/.workbench.example.toml"),
    ],
)
def test_the_hint_says_what_to_write(tmp_path: Path, text: str, hint: str) -> None:
    assert hint in str(refusal(write(tmp_path, text)).hint)


def test_a_known_name_that_is_not_a_table_is_named_as_such(tmp_path: Path) -> None:
    e = refusal(write(tmp_path, "caliper.repo = 3\n"))

    assert "must be the table [caliper.repo]" in e.message


def test_a_file_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    (tmp_path / ".workbench.toml").write_bytes(b"\xff\xfe")  # not UTF-8

    assert "cannot be read" in refusal(tmp_path).message


def test_a_file_without_read_permission_is_refused(tmp_path: Path) -> None:
    write(tmp_path, GOOD).joinpath(".workbench.toml").chmod(0)
    try:
        assert "cannot be read" in refusal(tmp_path).message
    finally:
        (tmp_path / ".workbench.toml").chmod(0o644)


def test_a_folder_named_like_the_file_is_not_taken_for_it(tmp_path: Path) -> None:
    (tmp_path / ".workbench.toml").mkdir()

    assert "No .workbench.toml" in refusal(tmp_path).message


def test_the_refusal_is_an_envelope_with_the_key() -> None:
    e = SettingsError(message="bad", hint="fix it", field="caliper.repo.owner")

    assert e.envelope() == {
        "ok": False,
        "error": settings.ERROR,
        "message": "bad",
        "hint": "fix it",
        "field": "caliper.repo.owner",
    }
    assert "field" not in SettingsError(message="bad", hint="fix it").envelope()


@pytest.mark.parametrize("before", [True, False])
def test_the_sections_of_other_tools_are_ignored(tmp_path: Path, before: bool) -> None:
    ours = '[caliper]\nversion = "1.2.3"\n' + GOOD
    others = '[level]\nversion = "0.0.1"\n[blueprint]\nversion = 3\nx = { y = 1 }\n[other.repo]\nowner = 4\n'

    loaded = load(write(tmp_path, others + ours if before else ours + others))

    assert loaded == Settings(repo=RepoSettings("octocat", 7), pin="1.2.3")


def test_the_example_file_is_valid_and_has_every_table(tmp_path: Path) -> None:
    example = EXAMPLE.read_text()

    loaded = load(write(tmp_path, example))

    assert set(loaded.tables) | {"repo"} == set(settings.TABLES)
    assert loaded.pin is not None
