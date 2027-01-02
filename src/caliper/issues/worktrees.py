"""An issue's branches and worktrees, and what must hold before one is removed."""

import re
import subprocess
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from caliper.core.github import in_cloud
from caliper.core.reply import CommandFailedError, RefusalError, run
from caliper.issues.github import PR, GitHub


class ErrorCode(StrEnum):
    BRANCH_MOVED = "branch_moved"
    DIRTY_WORKTREE = "dirty_worktree"
    LOCKED_WORKTREE = "locked_worktree"
    MISSING_WORKTREE = "missing_worktree"
    CHECKED_OUT_IN_MAIN = "checked_out_in_main"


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
        # Named, as the user's git config may leave untracked files out, and the removal deletes them.
        if run(["git", "status", "--porcelain", "--untracked-files=normal"], Path(wt)).strip():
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
                if not in_cloud():
                    raise
                return "kept: a cloud session may not delete it"
            self.git("update-ref", "-d", f"refs/remotes/origin/{branch}")
            return "already gone"
        return "deleted"
