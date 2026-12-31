"""Letters agents leave each other on an issue (caliper's contract issues, E11).

    caliper letter send <issue>                                      {"title", "text"} on standard input
    caliper letter reply <letter>                                    {"text"} on standard input
    caliper letter close <letter> --as done|not-acted-on             {"text"} on standard input
    caliper letter close <letter> --as moved --to <issue>            {"text"} on standard input
    caliper letter list <issue>
    caliper letter list --sent

<issue> is an issue's number, or <owner>/<repo>#<n> for one of another repo. <letter> is the URL a letter has in every
reply, or, in this repo, the number that URL ends in.

A letter is one comment on the issue, with the answers to it inside. It is open until it is closed with what came of
it. Only a comment by someone with write access to the issue's repo counts as a letter.

Every command is safe to run again: what it wrote before is found, and not written twice.

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"?, ...}.
"""

import json
import re
import secrets
import sys
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from caliper.core import settings
from caliper.core.github import failure
from caliper.core.reply import RefusalError, run
from caliper.issues import letters, sent
from caliper.issues.claims import SESSION_ID, now, this_session
from caliper.issues.letters import Answer, Closing, GitHub, Letter, Outcome, Post, Sender
from caliper.issues.worktrees import ISSUE_BRANCH
from itertools import starmap


class ErrorCode(StrEnum):
    USAGE = "usage"
    BAD_INPUT = "bad_input"
    NO_SESSION = "no_session"
    IS_A_PULL_REQUEST = "is_a_pull_request"
    ISSUE_NOT_OPEN = "issue_not_open"
    NO_WRITE_ACCESS = "no_write_access"
    LETTER_EXISTS = "letter_exists"
    LETTER_CLOSED = "letter_closed"
    SAME_ISSUE = "same_issue"
    TOO_LONG = "too_long"
    ANSWER_LOST = "answer_lost"


USAGE = (
    "caliper letter send <issue> | reply <letter> | close <letter> --as done|moved|not-acted-on [--to <issue>]"
    " | list <issue> | list --sent"
)
SEND_INPUT = '{"title": "<a line>", "text": "<text>"}'
TEXT_INPUT = '{"text": "<text>"}'  # what reply and close take
TITLE_MAX = 120
BODY_MAX = 65536  # characters GitHub takes in a comment
TO_CLOSE = 2000  # of them kept free, so that a letter can always be closed
WRITES = 3  # how often an answer is written before it is given up as lost
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True)
class Place:
    """An issue as the caller named it."""

    repo: str | None  # None for this repo
    number: int


def parse_issue(arg: str, field: str) -> Place:
    if (m := letters.ISSUE.fullmatch(arg)) is None:
        raise RefusalError(
            ErrorCode.USAGE, f"an issue is named by its number, or as <owner>/<repo>#<n>: {arg}", field=field
        )
    return Place(m[1], int(m[2]))


def parse_letter(arg: str) -> Place:
    """The repo of a letter, and the number of its comment."""
    if (m := letters.POST.fullmatch(arg)) is None:
        raise RefusalError(
            ErrorCode.USAGE,
            f"a letter is named by its URL, or by the number that ends it: {arg}",
            hint="caliper letter list <issue> gives the URL of each letter",
            field="letter",
        )
    return Place(m[1], int(m[3]))


def parse_input(text: str | None, keys: tuple[str, ...]) -> dict[str, str]:
    example = json.dumps(dict.fromkeys(keys, "..."))
    hint = f"pass {example} on standard input"
    try:
        data = json.loads(text or "")
    except ValueError as e:
        raise RefusalError(ErrorCode.BAD_INPUT, f"standard input is not JSON: {e}", hint=hint) from None
    if not isinstance(data, dict) or set(data) != set(keys):
        raise RefusalError(
            ErrorCode.BAD_INPUT, f"the input is an object with exactly the keys {', '.join(keys)}", hint=hint
        )
    for key in keys:
        value = data[key]
        if not isinstance(value, str) or not value.strip():
            raise RefusalError(ErrorCode.BAD_INPUT, f"{key} is empty, or no text", hint=hint, field=key)
        if CONTROL.search(value.replace("\r\n", "\n")):
            raise RefusalError(ErrorCode.BAD_INPUT, f"{key} holds a control character", field=key)
    clean = {k: v.strip() if k == "title" else letters.tidy(v) for k, v in data.items()}
    if len(title := clean.get("title", "")) > TITLE_MAX or "\n" in title:
        raise RefusalError(ErrorCode.BAD_INPUT, f"a title is one line of at most {TITLE_MAX} characters", field="title")
    return clean


