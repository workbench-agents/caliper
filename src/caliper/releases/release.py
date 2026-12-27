"""Make a release of the project (caliper's contract releases, E8), as `[caliper.release]` in .workbench.toml says.

    caliper release prepare [--level patch|minor|major]
    caliper release publish <commit> --before <sha>

With no mode, it opens the release PR, run on the user's machine when the user asks for a release: it
computes the next version from the PR titles on main since the last tag `<name>--v*` (`fix` patch,
`feat` minor, `!` minor before 1.0.0 and major after; the largest wins), or takes `--level`; files the
chore issue "Release <version>" on the repo's project, starts it as `issue.py start` does, commits the
version line of the version file alone, pushes, and opens the draft PR `chore(release): <version>`
as the user, so its checks run. Running it again after a failure finishes what the first run started.
It alone writes a file, through `json` or `tomlkit`, and in a uv project whose version is in pyproject.toml it runs
`uv lock` so uv.lock follows.

`publish` is run by .github/workflows/release.yml on a push to main: when the version in the version
file differs between <sha> and <commit>, it waits for the run of the workflow `tests` on <commit> on
main, and refuses, writing nothing, when that run fails or has not passed within TESTS_LIMIT. Then it
tags <commit> `<name>--v<version>`, fast-forwards the branch `release` to it, and replies with the
release notes, the PR titles on main since the previous tag grouped by type (E7), and the flags the GitHub
release is created with. The workflow then creates it: while the version's major is 0, a pre-release that
is not Latest. Running it again for one version is harmless, and after a refusal it releases.

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"}.
"""

import importlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from caliper.releases import commits
from caliper.issues import issue
from caliper.core import settings
from caliper.releases.commits import VERSION, ReleaseSettings, Type, UnreadableVersionError, VersionSpec, read_version

BRANCH = "release"
MAIN = "refs/remotes/origin/main"
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
NO_COMMIT = re.compile(r"0+")  # the `before` of a push that created the branch
FIRST = (Type.FEAT, Type.FIX)
GROUPS = [*FIRST, *(t for t in Type if t not in FIRST)]
OTHER = "other"
USAGE = (
    "Run `caliper release prepare` to open the release PR, with `--level patch|minor|major` to choose the "
    "step; or `caliper release publish <commit> --before <sha>`, each a full commit id."
)
RERUN = "Rerunning the workflow is harmless once that is fixed."
AGAIN = "Running `caliper release prepare` again finishes what this run started."
TESTS_WORKFLOW = "tests.yml"
# A run of the tests takes one to two minutes; the rest is room for GitHub's queue of runners.
TESTS_LIMIT = 30 * 60  # seconds
TESTS_POLL = 20  # seconds between two looks at the run
PR_SUFFIX = re.compile(r" \(#[0-9]+\)$")
RELEASE_ISSUE = re.compile(r"Release (" + VERSION.pattern + ")")
# A keyword GitHub reads as "close this issue" when the PR merges, followed by an issue reference.
CLOSING = re.compile(r"\b(close[sd]?|fix(?:e[sd])?|resolve[sd]?)(:?\s+)([\w.-]+/[\w.-]+)?#([0-9]+)", re.IGNORECASE)


class ErrorCode(StrEnum):
    USAGE = "usage"
    BAD_VERSION = "bad_version"
    VERSION_DOWN = "version_down"
    TAG_ELSEWHERE = "tag_elsewhere"
    NOT_FAST_FORWARD = "not_fast_forward"
    IN_WORKFLOW = "in_workflow"
    UNRELEASED_VERSION = "unreleased_version"
    NOTHING_TO_RELEASE = "nothing_to_release"
    LEVEL_NEEDED = "level_needed"
    TAG_EXISTS = "tag_exists"
    TESTS_FAILED = "tests_failed"
    VERSION_REWRITE = "version_rewrite"
    TESTS_UNFINISHED = "tests_unfinished"
    RELEASE_PR_OPEN = "release_pr_open"
    RELEASE_ISSUE_OPEN = "release_issue_open"
    COMMAND_FAILED = "command_failed"
    INTERNAL = "internal"


