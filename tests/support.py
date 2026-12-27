import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from caliper.core import settings
from caliper.issues.issue import PR, REVIEWED, Author, Comment, GitHub, Issue, OpenIssue

SETTINGS = settings.RepoSettings("octocat", 7)
REPO = Path(__file__).parents[1]
FILES = REPO / "src" / "caliper" / "files"  # what caliper repo setup writes into a repo
EXAMPLE = REPO / ".workbench.example.toml"  # caliper's own; repo setup writes it into no repo
MANIFEST = "plugin/.claude-plugin/plugin.json"
RELEASE = (
    f'[caliper.release]\nname = "blueprint"\npaths = ["plugin"]\nversion = {{ file = "{MANIFEST}", key = "version" }}\n'
)


def write_settings(folder: Path, release: str = RELEASE) -> None:
    """A .workbench.toml with SETTINGS and a [caliper.release] table, as a repo the scripts run in has."""
    (folder / settings.FILE).write_text(f'[caliper.repo]\nowner = "octocat"\nproject = 7\n\n{release}')


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def clear_git_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    # Run from a git hook, pytest inherits GIT_DIR and friends, and the test repos' git commands
    # would then act on the real repo.
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)


def isolate_git(monkeypatch: pytest.MonkeyPatch, config: Path) -> None:
    """Keep git off the machine's own config; `config`, which this writes, stands in for the user's."""
    clear_git_variables(monkeypatch)
    # No sample hooks in a new repo and no upkeep after a commit or a fetch: both cost time and no test needs them.
    config.write_text("[init]\n\ttemplateDir =\n[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")


def copy_repos(template: Path, to: Path) -> None:
    """A copy of the git repos in `template`, in `to`. The paths git keeps in them, of a remote or a worktree, are
    moved along, so the copy never reaches the template."""
    shutil.copytree(template, to, symlinks=True, dirs_exist_ok=True)
    for pattern in ("*/config", "*/.git/config", "*/.git", "*/worktrees/*/gitdir"):
        for path in to.glob(pattern):
            if path.is_file():
                path.write_text(path.read_text().replace(str(template), str(to)))


# People whose association with an organization's repo does not say whether they may write, by their login, each with
# their association and the permission GitHub gives.
PEOPLE = {
    "reader": ("MEMBER", "read"),
    "writer": ("MEMBER", "write"),  # what GitHub gives for maintain too
    "admin": ("MEMBER", "admin"),
    "guest": ("COLLABORATOR", "read"),
    "helper": ("COLLABORATOR", "write"),
}
READ_ONLY = [name for name, (_, permission) in PEOPLE.items() if permission == "read"]
MAY_WRITE = [name for name in PEOPLE if name not in READ_ONLY]


def author(who: str) -> Author:
    """One of PEOPLE by login, or somebody of the association named, such as OWNER or NONE."""
    return Author(who, PEOPLE[who][0]) if who in PEOPLE else Author("somebody", who)


class KnownPeople:
    """The permission of PEOPLE, for a fake GitHub; of anyone else it is never asked."""

    def permission(self, login: str) -> str:
        return PEOPLE[login][1]


@dataclass
class FakePR:
    number: int
    branch: str
    state: str
    head: str
    closes: int
    title: str = ""
    body: str = ""
    draft: bool = True
    labels: set[str] = field(default_factory=set)


