"""The letters each session sent, kept on this machine (caliper's contract issues, E11).

A file for each letter, under the session's folder, so that two commands of one session never write the same file at
once. It says how many of the letter's answers the session was shown.
"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path


@dataclass(frozen=True)
class Sent:
    letter: str  # its URL
    title: str
    sent: str
    shown: int = 0
    closed: bool = False  # and the session was shown so


def folder(session: str) -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME") or "")
    root = state if state.is_absolute() else Path.home() / ".local" / "state"
    return root / "caliper" / "letters" / session


def path_of(session: str, url: str) -> Path:
    owner, repo, comment = url.split("/")[3], url.split("/")[4], url.rsplit("-", 1)[-1]
    return folder(session) / f"{owner}.{repo}.{comment}.json"


def keep(session: str, entry: Sent) -> None:
    path = path_of(session, entry.letter)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, suffix=".tmp", delete=False, encoding="utf-8") as f:
        json.dump(asdict(entry), f)
    Path(f.name).replace(path)


def read(path: Path) -> Sent | None:
    """What the file keeps, or None when it cannot be read. The folder is shared by every version of caliper on this
    machine, so a key this one does not know is passed over."""
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
        return Sent(**{f.name: values[f.name] for f in fields(Sent) if f.name in values})
    except (OSError, ValueError, TypeError):
        return None


def sent_by(session: str) -> tuple[list[Sent], list[str]]:
    """The letters the session sent, the oldest first, and the files that cannot be read."""
    found = {path: read(path) for path in sorted(folder(session).glob("*.json"))}
    entries = [entry for entry in found.values() if entry is not None]
    return sorted(entries, key=lambda e: e.sent), [str(path) for path, entry in found.items() if entry is None]


def mark_shown(session: str, entry: Sent, answers: int, *, closed: bool) -> None:
    seen = replace(entry, shown=answers, closed=closed)
    if seen != entry:
        keep(session, seen)
