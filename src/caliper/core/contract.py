"""`caliper contract part` and `caliper contract show`: the contracts this version ships (caliper's contract core, E2).

A repo holds no copy of them. The plugin's hooks run the version the repo pins, and put what `contract part` replies
with into each session and subagent; `contract show` replies with one of them, for those read on demand.
"""

import re
from importlib.resources import files
from typing import Any

from caliper.core.reply import refusal

INDEX = "CONTRACTS.md"
# Claude Code cuts one hook's text at about 10,000 characters, so the plugin has a hook for each of so many parts.
PARTS = 5
PART_SIZE = 9000


def contracts() -> dict[str, str]:
    """Each contract's text, by its name: the file's, without .md."""
    folder = files("caliper").joinpath("files", "contracts")
    entries = sorted((e for e in folder.iterdir() if e.name.endswith(".md")), key=lambda e: e.name)
    return {e.name.removesuffix(".md"): e.read_text(encoding="utf-8") for e in entries}


def index() -> str:
    return files("caliper").joinpath("files", INDEX).read_text(encoding="utf-8")


def parts() -> list[str]:
    """The index, with each contract it imports in the place of its `@contracts/<name>.md`, cut where a rule starts into
    parts of at most PART_SIZE characters. The parts reach a session in no fixed order."""
    texts = contracts()
    whole = re.sub(r"(?m)^@contracts/(.+)\.md$", lambda line: texts[line[1]], index())
    cut = [""]
    for rule in re.split(r"(?m)^(?=## )", whole):
        if cut[-1] and len(cut[-1]) + len(rule) > PART_SIZE:
            cut.append("")
        cut[-1] += rule
    return cut


def part(number: int, version: str) -> dict[str, Any]:
    """The text of one part, for the hook of that number; empty when there are fewer parts than hooks."""
    cut = parts()
    text = f"caliper's contracts, part {number} of {len(cut)}:\n\n{cut[number - 1]}" if number <= len(cut) else ""
    return {"ok": True, "version": version, "parts": len(cut), "text": text}


def show(name: str, version: str) -> dict[str, Any]:
    texts = contracts()
    if name not in texts:
        return refusal(
            "unknown_contract", f"caliper {version} ships no contract {name!r}.", f"Name one of: {', '.join(texts)}."
        )
    return {"ok": True, "version": version, "name": name, "text": texts[name]}


def execute(argv: list[str], version: str) -> dict[str, Any]:
    match argv:
        case ["part", number] if number in map(str, range(1, PARTS + 1)):
            return part(int(number), version)
        case ["show", name]:
            return show(name, version)
        case _:
            return refusal(
                "usage",
                f"Unknown arguments: {argv}.",
                f"Run `caliper contract show <name>`, or `part <number>` with a number from 1 to {PARTS}.",
            )