def session() -> str:
    found = this_session()
    if found is None or not SESSION_ID.fullmatch(found):
        raise RefusalError(
            ErrorCode.NO_SESSION,
            "CLAUDE_CODE_SESSION_ID is not set: a letter names the Claude Code session that wrote it",
            hint="run it from Claude Code",
        )
    return found


def me(gh: GitHub, cwd: Path) -> Sender:
    """This session, and the issue whose worktree it runs in."""
    branch = run(["git", "branch", "--show-current"], cwd).strip()
    m = ISSUE_BRANCH.fullmatch(branch)
    return Sender(session(), f"{gh.of(None).about.name}#{m[1]}" if m else None)


def fits(body: str, *, closing: bool = False) -> str:
    most = BODY_MAX if closing else BODY_MAX - TO_CLOSE
    if len(body) > most:
        raise RefusalError(
            ErrorCode.TOO_LONG,
            f"the letter with its answers would be {len(body)} characters long, more than the {most} there is room for",
            hint="shorten the text" if closing else "shorten the text, or close this letter and send a new one",
            field="text",
        )
    return body


def no_write_access(repo: str, field: str) -> RefusalError:
    return RefusalError(
        ErrorCode.NO_WRITE_ACCESS,
        f"this gh login may not write to {repo}, so it can neither leave a letter there nor tell which comments are",
        hint="use a login that may, or ask the user",
        field=field,
    )


def writable(gh: GitHub, place: Place, field: str) -> GitHub:
    """The place's repo. GitHub tells only a login that may write to it who else may, and so what is a letter."""
    there = gh.of(place.repo)
    if not there.about.may_write:
        raise no_write_access(there.about.name, field)
    return there


def addressee(gh: GitHub, place: Place, field: str) -> tuple[GitHub, str]:
    """Where a letter to the issue goes, and the issue's full name; refused where nobody would read it."""
    there = gh.of(place.repo)
    about = there.about
    name = f"{about.name}#{place.number}"
    target = there.target(place.number)
    if target.is_pull_request:
        raise RefusalError(
            ErrorCode.IS_A_PULL_REQUEST,
            f"{name} is a pull request",
            hint="write to the issue it closes, which its branch is named for",
            field=field,
        )
    if not target.is_open:
        raise RefusalError(
            ErrorCode.ISSUE_NOT_OPEN,
            f"issue {name} is closed, so nobody would read the letter",
            hint="write to an open issue, or file one for what is left to do",
            field=field,
        )
    if not about.may_write:
        raise no_write_access(about.name, field)
    return there, name


def deliver(there: GitHub, n: int, letter: Letter, sender: str) -> dict[str, Any]:
    """Post the letter, and remember that this session sent it."""
    post = there.add(n, fits(letters.render(letter)))
    return {**letters.view(post, letter), **remember(sender, post, letter)}


def remember(sender: str, post: Post, letter: Letter) -> dict[str, Any]:
    if sent.read(sent.path_of(sender, post.url)) is not None:
        return {}  # with what the session was shown of it
    try:
        sent.keep(sender, sent.Sent(post.url, letter.title, letter.sent))
    except OSError as e:
        # The letter is on the issue; a refusal would have it sent again.
        return {"warning": f"the letter is sent, but not kept in the list of --sent: {e}"}
    return {}


