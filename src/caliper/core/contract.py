"""`caliper contract write` and `caliper contract show`: the contracts this version ships (caliper's contract core, E2).

A repo holds no copy of them. The plugin's hooks load the contracts of the version the repo pins from a folder in the
user's cache, one for each version, which `contract write` fills; `contract show` replies with one of them, for those
read on demand.
"""

import tempfile
from importlib.resources import files
from pathlib import Path
from typing import Any

from caliper.core.reply import refusal

INDEX = "CONTRACTS.md"


def contracts() -> dict[str, str]:
    """Each contract's text, by its name: the file's, without .md."""
    folder = files("caliper").joinpath("files", "contracts")
    entries = sorted((e for e in folder.iterdir() if e.name.endswith(".md")), key=lambda e: e.name)
    return {e.name.removesuffix(".md"): e.read_text(encoding="utf-8") for e in entries}


def index() -> str:
    return files("caliper").joinpath("files", "caliper", INDEX).read_text(encoding="utf-8")


def swap_in(folder: Path, texts: dict[str, str]) -> None:
    """Fills a folder beside this one and puts it in its place."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=f".{folder.name}.") as made:
        new = Path(made) / "new"
        for name, text in texts.items():
            path = new / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        if folder.exists():
            folder.rename(Path(made) / "old")
        new.rename(folder)


def holds(path: Path, text: str) -> bool:
    try:
        return path.read_bytes() == text.encode("utf-8")
    except OSError:  # it is missing, or cannot be read
        return False


def write(folder: Path, version: str) -> dict[str, Any]:
    """Writes the index and the contracts into a folder that is not there yet, or whose files are not all as shipped,
    as when one was emptied. It is filled beside its place and renamed into it, so a hook that reads it meanwhile sees
    all of it or none; the first run wins and the others find it there. A folder with other files in it is not
    caliper's, and is refused."""
    reply = {"ok": True, "version": version, "folder": str(folder)}
    texts = {INDEX: index(), **{f"contracts/{name}.md": text for name, text in contracts().items()}}

    def complete() -> bool:
        return all(holds(folder / name, text) for name, text in texts.items())

    if complete():
        return {**reply, "written": False}
    if folder.is_file() or {p.relative_to(folder).as_posix() for p in folder.rglob("*")} - {*texts, "contracts"}:
        return refusal(
            "not_a_folder",
            f"{folder} holds files that are not caliper's contracts, or is not a folder.",
            "Name a folder that is not there yet.",
        )
    try:
        swap_in(folder, texts)
    except OSError as e:
        if complete():
            return {**reply, "written": False}
        return refusal(
            "not_writable",
            f"The contracts could not be written to {folder}: {e}.",
            "Make its parent folder writable, or point XDG_CACHE_HOME at a folder that is.",
        )
    return {**reply, "written": True}


def show(name: str, version: str) -> dict[str, Any]:
    texts = contracts()
    if name not in texts:
        return refusal(
            "unknown_contract", f"caliper {version} ships no contract {name!r}.", f"Name one of: {', '.join(texts)}."
        )
    return {"ok": True, "version": version, "name": name, "text": texts[name]}


def execute(argv: list[str], cwd: Path, version: str) -> dict[str, Any]:
    match argv:
        case ["write", folder] if folder:
            return write(cwd / folder, version)
        case ["show", name]:
            return show(name, version)
        case _:
            return refusal(
                "usage", f"Unknown arguments: {argv}.", "Run `caliper contract write <folder>` or `show <name>`."
            )
