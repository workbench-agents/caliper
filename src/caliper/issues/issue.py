"""Start or finish work on an issue (caliper's contract issues, E4), and mark its PR reviewed and ready (E5).

    caliper issue start <n> <slug>
    caliper issue status <n>
    caliper issue claim <n> [--force]
    caliper issue next
    caliper issue list
    caliper issue ready <n>
    caliper issue draft <n>
    caliper issue finish <n> [--not-planned]

An issue split into sub-issues is worked through them: start refuses it, next steps into it,
and the finish of its last open sub-issue closes it and removes its branch.

Only issues and comments by people with write access to the repo count as phases and claims.

A claim names the Claude Code session that holds it, which is active (running on this machine),
dormant (not running, but its transcript is here, so it can be resumed) or gone (no transcript here).

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"?, ...}.
"""

import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from functools import cached_property
from pathlib import Path
from typing import Any

from caliper.core import settings

REVIEWED = "pr:reviewed"
REVIEWED_COLOR, REVIEWED_ABOUT = "5319E7", "PR: its current commits were reviewed; ready to merge"
LABELS_WORKFLOW = "pr-labels.yml"  # removes REVIEWED when a PR gets new commits


class ErrorCode(StrEnum):
    USAGE = "usage"
    ISSUE_NOT_OPEN = "issue_not_open"
    OPEN_PR = "open_pr"
    NO_OPEN_PR = "no_open_pr"
    LABELS_RUN_UNFINISHED = "labels_run_unfinished"
    BRANCH_WITHOUT_PR = "branch_without_pr"
    BRANCH_MOVED = "branch_moved"
    PATH_EXISTS = "path_exists"
    DIRTY_WORKTREE = "dirty_worktree"
    LOCKED_WORKTREE = "locked_worktree"
    MISSING_WORKTREE = "missing_worktree"
    CHECKED_OUT_IN_MAIN = "checked_out_in_main"
    NO_MERGED_PR = "no_merged_pr"
    OPEN_SUB_ISSUES = "open_sub_issues"
    SUB_ISSUES_CLOSED = "sub_issues_closed"
    NOT_ON_PROJECT = "not_on_project"
    CLAIMED = "claimed"
    CLAIM_ACTIVE = "claim_active"
    BAD_CLAIM = "bad_claim"
    NO_SESSION = "no_session"
    UNSUPPORTED_CLAUDE = "unsupported_claude"
    NOT_STARTED = "not_started"
    BAD_PHASE_TITLE = "bad_phase_title"
    RATE_LIMITED = "rate_limited"
    COMMAND_FAILED = "command_failed"
    INTERRUPTED = "interrupted"
    INTERNAL = "internal"


class RefusalError(Exception):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        hint: str | None = None,
        field: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.field = field


class CommandFailedError(Exception):
    def __init__(self, argv: list[str], stderr: str) -> None:
        super().__init__(f"{' '.join(argv)}: {stderr.strip()}")
        self.argv = argv
        self.stderr = stderr


def run(argv: list[str], cwd: Path) -> str:
    proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise CommandFailedError(argv, proc.stderr or proc.stdout)
    return proc.stdout


RATE_LIMIT = re.compile(r"rate limit", re.IGNORECASE)  # gh says "API rate limit exceeded" or "secondary rate limit"
SECONDARY = re.compile(r"secondary rate limit", re.IGNORECASE)


def rate_limited(e: CommandFailedError, cwd: Path) -> dict[str, Any] | None:
    """The refusal for a gh command GitHub turned down for its rate limit, or None for any other failure.

    Retrying at once spends no less, and GitHub may block a token that keeps going, so the refusal says
    when to rerun: in a minute for a secondary limit, as GitHub asks, or else when the budget resets. A
    query is turned down when it costs more than is left, so the budget need not read 0: the one of the
    GraphQL and REST budgets with the fewest points left is the one spent.
    """
    if e.argv[:1] != ["gh"] or not RATE_LIMIT.search(e.stderr):
        return None
    when = "in a minute"
    if not SECONDARY.search(e.stderr):
        try:  # reading the limits costs nothing against them
            resources = json.loads(run(["gh", "api", "rate_limit"], cwd))["resources"]
            spent = min((resources[r] for r in ("graphql", "core")), key=lambda r: r["remaining"] / r["limit"])
            reset = datetime.fromtimestamp(int(spent["reset"]), UTC).strftime(ISO)
            when = f"after {reset}, when GitHub resets the budget"
        except (CommandFailedError, ValueError, KeyError, TypeError, ZeroDivisionError):
            when = "after the budget resets"
    return {
        "ok": False,
        "error": ErrorCode.RATE_LIMITED,
        "message": str(e),
        "hint": f"rerun {when}; gh api rate_limit --jq .resources.graphql shows what is left",
    }


@dataclass(frozen=True)
class PR:
    number: int
    state: str  # OPEN, CLOSED or MERGED
    head: str


@dataclass(frozen=True)
class Issue:
    number: int
    state: str  # OPEN or CLOSED
    title: str


# Anyone may open an issue or comment on one (CONTRIBUTING.md), but only people with write access to the
# repo file phases and leave claims: what others write is never read as either. GitHub gives each issue and
# comment its author's association with the repo, which settles it for the owner and for an outsider. On a repo an
# organization owns, though, MEMBER is any member of the organization and COLLABORATOR anyone invited, with read
# access only among them, so their permission on the repo is looked up, as the workflows lock-own-threads.yml and
# outsider-forms.yml do.
MAY_WRITE = frozenset({"MEMBER", "COLLABORATOR"})
WRITE = frozenset({"admin", "write"})  # what the permission reads for write, maintain, admin and custom roles on them


@dataclass(frozen=True)
class Author:
    login: str | None  # None for a deleted account
    association: str  # with the repo: OWNER, MEMBER, COLLABORATOR, NONE...

    @classmethod
    def of(cls, node: dict[str, Any]) -> "Author":
        """The author of an issue or comment, as a GraphQL query gives it."""
        return cls((node["author"] or {}).get("login"), node["authorAssociation"])


class Writers:
    """Tells who has write access to the repo; a base of each piece's GitHub."""

    repo_dir: Path

    @cached_property
    def _permissions(self) -> dict[str, str]:
        return {}

    def permission(self, login: str) -> str:
        path = f"repos/{{owner}}/{{repo}}/collaborators/{login}/permission"
        return run(["gh", "api", path, "--jq", ".permission"], self.repo_dir).strip()

    def is_writer(self, author: Author) -> bool:
        if author.association == "OWNER":
            return True
        if author.association not in MAY_WRITE or author.login is None:
            return False
        if author.login not in self._permissions:  # each person is looked up once a command
            self._permissions[author.login] = self.permission(author.login)
        return self._permissions[author.login] in WRITE


def unknown_owner(owner: str) -> settings.SettingsError:
    # repositoryOwner answers null, not an error, for a login GitHub does not know.
    return settings.SettingsError(
        message=f"GitHub has no user or organization {owner!r}, the {settings.REPO}.owner in {settings.FILE}",
        hint="Write the user or organization the GitHub Project belongs to, as its URL shows it.",
        field=f"{settings.REPO}.owner",
    )