class Level(StrEnum):
    PATCH = "patch"
    MINOR = "minor"
    MAJOR = "major"


LEVELS = list(Level)


class Action(StrEnum):
    CREATED = "created"
    FORWARDED = "forwarded"
    ALREADY_THERE = "already_there"


class RefusalError(Exception):
    def __init__(self, code: ErrorCode, message: str, hint: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


class CommandFailedError(Exception):
    def __init__(self, argv: list[str], stderr: str) -> None:
        super().__init__(f"{' '.join(argv)}: {stderr.strip()}")


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=self.path, capture_output=True, text=True, check=False)

    def git(self, *args: str) -> str:
        proc = self._run(*args)
        if proc.returncode != 0:
            raise CommandFailedError(["git", *args], proc.stderr or proc.stdout)
        return proc.stdout

    def oid(self, ref: str) -> str | None:
        proc = self._run("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        return proc.stdout.strip() if proc.returncode == 0 else None

    def is_ancestor(self, a: str, b: str) -> bool:
        return self._run("merge-base", "--is-ancestor", a, b).returncode == 0

    def version_at(self, commit: str, spec: VersionSpec) -> str | None:
        proc = self._run("show", f"{commit}:{spec.file}")
        if proc.returncode != 0:
            return None
        try:
            return read_version(proc.stdout, spec)
        except UnreadableVersionError:
            return None


def parse_version(text: str | None) -> tuple[int, int, int] | None:
    found = VERSION.fullmatch(text or "")
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def resolve(repo: Repo, sha: str) -> str:
    oid = repo.oid(sha)
    if oid is None:
        raise RefusalError(ErrorCode.USAGE, f"{sha} is not a commit of this repository.", USAGE)
    return oid


# The release before this one: the highest version tagged in the commit's history, other than its own tag.
def previous_tag(repo: Repo, prefix: str, commit: str, tag: str | None = None) -> str | None:
    names = repo.git("tag", "--list", f"{prefix}*", "--merged", commit).split()
    versions = {name: v for name in names if name != tag and (v := parse_version(name.removeprefix(prefix)))}
    return max(versions, key=versions.__getitem__, default=None)


def item(title: str) -> tuple[str, str]:
    try:
        subject = commits.parse(title)
    except commits.RefusalError:
        return OTHER, f"- {title}"
    if subject.merge or subject.type is None:
        return OTHER, f"- {title}"
    line = f"{subject.scope}: {subject.subject}" if subject.scope else str(subject.subject)
    return subject.type, f"- **Breaking:** {line}" if subject.breaking else f"- {line}"


def release_notes(titles: list[str], previous: str | None) -> str:
    groups: dict[str, list[str]] = {}
    for title in titles:
        group, line = item(title)
        groups.setdefault(group, []).append(line)
    since = f"Changes since {previous}." if previous else "The first release: every change so far."
    sections = [f"## {g}\n\n" + "\n".join(groups[g]) for g in [*GROUPS, OTHER] if g in groups]
    return "\n\n".join([since, *sections]) if sections else f"{since}\n\nNo changes."


def titles_since(repo: Repo, previous: str | None, commit: str) -> list[str]:
    # Every PR lands on main as one squash commit whose subject is the PR's title (E7).
    span = f"{previous}..{commit}" if previous else commit
    return repo.git("log", "--first-parent", "--format=%s", span).splitlines()


def check_version(version: str | None, old: str | None, commit: str, spec: VersionSpec) -> str:
    number = parse_version(version)
    if version is None or number is None:
        raise RefusalError(
            ErrorCode.BAD_VERSION,
            f"`{spec.key}` in {spec.file} at {commit[:12]} is {json.dumps(version)}, not <major>.<minor>.<patch>.",
            "Set it to a version such as 0.2.0 in a new PR; its merge runs the release again.",
        )
    old_number = parse_version(old)
    if old_number is not None and number < old_number:
        raise RefusalError(
            ErrorCode.VERSION_DOWN,
            f"The version went down, from {old} to {version}; a release only moves it up.",
            f"Set `{spec.key}` in {spec.file} above {old} in a new PR.",
        )
    return version


def tag_action(repo: Repo, tag: str, commit: str) -> Action:
    tagged = repo.oid(f"refs/tags/{tag}")
    if tagged is None:
        return Action.CREATED
    if tagged != commit:
        raise RefusalError(
            ErrorCode.TAG_ELSEWHERE,
            f"The tag {tag} already marks {tagged[:12]}, not {commit[:12]}.",
            "A released version is never moved. Raise the version in a new PR to release this commit.",
        )
    return Action.ALREADY_THERE


def branch_action(repo: Repo, commit: str) -> Action:
    tip = repo.oid(f"refs/remotes/origin/{BRANCH}")
    if tip is None:
        return Action.CREATED
    # A rerun, or a run that waited while a later release moved the branch past this commit.
    if repo.is_ancestor(commit, tip):
        return Action.ALREADY_THERE
    if repo.is_ancestor(tip, commit):
        return Action.FORWARDED
    raise RefusalError(
        ErrorCode.NOT_FAST_FORWARD,
        f"The branch {BRANCH} is at {tip[:12]}, which {commit[:12]} does not build on; moving it would not be a "
        "fast-forward.",
        f"Find how {BRANCH} got commits that are not on main, and point it back at a commit of main by hand. {RERUN}",
    )


@dataclass(frozen=True)
class WorkflowRun:
    id: int
    status: str  # queued, in_progress, completed, ...
    conclusion: str  # once completed: success, failure, cancelled, ...; empty before
    url: str


class Clock:
    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


# The tests run on every push to main (tests.yml, C4), so the release commit has a run of its own. A rerun of
# the tests is a new attempt of the same run, whose status is the latest attempt's.
def wait_for_tests(gh: "GitHub", commit: str, clock: Clock) -> WorkflowRun:
    deadline = clock.now() + TESTS_LIMIT
    rerun = "rerun this run of the Release workflow: it publishes once the tests have passed"
    while True:
        run = max(gh.tests_runs(commit), key=lambda r: r.id, default=None)
        if run is not None and run.status == "completed":
            if run.conclusion == "success":
                return run
            raise RefusalError(
                ErrorCode.TESTS_FAILED,
                f"The tests of {commit[:12]} on main ended `{run.conclusion}` ({run.url}), so nothing was tagged "
                "or published.",
                f"If the cause is not in the code (a flaky test, a runner that failed, a cancel), rerun them with "
                f"`gh run rerun {run.id}`, and once they pass, {rerun}. If main is broken at this commit, this version "
                "cannot be released from it: tell the user, who fixes main and then skips the version with a PR "
                "titled `chore(release): <next version>` that sets the next version by hand.",
            )
        if clock.now() >= deadline:
            minutes = TESTS_LIMIT // 60
            if run is None:
                raise RefusalError(
                    ErrorCode.TESTS_UNFINISHED,
                    f"No run of {TESTS_WORKFLOW} on main started for {commit[:12]} within {minutes} minutes, so "
                    "nothing was tagged or published.",
                    f"Check that {TESTS_WORKFLOW} still runs on a push to main and find why it did not run; once "
                    f"a run of it has passed on this commit, {rerun}.",
                )
            raise RefusalError(
                ErrorCode.TESTS_UNFINISHED,
                f"The tests of {commit[:12]} on main ({run.url}) had not finished after {minutes} minutes, so "
                "nothing was tagged or published.",
                f"Wait for them (`gh run watch {run.id}`); once they pass, {rerun}.",
            )
        clock.sleep(TESTS_POLL)


def publish(
    repo: Repo, release: ReleaseSettings, commit_arg: str, before: str, gh: "GitHub", clock: Clock
) -> dict[str, Any]:
    commit = resolve(repo, commit_arg)
    spec = release.version
    # The path filter fires on any change to the version file; only a change of its version is a release.
    new = repo.version_at(commit, spec)
    old = None if NO_COMMIT.fullmatch(before) else repo.version_at(resolve(repo, before), spec)
    if new == old:
        return {"version": new, "changed": False}
    version = check_version(new, old, commit, spec)
    # Before anything is read from origin or written to it: a release never ships a commit whose tests fail.
    tests = wait_for_tests(gh, commit, clock)
    # The state of origin as it is now, not as the checkout found it.
    repo.git("fetch", "--quiet", "--prune", "--tags", "origin")
    tag = f"{release.tag_prefix}{version}"
    tagged = tag_action(repo, tag, commit)
    moved = branch_action(repo, commit)
    previous = previous_tag(repo, release.tag_prefix, commit, tag)
    notes = release_notes(titles_since(repo, previous, commit), previous)
    # Everything is checked; now the writes. One atomic push: origin takes the tag and the branch, or neither.
    if tagged is Action.CREATED:
        repo.git("tag", tag, commit)
    refs = [f"refs/tags/{tag}:refs/tags/{tag}"]
    if moved is not Action.ALREADY_THERE:
        refs.append(f"{commit}:refs/heads/{BRANCH}")
    repo.git("push", "--quiet", "--atomic", "origin", *refs)
    return {
        "version": version,
        "changed": True,
        "commit": commit,
        "tag": tag,
        "tag_action": tagged,
        "branch_action": moved,
        "previous_tag": previous,
        "title": release.title(version),
        "notes": notes,
        "release_flags": release_flags(version),
        "tests_run": tests.url,
    }


# The flags of `gh release create`, which the workflow passes as they are. Before 1.0.0 a project is not ready
# for use: its GitHub release is a pre-release and never Latest, which GitHub would otherwise decide by date and
# version (#238). From 1.0.0 on, GitHub decides. VERSION admits no leading zero, so a major of 0 is exactly a
# version that starts `0.`.
def release_flags(version: str) -> list[str]:
    return ["--prerelease", "--latest=false"] if version.startswith("0.") else []


# The release PR: everything is read and checked first, and only then are the issue, branch and PR made.


class GitHub(issue.GitHub):
    def _gh_input(self, text: str, *args: str) -> str:
        argv = ["gh", *args]
        proc = subprocess.run(argv, cwd=self.repo_dir, input=text, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise CommandFailedError(argv, proc.stderr or proc.stdout)
        return proc.stdout

    def tests_runs(self, sha: str) -> list[WorkflowRun]:
        """The runs of the tests on the commit, from its push to main."""
        found = self._json(
            "run", "list", "--workflow", TESTS_WORKFLOW, "--commit", sha, "--branch", "main", "--event", "push",
            "--json", "databaseId,status,conclusion,url",
        )  # fmt: skip
        return [WorkflowRun(r["databaseId"], r["status"], r["conclusion"] or "", r["url"]) for r in found]

    def open_issues(self) -> list[issue.Issue]:
        found = self._json("issue", "list", "--state", "open", "--limit", "1000", "--json", "number,state,title")
        return [issue.Issue(i["number"], i["state"], i["title"]) for i in found]

    def open_prs(self) -> list[tuple[int, str]]:
        found = self._json("pr", "list", "--state", "open", "--limit", "200", "--json", "number,title")
        return [(p["number"], p["title"]) for p in found]

    # gh files an issue on a project by the project's title, which the board itself holds.
    def project_title(self) -> str:
        return self._json("project", "view", self.project, "--owner", self.owner, "--format", "json")["title"]

    # gh prints the new issue's or PR's URL, which ends in its number.
    def create_issue(self, title: str, body: str) -> int:
        url = self._gh_input(
            body,
            "issue",
            "create",
            "--title",
            title,
            "--label",
            "chore",
            "--project",
            self.project_title(),
            "--body-file",
            "-",
        )
        return int(url.strip().rsplit("/", 1)[-1])

    def create_pr(self, branch: str, title: str, body: str) -> int:
        url = self._gh_input(
            body, "pr", "create", "--draft", "--base", "main", "--head", branch, "--title", title, "--body-file", "-"
        )
        return int(url.strip().rsplit("/", 1)[-1])


@dataclass(frozen=True)
class Plan:
    current: str
    version: str
    previous: str | None
    computed: Level | None
    level: Level
    titles: list[str]


def step(titles: list[str], current: tuple[int, int, int]) -> Level | None:
    found = []
    for title in titles:
        try:
            subject = commits.parse(title)
        except commits.RefusalError:
            continue  # free text, from before E7
        if subject.breaking:
            found.append(Level.MAJOR if current[0] >= 1 else Level.MINOR)
        elif subject.type is Type.FEAT:
            found.append(Level.MINOR)
        elif subject.type is Type.FIX:
            found.append(Level.PATCH)
    return max(found, key=LEVELS.index, default=None)


def bump(current: tuple[int, int, int], level: Level) -> str:
    major, minor, patch = current
    return {
        Level.PATCH: f"{major}.{minor}.{patch + 1}",
        Level.MINOR: f"{major}.{minor + 1}.0",
        Level.MAJOR: f"{major + 1}.0.0",
    }[level]


def project_changed(repo: Repo, paths: tuple[str, ...], previous: str | None, main: str) -> bool:
    if previous is None:
        return bool(repo.git("--literal-pathspecs", "ls-tree", "-r", "--name-only", main, "--", *paths).strip())
    return bool(repo.git("--literal-pathspecs", "diff", "--name-only", previous, main, "--", *paths).strip())


def current_version(repo: Repo, main: str, spec: VersionSpec) -> tuple[str, tuple[int, int, int]]:
    version = repo.version_at(main, spec)
    number = parse_version(version)
    if version is None or number is None:
        raise RefusalError(
            ErrorCode.BAD_VERSION,
            f"`{spec.key}` in {spec.file} on main is {json.dumps(version)}, not `<major>.<minor>.<patch>`.",
            "Fix it on main in a PR titled `chore(release): <version>`, then run this again.",
        )
    return version, number


def set_key(data: Any, key: str, value: str) -> None:
    *tables, last = key.split(".")
    for part in tables:
        data = data[part]
    data[last] = value


def json_indent(text: str) -> str | int | None:
    lines = text.splitlines()
    second = lines[1] if len(lines) > 1 else ""
    indent = second[: len(second) - len(second.lstrip())]
    return indent or None


# The version file with its version set to `new`, written by a library so the result is valid; refused when the
# library would change more of the file than the version's line, so a release commit changes that line alone.
def write_version(text: str, spec: VersionSpec, old: str, new: str) -> str:
    if spec.file.endswith(".json"):
        data = json.loads(text)
        set_key(data, spec.key, new)
        ending = "\n" if text.endswith("\n") else ""
        written = json.dumps(data, indent=json_indent(text), ensure_ascii=False) + ending
    else:
        # Loaded here, not at the top: only prepare writes TOML, and publish runs on the runner's bare python3.
        tomlkit = importlib.import_module("tomlkit")
        document = tomlkit.parse(text)
        set_key(document, spec.key, new)
        written = tomlkit.dumps(document)
    before, after = text.splitlines(keepends=True), written.splitlines(keepends=True)
    changed = [i for i, (a, b) in enumerate(zip(before, after, strict=False)) if a != b]
    if len(before) != len(after) or len(changed) != 1 or before[changed[0]].replace(old, new, 1) != after[changed[0]]:
        raise RefusalError(
            ErrorCode.VERSION_REWRITE,
            f"Setting `{spec.key}` in {spec.file} to {new} would change more than the version in its line: the file "
            f"is not laid out the way {'json' if spec.file.endswith('.json') else 'tomlkit'} writes it, or {old} "
            "appears earlier on the version's line.",
            f"Lay out {spec.file} on main the way that library writes it (for JSON: one key a line, the indent of "
            f"the second line throughout, no trailing spaces), with the version alone on its line, in a PR of its "
            "own, then run this again.",
        )
    return written


# The subject of the commit on main's first-parent line that set the version it has now.
def version_setter(repo: Repo, main: str, current: str, spec: VersionSpec) -> str | None:
    for line in repo.git("log", "--first-parent", "--format=%H %s", main, "--", spec.file).splitlines():
        sha, _, subject = line.partition(" ")
        before = repo.version_at(f"{sha}^", spec) if repo.oid(f"{sha}^") is not None else None
        if before != current:
            return subject
    return None


def make_plan(repo: Repo, release: ReleaseSettings, main: str, chosen: Level | None) -> Plan:
    spec = release.version
    current, number = current_version(repo, main, spec)
    previous = previous_tag(repo, release.tag_prefix, main)
    tag = f"{release.tag_prefix}{current}"
    # Only a release PR changes the version (E8), so a version set by a release commit and not tagged on main
    # was merged and not published. A version no release commit set, as the first one, was never released.
    setter = version_setter(repo, main, current, spec)
    if previous != tag and setter is not None and release_of(setter) == current:
        raise RefusalError(
            ErrorCode.UNRELEASED_VERSION,
            f"main is at version {current}, set by the release commit `{setter}`, but has no tag {tag}: the "
            f"release of {current} was merged and not published.",
            "Rerun the failed run of the Release workflow for that merge "
            "(`gh run list --workflow release.yml`, then `gh run rerun <id>`), then run this again. If that run "
            "refused `tests_failed` because main was broken at the release commit, a rerun cannot help: tell the "
            "user, who skips the version with a PR titled `chore(release): <next version>` that sets it by hand.",
        )
    if not project_changed(repo, release.paths, previous, main):
        raise RefusalError(
            ErrorCode.NOTHING_TO_RELEASE,
            f"Nothing under {', '.join(release.paths)} changed since {previous}, so there is nothing to release.",
            "Release after a change to the project has landed on main.",
        )
    titles = titles_since(repo, previous, main)
    computed = step(titles, number) if previous is not None else None
    level = chosen or computed
    if level is None:
        raise level_needed(release.tag_prefix, previous)
    version = bump(number, level)
    if repo.oid(f"refs/tags/{release.tag_prefix}{version}") is not None:
        raise RefusalError(
            ErrorCode.TAG_EXISTS,
            f"The tag {release.tag_prefix}{version} exists already, though main's last release is {previous}.",
            "A released version is never reused. Find where the tag came from, or choose another `--level`.",
        )
    # Before anything is written: the release commit can change the version's line alone.
    write_version(repo.git("show", f"{main}:{spec.file}"), spec, current, version)
    return Plan(current, version, previous, computed, level, titles)


def level_needed(prefix: str, previous: str | None) -> RefusalError:
    choose = "Ask the user which level, then run `caliper release prepare --level <patch|minor|major>`"
    if previous is None:
        return RefusalError(
            ErrorCode.LEVEL_NEEDED,
            f"There is no release yet (no tag {prefix}*), and the titles from before E7 are free text, so "
            "the step cannot be read from them.",
            f"{choose}: for the first release the level is always chosen.",
        )
    return RefusalError(
        ErrorCode.LEVEL_NEEDED,
        f"No title since {previous} is `feat`, `fix` or breaking (`!`), so the titles give no step.",
        f"{choose}; a release of refactors alone is usually a patch.",
    )


def release_of(title: str) -> str | None:
    try:
        # A squash merge adds ` (#<n>)` to the PR's title.
        return commits.released(commits.parse(PR_SUFFIX.sub("", title)))
    except commits.RefusalError:
        return None


# The open issue an earlier run filed for this version, if any; every other open release is refused.
def check_github(gh: GitHub, version: str) -> issue.Issue | None:
    if prs := [n for n, title in gh.open_prs() if release_of(title) is not None]:
        raise RefusalError(
            ErrorCode.RELEASE_PR_OPEN,
            f"A release PR is open already: {', '.join(f'#{n}' for n in prs)}.",
            "Finish it first: merge it on the user's word, or close it and its issue. Then run this again.",
        )
    releases = [i for i in gh.open_issues() if RELEASE_ISSUE.fullmatch(i.title)]
    if others := [i for i in releases if i.title != f"Release {version}"]:
        raise RefusalError(
            ErrorCode.RELEASE_ISSUE_OPEN,
            f"Issue {', '.join(f'#{i.number} ({i.title})' for i in others)} is open with no release PR: an earlier "
            f"run filed it and stopped, and this run would release {version}.",
            "If that release is still wanted, run this again with the `--level` that gives its version; if not, "
            "remove its branch and worktree if it has them, close it as not planned "
            "(`gh issue close <n> --reason 'not planned'`), and run this again.",
        )
    return min(releases, key=lambda i: i.number, default=None)


def unlinked(text: str) -> str:
    # In code, `fixes #12` is not a closing reference, so merging the PR closes only its own issue.
    return CLOSING.sub(lambda m: f"{m[1]}{m[2]}`{m[3] or ''}#{m[4]}`", text)


def describe(plan: Plan, release: ReleaseSettings) -> str:
    if plan.computed is not None and plan.level == plan.computed:
        how = f"a {plan.level} step, as the titles since {plan.previous} give it"
    else:
        given = f"the titles give {plan.computed}" if plan.computed else "the titles give no step"
        how = f"a {plan.level} step, chosen with `--level` ({given})"
    return f"Release {plan.version} of {release.name}, from {plan.current}: {how}."


def issue_body(plan: Plan, release: ReleaseSettings) -> str:
    return (
        f"### What and why\n\n{describe(plan, release)} Made by `caliper release prepare` when the user asked for a "
        f"release (E8); its PR changes the version line in `{release.version.file}` alone.\n"
    )


def pr_body(n: int, plan: Plan, release: ReleaseSettings) -> str:
    return (
        f"Closes #{n}.\n\n{describe(plan, release)}\n\n"
        f"Merging it tags the commit `{release.tag_prefix}{plan.version}`, moves the branch `{BRANCH}` to it and "
        "creates the GitHub release, whose notes are the titles on main since the last release (E8).\n\n"
        f"{unlinked(release_notes(plan.titles, plan.previous))}\n"
    )


# An earlier run made the release's branch and stopped before its worktree: start would refuse the branch,
# which has no PR yet, so its worktree is added here.
def add_worktree(starter: issue.Repo, branch: str) -> Path:
    path = starter.worktree_path(branch)
    if path.exists():
        raise issue.RefusalError(
            issue.ErrorCode.PATH_EXISTS,
            f"{path} already exists, and is not the worktree of {branch}",
            hint="look at what is in it and remove it, then run this again",
        )
    # issue_branches has just fetched it; a branch only on origin is checked out tracking it.
    starter.worktrees_dir.mkdir(exist_ok=True)
    starter.git("worktree", "add", "-q", str(path), branch)
    return path


def start_issue(starter: issue.Repo, gh: GitHub, n: int, slug: str) -> Path:
    branch = f"{n}-{slug}"
    worktree = starter.worktree_of(branch)
    if worktree is None:
        if branch not in starter.issue_branches(n):
            issue.start(starter, gh, n, slug)
            return starter.worktree_path(branch)
        worktree = add_worktree(starter, branch)
    # An earlier run started it and stopped: it is taken up only by the session that holds its claim, and
    # the steps of start after the worktree are done again, as they may not have been.
    holder = issue.held(issue.find_claim(gh, n))
    if holder is not None and holder.session != issue.this_session():
        refusal = issue.held_refusal(n, holder, issue.liveness(holder))
        refusal.hint = f"{refusal.hint}, then run this again"
        raise refusal
    if holder is None:
        issue.claim(starter, gh, n)
    starter.git("config", "core.hooksPath", ".githooks")
    gh.set_status(n, "In Progress")
    return worktree


def commit_version(worktree: Path, plan: Plan, spec: VersionSpec) -> None:
    title = commits.release_title(plan.version)
    work = Repo(worktree)
    if work.git("log", "-1", "--format=%s").strip() == title and work.version_at("HEAD", spec) == plan.version:
        return  # an earlier run made it
    if work.git("status", "--porcelain").strip():
        raise issue.RefusalError(
            issue.ErrorCode.DIRTY_WORKTREE,
            f"{worktree} has changes an earlier run did not commit",
            hint=f"look at them, discard them with git -C {worktree} checkout -- ., then run this again",
        )
    path = worktree / spec.file
    path.write_text(write_version(path.read_text(encoding="utf-8"), spec, plan.current, plan.version), encoding="utf-8")
    work.git("add", spec.file)
    # A uv project records its own version in uv.lock, so the lock moves with it, or `uv run --locked` refuses.
    if spec.file == "pyproject.toml" and (worktree / "uv.lock").is_file():
        subprocess.run(["uv", "lock", "--quiet"], cwd=worktree, check=True, capture_output=True)
        work.git("add", "uv.lock")
    work.git("commit", "-q", "-m", title)


def prepare(cwd: Path, gh: GitHub | None, chosen: Level | None) -> dict[str, Any]:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        raise RefusalError(
            ErrorCode.IN_WORKFLOW,
            "This runs in a GitHub workflow; a PR opened with a workflow's token starts no checks.",
            "Run `caliper release prepare` on the user's machine, logged in to gh as the user.",
        )
    if issue.this_session() is None:  # the release's issue is claimed for this session, after it is filed
        raise issue.RefusalError(
            issue.ErrorCode.NO_SESSION,
            "CLAUDE_CODE_SESSION_ID is not set: the release's issue is claimed for the session running this.",
            hint="Run `caliper release prepare` from a Claude Code session.",
        )
    starter = issue.Repo.at(cwd)
    repo = Repo(starter.main_dir)
    loaded = settings.load(cwd)
    release = commits.parse_release(loaded.table(commits.TABLE))
    gh = gh or GitHub(starter.main_dir, loaded.repo)
    repo.git("fetch", "--quiet", "--tags", "origin")  # main and the tags as they are on GitHub now
    main = repo.git("rev-parse", "--verify", f"{MAIN}^{{commit}}").strip()
    plan = make_plan(repo, release, main, chosen)
    filed = check_github(gh, plan.version)
    # Everything is checked; now the writes, each skipped when an earlier run did it.
    n = filed.number if filed is not None else gh.create_issue(f"Release {plan.version}", issue_body(plan, release))
    slug = f"release-{plan.version.replace('.', '-')}"
    worktree = start_issue(starter, gh, n, slug)
    commit_version(worktree, plan, release.version)
    branch = f"{n}-{slug}"
    Repo(worktree).git("push", "-q", "-u", "origin", branch)
    pr = gh.create_pr(branch, commits.release_title(plan.version), pr_body(n, plan, release))
    return {
        "version": plan.version,
        "from": plan.current,
        "level": plan.level,
        "computed": plan.computed,
        "previous_tag": plan.previous,
        "issue": n,
        "branch": branch,
        "worktree": str(worktree),
        "pr": pr,
        "resumed": filed is not None,
    }


def dispatch(argv: list[str], cwd: Path, gh: GitHub | None, clock: Clock | None) -> dict[str, Any]:
    match argv:
        case []:
            return prepare(cwd, gh, None)
        case ["--level", level] if level in LEVELS:
            return prepare(cwd, gh, Level(level))
        case ["publish", commit, "--before", before] if SHA.fullmatch(commit) and (
            SHA.fullmatch(before) or NO_COMMIT.fullmatch(before)
        ):
            loaded = settings.load(cwd)
            release = commits.parse_release(loaded.table(commits.TABLE))
            return publish(Repo(cwd), release, commit, before, gh or GitHub(cwd, loaded.repo), clock or Clock())
        case _:
            raise RefusalError(ErrorCode.USAGE, "Unknown arguments.", USAGE)


def execute(argv: list[str], cwd: Path, gh: GitHub | None = None, clock: Clock | None = None) -> dict[str, Any]:
    then = RERUN if argv[:1] == ["publish"] else AGAIN
    try:
        return {"ok": True, **dispatch(argv, cwd, gh, clock)}
    except RefusalError as e:
        return {"ok": False, "error": e.code, "message": e.message, "hint": e.hint}
    except settings.SettingsError as e:
        return e.envelope()
    except issue.RefusalError as e:  # from starting the release's issue, as issue.py start refuses it
        return {"ok": False, "error": e.code, "message": e.message, "hint": e.hint or f"Read the message. {then}"}
    except (CommandFailedError, issue.CommandFailedError) as e:
        return {"ok": False, "error": ErrorCode.COMMAND_FAILED, "message": str(e), "hint": f"Read the error. {then}"}
    except Exception as e:  # the caller gets an envelope, never a traceback
        return {
            "ok": False,
            "error": ErrorCode.INTERNAL,
            "message": f"{type(e).__name__}: {e}",
            "hint": "This is a bug in caliper.",
        }
