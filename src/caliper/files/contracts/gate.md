# Contract: the Python gate

The checks a change must pass, locally and in CI, and what its tests must catch. Each rule: claim, how it is enforced, and the records that hold its reasons.

## C4. Done means ruff, ty, pytest and coverage pass in CI; ruff and ty also run on each commit

- The configuration of ruff, ty, pytest and coverage lives in `pyproject.toml` and nowhere else in the repo. `.python-version` sets the Python the tests run on (the oldest the repo supports) and `required-version` in `pyproject.toml` the uv; both are read locally and by CI.
- `.githooks/pre-commit` runs `ruff format --check`, `ruff check`, `ty check` and `caliper repo check` (E10); `.githooks/commit-msg` checks the form of the commit message (E7); a push runs no check. `.githooks/pytest` runs pytest under coverage; it is not a hook: CI runs it, and so does a developer who runs the tests by hand. All three run each tool on the repo's config alone: they clear git's `GIT_*` variables, `PYTEST_ADDOPTS`, `PYTEST_PLUGINS`, `PYTEST_DISABLE_PLUGIN_AUTOLOAD`, `PYTEST_XDIST_AUTO_NUM_WORKERS`, `COVERAGE_*`, `TY_CONFIG_FILE` and `UV_CONFIG_FILE`, and point `XDG_CONFIG_HOME` at an empty folder, which hides user-level ruff, ty and uv config. A variable of the repo's own that its tests must not see is cleared by those tests. `caliper repo setup` and `caliper issue start` point git at `.githooks/`. CI runs `pre-commit` and `pytest` on each PR and again on each commit to `main`, on Linux (`ubuntu-latest`) only; macOS is checked by the author's own use, and Windows is not supported.
- `.githooks/pytest` runs the tests in parallel, a process for each core, when `pytest-xdist` is among the repo's packages, and one at a time when it is not. A repo whose tests cannot run side by side leaves the package out. How the tests are spread over the processes, such as `--dist loadfile`, is set in `pyproject.toml`.
- Coverage counts the lines of the folders its `source` in `pyproject.toml` names that the tests run, the processes they start with the tests' own Python included. The total must reach `fail_under` in `pyproject.toml`, and no source file may have statements of which none ran (`caliper gate uncovered`). A line no test can reach is marked `# pragma: no cover - <reason>`.
- A hook is never skipped with `--no-verify`.
- **Record:** caliper/gate
- **Enforced by:** the hooks locally, on a clone where `caliper repo setup` or `start` has run and a branch that has `.githooks/`; the check `tests`, required by `protect-main` on PRs. It also fails below the coverage minimum, and when no statement of a source file ran. Its run on a commit to `main` blocks no merge; a failure shows on the run and on the README's badge. What `.githooks/pytest` clears and `caliper gate uncovered` finds — caliper's tests. Not skipping a hook — nothing (judgement).

## C8. Behaviour that a decision or an issue states has a test that fails when it breaks

- This binds what the code must do as stated in a written decision the change makes or carries out (in a design record, a contract or the issue), or in its issue's "Done when". It asks nothing of other code, for which C4 and the repo's own rules hold.
- Such behaviour counts as tested once the agent can name a small, plausible change to the code that would break it, such as a case left out or a condition dropped, and the test that would then fail. When it can name no such test, it writes one; where no test in CI can reach the behaviour, the PR says so and how it was checked. One test may cover several statements, and nothing is added for a break that a test already catches.
- Where a limit is stated, the tests try the nearest value on each side of it (boundary value analysis): "at least 8 characters" is tried with 7 and with 8, not with 3 and 15.
- Where there can be several of something, a test has more than one.
- Where a decision or a "Done when" states several things, each has an assertion that fails when that one alone breaks.
- **Record:** caliper/gate D012
- **Departs from:** taking behaviour as tested because its lines are covered.
- **Enforced by:** nothing (judgement); coverage (C4) shows that a line ran, not that a test would notice it break. The PR's review is where a missing test is caught.
