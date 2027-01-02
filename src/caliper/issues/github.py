"""GitHub as `caliper issue` sees it: issues with their comments and sub-issues, PRs, and an issue's Status."""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from functools import cached_property
from typing import Any

from caliper.core import settings
from caliper.core.reply import RefusalError, json_lines
from caliper.core.github import Author, BaseGitHub, unknown_owner
from caliper.issues import letters


class ErrorCode(StrEnum):
    NOT_ON_PROJECT = "not_on_project"
    NO_STATUS_FIELD = "no_status_field"
    NO_STATUS_OPTION = "no_status_option"
    UNREADABLE_LINK = "unreadable_link"
    TOO_MANY_LINKS = "too_many_links"


PHASE_LABEL = "phase"
PHASE_TITLE = re.compile(r"Phase ([0-9]+): (.+)")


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
    repo: str | None = None  # <owner>/<repo> when it is another repo's, whose numbers say nothing here

    @property
    def ref(self) -> int | str:
        """How a reply names it: its number, or <owner>/<repo>#<n> for another repo's."""
        return self.number if self.repo is None else self.name

    @property
    def name(self) -> str:
        return f"{self.repo or ''}#{self.number}"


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


def repo_of(url: str) -> str:
    """The <owner>/<repo> of an issue's URL, https://<host>/<owner>/<repo>/issues/<n>."""
    return "/".join(url.split("/")[3:5])


def linked_issue(node: dict[str, Any], beside: str) -> Issue:
    """An issue gh gives as linked to the one at the URL `beside`. gh names its repo in its URL alone."""
    if not node["url"]:
        # Its state is not known either: taken for closed, it would let its parent be closed.
        raise RefusalError(
            ErrorCode.UNREADABLE_LINK,
            f"an issue linked to {beside} cannot be read with this gh login",
            hint="log in to gh as someone who can read it, or unlink it",
        )
    repo = repo_of(node["url"])
    return Issue(node["number"], node["state"], node["title"], repo if repo != repo_of(beside) else None)


