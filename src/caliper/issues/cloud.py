"""GitHub as `caliper issue` sees it from a Claude Code cloud session, whose proxy refuses GitHub's GraphQL API.

What github.py reads and writes with it goes through the REST API here. A project has no REST API there either, so an
issue's Status is not set, and its Priority, which `caliper issue next` goes by, cannot be read.
"""

import json
import re
from enum import StrEnum
from typing import Any
from urllib.parse import quote

from caliper.core.github import RATE_LIMIT, Author
from caliper.core.reply import CommandFailedError, RefusalError, json_lines, run
from caliper.issues import github
from caliper.issues.github import PHASE_LABEL, PR, Comment, Issue, OpenIssue, linked_issue


class ErrorCode(StrEnum):
    IS_A_PULL_REQUEST = "is_a_pull_request"


NO_STATUS = (
    "a cloud session cannot reach the project, so the issue's Status is not set; it can be set on the board by hand"
)

# What GitHub takes as closing an issue, in a PR's text: a keyword, then the issue by number, by name or by URL.
CLOSES = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+(?:https://[^/\s]+/)?(?P<repo>[\w.-]+/[\w.-]+)?(?:#|/issues/)(?P<n>[0-9]+)\b",
    re.IGNORECASE,
)
NO_TEXT = re.compile(
    r"<!--.*?-->|(`+).+?\1", re.DOTALL
)  # a comment, as in the PR template, or code: GitHub reads neither
NOT_THERE = re.compile(r"HTTP 40[34]")
REPO = "repos/{owner}/{repo}"  # gh fills these in
LINKED = "{number, title, state: (.state | ascii_upcase), url: .html_url}"  # what linked_issue reads


def closes(body: str, repo: str, n: int) -> bool:
    """Whether the text of a PR of the repo links its issue n."""
    found = CLOSES.finditer(NO_TEXT.sub("", body))
    return any(int(m["n"]) == n and (m["repo"] or repo).lower() == repo.lower() for m in found)


def number_beside(parent: str | None, url: str) -> int | None:
    """The number of a parent, by its API URL, when it is in the same repo as the issue at the other."""
    if parent is None or parent.rpartition("/")[0] != url.rpartition("/")[0]:
        return None
    return int(parent.rpartition("/")[2])


