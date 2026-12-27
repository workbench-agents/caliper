"""The repo's own settings for the Python gate (caliper's contract gate, C4): `[caliper.gate]` in .workbench.toml.

    caliper gate unset

`unset` names the environment variables of the repo's own that .githooks/pytest clears before the tests, beside
the ones every repo's gate clears (git's GIT_*, pytest's PYTEST_ADDOPTS, PYTEST_DISABLE_PLUGIN_AUTOLOAD and
PYTEST_XDIST_AUTO_NUM_WORKERS, COVERAGE_*), which .githooks/isolate.sh holds.

    [caliper.gate]
    unset = ["BLUEPRINT_LIVE"]   # a variable that turns on a test run by hand only

Prints one JSON object: {"ok": true, "unset": [<name>, ...]} or {"ok": false, "error", "message", "hint"}.
"""

import re
from enum import StrEnum
from pathlib import Path
from typing import Any

from caliper.core import settings

TABLE = "gate"
PATH = f"{settings.SECTION}.{TABLE}"
# A name the shell can unset, and that .githooks/pytest can read out of this script's JSON as it is.
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
USAGE = "Run `caliper gate unset`."


class ErrorCode(StrEnum):
    USAGE = "usage"
    INTERNAL = "internal"


def parse_gate(values: dict[str, Any]) -> list[str]:
    settings.check_keys(PATH, values, {"unset"})
    names = values["unset"]
    if not isinstance(names, list) or not all(isinstance(n, str) and NAME.fullmatch(n) for n in names):
        raise settings.SettingsError(
            message=f"{PATH}.unset in {settings.FILE} must be a list of environment variable names: letters, "
            "digits and `_`, not starting with a digit.",
            hint=f'Write the variables to clear, for example unset = ["MY_LIVE"], or unset = []. '
            f"{settings.EXAMPLE} shows an example.",
            field=f"{PATH}.unset",
        )
    return names


def execute(argv: list[str], cwd: Path | None = None) -> dict[str, Any]:
    try:
        if argv != ["unset"]:
            return {"ok": False, "error": ErrorCode.USAGE, "message": f"Unknown arguments: {argv}.", "hint": USAGE}
        return {"ok": True, "unset": parse_gate(settings.load(cwd or Path.cwd()).table(TABLE))}
    except settings.SettingsError as e:
        return e.envelope()
    except Exception as e:  # the caller gets an envelope, never a traceback
        return {
            "ok": False,
            "error": ErrorCode.INTERNAL,
            "message": f"{type(e).__name__}: {e}",
            "hint": "This is a bug in caliper.",
        }