class GitHub(BaseGitHub):
    no_status: str | None = None  # why an issue's Status cannot be set from here

    @cached_property
    def mail(self) -> letters.GitHub:
        """The letters on the repo's issues."""
        return letters.GitHub(self.repo_dir, settings.RepoSettings(self.owner, self.project))

    def _json(self, *args: str) -> Any:
        return json.loads(self._gh(*args))

    def issue_state(self, n: int, repo: str | None = None) -> tuple[str, str]:
        """The state of issue n, of this repo unless repo names another, and the reason it was closed for."""
        where = ["--repo", repo] if repo is not None else []
        data = self._json("issue", "view", str(n), *where, "--json", "state,stateReason")
        return data["state"], data.get("stateReason") or ""

    def open_prs_linked(self, n: int) -> list[int]:
        prs = self._json(
            "pr", "list", "--state", "open", "--limit", "200",
            "--json", "number,url,closingIssuesReferences",
        )  # fmt: skip
        # A PR may close an issue of another repo, whose number is another issue's here.
        return [
            pr["number"]
            for pr in prs
            if any(
                ref["number"] == n and repo_of(ref["url"]) == repo_of(pr["url"])
                for ref in pr["closingIssuesReferences"]
            )
        ]

    def prs_of_branch(self, branch: str) -> list[PR]:
        prs = self._json(
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "all",
            "--json",
            "number,state,headRefOid,isCrossRepository",
        )
        # gh goes by the branch's name alone, and a fork can have a branch of that name: its PR says nothing of ours,
        # which start and finish would then delete once that PR is closed.
        return [PR(p["number"], p["state"], p["headRefOid"]) for p in prs if not p["isCrossRepository"]]

    def pr_branch(self, pr: int) -> str:
        return self._json("pr", "view", str(pr), "--json", "headRefName")["headRefName"]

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
            raise RefusalError(
                ErrorCode.NO_STATUS_FIELD,
                f"project {self.project} has no Status field",
                hint=f"a new project has one; check {settings.REPO}.project in {settings.FILE}",
            )
        option = next((o for o in status_field["options"] if o["name"] == status), None)
        if option is None:
            raise RefusalError(
                ErrorCode.NO_STATUS_OPTION,
                f"project {self.project} has no Status option {status!r}",
                hint="run caliper project sync, which gives the project the options caliper uses",
            )
        items = [i for i in data["repository"]["issue"]["projectItems"]["nodes"] if i]  # None: a project not readable
        item = next((i for i in items if i["project"]["id"] == project["id"]), None)
        if item is None:
            raise RefusalError(
                ErrorCode.NOT_ON_PROJECT,
                f"issue #{n} is not on project {self.project}",
                hint=f"add it with gh project item-add {self.project} --owner {self.owner} --url <issue url>; "
                "running caliper issue ready or draft again then finishes it",
            )
        self._gh(
            "project", "item-edit", "--project-id", project["id"], "--id", item["id"],
            "--field-id", status_field["id"], "--single-select-option-id", option["id"],
        )  # fmt: skip

    def comments(self, n: int) -> list[Comment]:
        out = self._gh(
            "api", "--paginate", f"repos/{{owner}}/{{repo}}/issues/{n}/comments",
            "--jq", ".[] | {id, body, author_association, login: .user.login}",
        )  # fmt: skip
        return [Comment(c["id"], c["body"], Author(c["login"], c["author_association"])) for c in json_lines(out)]

    def add_comment(self, n: int, body: str) -> None:
        self._gh("api", "-X", "POST", f"repos/{{owner}}/{{repo}}/issues/{n}/comments", "-f", f"body={body}")

    def edit_comment(self, comment_id: int, body: str) -> None:
        self._gh("api", "-X", "PATCH", f"repos/{{owner}}/{{repo}}/issues/comments/{comment_id}", "-f", f"body={body}")

    def open_issues_with_comments(self) -> list[tuple[Issue, list[Comment]]]:
        """Every open issue with its comments, in one paginated query rather than a call per issue."""
        found = []
        for node in self._issues(OPEN_ISSUES):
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
        return [self._open_issue(node) for node in self._issues(OPEN_PLAN)]

    def _open_issue(self, node: dict[str, Any]) -> OpenIssue:
        parent = node["parent"]
        ours = parent is not None and parent["repository"] == node["repository"]
        priority = None
        for item in node["projectItems"]["nodes"]:
            if item is None:  # on a project not readable
                continue
            project = item["project"]
            if (project["number"], project["owner"]["login"].lower()) == (self.project, self.owner.lower()):
                priority = (item["fieldValueByName"] or {}).get("name")
        return OpenIssue(
            Issue(node["number"], "OPEN", node["title"]),
            Author.of(node),
            is_phase=any(label["name"] == PHASE_LABEL for label in node["labels"]["nodes"]),
            parent=parent["number"] if ours else None,
            priority=priority,
        )

    def _linked(self, n: int, kind: str) -> list[Issue]:
        read = self._json("issue", "view", str(n), "--json", f"{kind},url")
        data = read[kind]
        # gh reads one page; a longer list would be cut short without saying so.
        if data["totalCount"] > len(data["nodes"]):
            raise RefusalError(
                ErrorCode.TOO_MANY_LINKS,
                f"issue #{n} has {data['totalCount']} {kind}, more than gh returned ({len(data['nodes'])})",
                hint="unlink some, so gh returns them all",
            )
        return [linked_issue(i, read["url"]) for i in data["nodes"]]

    def sub_issues(self, n: int) -> list[Issue]:
        return self._linked(n, "subIssues")

    def blockers(self, n: int) -> list[Issue]:
        return self._linked(n, "blockedBy")

    def parent(self, n: int) -> Issue | None:
        read = self._json("issue", "view", str(n), "--json", "parent,url")
        return linked_issue(read["parent"], read["url"]) if read["parent"] else None