class GitHub(github.GitHub):
    no_status = NO_STATUS

    def _pages_of(self, path: str, jq: str) -> list[Any]:
        """What jq finds of each item of a list, whatever the number of pages."""
        mark = "&" if "?" in path else "?"
        return json_lines(self._gh("api", "--paginate", f"{REPO}/{path}{mark}per_page=100", "--jq", f".[] | {jq}"))

    def _issue(self, n: int, jq: str, repo: str | None = None) -> Any:
        where = REPO if repo is None else f"repos/{repo}"
        return json.loads(self._gh("api", f"{where}/issues/{n}", "--jq", jq))

    def _edit(self, n: int, **fields: str) -> None:
        given = [f for k, v in fields.items() for f in ("-f", f"{k}={v}")]
        self._gh("api", "-X", "PATCH", f"{REPO}/issues/{n}", *given)

    def issue_state(self, n: int, repo: str | None = None) -> tuple[str, str]:
        data = self._issue(n, "{state, state_reason, pr: (.pull_request != null)}", repo)
        if data["pr"]:  # which REST gives as an issue: start would claim it, and finish close it
            raise RefusalError(
                ErrorCode.IS_A_PULL_REQUEST,
                f"#{n} is a pull request, not an issue",
                hint="name the issue it closes, which its branch is named for",
            )
        return data["state"].upper(), (data["state_reason"] or "").upper()

    def open_prs_linked(self, n: int) -> list[int]:
        # REST does not say which issues a PR closes: its text does, or else the name of its branch, as one made on the
        # user's machine is linked to its issue.
        jq = "{number, body, repo: .base.repo.full_name, from: .head.repo.full_name, branch: .head.ref}"
        return [
            pr["number"]
            for pr in self._pages_of("pulls?state=open&base=main", jq)
            if closes(pr["body"] or "", pr["repo"], n)
            or (pr["from"] == pr["repo"] and pr["branch"].startswith(f"{n}-"))
        ]

    def prs_of_branch(self, branch: str) -> list[PR]:
        prs = self._pages_of(
            f"pulls?state=all&head={{owner}}:{quote(branch, safe='')}",
            "{number, state, merged_at, head: .head.sha, ours: (.head.repo.full_name == .base.repo.full_name)}",
        )
        return [
            PR(p["number"], "MERGED" if p["merged_at"] else p["state"].upper(), p["head"]) for p in prs if p["ours"]
        ]

    def pr_branch(self, pr: int) -> str:
        return self._gh("api", f"{REPO}/pulls/{pr}", "--jq", ".head.ref").strip()

    def set_draft(self, pr: int, *, draft: bool) -> None:
        # GitHub's own REST API cannot: these two are the proxy's, which fails to do again what is done.
        if json.loads(self._gh("api", f"{REPO}/pulls/{pr}", "--jq", ".draft")) == draft:
            return
        self._gh("api", "-X", "POST", f"{REPO}/pulls/{pr}/ccr/{'convert_to_draft' if draft else 'ready_for_review'}")

    def develop(self, n: int, branch: str) -> None:  # a branch is linked to its issue through GraphQL alone
        run(["git", "push", "-q", "origin", f"refs/remotes/origin/main:refs/heads/{branch}"], self.repo_dir)

    def close(self, n: int, reason: str) -> None:
        self._edit(n, state="closed", state_reason=reason.replace(" ", "_"))

    def reopen(self, n: int) -> None:
        self._edit(n, state="open")

    def open_issues_with_comments(self) -> list[tuple[Issue, list[Comment]]]:
        issues = self._pages_of("issues?state=open", "select(.pull_request | not) | {number, title, comments}")
        return [
            (Issue(i["number"], "OPEN", i["title"]), self.comments(i["number"]) if i["comments"] else [])
            for i in issues
        ]

    def issues_to_plan(self) -> list[OpenIssue]:
        """As ever, but for the Priority: a project cannot be read here."""
        jq = (
            "select(.pull_request | not) | {number, title, association: .author_association, login: .user.login, "
            f'phase: any(.labels[]; .name == "{PHASE_LABEL}"), parent: .parent_issue_url, url}}'
        )
        return [
            OpenIssue(
                Issue(i["number"], "OPEN", i["title"]),
                Author(i["login"], i["association"]),
                is_phase=i["phase"],
                parent=number_beside(i["parent"], i["url"]),
            )
            for i in self._pages_of("issues?state=open", jq)
        ]

    def _linked_to(self, n: int, path: str, total: str) -> list[Issue]:
        beside = self._issue(n, f"{{url: .html_url, total: ({total} // 0)}}")
        nodes = self._pages_of(f"issues/{n}/{path}", LINKED)
        # Those counted and not listed are ones this login cannot read.
        nodes += [{"url": ""}] * (beside["total"] - len(nodes))
        return [linked_issue(i, beside["url"]) for i in nodes]

    def sub_issues(self, n: int) -> list[Issue]:
        return self._linked_to(n, "sub_issues", ".sub_issues_summary.total")

    def blockers(self, n: int) -> list[Issue]:
        return self._linked_to(n, "dependencies/blocked_by", ".issue_dependencies_summary.total_blocked_by")

    def parent(self, n: int) -> Issue | None:
        beside = self._issue(n, "{url: .html_url, parent: .parent_issue_url}")
        if beside["parent"] is None:
            return None
        try:
            node = json.loads(self._gh("api", beside["parent"], "--jq", LINKED))
        except CommandFailedError as e:
            if RATE_LIMIT.search(e.stderr) or not NOT_THERE.search(e.stderr):
                raise
            node = {"url": ""}
        return linked_issue(node, beside["url"])
