"""Who holds an issue (caliper's contract issues, E4).

A claim is a comment on the issue that names a Claude Code session and says since when it holds the issue; whether that
session still runs is not known. Only a comment by someone with write access to the repo counts as a claim.
"""

import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum

from caliper.core.reply import RefusalError
from caliper.core.github import ISO
from caliper.issues.github import Comment, GitHub


class ErrorCode(StrEnum):
    CLAIMED = "claimed"
    BAD_CLAIM = "bad_claim"


# The claim is one comment on the issue; its first line carries the facts as JSON, the rest is for people.
CLAIM_MARK = "<!-- issue.py claim "

CLAIM_RE = re.compile(re.escape(CLAIM_MARK) + r"(\{.*?\}) -->")


@dataclass(frozen=True)
class Claim:
    session: str | None
    since: str
    finished: str | None = None

    def render(self) -> str:
        facts = json.dumps(asdict(self))
        who = f"session `{self.session}`" if self.session else "no session id (started outside Claude Code)"
        if self.finished:
            text = f"**Finished** {self.finished}. Held since {self.since} by {who}."
        else:
            text = f"**In progress** since {self.since}, held by {who}."
            if self.session:
                text += f"\n\nLeave it a letter with `caliper letter send`; `claude --resume {self.session}` opens it."
        return f"{CLAIM_MARK}{facts} -->\n{text}"


def now() -> str:
    return datetime.now(UTC).strftime(ISO)


def this_session() -> str | None:
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or None


SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")


def held_refusal(n: int, holder: Claim) -> RefusalError:
    """The refusal of a command on an issue another session holds: whom to ask, and how to take it over."""
    who = f"session {holder.session}" if holder.session else "a run without a session id"
    return RefusalError(
        ErrorCode.CLAIMED,
        f"issue #{n} is held by {who} since {holder.since}",
        hint=f"ask it with caliper letter send {n}, and look for its answer later; or, if the user says to take the "
        f"issue over, caliper issue claim {n} --force",
    )


def find_claim(gh: GitHub, n: int) -> tuple[int, Claim] | None:
    """The issue's latest claim comment, with its id."""
    return claim_in(gh, n, gh.comments(n))


def claim_in(gh: GitHub, n: int, comments: list[Comment]) -> tuple[int, Claim] | None:
    """The latest claim among issue n's comments, with its id.

    A comment by someone without write access is never a claim: an outsider can neither hold an issue
    nor, with a malformed one, stop a command.
    """
    found = None
    for comment in comments:
        if (m := CLAIM_RE.match(comment.body)) is None or not gh.is_writer(comment.author):
            continue
        try:
            facts = json.loads(m.group(1))
        except json.JSONDecodeError:
            facts = None
        if not isinstance(facts, dict) or not isinstance(facts.get("since"), str):
            raise RefusalError(
                ErrorCode.BAD_CLAIM,
                f"issue #{n} has a claim comment (id {comment.id}) whose first line is not one this script wrote",
                hint="fix its first line on GitHub, or delete the comment, then rerun",
            )
        found = comment.id, Claim(facts.get("session"), facts["since"], facts.get("finished"))
    return found


def held(found: tuple[int, Claim] | None) -> Claim | None:
    return found[1] if found is not None and found[1].finished is None else None
