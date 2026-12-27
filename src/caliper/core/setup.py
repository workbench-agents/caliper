"""`caliper repo setup`: write the files a repo holds itself, and pin this version (caliper's contract core, E2).

caliper ships, under caliper/files, what a repo must hold in its own tree: the git hooks, the workflows, the issue
forms and the PR template; it writes nothing else, so a repo keeps its own rules wherever it likes. `repo setup` writes
each into the repo with a mark on its first line (after a shebang) saying caliper wrote it. A file that is missing or
still carries the mark is written; a file without the mark is the repo's own copy, and is kept. It then sets
`[caliper] version` in .workbench.toml to this version, so the repo runs on it, and points git at .githooks/. The
contracts are not among the files: the plugin's hooks load the pinned version's (caliper.core.contract), and `repo
setup` removes the marked copies an earlier version wrote in .caliper/.

Run it again after installing another version, and commit what it changed.
"""

import json
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from caliper.core import settings
from caliper.releases import commits

REPO_URL = "https://github.com/workbench-agents/caliper"
MARK = "wrote this file (caliper repo setup); to keep your own copy, edit it and delete this line."

# Each folder of caliper/files, and where its files go in the repo.
PLACES = {
    "githooks": ".githooks",
    "workflows": ".github/workflows",
    "ISSUE_TEMPLATE": ".github/ISSUE_TEMPLATE",
    "github": ".github",
}
EXECUTABLE = {"githooks"}
# Where versions before 0.12.0 wrote the contracts, the inner folder first.
CONTRACTS = (".caliper/contracts", ".caliper")


def source(version: str) -> str:
    """What `uv tool install` and `uvx --from` take to run this version of caliper."""
    return f"git+{REPO_URL}@caliper--v{version}"


def resolve(version: str) -> str | None:
    """The commit of this version's tag, which `repo setup` writes in place of the tag: uv fetches a tag again on
    every run, a commit only once, so a hook that runs the pinned caliper works offline after the first time."""
    result = subprocess.run(
        ["git", "ls-remote", REPO_URL, f"refs/tags/caliper--v{version}"], capture_output=True, text=True, check=False
    )
    found = result.stdout.split()
    return found[0] if result.returncode == 0 and found else None


@dataclass(frozen=True)
class Shipped:
    folder: str
    name: str
    text: str

    @property
    def target(self) -> str:
        return f"{PLACES[self.folder]}/{self.name}"


def shipped() -> list[Shipped]:
    root: Traversable = files("caliper").joinpath("files")
    return [
        Shipped(folder, entry.name, entry.read_text(encoding="utf-8"))
        for folder in PLACES
        for entry in sorted(root.joinpath(folder).iterdir(), key=lambda e: e.name)
        if entry.is_file()
    ]


def mark_line(name: str, version: str) -> str:
    text = f"caliper {version} {MARK}"
    return f"<!-- {text} -->" if name.endswith(".md") else f"# {text}"


def marked(text: str) -> bool:
    return any(MARK in line for line in text.splitlines()[:2])


def render(item: Shipped, values: dict[str, str]) -> str:
    text = item.text
    for key, value in values.items():
        text = text.replace(f"@caliper.{key}@", value)
    lines = text.splitlines(keepends=True)
    at = 1 if lines and lines[0].startswith("#!") else 0
    lines.insert(at, mark_line(item.name, values["version"]) + "\n")
    return "".join(lines)


def changes(before: str, after: str) -> str:
    """Where the user reads what a move changed, the rules among it: the repo's own diff does not show them. The older
    version comes first, as GitHub shows nothing for the other order."""
    older, newer = sorted([before, after], key=lambda v: [int(n) if n.isdigit() else 0 for n in v.split(".")])
    return f"{REPO_URL}/compare/caliper--v{older}...caliper--v{newer}"


# The [caliper] header, the start of the next table, and a version line, as they are in the file's text.
HEADER = re.compile(r"""^[ \t]*\[[ \t]*["']?caliper["']?[ \t]*\][ \t]*(?:#[^\r\n]*)?(?=\r?$)""", re.MULTILINE)
TABLE = re.compile(r"^[ \t]*\[", re.MULTILINE)
VERSION_LINE = re.compile(r"""^[ \t]*version[ \t]*=[ \t]*("[^"\r\n]*"|'[^'\r\n]*')""", re.MULTILINE)


