# Contract: the issue flow

How work moves from an issue to a merged PR on GitHub: branches, worktrees, the board, and the PR's state. Each rule: claim, how it is enforced, and the records that hold its reasons.

## E1. Every change starts from an issue and lands through a reviewed PR

- All work starts from an issue; with none yet, file one first (E3). The branch is created with `gh issue develop <n>` and named `<issue#>-<slug>`.
- A PR that Dependabot opens is the exception: its branch is `dependabot/…`, and no issue asked for it.
- An issue has at most one open PR at a time.
- Nothing is committed to `main` directly.
- **Record:** caliper/issues D001, D003, D004
- **Departs from:** a branch prefix that names the author or the kind of work (`<name>/…`, `feature/…`) — here the branch starts with the issue number.
- **Enforced by:** PR-only `main` — repo ruleset `protect-main`. Issue-first and one open PR — the check `issue-link` (`.github/workflows/issue-link.yml`), required by `protect-main`: a PR merges only from branch `<n>-<slug>`, linked to open issue `n`, with no other open PR linked to it. The check runs as it is on `main` (`pull_request_target`), so a PR cannot edit its own check; `.github/workflows/issue-recheck.yml` reruns it on an issue's open PRs when one of them closes or the issue closes or reopens. A branch with no PR is not caught; it cannot reach `main`. Two PRs opened within seconds of each other can both pass. `issue-link` passes a PR whose author is `dependabot[bot]`, from this repo and a `dependabot/` branch; no person can be that author. Someone with write access can still push to its branch, and the review is where that is caught.

## E3. Work is tracked as issues on the repo's GitHub Project

- The Project is the one `[caliper.repo]` in `.workbench.toml` names, linked to the repo. File issues with `--project <its title>`; PRs are not added.
- Its fields Status, Priority and Size with their options, its views and the order of its items are set by `caliper project sync`, which changes only what differs from what the script describes. The agent runs it after it files or closes an issue, or changes the order of sub-issues, so the board shows the phases, and the issues in each, in the order `next` follows (I3). What the API cannot set, a view's grouping among them, the script lists as steps in the web UI.
- Every issue the agent files gets a Priority, `P0` (urgent: other work stops for it), `P1` (next) or `P2` (later), and a Size, `XS`, `S`, `M`, `L` or `XL`, by the lines and topics it will change. The user may change either.
- **Record:** caliper/issues D015, D023
- **Enforced by:** what `sync` sets — caliper's tests. Filing issues on the project with a Priority and a Size, and running `sync` — nothing (judgement).

## E4. Each issue is worked in its own worktree, started and finished by `caliper issue`

- `caliper issue start <n> <slug>` creates the linked branch `<n>-<slug>`, its worktree at `../<repo>-worktrees/<repo>-<n>-<slug>`, beside the main checkout `<repo>`, and moves the issue to In Progress. It refuses while the issue has an open PR or a branch without a PR, or has sub-issues (E9), and first removes the branches and worktrees of its PRs that were closed or merged.
- After the PR merges or is closed, `caliper issue finish <n> [--not-planned]`, run from the main checkout, first fast-forwards `main` when it is checked out there, so the checkout has what the PR merged; then it removes the worktrees and branches (a remote branch GitHub already deleted counts as removed) and closes the issue with the right reason. It refuses an issue with open sub-issues, and closes the parents whose last open sub-issue it finished (E9). Merging a linked branch closes the issue as completed regardless; `--not-planned` rewrites that, and other close reasons set by hand are kept.
- `start` leaves a claim on the issue: one comment with the time it started and the session's id (`CLAUDE_CODE_SESSION_ID`). It refuses outside a Claude Code session, and refuses an issue another session holds, naming the holder and how to take it over. `finish` marks the claim finished.
- Only issues and comments by people with write access to the repo count: a claim is a comment by the repo's owner, or by a member of its organization or a collaborator whose permission on the repo is write, maintain or admin. caliper looks that up, which GitHub allows only to someone with write access themselves. Anyone else's comment, that of a member with read access only included, is never read as one, well-formed or not. The workflows `lock-own-threads.yml` and `outsider-forms.yml` tell an outsider the same way.
- A claim's holder is **active** when a Claude Code session with its id runs on this machine, **dormant** when none runs but the session's transcript is here, so `claude --resume` brings it back, and **gone** when this machine has no transcript of it. The script reads this from Claude Code's own files, which are not documented, from the version `CLAUDE_MIN_VERSION` in `claims.py` names on, and refuses with `unsupported_claude` when they are not as it reads them; it never guesses a state. Only local sessions are known.
- `caliper issue status <n>` reports the claim with its holder's state, and when a dormant one was last active, and, as they are now, the issue's branches, worktrees and PRs. The claim holds only what does not change; the rest is looked up.
- `caliper issue list` lists every open issue that has a claim or a branch, each as `status` reports it: the claim with its holder's state, and the branches, worktrees and PRs. Free issues are left out. The claims of all open issues are read in one GraphQL query.
- `caliper issue next` names the next issue to start (I3); it writes nothing to GitHub.
- `caliper issue claim <n> [--force]` moves the claim to the running session and keeps the branch and worktree. It takes over a dormant or gone holder; an active one only with `--force`, and then warns that the old session still runs. The agent runs it, and `--force` above all, only after the user says so; where it can, the holder is asked first (`claude --resume <id>`). It refuses an issue that has sub-issues (E9).
- `caliper issue ready <n>` says the issue's PR is reviewed and can merge (E5): it adds `pr:reviewed`, marks the PR ready and moves the issue to In Review. `caliper issue draft <n>` takes it back: the PR returns to draft and loses the label, and the issue returns to In Progress. Both refuse an issue another session holds, and one that does not have exactly one open PR. A PR marked ready or draft in the GitHub UI moves no issue.
- Each worktree has its own `.venv`: the first `uv run` of the project's tools there creates it (in practice the pre-commit hook's), and `finish` removes it with the worktree.
- GitHub deletes the remote branch on merge (repo setting); the project moves closed issues to Done.
- A `caliper issue`, `caliper project` or `caliper phase` command that GitHub turns down for its rate limit refuses with `rate_limited`, and its hint says when to rerun: when the spent budget resets, or in a minute for a secondary limit. It does not retry. Moving an issue on the board reads only that issue's items, never the whole board.
- **Record:** caliper/issues D005–D010, D018–D022, D024, D027
- **Departs from:** worktrees beside the main checkout — here grouped under `../<repo>-worktrees/`; a progress file kept in the worktree — the issue and PR track progress; asking before anything is pushed or deleted on GitHub — `start` and `finish` delete the remote branches of closed or merged PRs; worktrees that share the main checkout's `.venv` through a symlink — here each worktree has its own.
- **Enforced by:** what the commands do and refuse, above all that nothing is deleted unless every branch matches the head its merged or closed PR recorded and every worktree to remove is clean — caliper's tests; the branch of an issue with sub-issues needs no PR (E9). Using the commands, and running `claim` only with the user's go-ahead — nothing (judgement).