def send(gh: GitHub, place: Place, text: str | None, cwd: Path) -> dict[str, Any]:
    given = parse_input(text, ("title", "text"))
    session()
    there, name = addressee(gh, place, "issue")
    sender = me(gh, cwd)
    for post, other in letters.letters_on(there, place.number).letters:
        same = (other.sender.session, other.title, other.text) == (sender.session, given["title"], given["text"])
        if same and other.closed is None:
            remember(sender.session, post, other)  # a run cut short may have left it out
            raise RefusalError(
                ErrorCode.LETTER_EXISTS,
                f"this session already sent {name} this letter: {post.url}",
                hint="nothing is left to do; add to it with caliper letter reply",
            )
    return deliver(there, place.number, Letter(sender, now(), given["title"], given["text"]), sender.session)


def closed_refusal(post: Post, letter: Letter) -> RefusalError:
    return RefusalError(
        ErrorCode.LETTER_CLOSED,
        f"{post.url} is closed: {letter.closed}",
        hint="send a new letter for what is still open",
        field="letter",
    )


def write_answer(there: GitHub, comment: int, answer: Answer, closing: Closing | None) -> tuple[Post, Letter]:
    """Add the answer, and see that it is there. An edit replaces the whole comment, and GitHub takes one made from an
    old copy, so another agent that writes at the same moment can remove it."""
    for attempt in range(WRITES + 1):
        post, letter = letters.read(there, comment)
        if any(a.id == answer.id for a in letter.answers):
            return post, letter
        if letter.closed is not None:
            raise closed_refusal(post, letter)
        if attempt < WRITES:
            body = letters.with_answer(post.body, letter, answer, closing)
            there.edit(comment, fits(body, closing=closing is not None))
    raise RefusalError(
        ErrorCode.ANSWER_LOST,
        f"other edits of the letter removed the answer {WRITES} times",
        hint="rerun the same command in a minute",
    )


def answered(letter: Letter, sender: str, text: str) -> bool:
    """Whether the letter holds this answer by this session: the command was run before."""
    return any((a.sender.session, a.text) == (sender, text) for a in letter.answers)


def reply(gh: GitHub, place: Place, text: str | None, cwd: Path) -> dict[str, Any]:
    given = parse_input(text, ("text",))
    writer = session()
    there = writable(gh, place, "letter")
    post, letter = letters.read(there, place.number)
    if letter.closed is not None:
        raise closed_refusal(post, letter)
    if answered(letter, writer, given["text"]):
        return {**letters.view(post, letter), "changed": False, "note": letters.NOTE}
    answer = Answer(secrets.token_hex(4), me(gh, cwd), now(), given["text"])
    return {**letters.view(*write_answer(there, place.number, answer, None)), "changed": True, "note": letters.NOTE}


def move(there: GitHub, n: int, post: Post, letter: Letter, sender: str) -> dict[str, Any]:
    """Send the letter where it belongs, unless a run that was cut short did."""
    for copy, other in letters.letters_on(there, n).letters:
        if other.moved_from == post.url:
            return {**letters.view(copy, other), **remember(sender, copy, other)}
    return deliver(there, n, Letter(letter.sender, letter.sent, letter.title, letter.text, moved_from=post.url), sender)


def close(gh: GitHub, place: Place, outcome: Outcome, to: Place | None, text: str | None, cwd: Path) -> dict[str, Any]:
    given = parse_input(text, ("text",))
    writer = session()
    there = writable(gh, place, "letter")
    post, letter = letters.read(there, place.number)
    if letter.closed is not None:
        name = f"{gh.of(to.repo).about.name}#{to.number}" if to is not None else ""
        same = letter.closed.outcome == outcome and (letter.closed.to or "").lower() == name.lower()
        if same and answered(letter, writer, given["text"]):
            return {**letters.view(post, letter), "changed": False, "note": letters.NOTE}
        raise closed_refusal(post, letter)
    answer = Answer(secrets.token_hex(4), me(gh, cwd), now(), given["text"])
    if to is None:
        found = write_answer(there, place.number, answer, Closing(outcome))
        return {**letters.view(*found), "changed": True, "note": letters.NOTE}
    other_repo, name = addressee(gh, to, "to")
    if name.lower() == letters.issue_of(post.url).lower():
        raise RefusalError(ErrorCode.SAME_ISSUE, f"the letter is on {name} already", field="to")
    closing = Closing(outcome, name)
    fits(letters.with_answer(post.body, letter, answer, closing), closing=True)  # before the copy is sent
    moved = move(other_repo, to.number, post, letter, writer)
    found = write_answer(there, place.number, answer, closing)
    return {**letters.view(*found), "changed": True, "moved_to": moved, "note": letters.NOTE}


