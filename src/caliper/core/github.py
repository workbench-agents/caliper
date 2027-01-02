"""What each piece's GitHub shares: gh, who may write to the repo, and the reply when a command of gh or git fails."""

import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from functools import cached_property
from pathlib import Path
from typing import Any

from caliper.core import settings
from caliper.core.reply import CommandFailedError, RefusalError, internal, json_lines, run


class ErrorCode(StrEnum):
    RATE_LIMITED = "rate_limited"
    COMMAND_FAILED = "command_failed"
    INTERRUPTED = "interrupted"
    NOT_IN_CLOUD = "not_in_cloud"


def in_cloud() -> bool:
    """Whether this is a Claude Code cloud session, whose proxy refuses GitHub's GraphQL API and so its projects."""
    return os.environ.get("CLAUDE_CODE_REMOTE") == "true"


NO_GRAPHQL = re.compile(r"GraphQL is not available")  # the proxy's words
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


class BaseGitHub:
    """What each piece's GitHub has: gh, run in the repo, its GraphQL API, and who may write to the repo."""

    def __init__(self, repo_dir: Path, repo: settings.RepoSettings) -> None:
        self.repo_dir = repo_dir
        self.owner = repo.owner
        self.project = repo.project

    def _gh(self, *args: str, stdin: str | None = None) -> str:
        return run(["gh", *args], self.repo_dir, stdin)

    def _graphql(self, query: str, variables: dict[str, Any]) -> Any:
        body = json.dumps({"query": query, "variables": variables})
        return json.loads(self._gh("api", "graphql", "--input", "-", stdin=body))["data"]

    def _pages(self, query: str, jq: str, **fields: str) -> list[Any]:
        """What jq finds on each page of a query, one JSON value a line; the fields are those gh fills in."""
        args = [f for k, v in fields.items() for f in ("-F", f"{k}={v}")]
        return json_lines(self._gh("api", "graphql", "--paginate", *args, "-f", f"query={query}", "--jq", jq))

    def _issues(self, query: str) -> list[Any]:
        """The issues of the repo that the query reads."""
        return self._pages(query, ".data.repository.issues.nodes[]", owner="{owner}", name="{repo}")

    @cached_property
    def _permissions(self) -> dict[str, str]:
        return {}

    def permission(self, login: str) -> str:
        return self._gh(
            "api", f"repos/{{owner}}/{{repo}}/collaborators/{login}/permission", "--jq", ".permission"
        ).strip()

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


# Every time this script writes or compares is ISO-8601, to the second, in UTC.
ISO = "%Y-%m-%dT%H:%M:%SZ"


def not_in_cloud() -> RefusalError:
    return RefusalError(
        ErrorCode.NOT_IN_CLOUD,
        "this command needs GitHub's projects or its GraphQL API, which a Claude Code cloud session cannot reach",
        hint="run it on the user's machine, or ask the user to",
    )


def failure(e: BaseException, cwd: Path) -> dict[str, Any]:
    """The reply for what stopped a command that asks GitHub: a refusal, gh or git failing, an interrupt or a crash."""
    match e:
        case RefusalError():
            return e.envelope()
        case CommandFailedError():
            failed = {"ok": False, "error": ErrorCode.COMMAND_FAILED, "message": str(e)}
            if NO_GRAPHQL.search(e.stderr):
                return not_in_cloud().envelope()
            return rate_limited(e, cwd) or failed
        case KeyboardInterrupt():
            return {"ok": False, "error": ErrorCode.INTERRUPTED, "message": "interrupted"}
        case _:
            return internal(e)