@dataclass
class FakeGitHub(KnownPeople, GitHub):
    """GitHub as issue.py sees it, backed by a local bare repo standing in for origin."""

    origin: Path
    issues: dict[int, tuple[str, str]] = field(default_factory=dict)
    prs: list[FakePR] = field(default_factory=list)
    status: dict[int, str] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    comments_by_issue: dict[int, list[list]] = field(default_factory=dict)  # [id, body, who wrote it]
    titles: dict[int, str] = field(default_factory=dict)
    subs: dict[int, list[int]] = field(default_factory=dict)  # each parent's sub-issues, in order
    blocked_by: dict[int, list[int]] = field(default_factory=dict)
    runs: dict[str, list[str]] = field(default_factory=dict)  # a head's labels runs, when not one finished run
    comment_reads: list[int] = field(default_factory=list)  # each issue whose comments were read on their own
    priorities: dict[int, str] = field(default_factory=dict)  # an issue's Priority on the project
    authors: dict[int, str] = field(default_factory=dict)  # who filed an issue, as author() takes it, when not OWNER

    def issue_state(self, n: int) -> tuple[str, str]:
        return self.issues[n]

    def open_prs_linked(self, n: int) -> list[int]:
        return [p.number for p in self.prs if p.state == "OPEN" and p.closes == n]

    def prs_of_branch(self, branch: str) -> list[PR]:
        return [PR(p.number, p.state, p.head) for p in self.prs if p.branch == branch]

    def pr(self, number: int) -> FakePR:
        return next(p for p in self.prs if p.number == number)

    def pr_head(self, pr: int) -> tuple[str, str]:
        return self.pr(pr).branch, self.pr(pr).head

    def labels_runs(self, sha: str) -> list[str]:
        return self.runs.get(sha, ["completed"])

    def set_reviewed(self, pr: int, *, reviewed: bool) -> None:
        self.calls.append(f"reviewed {pr} {reviewed}")
        (self.pr(pr).labels.add if reviewed else self.pr(pr).labels.discard)(REVIEWED)

    def set_draft(self, pr: int, *, draft: bool) -> None:
        self.calls.append(f"draft {pr} {draft}")
        self.pr(pr).draft = draft

    def develop(self, n: int, branch: str) -> None:
        self.calls.append(f"develop {n} {branch}")
        git(self.origin, "branch", branch, "main")

    def close(self, n: int, reason: str) -> None:
        self.calls.append(f"close {n} {reason}")
        if self.issues[n][0] == "OPEN":  # gh leaves a closed issue as it is
            self.issues[n] = ("CLOSED", reason.upper().replace(" ", "_"))

    def reopen(self, n: int) -> None:
        self.calls.append(f"reopen {n}")
        self.issues[n] = ("OPEN", "REOPENED")

    def set_status(self, n: int, status: str) -> None:
        assert status in {"Todo", "In Progress", "In Review", "Done"}  # the project's options
        self.status[n] = status

    def comments(self, n: int) -> list[Comment]:
        self.comment_reads.append(n)
        return self.comments_of(n)

    def comments_of(self, n: int) -> list[Comment]:
        return [Comment(i, body, author(who)) for i, body, who in self.comments_by_issue.get(n, [])]

    def add_comment(self, n: int, body: str, who: str = "OWNER") -> None:
        """A comment, by default by the repo's owner, as gh run by the user leaves it."""
        all_ids = [c[0] for cs in self.comments_by_issue.values() for c in cs]
        self.comments_by_issue.setdefault(n, []).append([max(all_ids, default=0) + 1, body, who])

    def edit_comment(self, comment_id: int, body: str) -> None:
        c = next(c for cs in self.comments_by_issue.values() for c in cs if c[0] == comment_id)
        c[1] = body

    def open_issues_with_comments(self) -> list[tuple[Issue, list[Comment]]]:
        self.calls.append("open issues with comments")
        return [(self.issue(n), self.comments_of(n)) for n, (state, _) in self.issues.items() if state == "OPEN"]

    def bodies(self, n: int) -> list[str]:
        return [c.body for c in self.comments(n)]

    def issue(self, n: int) -> Issue:
        return Issue(n, self.issues[n][0], self.titles.get(n, f"issue {n}"))

    def issues_to_plan(self) -> list[OpenIssue]:
        # A phase is a parent the test gave a title; a split issue is a parent too.
        return [
            OpenIssue(
                self.issue(n),
                author(self.authors.get(n, "OWNER")),
                is_phase=n in self.subs and n in self.titles,
                parent=next((p for p, subs in self.subs.items() if n in subs), None),
                priority=self.priorities.get(n),
            )
            for n, (state, _) in self.issues.items()
            if state == "OPEN"
        ]

    def sub_issues(self, n: int) -> list[Issue]:
        return [self.issue(s) for s in self.subs.get(n, [])]

    def parent(self, n: int) -> Issue | None:
        return next((self.issue(p) for p, subs in self.subs.items() if n in subs), None)

    def blockers(self, n: int) -> list[Issue]:
        return [self.issue(b) for b in self.blocked_by.get(n, [])]


def fake_gh(tmp: Path, monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> Path:
    """A gh on PATH that answers by the first answer key found in its arguments or its input, and logs each call.

    An answer that is a list is given one item a call, the last one from then on. tmp is the repo the command
    runs in, with its .workbench.toml."""
    write_settings(tmp)
    bin_dir, log = tmp / "fake-bin", tmp / "gh.log"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        f"answers = json.loads({json.dumps(answers)!r})\n"
        "stdin = sys.stdin.read()\n"
        f"log = {str(log)!r}\n"
        "said = ' '.join(sys.argv[1:]) + stdin\n"
        "seen = [json.loads(line)[2] for line in open(log)] if os.path.exists(log) else []\n"
        "key = next((k for k in answers if k in said), None)\n"
        "open(log, 'a').write(json.dumps([sys.argv[1:], stdin, key]) + '\\n')\n"
        "if key is None:\n"
        "    print('unexpected call', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "answer = answers[key]\n"
        "if isinstance(answer, list):\n"
        "    answer = answer[min(seen.count(key), len(answer) - 1)]\n"
        "print(answer if isinstance(answer, str) else json.dumps(answer))\n"
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def caliper(tmp: Path, *argv: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "caliper", *argv], cwd=tmp, input=stdin, capture_output=True, text=True, check=False
    )


def caliper_on_path(folder: Path) -> str:
    """A folder holding a `uvx` that runs `uvx ... --from <source> caliper ...` as this checkout's caliper, as the
    hooks call it, and refuses any other call; returns a PATH with it first. No `caliper` is on it, so a hook that
    called one would fail."""
    folder.mkdir(parents=True, exist_ok=True)
    shims = {
        # Only as the hooks call it: --from the pinned source, then caliper and its arguments.
        "uvx": (
            '#!/bin/sh\ncase "$*" in *"--from @caliper.source@ caliper "*|*"--from git+"*" caliper "*) ;; '
            '*) echo "uvx called as: $*" >&2; exit 9 ;; esac\n'
            f'while [ "$1" != caliper ]; do shift; done\nshift\nexec "{sys.executable}" -m caliper "$@"\n'
        ),
    }
    for name, text in shims.items():
        (folder / name).write_text(text)
        (folder / name).chmod((folder / name).stat().st_mode | stat.S_IEXEC)
    return f"{folder}{os.pathsep}{os.environ['PATH']}"