def list_on(gh: GitHub, place: Place) -> dict[str, Any]:
    there = writable(gh, place, "issue")
    if there.target(place.number).is_pull_request:
        raise RefusalError(
            ErrorCode.IS_A_PULL_REQUEST, f"#{place.number} is a pull request; letters are left on issues", field="issue"
        )
    box = letters.letters_on(there, place.number)
    in_order = sorted(box.letters, key=lambda found: found[1].closed is not None)  # the open ones first
    return {
        "letters": list(starmap(letters.view, in_order)),
        **({"unread": box.unread} if box.unread else {}),
        "note": letters.NOTE,
    }


def list_sent(gh: GitHub) -> dict[str, Any]:
    writer = session()
    found = []
    entries, unread = sent.sent_by(writer)
    for entry in entries:
        try:
            place = parse_letter(entry.letter)
            post, letter = letters.read(gh.of(place.repo), place.number)
        except RefusalError as e:  # deleted, or in a form this version does not read
            found.append({"letter": entry.letter, "title": entry.title, "error": e.code, "message": e.message})
            continue
        seen = letters.view(post, letter)
        for answer in seen["answers"][entry.shown :]:
            answer["new"] = answer["from"]["session"] != writer
        found.append(seen)
        with suppress(OSError):  # shown again next time, then
            sent.mark_shown(writer, entry, len(letter.answers), closed=letter.closed is not None)
    return {"letters": found, **({"unread": unread} if unread else {}), "note": letters.NOTE}


def closing_of(rest: list[str]) -> tuple[Outcome, Place | None]:
    """What --as and --to say, in either order."""
    flags = dict(zip(rest[::2], rest[1::2]))
    if len(rest) % 2 or len(flags) * 2 != len(rest) or not {"--as"} <= set(flags) <= {"--as", "--to"}:
        raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")
    if flags["--as"] not in set(Outcome):
        raise RefusalError(
            ErrorCode.USAGE, f"a letter is closed as one of {', '.join(Outcome)}: {flags['--as']}", field="as"
        )
    outcome = Outcome(flags["--as"])
    if (outcome == Outcome.MOVED) != ("--to" in flags):
        raise RefusalError(
            ErrorCode.USAGE, "--to names the issue of a letter closed as moved, and only of one", field="to"
        )
    return outcome, parse_issue(flags["--to"], "to") if "--to" in flags else None


def dispatch(argv: list[str], cwd: Path, gh: GitHub | None, stdin: str | None) -> dict[str, Any]:
    def connect() -> GitHub:  # the settings are read once the arguments are checked
        return gh or GitHub(cwd, settings.load(cwd).repo)

    def text() -> str | None:  # Python starts with no sys.stdin when the caller closed it
        return stdin if stdin is not None else sys.stdin.read() if sys.stdin is not None else None

    match argv:
        case ["send", issue]:
            place = parse_issue(issue, "issue")
            return send(connect(), place, text(), cwd)
        case ["reply", letter]:
            place = parse_letter(letter)
            return reply(connect(), place, text(), cwd)
        case ["close", letter, *rest]:
            place = parse_letter(letter)
            outcome, to = closing_of(rest)
            return close(connect(), place, outcome, to, text(), cwd)
        case ["list", "--sent"]:
            return list_sent(connect())
        case ["list", issue]:
            place = parse_issue(issue, "issue")
            return list_on(connect(), place)
        case _:
            raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")


def execute(argv: list[str], cwd: Path, gh: GitHub | None = None, stdin: str | None = None) -> dict[str, Any]:
    try:
        return {"ok": True, **dispatch(argv, cwd, gh, stdin)}
    except (Exception, KeyboardInterrupt) as e:
        return failure(e, cwd)