def with_pin(text: str, version: str) -> str:
    """The text of .workbench.toml with `[caliper] version` set. Other tools' sections share the file, so it changes
    only that value, or adds the line, or the section at the end, and keeps every other character. What it wrote is
    read back, and a file laid out in a way this does not follow, such as `caliper = {}`, is refused."""
    end = "\r\n" if "\r\n" in text else "\n"
    line = f'version = "{version}"'
    if header := HEADER.search(text):
        after = TABLE.search(text, header.end())
        if found := VERSION_LINE.search(text, header.end(), after.start() if after else len(text)):
            new = f'{text[: found.start(1)]}"{version}"{text[found.end(1) :]}'
        else:
            new = f"{text[: header.end()]}{end}{line}{text[header.end() :]}"
    else:
        comment = "# The release of caliper the repo runs on; caliper repo setup writes it."
        gap = end if text.endswith("\n") else end * 2
        new = f"{text}{gap}{comment}{end}[caliper]{end}{line}{end}"
    wanted = tomllib.loads(text)
    wanted[settings.SECTION]["version"] = version
    try:
        same = tomllib.loads(new) == wanted
    except tomllib.TOMLDecodeError:
        same = False
    if not same:
        raise settings.SettingsError(
            message=f"caliper cannot tell where {settings.FILE} sets [caliper] version.",
            hint=f"Write [caliper] on a line of its own with {line} below it, then run `caliper repo setup` again.",
            field="caliper.version",
        )
    return new


def write(root: Path, item: Shipped, text: str) -> str:
    path = root / item.target
    if path.exists():
        current = path.read_text(encoding="utf-8")
        if not marked(current):
            return "kept"
        if current == text:
            if item.folder in EXECUTABLE:
                path.chmod(0o755)
            return "unchanged"
    state = "updated" if path.exists() else "written"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if item.folder in EXECUTABLE:
        path.chmod(0o755)
    return state


def refusal(error: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "error": error, "message": message, "hint": hint}


def execute(argv: list[str], cwd: Path, version: str, *, check: bool = False) -> dict[str, Any]:
    try:
        return run(argv, cwd, version, check=check)
    except Exception as e:  # the caller gets an envelope, never a traceback
        return refusal("internal", f"{type(e).__name__}: {e}", "This is a bug in caliper.")


@dataclass(frozen=True)
class Prepared:
    path: Path  # .workbench.toml
    values: dict[str, str]  # what the shipped files are written with
    before: str | None  # the version the repo pins now
    repinned: str  # the text of .workbench.toml that pins this version


def prepare(argv: list[str], cwd: Path, version: str, verb: str) -> Prepared | dict[str, Any]:
    if argv:
        return refusal("usage", f"Unknown arguments: {argv}.", f"Run `caliper repo {verb}`, with no arguments.")
    try:
        path = settings.find(cwd.resolve())
        loaded = settings.load(path.parent)
        release = commits.parse_release(loaded.table(commits.TABLE))
        # As bytes, so the line endings stay as they are.
        text = path.read_bytes().decode("utf-8")
        repinned = text if verb == "check" or loaded.pin == version else with_pin(text, version)
    except settings.SettingsError as e:
        return e.envelope()
    root = path.parent
    inside = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=root, capture_output=True, check=False)
    if inside.returncode != 0:
        return refusal(
            "no_git",
            f"{root} holds {settings.FILE} but is not a git repo.",
            "Run `git init` there first, or run it in a git repo.",
        )
    if folders := [i.target for i in shipped() if (root / i.target).is_dir()]:
        return refusal(
            "not_a_file",
            f"{folders[0]} is a folder, where caliper writes a file.",
            "Move the folder away, then run the command again.",
        )
    commit = resolve(version)
    if commit is None:
        return refusal(
            "no_release",
            f"caliper {version} has no tag caliper--v{version} at {REPO_URL}, or GitHub cannot be reached.",
            "Run a released caliper: uv tool install git+" + REPO_URL + "@caliper--v<version>, then run it again.",
        )
    # The version file goes into a workflow's YAML; a JSON string is a YAML string, so a path never breaks it.
    values = {
        "version": version,
        "source": f"git+{REPO_URL}@{commit}",
        "release_version_file": json.dumps(release.version.file),
    }
    return Prepared(path, values, loaded.pin, repinned)


