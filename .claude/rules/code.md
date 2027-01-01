# Contract: agent ↔ code (caliper)

caliper's own architecture, conventions and how it is tested. The rules it ships to every repo that uses it, this one included, are in `src/caliper/files/contracts/`, by piece; the caliper plugin loads the pinned version's into every session. Each rule: claim, why, and how it is enforced.

## P1. caliper is the package in `src/caliper`, a folder per piece

- `src/caliper/` holds `cli.py`, which sends each command to its piece, and the pieces: `core/` (the settings, `repo setup`, `contract`, and what the pieces share: in `reply.py` the refusal and the way to run git and gh, in `github.py` who may write to the repo and the reply when git or gh fails), `issues/` (a module for each noun: `issue.py`, `letter.py`, `project.py`, `phase.py`, `place.py`; and what these are built from: `github.py`, `cloud.py` (GitHub as a cloud session reaches it), `claims.py`, `letters.py`, `sent.py`, `mail.py`, `worktrees.py`, `status.py`, `planning.py`), `releases/` (`commits.py`, `release.py`) and `gate/` (`uncovered.py`). A piece imports another through the package (`from caliper.core import settings`); `releases/` builds on `issues/`, and no piece imports `cli.py`. `files/` holds what `caliper repo setup` writes into a repo, one folder for each place it goes, and the contracts with their index, which the plugin loads and no repo holds. `plugin/` is the Claude Code plugin: `bin/caliper`, which runs the release a repo pins through uvx; `hooks/`, which check what caliper needs when a session starts (`requirements.sh`) and load the pinned version's contracts into every session and subagent (`contracts.sh`); `lib/`, the shell these share; and the skills `caliper` and `init`. It holds none of the package's code and sets no version of its own, as Claude Code follows the branch `release` for updates.
- caliper has no dependency; one needs the user's approval. The dev tools are pinned in `uv.lock`.
- **Why:** a piece with clear edges can move to a repo of its own when a repo wants it without the rest (workbench-agents/blueprint#337), and each dependency is a cost every repo that installs caliper pays.
- **Enforced by:** nothing (judgement).

## P2. Every command replies with one JSON object

- A command returns `{"ok": true, ...}` or a refusal `{"ok": false, "error", "message", "hint"}`, the hint, which some refusals leave out, saying what to do instead; it never prints and never exits. A crash is caught and answered as `internal`, with no traceback. The exit status is 0 for `ok` and 1 otherwise.
- **Why:** the caller is an agent, which acts on a code and a hint and is thrown off by free text or a traceback.
- **Enforced by:** the tests of each piece, through its `execute`, and `tests/test_cli.py` for the process.

## P3. Behaviour is tested through the command, and the tests mirror the code

- A test calls a piece's `execute` (or the CLI's) and asserts on the reply, against a temporary git repo and a fake GitHub as far as the command uses them, so it holds when the code behind the command is rearranged. The tests of `src/caliper/<path>/<module>.py` are in `tests/<path>/test_<module>.py`; a folder of tests holds only those, plus `__init__.py`, and `tests/` also `conftest.py` and `support.py`.
- Every error code a change introduces a producer for gets a test that produces it. A hook or workflow caliper ships is tested where it can run locally, through the command it calls.
- **Why:** the reply and the files `repo setup` writes are the contract every repo depends on; the internals are free to change.
- **Enforced by:** the check `tests` (caliper's contract gate, C4). That a code has its test — nothing (judgement).

## P4. A change to what caliper does updates the rules it ships in the same PR

- A PR that changes a command, a hook, a workflow or a form caliper ships revises the rule in `src/caliper/files/contracts/` that describes it. This repo's sessions load the new text once it runs on the release that has it.
- **Why:** a rule and the check that enforces it land together (level's U7), and a repo that moves to a new version gets both at once.
- **Enforced by:** nothing (judgement); the review is where a stale rule is caught.
