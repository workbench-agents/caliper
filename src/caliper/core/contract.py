"""`caliper contract write` and `caliper contract show`: the contracts this version ships (caliper's contract core, E2).

A repo holds no copy of them. The plugin's hooks load the contracts of the version the repo pins from a folder in the
user's cache, one for each version, which `contract write` fills; `contract show` replies with one of them, for those
read on demand.
"""

import shutil
import tempfile
from importlib.resources import files
from pathlib import Path
from typing import Any

INDEX = "CONTRACTS.md"


def refusal(error: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "error": error, "message": message, "hint": hint}


def contracts() -> dict[str, str]:
    """Each contract's text, by its name: the file's, without .md."""
    folder = files("caliper").joinpath("files", "contracts")
    entries = sorted((e for e in folder.iterdir() if e.name.endswith(".md")), key=lambda e: e.name)
    return {e.name.removesuffix(".md"): e.read_text(encoding="utf-8") for e in entries}


def index() -> str:
    return files("caliper").joinpath("files", "caliper", INDEX).read_text(encoding="utf-8")


def write(folder: Path, version: str) -> dict[str, Any]:
    """Writes the index and the contracts into a new folder, through a sibling that is renamed into place, so a hook
    that reads the folder while another writes it sees all of it or none."""
    reply = {"ok": True, "version": version, "folder": str(folder)}
    if folder.is_dir():
        return {**reply, "written": False}
    if folder.exists() or folder.is_symlink():
        return refusal("not_a_folder", f"{folder} is not a folder.", "Move it away, or name another folder.")
    folder.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{folder.name}.", dir=folder.parent))
    try:
        (temporary / INDEX).write_text(index(), encoding="utf-8")
        (temporary / "contracts").mkdir()
        for name, text in contracts().items():
            (temporary / "contracts" / f"{name}.md").write_text(text, encoding="utf-8")
        try:
            temporary.rename(folder)
        except OSError:
            if not folder.is_dir():
                raise
            return {**reply, "written": False}  # another run wrote it first
        return {**reply, "written": True}
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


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