def run(argv: list[str], cwd: Path, version: str, *, check: bool) -> dict[str, Any]:
    prepared = prepare(argv, cwd, version, "check" if check else "setup")
    if isinstance(prepared, dict):
        return prepared
    path, values, before = prepared.path, prepared.values, prepared.before
    root = path.parent
    if check:
        return compare(root, values)
    report: dict[str, list[str]] = {"written": [], "updated": [], "unchanged": [], "kept": []}
    for item in shipped():
        report[write(root, item, render(item, values))].append(item.target)
    copies = marked_contracts(root)
    report["removed"] = [*(t for t in copies if committed(root, t)), *stale(root)]
    for target in report["removed"]:
        (root / target).unlink()
    for folder in [root / place for place in CONTRACTS]:
        if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
            folder.rmdir()
    report["kept"] += [*own_contracts(root), *marked_contracts(root)]
    if moved := before != version:
        path.write_bytes(prepared.repinned.encode("utf-8"))
    subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=root, check=True, capture_output=True)
    reply: dict[str, Any] = {"ok": True, "version": version, "pinned": moved, **report}
    if copies:
        reply["note"] = NOTE
    return {**reply, "changes": changes(before, version)} if moved and before else reply


# Files an earlier version wrote outside today's places, by name: the root held .caliper.example.toml until 0.3.0.
RETIRED = (".caliper.example.toml",)


NOTE = (
    "The contracts are no longer in the repo: caliper's plugin loads them. Update the plugin before this is merged "
    "(claude plugin update caliper@workbench); an older one finds no contracts here and says nothing."
)


def stale(root: Path) -> list[str]:
    """The files an earlier version wrote, with the mark still on them, that this version no longer ships: in
    today's places, and the retired names. Only a file git tracks counts, so an uncommitted copy is never lost, and
    the settings file never does."""
    shipped_now = {item.target for item in shipped()}
    candidates = [root / name for name in RETIRED]
    for place in PLACES.values():
        folder = root / place
        candidates += sorted(folder.iterdir()) if folder.is_dir() else []
    found = []
    for path in candidates:
        target = path.relative_to(root).as_posix()
        if target in shipped_now or target == settings.FILE or not path.is_file() or not tracked(root, target):
            continue
        if marked(read(path)):
            found.append(target)
    return found


def own_contracts(root: Path) -> list[str]:
    """The files in .caliper/ without the mark: the repo's own, kept, though the hooks never load them."""
    return [target for target, ours in held_contracts(root) if not ours]


def marked_contracts(root: Path) -> list[str]:
    """The contracts an earlier version wrote that are still in .caliper/, whether git has them or not."""
    return [target for target, ours in held_contracts(root) if ours]


def held_contracts(root: Path) -> list[tuple[str, bool]]:
    """The contracts in .caliper/, each with whether caliper wrote it. A link is never caliper's."""
    folders = [root / place for place in CONTRACTS]
    paths = [p for f in folders if f.is_dir() and not f.is_symlink() for p in sorted(f.glob("*.md"))]
    return [(p.relative_to(root).as_posix(), not p.is_symlink() and marked(read(p))) for p in paths if p.is_file()]


def committed(root: Path, target: str) -> bool:
    """git has the file as it is now, so removing it loses nothing."""
    command = ["git", "diff", "--quiet", "HEAD", "--", target]
    result = subprocess.run(command, cwd=root, capture_output=True, check=False)
    return result.returncode == 0 and tracked(root, target)


def tracked(root: Path, target: str) -> bool:
    command = ["git", "ls-files", "--error-unmatch", "--", target]
    result = subprocess.run(command, cwd=root, capture_output=True, check=False)
    return result.returncode == 0


def read(path: Path) -> str:
    """The first two lines, where the mark would be."""
    try:
        with path.open(encoding="utf-8") as file:
            return file.readline() + file.readline()
    except (OSError, UnicodeDecodeError):
        return ""  # not a file caliper wrote


def compare(root: Path, values: dict[str, str]) -> dict[str, Any]:
    """`caliper repo check`: every file caliper ships is there, and each marked one is what this version writes."""
    missing, drifted, kept = [], [], []
    for item in shipped():
        path = root / item.target
        if not path.exists():
            missing.append(item.target)
            continue
        current = path.read_text(encoding="utf-8")
        if not marked(current):
            kept.append(item.target)
        elif current != render(item, values) or (item.folder in EXECUTABLE and not os.access(path, os.X_OK)):
            drifted.append(item.target)
    kept += own_contracts(root)
    removed = [*marked_contracts(root), *stale(root)]
    if missing or drifted or removed:
        reply = refusal(
            "drift",
            f"{len(missing) + len(drifted) + len(removed)} file(s) are not as caliper {values['version']} writes them.",
            "Run `caliper repo setup` and commit what it writes; to keep an edited file as the repo's own, delete its "
            "first line, the mark. Setup leaves a contract in .caliper/ that has uncommitted changes: commit or drop "
            "them first.",
        )
        return {**reply, "missing": missing, "drifted": drifted, "stale": removed}
    return {"ok": True, "version": values["version"], "kept": kept}
