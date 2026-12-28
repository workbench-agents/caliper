"""The letters each session sent, kept on this machine (caliper's contract issues, E11).

A file for each letter, under the session's folder, so that two commands of one session never write the same file at
once.
"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Sent:
    letter: str  # its URL
    title: str
    sent: str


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


def sent_by(session: str) -> list[Sent]:
    """The letters the session sent, the oldest first."""
    entries = [Sent(**json.loads(p.read_text(encoding="utf-8"))) for p in folder(session).glob("*.json")]
    return sorted(entries, key=lambda e: (e.sent, e.letter))