## E5. A PR shows its progress: draft until reviewed, then labelled

- A PR opens as a draft. Once it is reviewed, as the repo's way of working says, the agent runs `caliper issue ready <n>` (E4): ready means its review is settled and it waits for its merge, and the issue is In Review. The merge waits on the user, who may still ask for changes, unless the repo's way of working lets the agent merge, as level does on an issue the user labelled `hands-off`. While the agent works on more changes, `caliper issue draft <n>` takes it back to draft, and the issue to In Progress.
- A PR that Dependabot opens (E1) is the exception: it opens ready. Its required checks, the tests among them, are its review; the user reads the update and merges it.
- `ready` creates the label `pr:reviewed` when the repo lacks it. New commits (a push, or a reopen) remove `pr:reviewed`, so the label always means the PR's current commits were reviewed. When the next review is done, or none is needed, the agent re-adds it with `ready`, which refuses until that push's run of `pr-labels.yml` has finished, because the run would remove the label again.
- A PR that edits the rules in `.claude/rules/` gets `pr:contract-change`: its wording needs the user's approval. A repo's rules kept anywhere else get no label, nor does a PR that moves the repo to another version of caliper, whose changed rules are quoted in its body (E10).
- PR labels start with `pr:`; issue labels are the form labels (I2) and any the repo's way of working defines, such as level's `hands-off`. Dependabot's PRs get `pr:dependencies`, in place of the labels it would add on its own.
- **Record:** caliper/issues D013, D014, D025, D026
- **Enforced by:** GitHub refuses to merge a draft. `.github/workflows/pr-labels.yml` sets `pr:contract-change` and removes `pr:reviewed` on new commits. What `ready` and `draft` do — caliper's tests. Marking ready only after the review, using them in place of `gh pr ready`, and re-adding `pr:reviewed` — nothing (judgement).

## E9. A split issue is a parent with sub-issues, which `caliper issue` follows

- A split issue stays open as the parent. Each piece is a sub-issue of it, filed with its form's headings (I2), in the order the pieces are built, and worked like any issue: its own branch, worktree and PR (E1, E4, E5). When and how to split is the repo's way of working.
- `caliper issue` follows a split issue. `start` and `claim` refuse an issue that has sub-issues, and `finish` one whose sub-issues are still open. `next` steps into it and returns its first free sub-issue, by the sub-issues' own claims; when all of them are closed it passes over the issue and names `finish`. The `finish` of the last open sub-issue also closes the parent, as completed when one of its sub-issues was and as not planned otherwise, marks its claim finished, and removes its branch and worktree, unmerged commits included, naming the head it removed, and the remote one too when the two differ. It goes on up, so a phase closes the same way (I3); a parent already closed is passed through, and its branch and claim are cleaned up.
- **Record:** caliper/issues D016, D019
- **Enforced by:** what the commands do — caliper's tests. Filing the pieces as sub-issues, in build order — nothing (judgement).
