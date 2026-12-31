# Setup, in detail

The short way is the plugin and `/caliper:init`, as the [README](../README.md) says. This page holds the rest.

## The commands

| You run | You get |
|---|---|
| `caliper issue next` | The next issue: a P0 first, then the phases in order, then what is in none. |
| `caliper issue start 12 fix-login` | A branch, a worktree, and the issue In Progress, claimed by your session. |
| `caliper issue ready 12` | The PR marked ready to merge, and the issue In Review. |
| `caliper issue finish 12` | The branch and worktree removed, and the issue closed. |
| `caliper release prepare` | A release PR, its version computed from the PR titles on `main`. |

`caliper` alone lists every command. Each replies with one JSON object, and a refusal usually carries a hint that says what to do instead.

## What the plugin does

- It puts `caliper` on the agent's PATH. That `caliper` runs the release the repo pins in `.workbench.toml`, or the latest one before the first setup.
- In a caliper repo, it loads the contracts of the pinned version into every session and subagent, also into a session that moves into the repo after it started.
- It adds two skills. `/caliper:init` sets a repo up. `/caliper:caliper` tells the agent how to work in one.
- At the start of each session it checks what caliper needs, and shows a note only when something is missing:
  - uv, git and its identity, gh and its login;
  - in a caliper repo, the gh token's `project` scope, git's hooks path, and a `caliper` ahead of the plugin's at another version.
- In a caliper repo pinned behind the newest release, it says so, and tells the agent how the repo moves to it. It looks the newest release up once a day at most.

## Without Claude Code

Run a release with uv:

```
uvx --from git+https://github.com/workbench-agents/caliper@caliper--v<version> caliper
```

Or install it as a tool with `uv tool install`. Not both a tool and the plugin: the tool comes first on the PATH, and then a repo pinned to another version refuses to run.

## Start a repo by hand

`/caliper:init` walks you through these steps, and the GitHub settings after them (labels, merge settings, the rulesets). By hand:

The repo must be a git repo with a GitHub remote, a GitHub Project of the account that owns it (a user or an organization), and a uv project: the gate runs ruff, ty, pytest and coverage through `uv run --locked`. If it is not one yet, run `uv init` and `uv add --dev ruff ty pytest pytest-xdist coverage` first, and put their settings in `pyproject.toml`, as [caliper's own](../pyproject.toml) does.

1. Copy [`.workbench.example.toml`](../.workbench.example.toml) to `.workbench.toml` at the root of the repo, and fill it in. When the repo has that file already, for another of the workbench's tools, add caliper's sections to it: each tool reads its own and ignores the rest.
2. Run `caliper repo setup` from inside the repo. It writes the hooks, the workflows, the issue forms and the PR template, pins its version in `.workbench.toml`, and points git at `.githooks/`. Commit what it wrote.
3. Install the caliper plugin (`/plugin install caliper@workbench`): its hooks load the contracts of the pinned version into every session and subagent. Your repo holds no copy: that version prints them, and `caliper contract show <name>` prints one. Nothing goes into `CLAUDE.md`, and the repo's own rules stay wherever it keeps them.

## The files caliper writes

- A file `repo setup` wrote carries a mark on its first line.
- To keep your own copy of one, edit it and delete that line. `repo setup` then leaves it alone.
- `caliper repo check`, which the pre-commit hook runs, refuses while a marked file differs from what the pinned version writes.

## Move to another version

Read the [notes](https://github.com/workbench-agents/caliper/releases) of each release after the one you pin: a section "Upgrading" says what to change by hand. Then run the new version's setup, in a PR of its own, and commit what it changed:

```
uvx --from git+https://github.com/workbench-agents/caliper@caliper--v<version> caliper repo setup
```

The rules that changed are not in your diff; `changes` in setup's reply links the comparison of the two versions, where they are under `src/caliper/files/contracts/`.

The hooks and workflows run the pinned version through `uvx`, so each checkout runs its own pin. caliper's own repo runs on a release too: a change to what caliper ships reaches its hooks and workflows when that release is pinned here.

## Tests in parallel

`.githooks/pytest` runs the tests in parallel in a repo that has pytest-xdist among its packages, with a process for each core whatever `-n` its `addopts` sets. A repo without it runs them one at a time. To change that:

1. `uv add --dev pytest-xdist`. `.githooks/pytest` then runs a process for each core.
2. Under `[tool.coverage.run]` in `pyproject.toml`, set `patch = ["subprocess"]` and `parallel = true`, or the lines the tests run in those processes are not counted.
3. The tests of one file may now run in several processes at once, in any order. Tests that share something, such as a port or a fixed path, break; `addopts = "--dist loadfile"` under `[tool.pytest.ini_options]` keeps each file's tests in one process. If they still break, take pytest-xdist and that `--dist` line out again: without the package, pytest refuses the option.

## Code that is not Python

The gate has tools for Python only. Code in another language is checked by a pytest test that runs its build, or its own tests:

```python
import subprocess
from pathlib import Path

FIRMWARE = Path(__file__).parent.parent / "firmware"


def test_the_firmware_builds():
    subprocess.run(["make", "-C", FIRMWARE], check=True)
```

A build that breaks fails this test, and with it the check `tests`. No file of caliper's changes, so it goes on updating them all.

- It fails on the PR, not on the commit: the pre-commit hook runs no tests.
- Coverage counts Python only, so it says nothing about the other code.
- The build's tools must be on GitHub's `ubuntu-latest`, which has make, CMake and GCC, or among the repo's Python packages (`uv add --dev <package>`). When they are neither, run the build in a workflow of your own instead, on every PR, and add its check to the required ones in the ruleset `protect-main`. A broken build then fails that check, not `tests`, and a release does not wait for it.

A repo with no Python code still needs a uv project and one such test, as the gate fails when pytest finds none. Make the project with `uv init --bare`, which adds no Python package, and have coverage count the tests themselves:

```toml
[tool.coverage.run]
source = ["tests"]
patch = ["subprocess"]
parallel = true
```

## Pieces

| Piece | Commands | Rules |
|---|---|---|
| core | `caliper`, `caliper repo setup`, `caliper repo check`, `caliper contract …`, `.workbench.toml` | E2, E10 |
| issue flow | `caliper issue …`, `caliper project sync`, `caliper phase …`, the workflows issue-link and pr-labels, the forms Ask, Chore and Phase, the PR template | E1, E3 to E5, E9, I2, I3 |
| commits and release | `caliper commit check`, `caliper pr check`, `caliper release …`, the workflow commit-format and the job release of tests | E7, E8 |
| Python gate | `caliper gate …`, the hooks, the workflow tests | C4, C8 |
| hygiene | the workflows outsider-forms and lock-own-threads, the forms Proposal and Bug report | none yet |
