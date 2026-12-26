"""Refuse a source file the tests never run (caliper's contract gate, C4, issue #81).

    caliper gate uncovered <coverage.json>

Reads the report of `coverage json`. coverage's own `fail_under` checks only the total, so a new
file with no test can hide behind the others; this names every measured file with statements of
which none ran. A file without statements is not one of them.

Prints one JSON object: {"ok": true, "files": <n>} or {"ok": false, "error", "message", "hint"},
with the files at 0% under `uncovered` when that is the refusal.
"""

import json
from enum import StrEnum
from pathlib import Path
from typing import Any


class ErrorCode(StrEnum):
    USAGE = "usage"
    NO_FILE = "no_file"
    UNREADABLE = "unreadable"
    UNCOVERED = "uncovered"
    INTERNAL = "internal"


USAGE = "Run `caliper gate uncovered <coverage.json>`, the report `coverage json` writes."


class RefusalError(Exception):
    def __init__(self, code: ErrorCode, message: str, hint: str, uncovered: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.uncovered = uncovered

    def envelope(self) -> dict[str, Any]:
        reply: dict[str, Any] = {"ok": False, "error": self.code, "message": self.message, "hint": self.hint}
        if self.uncovered is not None:
            reply["uncovered"] = self.uncovered
        return reply


def read_report(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise RefusalError(ErrorCode.NO_FILE, f"No coverage report at {path}.", USAGE)
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise RefusalError(ErrorCode.UNREADABLE, f"{path} is not JSON: {e}.", USAGE) from e
    files = report.get("files") if isinstance(report, dict) else None
    if not isinstance(files, dict):
        raise RefusalError(ErrorCode.UNREADABLE, f"{path} has no `files` object.", USAGE)
    return files


def uncovered(files: dict[str, Any]) -> list[str]:
    found = []
    for name, data in sorted(files.items()):
        summary = data.get("summary") if isinstance(data, dict) else None
        if not isinstance(summary, dict) or not {"num_statements", "covered_lines"} <= summary.keys():
            raise RefusalError(ErrorCode.UNREADABLE, f"The report's entry for {name} has no line counts.", USAGE)
        if summary["num_statements"] > 0 and summary["covered_lines"] == 0:
            found.append(name)
    return found


def dispatch(argv: list[str]) -> dict[str, Any]:
    if len(argv) != 1 or argv[0].startswith("-"):
        raise RefusalError(ErrorCode.USAGE, f"Expected one argument, the report; got {argv}.", USAGE)
    files = read_report(Path(argv[0]))
    found = uncovered(files)
    if found:
        raise RefusalError(
            ErrorCode.UNCOVERED,
            f"{len(found)} source file(s) with no line run by the tests.",
            "Add a test that runs each file through its command, or delete the file.",
            found,
        )
    return {"files": len(files)}


def execute(argv: list[str]) -> dict[str, Any]:
    try:
        return {"ok": True, **dispatch(argv)}
    except RefusalError as e:
        return e.envelope()
    except Exception as e:  # the caller gets an envelope, never a traceback
        return {
            "ok": False,
            "error": ErrorCode.INTERNAL,
            "message": f"{type(e).__name__}: {e}",
            "hint": "This is a bug in caliper.",
        }
