"""What `caliper issue` shows of letters, and where an open one stops it (caliper's contract issues, E11)."""

from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from caliper.core.github import RATE_LIMIT
from caliper.core.reply import CommandFailedError, RefusalError
from caliper.issues import letters, sent
from caliper.issues.github import GitHub, Issue
from caliper.issues.letters import Letter, Post


class ErrorCode(StrEnum):
    OPEN_LETTERS = "open_letters"


TEXT_SHOWN = 1000  # characters of a letter's text; caliper letter list gives it whole


@dataclass(frozen=True)
class Mail:
    """The open letters on an issue and on its parents in this repo, and those this version cannot read."""

    own: list[tuple[Post, Letter]]
    unread: list[str]
    parents: dict[int, "Mail"] = field(default_factory=dict)  # by number, the nearest first

    def report(self) -> dict[str, Any]:
        """What the reply says of them: nothing when there are none."""
        found: dict[str, Any] = {}
        everyone = [self, *self.parents.values()]
        if still_open := [brief(*one) for mail in everyone for one in mail.own]:
            found["open"] = still_open
        if unread := [url for mail in everyone for url in mail.unread]:
            found["unread"] = unread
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
    return Mail([one for one in box.letters if one[1].closed is None], box.unread)


def around(gh: GitHub, n: int) -> Mail:
    """The letters on the issue and on each parent above it, up to one of another repo."""
    mail = on(gh, n)
    child = n
    while (parent := gh.parent(child)) is not None and parent.repo is None:
        mail.parents[parent.number] = on(gh, parent.number)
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


NO_LETTER = (letters.ErrorCode.NO_SUCH_LETTER, letters.ErrorCode.NOT_A_LETTER)  # and never one again


def news(mail: letters.GitHub, session: str) -> tuple[list[dict[str, Any]], list[str]]:
    """What came of the letters the session sent since it was last shown them, each once, and what went wrong with a
    letter: it hides no other. It costs a call to GitHub for each that is still open."""
    found, wrong = [], []
    for entry in sent.sent_by(session)[0]:
        if entry.closed:
            continue
        try:
            new = news_of(mail, session, entry)
        except Exception as e:
            wrong.append(f"{entry.letter}: {e}")
            if isinstance(e, CommandFailedError) and RATE_LIMIT.search(e.stderr):
                break  # every other read would fail too
            continue
        if new is not None:
            found.append(new)
    return found, wrong


def news_of(mail: letters.GitHub, session: str, entry: sent.Sent) -> dict[str, Any] | None:
    if (place := letters.POST.fullmatch(entry.letter)) is None:
        return None
    there = mail.of(place[1])
    try:
        post, letter = letters.read(there, int(place[3]))
    except RefusalError as e:
        if e.code not in NO_LETTER:
            raise
        _ = there.about  # refused when it is the repo that this login does not see
        mark(session, entry, entry.shown, closed=True)
        return {"letter": entry.letter, "title": entry.title, "state": "gone"}
    whole = letters.view(post, letter)
    new = [a for a in whole["answers"][entry.shown :] if a["from"]["session"] != session]
    mark(session, entry, len(letter.answers), closed=letter.closed is not None)
    if not new:
        return None
    return {**{k: whole[k] for k in ("letter", "issue", "title", "state", "closed") if k in whole}, "new_answers": new}


def mark(session: str, entry: sent.Sent, answers: int, *, closed: bool) -> None:
    with suppress(OSError):  # shown again next time, then
        sent.mark_shown(session, entry, answers, closed=closed)