@dataclass(frozen=True)
class Comment:
    id: int
    body: str
    author: Author


@dataclass(frozen=True)
class OpenIssue:
    issue: Issue
    author: Author
    is_phase: bool = False  # labelled phase, whoever filed it
    parent: int | None = None  # None too for a parent in another repo
    priority: str | None = None  # its Priority on the repo's project


OPEN_ISSUES = """
query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    issues(states: OPEN, first: 100, after: $endCursor) {
      nodes {
        number title
        comments(last: 100) { totalCount nodes { databaseId body authorAssociation author { login } } }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

# The issue's items on projects, and the project's Status field: what set_status needs, at about one point.
STATUS_TARGET = """
query($owner: String!, $name: String!, $number: Int!, $login: String!, $project: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) { projectItems(first: 100, includeArchived: false) { nodes { id project { id } } } }
  }
  repositoryOwner(login: $login) {
    ... on ProjectV2Owner {
      projectV2(number: $project) {
        id
        field(name: "Status") { ... on ProjectV2SingleSelectField { id options { id name } } }
      }
    }
  }
}
"""

# What `next` plans from: gh issue list gives neither an issue's author association nor its Priority.
OPEN_PLAN = """
query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    issues(states: OPEN, first: 100, after: $endCursor) {
      nodes {
        number title authorAssociation author { login }
        repository { nameWithOwner }
        labels(first: 100) { nodes { name } }
        parent { number repository { nameWithOwner } }
        projectItems(first: 20, includeArchived: false) {
          nodes {
            project { number owner { ... on Organization { login } ... on User { login } } }
            fieldValueByName(name: "Priority") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
          }
        }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""


class GitHub(Writers):
    def __init__(self, repo_dir: Path, repo: settings.RepoSettings) -> None:
        self.repo_dir = repo_dir
        self.owner = repo.owner
        self.project = str(repo.project)

    def _gh(self, *args: str) -> str:
        return run(["gh", *args], self.repo_dir)

    def _json(self, *args: str) -> Any:
        return json.loads(self._gh(*args))

    def issue_state(self, n: int) -> tuple[str, str]:
        data = self._json("issue", "view", str(n), "--json", "state,stateReason")
        return data["state"], data.get("stateReason") or ""

    def open_prs_linked(self, n: int) -> list[int]:
        prs = self._json(
            "pr", "list", "--state", "open", "--limit", "200",
            "--json", "number,closingIssuesReferences",
        )  # fmt: skip
        return [pr["number"] for pr in prs if any(ref["number"] == n for ref in pr["closingIssuesReferences"])]

    def prs_of_branch(self, branch: str) -> list[PR]:
        prs = self._json(
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "all",
            "--json",
            "number,state,headRefOid",
        )
        return [PR(p["number"], p["state"], p["headRefOid"]) for p in prs]

    def pr_head(self, pr: int) -> tuple[str, str]:
        """The PR's branch and its head commit, as GitHub has them."""
        data = self._json("pr", "view", str(pr), "--json", "headRefName,headRefOid")
        return data["headRefName"], data["headRefOid"]

    def labels_runs(self, sha: str) -> list[str]:
        """The status of each run of the labels workflow on the commit."""
        runs = self._json("run", "list", "--workflow", LABELS_WORKFLOW, "--commit", sha, "--json", "status")
        return [r["status"] for r in runs]

    def set_reviewed(self, pr: int, *, reviewed: bool) -> None:
        # The label is made first, so a repo set up before it was renamed from pr:ai-reviewed needs no step of its own.
        self._gh("label", "create", REVIEWED, "--color", REVIEWED_COLOR, "--description", REVIEWED_ABOUT, "--force")
        self._gh("pr", "edit", str(pr), "--add-label" if reviewed else "--remove-label", REVIEWED)

    def set_draft(self, pr: int, *, draft: bool) -> None:
        self._gh("pr", "ready", str(pr), *(["--undo"] if draft else []))

    def develop(self, n: int, branch: str) -> None:
        self._gh("issue", "develop", str(n), "--name", branch, "--base", "main")

    def close(self, n: int, reason: str) -> None:
        self._gh("issue", "close", str(n), "--reason", reason)

    def reopen(self, n: int) -> None:
        self._gh("issue", "reopen", str(n))

    def set_status(self, n: int, status: str) -> None:
        # One small query: gh project item-list reads every item with all its field values, which GitHub
        # prices at hundreds of points a call, whatever the board's size.
        out = self._gh(
            "api", "graphql", "-F", "owner={owner}", "-F", "name={repo}", "-F", f"number={n}",
            "-f", f"login={self.owner}", "-F", f"project={self.project}", "-f", f"query={STATUS_TARGET}",
        )  # fmt: skip
        data = json.loads(out)["data"]
        if data["repositoryOwner"] is None:
            raise unknown_owner(self.owner)
        project = data["repositoryOwner"]["projectV2"]
        status_field = project["field"]
        if status_field is None:
            msg = f"project {self.project} has no Status field"
            raise RuntimeError(msg)
        option = next((o for o in status_field["options"] if o["name"] == status), None)
        if option is None:
            msg = f"project {self.project} has no Status option {status!r}"
            raise RuntimeError(msg)
        items = [i for i in data["repository"]["issue"]["projectItems"]["nodes"] if i]  # None: a project not readable
        item = next((i for i in items if i["project"]["id"] == project["id"]), None)
        if item is None:
            raise RefusalError(ErrorCode.NOT_ON_PROJECT, f"issue #{n} is not on project {self.project}")
        self._gh(
            "project", "item-edit", "--project-id", project["id"], "--id", item["id"],
            "--field-id", status_field["id"], "--single-select-option-id", option["id"],
        )  # fmt: skip

    def comments(self, n: int) -> list[Comment]:
        out = self._gh(
            "api", "--paginate", f"repos/{{owner}}/{{repo}}/issues/{n}/comments",
            "--jq", ".[] | {id, body, author_association, login: .user.login}",
        )  # fmt: skip
        return [
            Comment(c["id"], c["body"], Author(c["login"], c["author_association"]))
            for line in out.splitlines()
            if line
            for c in [json.loads(line)]
        ]

    def add_comment(self, n: int, body: str) -> None:
        self._gh("api", "-X", "POST", f"repos/{{owner}}/{{repo}}/issues/{n}/comments", "-f", f"body={body}")

    def edit_comment(self, comment_id: int, body: str) -> None:
        self._gh("api", "-X", "PATCH", f"repos/{{owner}}/{{repo}}/issues/comments/{comment_id}", "-f", f"body={body}")

    def open_issues_with_comments(self) -> list[tuple[Issue, list[Comment]]]:
        """Every open issue with its comments, in one paginated query rather than a call per issue."""
        out = self._gh(
            "api", "graphql", "--paginate", "-F", "owner={owner}", "-F", "name={repo}", "-f", f"query={OPEN_ISSUES}",
            "--jq", ".data.repository.issues.nodes[]",
        )  # fmt: skip
        found = []
        for line in out.splitlines():
            if not line:
                continue
            node = json.loads(line)
            comments = node["comments"]
            # The query reads an issue's last 100 comments; one with more is read in full on its own.
            if comments["totalCount"] > len(comments["nodes"]):
                read = self.comments(node["number"])
            else:
                read = [Comment(c["databaseId"], c["body"], Author.of(c)) for c in comments["nodes"]]
            found.append((Issue(node["number"], "OPEN", node["title"]), read))
        return found

    def issues_to_plan(self) -> list[OpenIssue]:
        """Every open issue, whoever filed it, with what `next` plans from, in one paginated query."""
        out = self._gh(
            "api", "graphql", "--paginate", "-F", "owner={owner}", "-F", "name={repo}", "-f", f"query={OPEN_PLAN}",
            "--jq", ".data.repository.issues.nodes[]",
        )  # fmt: skip
        return [self._open_issue(json.loads(line)) for line in out.split("\n") if line]

    def _open_issue(self, node: dict[str, Any]) -> OpenIssue:
        parent = node["parent"]
        ours = parent is not None and parent["repository"] == node["repository"]
        priority = None
        for item in node["projectItems"]["nodes"]:
            if item is None:  # on a project not readable
                continue
            project = item["project"]
            if (str(project["number"]), project["owner"]["login"].lower()) == (self.project, self.owner.lower()):
                priority = (item["fieldValueByName"] or {}).get("name")
        return OpenIssue(
            Issue(node["number"], "OPEN", node["title"]),
            Author.of(node),
            is_phase=any(label["name"] == "phase" for label in node["labels"]["nodes"]),
            parent=parent["number"] if ours else None,
            priority=priority,
        )

    def _linked(self, n: int, kind: str) -> list[Issue]:
        data = self._json("issue", "view", str(n), "--json", kind)[kind]
        # gh reads one page; a longer list would be cut short without saying so.
        if data["totalCount"] > len(data["nodes"]):
            msg = f"issue #{n} has {data['totalCount']} {kind}, more than gh returned ({len(data['nodes'])})"
            raise RuntimeError(msg)
        return [Issue(i["number"], i["state"], i["title"]) for i in data["nodes"]]

    def sub_issues(self, n: int) -> list[Issue]:
        return self._linked(n, "subIssues")

    def blockers(self, n: int) -> list[Issue]:
        return self._linked(n, "blockedBy")

    def parent(self, n: int) -> Issue | None:
        p = self._json("issue", "view", str(n), "--json", "parent")["parent"]
        return Issue(p["number"], p["state"], p["title"]) if p else None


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


# Every time this script writes or compares is ISO-8601, to the second, in UTC.
ISO = "%Y-%m-%dT%H:%M:%SZ"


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
        "update running_sessions in caliper.issues.issue to read them",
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


# A branch name can be reused, so it can have several PRs: its open one counts, else the latest.
def branch_pr(prs: list[PR]) -> PR | None:
    return next((p for p in prs if p.state == "OPEN"), None) or max(prs, key=lambda p: p.number, default=None)


ISSUE_BRANCH = re.compile(r"([1-9][0-9]*)-[^/]*")


@dataclass
class Repo:
    main_dir: Path
    removed: list[dict[str, str]] = field(default_factory=list)

    @classmethod
    def at(cls, cwd: Path) -> "Repo":
        common = run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd)
        return cls(Path(common.strip()).parent)

    @property
    def worktrees_dir(self) -> Path:
        return self.main_dir.parent / f"{self.main_dir.name}-worktrees"

    def worktree_path(self, branch: str) -> Path:
        return self.worktrees_dir / f"{self.main_dir.name}-{branch}"

    def git(self, *args: str) -> str:
        return run(["git", *args], self.main_dir)

    def oid(self, ref: str) -> str | None:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            cwd=self.main_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else None

    def is_ancestor(self, a: str, b: str) -> bool:
        argv = ["git", "merge-base", "--is-ancestor", a, b]
        proc = subprocess.run(argv, cwd=self.main_dir, capture_output=True, check=False)
        return proc.returncode == 0

    def merge_base(self, a: str, b: str) -> str | None:
        argv = ["git", "merge-base", a, b]
        proc = subprocess.run(argv, cwd=self.main_dir, capture_output=True, text=True, check=False)
        return proc.stdout.strip() if proc.returncode == 0 else None

    def builds_on(self, head: str, tip: str) -> bool:
        # A branch cut from main after a merge commit also descends from the merged head, but
        # its fork point with main lies past that head; the PR's own branch forks at or before it.
        if not self.is_ancestor(head, tip):
            return False
        fork = self.merge_base(tip, "refs/remotes/origin/main")
        return fork is None or fork == head or not self.is_ancestor(head, fork)

    def pr_of(self, gh: GitHub, branch: str) -> PR | None:
        pr = branch_pr(gh.prs_of_branch(branch))
        if pr is None or pr.state == "OPEN":
            return pr
        # gh finds PRs by branch name: a branch that does not build on a closed or merged PR's
        # head is a new branch reusing the name, with no PR of its own yet.
        refs = (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}")
        oids = [oid for ref in refs if (oid := self.oid(ref)) is not None]
        return pr if all(self.builds_on(pr.head, oid) for oid in oids) else None

    def issue_branches(self, n: int) -> list[str]:
        return self.branches_by_issue().get(n, [])

    def branches_by_issue(self) -> dict[int, list[str]]:
        """Each issue's branches, here or on origin: a branch <n>-<slug> is issue n's, with no / in the slug."""
        self.git("fetch", "-q", "--prune", "origin")
        local = self.git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads")
        remote = self.git("for-each-ref", "--format=%(refname:lstrip=3)", "refs/remotes/origin")
        by_issue: dict[int, list[str]] = {}
        for b in sorted(set(local.split()) | set(remote.split())):
            if (m := ISSUE_BRANCH.fullmatch(b)) is not None:
                by_issue.setdefault(int(m.group(1)), []).append(b)
        return by_issue

    def worktree_entry(self, branch: str) -> dict[str, str] | None:
        blocks = self.git("worktree", "list", "--porcelain").strip().split("\n\n")
        entries = [dict(line.partition(" ")[::2] for line in b.splitlines()) for b in blocks]
        return next((e for e in entries if e.get("branch") == f"refs/heads/{branch}"), None)

    def worktree_of(self, branch: str) -> Path | None:
        entry = self.worktree_entry(branch)
        return Path(entry["worktree"]) if entry else None

    def check_removable(self, branch: str, pr: PR | None) -> None:
        """Every check that removing the branch depends on, so a refusal deletes nothing.

        pr is None for the branch of an issue that was split: its work went to the sub-issues.
        """
        for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
            oid = self.oid(ref)
            if pr is not None and oid is not None and oid != pr.head:
                raise RefusalError(
                    ErrorCode.BRANCH_MOVED,
                    f"{ref} has commits since PR #{pr.number} was closed or merged; not deleting anything",
                    hint="open a PR for them, or delete the branch by hand if abandoned",
                )
        entry = self.worktree_entry(branch)
        if entry is None:
            return
        wt = entry["worktree"]
        if Path(wt).resolve() == self.main_dir.resolve():
            raise RefusalError(
                ErrorCode.CHECKED_OUT_IN_MAIN,
                f"{branch} is checked out in the main checkout; not deleting anything",
                hint=f"git -C {wt} switch main, then rerun",
            )
        if "prunable" in entry or not Path(wt).is_dir():
            raise RefusalError(
                ErrorCode.MISSING_WORKTREE,
                f"{wt} is gone but still registered; not deleting anything",
                hint="git worktree prune, then rerun",
            )
        if "locked" in entry:
            raise RefusalError(
                ErrorCode.LOCKED_WORKTREE,
                f"{wt} is locked; not deleting anything",
                hint=f"git worktree unlock {wt}, then rerun",
            )
        if run(["git", "status", "--porcelain"], Path(wt)).strip():
            raise RefusalError(
                ErrorCode.DIRTY_WORKTREE,
                f"{wt} has changes or untracked files; not deleting anything",
                hint="clean it and rerun",
            )

    def remove_branch(self, branch: str, pr: PR | None) -> None:
        done = {"branch": branch}
        # A branch without a PR takes commits with it that are nowhere else. Its heads are reported:
        # git keeps the commits for a while after (about two weeks by default), and
        # git branch <name> <head> brings them back.
        head: dict[str, str] = {}
        if pr is None:
            local, remote = self.oid(f"refs/heads/{branch}"), self.oid(f"refs/remotes/origin/{branch}")
            if (first := local or remote) is not None:
                head["head"] = first
            if local is not None and remote is not None and local != remote:
                head["remote_head"] = remote
        try:
            wt = self.worktree_of(branch)
            if wt is not None:
                self.git("worktree", "remove", str(wt))
                done["worktree"] = str(wt)
            if self.oid(f"refs/heads/{branch}") is not None:
                self.git("branch", "-q", "-D", branch)
                done["local"] = "deleted"
            if self.oid(f"refs/remotes/origin/{branch}") is not None:
                done["remote"] = self.delete_remote(branch)
        finally:
            if len(done) > 1:
                self.removed.append(done | head)

    def delete_remote(self, branch: str) -> str:
        try:
            self.git("push", "-q", "origin", "--delete", branch)
        except CommandFailedError:
            # GitHub deletes a merged PR's branch on its own, and may do so after the fetch saw it.
            if self.git("ls-remote", "--heads", "origin", f"refs/heads/{branch}").strip():
                raise
            self.git("update-ref", "-d", f"refs/remotes/origin/{branch}")
            return "already gone"
        return "deleted"


def numbers(issues: list[Issue]) -> str:
    return ", ".join(f"#{i.number}" for i in issues)


def refuse_split(gh: GitHub, n: int) -> None:
    """An issue with sub-issues is never worked itself: finish would remove its branch without a PR."""
    if not (subs := gh.sub_issues(n)):
        return
    if still := [s for s in subs if s.state == "OPEN"]:
        raise RefusalError(
            ErrorCode.OPEN_SUB_ISSUES,
            f"issue #{n} is worked through its sub-issues; {numbers(still)} still open",
            hint=f"caliper issue start {still[0].number} <slug>",
        )
    raise RefusalError(
        ErrorCode.SUB_ISSUES_CLOSED,
        f"issue #{n} is worked through its sub-issues, and all of them are closed",
        hint=f"caliper issue finish {n}; for more work, file a sub-issue and start that",
    )


@dataclass(frozen=True)
class Step[C]:
    name: str
    check: Callable[[C], None] | None = None  # only reads, and may refuse
    apply: Callable[[C], None] | None = None  # writes


def run_steps[C](steps: list[Step[C]], c: C) -> None:
    # A command is a list of steps. Every check runs before the first apply, so a refusal writes
    # nothing. A check and a write that belong at different places in the order are two steps.
    for step in steps:
        if step.check is not None:
            step.check(c)
    for step in steps:
        if step.apply is not None:
            step.apply(c)


@dataclass
class Context:
    """What the steps of one command share: its arguments, what its checks found, and its reply."""

    repo: Repo
    gh: GitHub
    n: int
    result: dict[str, Any] = field(default_factory=dict, kw_only=True)


def issue_is_open(c: Context) -> None:
    if c.gh.issue_state(c.n)[0] != "OPEN":
        raise RefusalError(ErrorCode.ISSUE_NOT_OPEN, f"issue #{c.n} is not open")


def issue_is_not_split(c: Context) -> None:
    refuse_split(c.gh, c.n)


@dataclass
class HeldContext(Context):
    found: tuple[int, Claim] | None = field(default=None, kw_only=True)
    holder: Claim | None = field(default=None, kw_only=True)


def no_other_session_holds_it(c: HeldContext) -> None:
    c.found = find_claim(c.gh, c.n)
    c.holder = held(c.found)
    if c.holder is not None and c.holder.session != this_session():
        raise held_refusal(c.n, c.holder, liveness(c.holder))


def in_a_session(c: Context) -> None:
    # A claim names the session that holds it, so it can be asked, resumed and told from a gone one.
    if this_session() is None:
        raise RefusalError(
            ErrorCode.NO_SESSION,
            "CLAUDE_CODE_SESSION_ID is not set: a claim needs the id of the Claude Code session that holds it",
            hint="run this from a Claude Code session",
        )


@dataclass
class StartContext(HeldContext):
    branch: str
    path: Path
    stale: list[tuple[str, PR]] = field(default_factory=list)


def no_open_pr(c: StartContext) -> None:
    if open_prs := c.gh.open_prs_linked(c.n):
        raise RefusalError(
            ErrorCode.OPEN_PR,
            f"issue #{c.n} already has open PR {', '.join(f'#{p}' for p in open_prs)}",
            hint="continue in its worktree",
        )


def stale_branches_are_removable(c: StartContext) -> None:
    for b in c.repo.issue_branches(c.n):
        pr = c.repo.pr_of(c.gh, b)
        if pr is None:
            raise RefusalError(
                ErrorCode.BRANCH_WITHOUT_PR,
                f"branch {b} has no PR yet",
                hint=f"continue in it (run caliper issue claim {c.n} if it has no claim), or delete it by hand",
            )
        if pr.state == "OPEN":
            raise RefusalError(
                ErrorCode.OPEN_PR,
                f"branch {b} has open PR #{pr.number}",
                hint="continue in its worktree",
            )
        c.repo.check_removable(b, pr)
        c.stale.append((b, pr))


def remove_stale_branches(c: StartContext) -> None:
    for b, pr in c.stale:
        c.repo.remove_branch(b, pr)


def path_is_free(c: StartContext) -> None:
    reused = {wt.resolve() for b, _ in c.stale if (wt := c.repo.worktree_of(b)) is not None}
    if c.path.exists() and c.path.resolve() not in reused:
        raise RefusalError(ErrorCode.PATH_EXISTS, f"{c.path} already exists")


def create_worktree(c: StartContext) -> None:
    c.gh.develop(c.n, c.branch)
    c.repo.git("fetch", "-q", "origin", c.branch)
    c.repo.worktrees_dir.mkdir(exist_ok=True)
    c.repo.git("worktree", "add", "-q", str(c.path), c.branch)


def leave_claim(c: StartContext) -> None:
    # A claim this session already holds is rewritten rather than left open beside a new one.
    claim = Claim(this_session(), now())
    if c.found is not None and c.holder is not None:
        c.gh.edit_comment(c.found[0], claim.render())
    else:
        c.gh.add_comment(c.n, claim.render())
    c.result["claim"] = asdict(claim)


def point_git_at_hooks(c: StartContext) -> None:
    # Shared by every worktree of the clone; the path is relative to each worktree's root.
    c.repo.git("config", "core.hooksPath", ".githooks")


def set_in_progress(c: Context) -> None:
    c.gh.set_status(c.n, "In Progress")
    c.result["status"] = "In Progress"


START: list[Step[StartContext]] = [
    Step("in a session", check=in_a_session),
    Step("the issue is open", check=issue_is_open),
    Step("the issue is not split", check=issue_is_not_split),
    Step("no other session holds it", check=no_other_session_holds_it),
    Step("no open PR", check=no_open_pr),
    Step("stale branches", check=stale_branches_are_removable, apply=remove_stale_branches),
    Step("worktree", check=path_is_free, apply=create_worktree),
    # Written as soon as the worktree exists, so a later failure leaves the work claimed.
    Step("claim", apply=leave_claim),
    Step("hooks", apply=point_git_at_hooks),
    Step("status", apply=set_in_progress),
]


def start(repo: Repo, gh: GitHub, n: int, slug: str) -> dict[str, Any]:
    branch = f"{n}-{slug}"
    c = StartContext(repo, gh, n, branch, repo.worktree_path(branch))
    run_steps(START, c)
    return {
        "issue": n,
        "branch": branch,
        "worktree": str(c.path),
        "status": c.result["status"],
        "claim": c.result["claim"],
    }


@dataclass
class ReviewContext(HeldContext):
    pr: int = 0
    branch: str = ""
    head: str = ""


def has_one_open_pr(c: ReviewContext) -> None:
    prs = c.gh.open_prs_linked(c.n)
    if not prs:
        raise RefusalError(
            ErrorCode.NO_OPEN_PR,
            f"issue #{c.n} has no open PR",
            hint="open its PR as a draft first (gh pr create --draft)",
        )
    if len(prs) > 1:
        raise RefusalError(
            ErrorCode.OPEN_PR,
            f"issue #{c.n} has several open PRs: {', '.join(f'#{p}' for p in prs)}",
            hint=f"close all but one, or take the closing link to #{c.n} out of the others (E1), then rerun",
        )
    c.pr = prs[0]
    c.branch, c.head = c.gh.pr_head(c.pr)
    # A PR can link more issues than its own (E1 checks only the one its branch names).
    if not c.branch.startswith(f"{c.n}-"):
        raise RefusalError(
            ErrorCode.NO_OPEN_PR,
            f"PR #{c.pr} closes issue #{c.n} but is on branch {c.branch}, which is not a branch of that issue",
            hint=f"run this for the issue the branch names, or take the closing link to #{c.n} out of PR #{c.pr}",
        )
    c.result["pr"] = c.pr


def labels_run_is_finished(c: ReviewContext) -> None:
    # A run still going would remove the label this command is about to add.
    # GitHub moves a PR's head a moment after a push; until then the run to wait for cannot be found.
    c.repo.git("fetch", "-q", "--prune", "origin")
    tip = c.repo.oid(f"refs/remotes/origin/{c.branch}")
    if tip != c.head:
        raise RefusalError(
            ErrorCode.LABELS_RUN_UNFINISHED,
            f"PR #{c.pr} is at {c.head[:7]} on GitHub, but its branch {c.branch} is at "
            f"{tip[:7] if tip else 'no commit'}: the last push has not reached the PR",
            hint="rerun in a few seconds",
        )
    runs = c.gh.labels_runs(c.head)
    if not runs:
        raise RefusalError(
            ErrorCode.LABELS_RUN_UNFINISHED,
            f"no run of {LABELS_WORKFLOW} on {c.head[:7]}, the head of PR #{c.pr}, has started",
            hint="rerun in a few seconds; a head that conflicts with main gets no run until main is merged into it",
        )
    if any(status != "completed" for status in runs):
        raise RefusalError(
            ErrorCode.LABELS_RUN_UNFINISHED,
            f"the run of {LABELS_WORKFLOW} on {c.head[:7]}, the head of PR #{c.pr}, has not finished",
            hint=f"wait for it (gh run list --workflow {LABELS_WORKFLOW} --commit {c.head}, then gh run watch <id>) "
            f"and rerun",
        )


def add_reviewed_label(c: ReviewContext) -> None:
    c.gh.set_reviewed(c.pr, reviewed=True)


def remove_reviewed_label(c: ReviewContext) -> None:
    c.gh.set_reviewed(c.pr, reviewed=False)


def mark_ready(c: ReviewContext) -> None:
    c.gh.set_draft(c.pr, draft=False)


def mark_draft(c: ReviewContext) -> None:
    c.gh.set_draft(c.pr, draft=True)


def set_in_review(c: ReviewContext) -> None:
    c.gh.set_status(c.n, "In Review")
    c.result["status"] = "In Review"


# In Review means the PR's review is settled and it waits for its merge (E5): it is ready and labelled.
READY: list[Step[ReviewContext]] = [
    Step("the issue is open", check=issue_is_open),
    Step("no other session holds it", check=no_other_session_holds_it),
    Step("pull request", check=has_one_open_pr),
    Step("labels run", check=labels_run_is_finished),
    Step("label", apply=add_reviewed_label),
    Step("ready", apply=mark_ready),
    Step("status", apply=set_in_review),
]

DRAFT: list[Step[ReviewContext]] = [
    Step("the issue is open", check=issue_is_open),
    Step("no other session holds it", check=no_other_session_holds_it),
    Step("pull request", check=has_one_open_pr),
    Step("draft", apply=mark_draft),
    Step("label", apply=remove_reviewed_label),
    Step("status", apply=set_in_progress),
]


def review(steps: list[Step[ReviewContext]], repo: Repo, gh: GitHub, n: int) -> dict[str, Any]:
    c = ReviewContext(repo, gh, n)
    run_steps(steps, c)
    return {"issue": n, **c.result}


def claim_report(holder: Claim | None) -> dict[str, Any] | None:
    # Only a claim someone still holds; a finished one is history, kept on the issue.
    if holder is None:
        return None
    return {**asdict(holder), "yours": holder.session == this_session(), **liveness(holder)}


def branches_report(repo: Repo, gh: GitHub, branches: list[str]) -> list[dict[str, Any]]:
    report = []
    for b in branches:
        pr = repo.pr_of(gh, b)
        wt = repo.worktree_of(b)
        report.append({
            "branch": b,
            "worktree": str(wt) if wt is not None else None,
            "pr": {"number": pr.number, "state": pr.state} if pr is not None else None,
        })  # fmt: skip
    return report


def status(repo: Repo, gh: GitHub, n: int) -> dict[str, Any]:
    state, state_reason = gh.issue_state(n)
    return {
        "issue": n,
        "state": state,
        "state_reason": state_reason,
        "claim": claim_report(held(find_claim(gh, n))),
        "branches": branches_report(repo, gh, repo.issue_branches(n)),
    }


def list_held(repo: Repo, gh: GitHub) -> dict[str, Any]:
    """Every open issue that has a claim or a branch, as status reports it; free issues are left out."""
    by_issue = repo.branches_by_issue()
    held_issues = []
    for i, comments in sorted(gh.open_issues_with_comments(), key=lambda found: found[0].number):
        holder = held(claim_in(gh, i.number, comments))
        branches = by_issue.get(i.number, [])
        if holder is None and not branches:
            continue
        held_issues.append({
            "issue": i.number,
            "title": i.title,
            "claim": claim_report(holder),
            "branches": branches_report(repo, gh, branches),
        })  # fmt: skip
    return {"issues": held_issues}


PHASE_TITLE = re.compile(r"Phase ([0-9]+): .+")


def pick(repo: Repo, gh: GitHub, i: Issue, skipped: list[dict[str, Any]]) -> tuple[Issue | None, list[Issue]]:
    """Issue i when it is free, or the first free one of its open sub-issues when it was split.

    Otherwise None, with why added to skipped. Also the open blockers of i, or of its sub-issues.
    """
    if blockers := [b for b in gh.blockers(i.number) if b.state == "OPEN"]:
        skipped.append({
            "issue": i.number,
            "title": i.title,
            "reason": "blocked",
            "blockers": [b.number for b in blockers],
        })  # fmt: skip
        return None, blockers
    if subs := gh.sub_issues(i.number):
        # A split issue is worked through its sub-issues: their claims count, not the one its own
        # branch and claim still carry, which a later session could not take.
        met: list[Issue] = []
        for s in subs:
            if s.state != "OPEN":
                continue
            found, blockers = pick(repo, gh, s, skipped)
            if found is not None:
                return found, []
            met += blockers
        if all(s.state != "OPEN" for s in subs):
            skipped.append({
                "issue": i.number,
                "title": i.title,
                "reason": "sub_issues_closed",
                "hint": f"caliper issue finish {i.number}",
            })  # fmt: skip
        return None, met
    st = status(repo, gh, i.number)
    # Held by another session: its claim, or with no claim (started before claims existed), a branch.
    if (st["claim"] is not None and not st["claim"]["yours"]) or (st["claim"] is None and st["branches"]):
        skip = {"issue": i.number, "title": i.title, "reason": "held", "claim": st["claim"], "branches": st["branches"]}
        if st["claim"] is not None and st["claim"]["state"] == SessionState.GONE:
            skip["hint"] = (
                f"its session cannot be resumed on this machine; if the user agrees, caliper issue claim {i.number}"
            )
        skipped.append(skip)
        return None, []
    return i, []


def under(gh: GitHub, n: int, tops: set[int]) -> bool:
    """Whether issue n is a sub-issue, at any depth, of one of tops: a piece of a split issue of the phase."""
    while (p := gh.parent(n)) is not None:
        if p.number in tops:
            return True
        n = p.number
    return False


URGENT = "P0"  # the Priority other work stops for (E3)


@dataclass(frozen=True)
class Plan:
    """The open issues, sorted into what `next` looks through."""

    phases: list[Issue]  # by the <n> of their title
    urgent: list[Issue]
    unphased: list[OpenIssue]  # by Priority, then number; a split issue stands for its pieces
    triage: list[Issue]  # filed by an outsider, and taken into no issue or phase of ours
    ancestors: dict[int, list[Issue]]  # each issue of ours that is no phase, with the open ones it is a piece of


def open_phases(gh: GitHub, found: list[OpenIssue], skipped: list[dict[str, Any]]) -> list[Issue]:
    phases: dict[int, Issue] = {}  # by the <n> of their title
    for i in found:
        if not i.is_phase:
            continue
        p = i.issue
        if not gh.is_writer(i.author):
            # Anyone can file the Phase form; one filed by an outsider is reported, never planned from.
            skipped.append({
                "issue": p.number,
                "title": p.title,
                "reason": "filed_by_outsider",
                "author_association": i.author.association,
                "hint": f"its author has no write access, so it is not a phase; if it is a proposal, "
                f"gh issue edit {p.number} --remove-label phase",
            })  # fmt: skip
            continue
        if (m := PHASE_TITLE.fullmatch(p.title)) is None:
            raise RefusalError(
                ErrorCode.BAD_PHASE_TITLE,
                f"phase #{p.number} is titled {p.title!r}, not 'Phase <n>: <name>'",
                hint=f"rename it with gh issue edit {p.number} --title, or remove its phase label, then rerun",
            )
        if (other := phases.get(int(m.group(1)))) is not None:
            raise RefusalError(
                ErrorCode.BAD_PHASE_TITLE,
                f"phases #{other.number} and #{p.number} are both numbered {m.group(1)}",
                hint="renumber one of them with gh issue edit <n> --title, then rerun",
            )
        phases[int(m.group(1))] = p
    return [phases[n] for n in sorted(phases)]


def plan_from(gh: GitHub, found: list[OpenIssue], skipped: list[dict[str, Any]]) -> Plan:
    phases = open_phases(gh, found, skipped)
    by_number = {i.issue.number: i for i in found}

    def line(i: OpenIssue) -> list[OpenIssue]:
        """The issue, its open parent, and so on up."""
        up = [i]
        while (p := by_number.get(up[-1].parent or 0)) is not None:
            up.append(p)
        return up

    work: dict[int, OpenIssue] = {}
    triage, unphased = [], []
    for i in sorted(found, key=lambda i: i.issue.number):
        if i.is_phase:
            continue
        above = line(i)[1:]
        # An outsider's issue is ours once someone with write access took it into an issue or a phase.
        taken_in = any(gh.is_writer(a.author) for a in above)
        if not taken_in and not gh.is_writer(i.author):
            triage.append(i.issue)
            continue
        work[i.issue.number] = i
        if not taken_in:
            unphased.append(i)
    # An outsider's issue, or a phase, that ours is under holds nothing up.
    ancestors = {n: [a.issue for a in line(i)[1:] if a.issue.number in work] for n, i in work.items()}
    urgent = [i.issue for i in work.values() if i.priority == URGENT]
    unphased.sort(key=lambda i: (i.priority is None, i.priority or "", i.issue.number))
    return Plan(phases, urgent, unphased, triage, ancestors)


def standing(gh: GitHub, plan: Plan, i: Issue) -> Issue:
    """The issue i is a piece of when that one is blocked, as i then waits with it; else i itself."""
    blocked = [a for a in plan.ancestors[i.number] if any(b.state == "OPEN" for b in gh.blockers(a.number))]
    return blocked[-1] if blocked else i


def first_free(repo: Repo, gh: GitHub, plan: Plan, issues: list[Issue], skipped: list[dict[str, Any]]) -> Issue | None:
    """The first free one of issues, in order, or else the first free one of the open issues that block them."""
    own = {i.number for i in issues}
    outside: dict[int, Issue] = {}  # open blockers from outside issues, in the order first named
    for i in issues:
        found, blockers = pick(repo, gh, i, skipped)
        if found is not None:
            return found
        # A phase is not work, and an outsider's issue is not ours to do: neither is in ancestors.
        outside |= {b.number: b for b in blockers if b.number in plan.ancestors.keys() - own - outside.keys()}
    # None is free, so the blockers come first; one level deep: their own blockers are named in the skip
    # list but not followed.
    for b in outside.values():
        if not under(gh, b.number, own):
            found, _ = pick(repo, gh, standing(gh, plan, b), skipped)
            if found is not None:
                return found
    return None


def first_urgent(repo: Repo, gh: GitHub, plan: Plan, skipped: list[dict[str, Any]]) -> Issue | None:
    """The first free P0, or else the first free issue that blocks one."""
    stand = {i.number: i for i in (standing(gh, plan, i) for i in plan.urgent)}
    return first_free(repo, gh, plan, list(stand.values()), skipped)


def first_phased(
    repo: Repo, gh: GitHub, plan: Plan, skipped: list[dict[str, Any]]
) -> tuple[Issue | None, Issue | None]:
    """The lowest phase with an open sub-issue, and the first free one in it; never one of a later phase."""
    for phase in plan.phases:
        subs = gh.sub_issues(phase.number)
        if opened := [s for s in subs if s.state == "OPEN"]:
            return phase, first_free(repo, gh, plan, opened, skipped)
        skipped.append({
            "issue": phase.number,
            "title": phase.title,
            "reason": "no_open_sub_issues",
            "hint": f"caliper issue finish {phase.number}"
            if subs
            else f"plan it: caliper issue place <n> --phase {phase.number}",
        })  # fmt: skip
    return None, None


def next_issue(repo: Repo, gh: GitHub) -> dict[str, Any]:
    skipped: list[dict[str, Any]] = []
    plan = plan_from(gh, gh.issues_to_plan(), skipped)
    phase, source = None, "urgent"
    found = first_urgent(repo, gh, plan, skipped)
    if found is None:
        source = "phase"
        phase, found = first_phased(repo, gh, plan, skipped)
    if found is None:
        source = "unphased"
        # What blocks these from outside them is in a phase, whose turn it is not.
        tries = (pick(repo, gh, i.issue, skipped)[0] for i in plan.unphased)
        found = next((i for i in tries if i is not None), None)
    return {
        "next": {"number": found.number, "title": found.title, "from": source} if found is not None else None,
        "phase": {"number": phase.number, "title": phase.title} if phase is not None else None,
        # An issue looked at twice, such as a held P0 in the phase, is named once.
        "skipped": list({s["issue"]: s for s in skipped}.values()),
        "unphased": [{"issue": i.issue.number, "title": i.issue.title, "priority": i.priority} for i in plan.unphased],
        "triage": [
            {
                "issue": i.number,
                "title": i.title,
                "hint": f"to accept it, caliper issue place {i.number} --phase <phase>; else close it",
            }
            for i in plan.triage
        ],
    }


@dataclass
class ClaimContext(HeldContext):
    force: bool = field(default=False, kw_only=True)
    state: dict[str, Any] | None = field(default=None, kw_only=True)


def has_a_branch_or_a_claim(c: ClaimContext) -> None:
    c.found = find_claim(c.gh, c.n)
    c.holder = held(c.found)
    # A held claim can be taken over even when its branch is gone: start refuses it, so claim must not.
    if c.holder is None and not c.repo.issue_branches(c.n):
        raise RefusalError(
            ErrorCode.NOT_STARTED,
            f"issue #{c.n} has no branch and no claim to take over",
            hint=f"caliper issue start {c.n} <slug>",
        )
    if c.holder is None or c.holder.session == this_session():
        return
    # A running session is not pushed aside unless the user said so: it would go on working on the issue.
    c.state = liveness(c.holder)
    if c.state["state"] == SessionState.ACTIVE and not c.force:
        raise RefusalError(
            ErrorCode.CLAIM_ACTIVE,
            f"issue #{c.n} is held by session {c.holder.session}, running on this machine, since {c.holder.since}",
            hint=f"ask the user whether to take it over with caliper issue claim {c.n} --force",
        )


def move_claim(c: ClaimContext) -> None:
    if c.found is not None and c.holder is not None and c.holder.session == this_session():
        c.result.update(claim=asdict(c.holder), previous=None)
        return
    new = Claim(this_session(), now())
    if c.found is not None and c.holder is not None:
        c.gh.edit_comment(c.found[0], new.render())
    else:
        c.gh.add_comment(c.n, new.render())
    previous = {**asdict(c.holder), **(c.state or {})} if c.holder else None
    c.result.update(claim=asdict(new), previous=previous)
    if c.holder is not None and c.state is not None and c.state["state"] == SessionState.ACTIVE:
        c.result["warning"] = (
            f"session {c.holder.session} still runs and may go on working in the issue's worktree; stop it"
        )


CLAIM: list[Step[ClaimContext]] = [
    Step("in a session", check=in_a_session),
    Step("the issue is open", check=issue_is_open),
    Step("the issue is not split", check=issue_is_not_split),
    Step("claim", check=has_a_branch_or_a_claim, apply=move_claim),
]


def claim(repo: Repo, gh: GitHub, n: int, *, force: bool = False) -> dict[str, Any]:
    c = ClaimContext(repo, gh, n, force=force)
    run_steps(CLAIM, c)
    return {"issue": n, **c.result}


def finish(repo: Repo, gh: GitHub, n: int, reason: str) -> dict[str, Any]:
    # main is fast-forwarded first, so the checkout has what the PR merged.
    repo.git("fetch", "-q", "--prune", "origin")
    warnings = []
    if repo.git("branch", "--show-current").strip() == "main":
        try:
            repo.git("merge", "-q", "--ff-only", "origin/main")
        except CommandFailedError as e:
            warnings.append(f"could not fast-forward main in {repo.main_dir}: {e}")
    c = FinishContext(repo, gh, n, reason)
    run_steps(FINISH, c)
    if warnings:
        c.result["warnings"] = warnings
    return c.result


@dataclass
class FinishContext(Context):
    reason: str
    subs: list[Issue] = field(default_factory=list)
    branches: list[tuple[str, PR | None]] = field(default_factory=list)
    found: tuple[int, Claim] | None = None
    state: str = ""
    state_reason: str = ""
    # Each parent this finish closes, with its branches and its claim.
    parents: list[tuple[Issue, list[tuple[str, PR | None]], tuple[int, Claim] | None]] = field(default_factory=list)


def sub_issues_are_closed(c: FinishContext) -> None:
    c.subs = c.gh.sub_issues(c.n)
    if still := [s for s in c.subs if s.state == "OPEN"]:
        raise RefusalError(
            ErrorCode.OPEN_SUB_ISSUES,
            f"issue #{c.n} has open sub-issues {numbers(still)}",
            hint="finish them; the finish of the last one closes this issue too",
        )


def branches_are_removable(c: FinishContext) -> None:
    c.branches = removable_branches(c.repo, c.gh, c.n, split=bool(c.subs))


def remove_branches(c: FinishContext) -> None:
    for b, pr in c.branches:
        c.repo.remove_branch(b, pr)


def claim_is_readable(c: FinishContext) -> None:
    c.found = find_claim(c.gh, c.n)


def close_reason_is_known(c: FinishContext) -> None:
    merged = sum(pr is not None and pr.state == "MERGED" for _, pr in c.branches)
    c.state, c.state_reason = c.gh.issue_state(c.n)
    if c.subs and c.reason == "completed":
        # Only an open issue takes its reason from its sub-issues; a close set by hand is kept.
        if c.state == "OPEN":
            c.reason = reason_from(c.gh, c.subs)
    elif c.state == "OPEN" and c.reason == "completed" and merged == 0:
        raise RefusalError(
            ErrorCode.NO_MERGED_PR,
            f"issue #{c.n} has no merged branch",
            hint="pass --not-planned to close it unmerged",
        )


def close_issue(c: FinishContext) -> None:
    # Merging a linked branch closes its issue as completed, whatever was intended;
    # that is the one closed state rewritten. Other close reasons set by hand are kept.
    if c.state == "OPEN":
        c.gh.close(c.n, c.reason)
    elif c.state_reason == "COMPLETED" and c.reason == "not planned":
        c.gh.reopen(c.n)
        c.gh.close(c.n, c.reason)
    state, state_reason = c.gh.issue_state(c.n)
    c.result.update(issue=c.n, state=state, state_reason=state_reason)


def mark_claim_finished(c: FinishContext) -> None:
    finish_claim(c.gh, c.found)


def parents_are_removable(c: FinishContext) -> None:
    # A parent closes with its last open sub-issue, and so on up: a piece, the issue it was split
    # from, that issue's phase. A parent already closed is passed through, and what it left behind
    # is removed: a rerun after a failure, or a close by hand, still reaches the top.
    child = c.n
    while (p := c.gh.parent(child)) is not None:
        if any(s.state == "OPEN" and s.number != child for s in c.gh.sub_issues(p.number)):
            break
        c.parents.append((p, removable_branches(c.repo, c.gh, p.number, split=True), find_claim(c.gh, p.number)))
        child = p.number


def close_parents(c: FinishContext) -> None:
    closed = []
    for parent, its_branches, its_claim in c.parents:
        # Read before its branch is removed; a close reason it already has is kept.
        its_reason = reason_from(c.gh, c.gh.sub_issues(parent.number)) if parent.state == "OPEN" else None
        for b, pr in its_branches:
            c.repo.remove_branch(b, pr)
        if its_reason is not None:
            c.gh.close(parent.number, its_reason)
        finish_claim(c.gh, its_claim)
        state, state_reason = c.gh.issue_state(parent.number)
        closed.append({"issue": parent.number, "state": state, "state_reason": state_reason})
    if closed:
        c.result["parents"] = closed


# Every branch, of this issue and of the parents it closes, and the close reason are checked
# before anything is deleted.
FINISH: list[Step[FinishContext]] = [
    Step("sub-issues are closed", check=sub_issues_are_closed),
    Step("branches", check=branches_are_removable, apply=remove_branches),
    Step("the claim is readable", check=claim_is_readable),
    Step("close", check=close_reason_is_known, apply=close_issue),
    Step("claim", apply=mark_claim_finished),
    Step("parents", check=parents_are_removable, apply=close_parents),
]


def removable_branches(repo: Repo, gh: GitHub, n: int, *, split: bool) -> list[tuple[str, PR | None]]:
    """The issue's branches with their PRs, each checked for removal; a refusal deletes nothing.

    The branch of a split issue needs no PR: its work was carried into the sub-issues.
    """
    branches = []
    for b in repo.issue_branches(n):
        pr = repo.pr_of(gh, b)
        if pr is None and not split:
            raise RefusalError(
                ErrorCode.BRANCH_WITHOUT_PR,
                f"branch {b} has no PR; not deleting anything",
                hint="delete it by hand if abandoned",
            )
        if pr is not None and pr.state == "OPEN":
            raise RefusalError(
                ErrorCode.OPEN_PR,
                f"branch {b} has open PR #{pr.number}",
                hint="merge or close it first",
            )
        repo.check_removable(b, pr)
        branches.append((b, pr))
    return branches


def reason_from(gh: GitHub, subs: list[Issue]) -> str:
    """A parent is completed when one of its sub-issues was, and not planned when all were dropped."""
    return "completed" if any(gh.issue_state(s.number)[1] == "COMPLETED" for s in subs) else "not planned"


def finish_claim(gh: GitHub, found: tuple[int, Claim] | None) -> None:
    if (holder := held(found)) is not None and found is not None:
        gh.edit_comment(found[0], Claim(holder.session, holder.since, now()).render())


def parse_issue_number(arg: str) -> int:
    if not re.fullmatch(r"[0-9]+", arg):
        raise RefusalError(ErrorCode.USAGE, f"issue number must be digits: {arg}", field="n")
    return int(arg)


USAGE = (
    "caliper issue start <n> <slug> | status <n> | claim <n> [--force] | next | list | ready <n> | draft <n>"
    " | finish <n> [--not-planned] | place <n> --phase <phase> [--before <issue>]"
)


def dispatch(argv: list[str], repo: Repo, gh: GitHub | None, cwd: Path) -> dict[str, Any]:
    def connect() -> GitHub:  # the settings are read once the arguments are checked
        return GitHub(repo.main_dir, settings.load(cwd).repo)

    match argv:
        case ["start", n, slug]:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
                raise RefusalError(
                    ErrorCode.USAGE,
                    f"slug must be lowercase letters, digits and dashes: {slug}",
                    field="slug",
                )
            number = parse_issue_number(n)
            return start(repo, gh or connect(), number, slug)
        case ["status", n]:
            number = parse_issue_number(n)
            return status(repo, gh or connect(), number)
        case ["claim", n, *rest] if rest in ([], ["--force"]):
            number = parse_issue_number(n)
            return claim(repo, gh or connect(), number, force=bool(rest))
        case ["next"]:
            return next_issue(repo, gh or connect())
        case ["list"]:
            return list_held(repo, gh or connect())
        case ["ready", n]:
            number = parse_issue_number(n)
            return review(READY, repo, gh or connect(), number)
        case ["draft", n]:
            number = parse_issue_number(n)
            return review(DRAFT, repo, gh or connect(), number)
        case ["finish", n, *rest] if rest in ([], ["--not-planned"]):
            reason = "not planned" if rest else "completed"
            number = parse_issue_number(n)
            return finish(repo, gh or connect(), number, reason)
        case _:
            raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")


def execute(argv: list[str], cwd: Path, gh: GitHub | None = None) -> dict[str, Any]:
    repo: Repo | None = None
    try:
        repo = Repo.at(cwd)
        envelope: dict[str, Any] = {"ok": True, **dispatch(argv, repo, gh, cwd)}
    except RefusalError as e:
        envelope = {"ok": False, "error": e.code, "message": e.message}
        if e.hint:
            envelope["hint"] = e.hint
        if e.field:
            envelope["field"] = e.field
    except settings.SettingsError as e:
        envelope = e.envelope()
    except CommandFailedError as e:
        envelope = rate_limited(e, cwd) or {"ok": False, "error": ErrorCode.COMMAND_FAILED, "message": str(e)}
    except KeyboardInterrupt:
        envelope = {
            "ok": False,
            "error": ErrorCode.INTERRUPTED,
            "message": "interrupted",
        }
    except Exception as e:  # the caller gets an envelope, never a traceback
        envelope = {
            "ok": False,
            "error": ErrorCode.INTERNAL,
            "message": f"{type(e).__name__}: {e}",
        }
    if repo is not None and repo.removed:
        envelope["removed"] = repo.removed
    return envelope
