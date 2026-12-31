"""What every piece shares to answer an agent: a refusal, a crash, and a git or gh command that failed."""

import json
import subprocess
from pathlib import Path
from typing import Any


class RefusalError(Exception):
    """A command that does not do what it was asked: a code, what is wrong, and what to do instead."""

    def __init__(self, code: str, message: str, hint: str | None = None, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.field = field  # the argument, or the key of the settings, that is wrong

    def envelope(self) -> dict[str, Any]:
        reply: dict[str, Any] = {"ok": False, "error": self.code, "message": self.message}
        if self.hint:
            reply["hint"] = self.hint
        if self.field:
            reply["field"] = self.field
        return reply


class CommandFailedError(Exception):
    def __init__(self, argv: list[str], stderr: str) -> None:
        super().__init__(f"{' '.join(argv)}: {stderr.strip()}")
        self.argv = argv
        self.stderr = stderr


def refusal(error: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "error": error, "message": message, "hint": hint}


def internal(e: BaseException) -> dict[str, Any]:
    """A crash: the caller gets an envelope, never a traceback."""
    return refusal("internal", f"{type(e).__name__}: {e}", "This is a bug in caliper.")


def run(argv: list[str], cwd: Path | None = None, stdin: str | None = None) -> str:
    """What the command prints; one that fails raises CommandFailedError."""
    proc = subprocess.run(argv, cwd=cwd, input=stdin, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise CommandFailedError(argv, proc.stderr or proc.stdout)
    return proc.stdout


def json_lines(out: str) -> list[Any]:
    """The JSON values gh prints with --jq, one a line. Only "\\n" ends one: gh prints U+0085 raw, and splitlines would
    cut there."""
    return [json.loads(line) for line in out.split("\n") if line]
