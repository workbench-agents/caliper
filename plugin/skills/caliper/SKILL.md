---
name: caliper
description: "How to work in a repo that uses caliper (a `[caliper]` section in the `.workbench.toml` at its root): start, review and finish work on an issue, sync the board, check commits, cut a release, and move to another version, all through the `caliper` command. Use it before you file or start an issue, open or finish a PR, make a release, or work out which caliper command to run. To set up a repo, use the skill init."
---

# Working with caliper

caliper is a repo's own tooling: every change starts from an issue on the repo's GitHub Project and lands through a reviewed PR, commits are Conventional Commits, a release is cut from their titles, and a Python gate (ruff, ty, pytest, coverage) runs the same way locally and in CI. A repo that uses it has a `[caliper]` section in the `.workbench.toml` at its root, and the plugin's hooks load the rules of the caliper version it pins into every session and subagent: follow them. The repo holds no copy; `caliper contract show <name>` prints one, such as `issue-forms`, which is read before filing an issue.

`caliper` runs the release the repo pins in `.workbench.toml`. When a session starts, the plugin checks what caliper needs (uv, git, gh and its login, and in a caliper repo the token's project scope, the hooks path and a caliper at another version) and shows a note only when something is missing; help the user fix it first. It also says when a newer caliper release is out than the repo pins, with the steps to move to it: tell the user, and move only when they say so. Every command prints one JSON object: `{"ok": true, ...}`, or a refusal with `error`, `message` and a `hint` that says what to do instead. Follow the hint. `caliper` with no arguments lists the commands of the pinned version; where this skill and that list, or the loaded rules, differ, they are right and the skill is of another version.

## The issue flow

- `caliper issue next`: the next issue to work on: an open P0, else the next of the lowest phase, else one outside any phase, by Priority. It also lists the issues outside any phase, and outsiders' issues to triage: tell the user of any to triage.
- `caliper issue start <n> <slug>`: the branch `<n>-<slug>` and its worktree, `../<repo>-worktrees/<repo>-<n>-<slug>` beside the main checkout; the issue moves to In Progress and is claimed for this session. Work in that worktree. It refuses an issue that is blocked by an open one: work on another until that one has merged, and pass `--blocked` only when the user wants it started now.
- Commit there; the hooks check each commit. Open the PR as a draft with `gh pr create --draft`, its body starting `Closes #<n>`.
- After the review, once its findings are settled as the repo's way of working says and the fixes are pushed: `caliper issue ready <n>`. `caliper issue draft <n>` takes it back.
- After the PR merges, from the main checkout: `caliper issue finish <n>`.
- `caliper issue status <n>` and `caliper issue list`: who holds what, and the branches, worktrees and PRs.
- `caliper letter list <issue>`: the letters other agents left on an issue, whole. The issue commands show the open ones, and `ready` and `finish` wait until each is closed. `caliper letter reply <letter>` answers one, and `caliper letter close <letter> --as done|not-acted-on`, or `--as moved --to <issue>`, ends it with what came of it; both take `{"text": "<text>"}` as JSON on standard input, and `<letter>` is the URL that `list` gives. `caliper letter send <issue>`, with `{"title": "<a line>", "text": "<text>"}`, leaves one for whoever works another issue; `caliper letter list --sent` shows what came of yours.
- `caliper project sync` after you file or close an issue, or reorder sub-issues.
- `caliper phase new [--before <phase>]`, the phase as JSON on standard input (`{"name": "<a line>", "goal": "<text>", "done_when": ["<outcome, a line>", ...]}`): files a phase, last or before the one named by its issue number. `caliper phase move <phase> [--before <phase>]` reorders them. Both renumber the open phases and sync the board.
- `caliper issue place <n> --phase <phase> [--before <issue>]`: puts an open issue in a phase, last or before the sub-issue named, and syncs the board.

Do not take over an issue another session holds (`caliper issue claim`) without the user's word.

## A release

Only when the user asks: `caliper release prepare` files the release's issue and opens its PR. When a change since the last release is breaking, it first asks for a text on how to upgrade (`--upgrading <file>`). Merging it publishes the release.

## Setting up a new repo

Use the skill `/caliper:init`: it walks the user through what the repo needs, from a uv project and `.workbench.toml` to the GitHub settings. A file `repo setup` wrote has a mark on its first line; never edit it by hand. `caliper repo check` refuses one that differs from what the pinned version writes. To change a marked file, change it in caliper, or delete its mark to make it the repo's own.

## Moving to another version

`caliper` runs the pinned version, so it cannot move the pin. Move it in a PR of its own. First read the notes of each release after the pin, up to the new version (`gh release view caliper--v<version> --repo workbench-agents/caliper`; `gh release list` with the same `--repo` names them), and do what each section "Upgrading" asks, oldest first, in that PR. Then run the new version's setup, below, and commit what it changed. The rules that changed are not in the diff: read them at the link its reply gives as `changes`, under `src/caliper/files/contracts/`, tell the user, and quote each in the PR's body:

```
uvx --from git+https://github.com/workbench-agents/caliper@caliper--v<new version> caliper repo setup
```

Do not install caliper with `uv tool install` beside the plugin: the PATH finds that one first, and then every repo pinned to another version refuses with `version_mismatch`.
