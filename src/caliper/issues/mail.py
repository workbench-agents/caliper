"""What `caliper issue` shows of letters, and where an open one stops it (caliper's contract issues, E11)."""

from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from caliper.core.reply import CommandFailedError, RefusalError
from caliper.issues import letters, sent
from caliper.issues.github import GitHub, Issue
from caliper.issues.letters import Letter, Post
from itertools import starmap


class ErrorCode(StrEnum):
    OPEN_LETTERS = "open_letters"


TEXT_SHOWN = 1000  # characters of a letter's text; caliper letter list gives it whole


@dataclass(frozen=True)
class Mail:
    """The open letters on an issue and on its parents in this repo, and those this version cannot read."""

    own: list[tuple[Post, Letter]]
    above: list[tuple[Post, Letter]] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)

    def report(self) -> dict[str, Any]:
        """What the reply says of them: nothing when there are none."""
        found: dict[str, Any] = {}
        if self.own or self.above:
            found["open"] = list(starmap(brief, (*self.own, *self.above)))
        if self.unread:
            found["unread"] = self.unread
        return {"letters": {**found, "note": letters.NOTE}} if found else {}


def brief(post: Post, letter: Letter) -> dict[str, Any]:
    whole = letters.view(post, letter)
    text = whole["text"]
    return {
        **{key: whole[key] for key in ("letter", "issue", "title", "from", "sent")},
        "text": text if len(text) <= TEXT_SHOWN else f"{text[:TEXT_SHOWN]}…",
        "answers": len(letter.answers),
    }


def on(gh: GitHub, n: int) -> Mail:
    """The letters on the issue alone."""
    box = letters.letters_on(gh.mail, n)
    return Mail([one for one in box.letters if one[1].closed is None], unread=box.unread)


def around(gh: GitHub, n: int) -> Mail:
    """The letters on the issue and on each parent above it, up to one of another repo."""
    mail = on(gh, n)
    child = n
    while (parent := gh.parent(child)) is not None and parent.repo is None:
        more = on(gh, parent.number)
        mail = Mail(mail.own, mail.above + more.own, mail.unread + more.unread)
        child = parent.number
    return mail


def named(found: list[tuple[Post, Letter]]) -> str:
    return "; ".join(f"{letter.title!r} ({post.url})" for post, letter in found)


def refuse_open(mail: Mail, n: int) -> None:
    if mail.own:
        raise RefusalError(
            ErrorCode.OPEN_LETTERS,
            f"issue #{n} has open letters: {named(mail.own)}",
            hint=f"read them with caliper letter list {n}, deal with each, and close it with what came of it: caliper "
            "letter close <letter> --as done|not-acted-on, or --as moved --to <issue>; then rerun",
        )


def held_up(parent: Issue, mail: Mail) -> dict[str, Any]:
    """A parent that would be closed, but for the open letters on it."""
    return {
        "issue": parent.number,
        "title": parent.title,
        "letters": [post.url for post, _ in mail.own],
        "hint": f"close each of its letters, then caliper issue finish {parent.number}",
    }


def news(mail: letters.GitHub, session: str) -> list[dict[str, Any]]:
    """What came of the letters the session sent since it was last shown them, each once. A letter that cannot be read
    now is left for the next command: what the command was run for is done."""
    found = []
    for entry in sent.sent_by(session)[0]:
        place = letters.POST.fullmatch(entry.letter)
        if entry.closed or place is None:
            continue
        try:
            post, letter = letters.read(mail.of(place[1]), int(place[3]))
        except (RefusalError, CommandFailedError):
            continue
        whole = letters.view(post, letter)
        new = [a for a in whole["answers"][entry.shown :] if a["from"]["session"] != session]
        if new:
            found.append({**{k: whole[k] for k in ("letter", "issue", "title", "state")}, "new_answers": new})
        with suppress(OSError):  # shown again next time, then
            sent.mark_shown(session, entry, len(letter.answers), closed=letter.closed is not None)
    return found
