"""Who holds an issue (caliper's contract issues, E4).

A claim is a comment on the issue that names a Claude Code session. That session is active (running on this machine),
dormant (not running, but its transcript is here, so it can be resumed) or gone (no transcript here). Only a comment by
someone with write access to the repo counts as a claim.
"""

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from caliper.core.reply import CommandFailedError, RefusalError
from caliper.core.github import ISO
from caliper.issues.github import Comment, GitHub


class ErrorCode(StrEnum):
    CLAIMED = "claimed"
    BAD_CLAIM = "bad_claim"
    UNSUPPORTED_CLAUDE = "unsupported_claude"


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
                text += f"\n\nAsk that session: `claude --resume {self.session}`"
        return f"{CLAIM_MARK}{facts} -->\n{text}"


def now() -> str:
    return datetime.now(UTC).strftime(ISO)


def this_session() -> str | None:
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or None


# The files of Claude Code read here are not documented: each running session keeps sessions/<pid>.json,
# and each session's transcript is projects/<folder>/<session>.jsonl. They were read as they are in this
# version; an older one is refused, and a newer one that writes them differently is refused by its shape.
CLAUDE_MIN_VERSION = "2.1.316"

SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")


class SessionState(StrEnum):
    ACTIVE = "active"  # running on this machine
    DORMANT = "dormant"  # not running, but its transcript is here: claude --resume brings it back
    GONE = "gone"  # no transcript on this machine: it cannot be resumed from here


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def version_key(version: str) -> tuple[int, ...] | None:
    return tuple(int(p) for p in version.split(".")) if re.fullmatch(r"[0-9]+(\.[0-9]+)*", version) else None


def unsupported(message: str, hint: str | None = None) -> RefusalError:
    return RefusalError(
        ErrorCode.UNSUPPORTED_CLAUDE,
        message,
        hint=hint
        or f"rerun; if it stays, this Claude Code keeps its session files differently from {CLAUDE_MIN_VERSION}: "
        "update running_sessions in caliper.issues.claims to read them",
    )


# How ps -o lstart= gives a start time in English (LC_ALL=C); Claude Code writes procStart so, in UTC.
LSTART = "%a %b %d %H:%M:%S %Y"


def iso_from_lstart(text: str) -> str | None:
    try:
        return datetime.strptime(text.strip(), LSTART).replace(tzinfo=UTC).strftime(ISO)
    except ValueError:
        return None


def process_started(pid: int) -> str | None:
    """When the process started, or None when no such process runs."""
    argv = ["ps", "-p", str(pid), "-o", "lstart="]
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, check=False, env={**os.environ, "LC_ALL": "C", "TZ": "UTC"}
        )
    except OSError as e:  # no ps, or one this process may not run
        raise CommandFailedError(argv, str(e)) from e
    # ps exits 1 and says nothing when no such process runs; anything else it says is a failure, not an answer.
    if proc.stderr.strip():
        raise CommandFailedError(argv, proc.stderr)
    if not proc.stdout.strip():
        return None
    if (started := iso_from_lstart(proc.stdout)) is None:
        raise CommandFailedError(argv, f"printed {proc.stdout.strip()!r}, not a start time of the form {LSTART}")
    return started


def running_sessions() -> set[str]:
    """The sessions running on this machine: each keeps a file naming its process, removed when it exits."""
    folder = claude_dir() / "sessions"
    if not folder.is_dir():
        msg = f"{folder} is not a folder; Claude Code keeps a file there for each running session"
        raise unsupported(msg)
    oldest = tuple(int(p) for p in CLAUDE_MIN_VERSION.split("."))
    running = set()
    for path in sorted(folder.glob("*.json")):
        try:
            facts = json.loads(path.read_text())
        except FileNotFoundError:
            continue  # its session exited since the folder was listed
        except (OSError, ValueError) as e:
            msg = f"{path} cannot be read as JSON: {e}"
            raise unsupported(msg) from e
        if not isinstance(facts, dict):
            facts = {}
        session, pid, started, version = (facts.get(k) for k in ("sessionId", "pid", "procStart", "version"))
        typed = isinstance(session, str) and isinstance(pid, int) and isinstance(started, str)
        if not typed or not isinstance(version, str):
            msg = f"{path} lacks sessionId, pid, procStart or version"
            raise unsupported(msg)
        if (since := iso_from_lstart(started)) is None:
            msg = f"{path} gives procStart as {started!r}, not as ps -o lstart= does"
            raise unsupported(msg)
        # A process that started at another time holds a pid reused after the session's crash; a file left
        # by a session that is not running says nothing, whatever its version.
        if process_started(pid) != since:
            continue
        if (key := version_key(version)) is None:
            msg = f"session {session} gives its Claude Code version as {version!r}, which is not a version"
            raise unsupported(msg)
        if key < oldest:
            msg = (
                f"session {session} runs Claude Code {version}, older than {CLAUDE_MIN_VERSION}, the oldest this reads"
            )
            raise unsupported(msg, hint="exit that session, or update Claude Code and restart it, then rerun")
        running.add(session)
    return running


def last_active(session: str) -> str | None:
    """When the session's transcript last changed, or None when this machine has none."""
    if not SESSION_ID.fullmatch(session):
        return None
    # A session is filed under the folder it started in, the main checkout or a worktree.
    times = [p.stat().st_mtime for p in (claude_dir() / "projects").glob(f"*/{session}.jsonl")]
    return datetime.fromtimestamp(max(times), UTC).strftime(ISO) if times else None


def liveness(holder: Claim) -> dict[str, Any]:
    """The state of the session that holds a claim, and when a dormant one was last active."""
    if holder.session is not None and holder.session == this_session():
        return {"state": SessionState.ACTIVE, "last_active": None}
    if holder.session is None:  # claimed before every claim named its session: nothing to resume
        return {"state": SessionState.GONE, "last_active": None}
    if holder.session in running_sessions():
        return {"state": SessionState.ACTIVE, "last_active": None}
    if (when := last_active(holder.session)) is not None:
        return {"state": SessionState.DORMANT, "last_active": when}
    return {"state": SessionState.GONE, "last_active": None}


def held_refusal(n: int, holder: Claim, state: dict[str, Any]) -> RefusalError:
    """The refusal of a command on an issue another session holds: whom to ask, and how to take it over."""
    who = f"session {holder.session}" if holder.session else "a run without a session id"
    since = f"since {holder.since}"
    take = f"caliper issue claim {n}"
    match state["state"]:
        case SessionState.ACTIVE:
            return RefusalError(
                ErrorCode.CLAIMED,
                f"issue #{n} is held by {who}, running on this machine, {since}",
                hint=f"ask it in its terminal; or ask the user whether to take it over with {take} --force",
            )
        case SessionState.DORMANT:
            return RefusalError(
                ErrorCode.CLAIMED,
                f"issue #{n} is held by {who}, not running (last active {state['last_active']}), {since}",
                hint=f"ask it with claude --resume {holder.session}; or, if the user agrees, {take}",
            )
        case _:
            return RefusalError(
                ErrorCode.CLAIMED,
                f"issue #{n} is held by {who}, which cannot be resumed on this machine, {since}",
                hint=f"if the user agrees, {take}",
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
