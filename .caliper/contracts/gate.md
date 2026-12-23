<!-- caliper 0.10.0 wrote this file (caliper repo setup); to keep your own copy, edit it and delete this line. -->
# Contract: the Python gate

The checks a change must pass, locally and in CI. Each rule: claim, how it is enforced, and the records that hold its reasons.

## C4. Done means ruff, ty, pytest and coverage pass in CI; ruff and ty also run on each commit

- The configuration of ruff, ty, pytest and coverage lives in `pyproject.toml` and nowhere else in the repo. `.python-version` sets the Python the tests run on (the oldest the repo supports) and `required-version` in `pyproject.toml` the uv; both are read locally and by CI.
- `.githooks/pre-commit` runs `ruff format --check`, `ruff check`, `ty check` and `caliper repo check` (E2); `.githooks/commit-msg` checks the form of the commit message (E7); a push runs no check. `.githooks/pytest` runs pytest under coverage; it is not a hook: CI runs it, and so does a developer who runs the tests by hand. All three run each tool on the repo's config alone: they clear git's `GIT_*` variables, `PYTEST_ADDOPTS` and `COVERAGE_*`, `.githooks/pytest` also the repo's own variables that `[gate] unset` in `.caliper.toml` names, and point `XDG_CONFIG_HOME` at an empty folder, which hides user-level ruff, ty and uv config. `caliper repo setup` and `caliper issue start` point git at `.githooks/`. CI runs `pre-commit` and `pytest` on each PR and again on each commit to `main`, on Linux (`ubuntu-latest`) only; macOS is checked by the author's own use, and Windows is not supported.
- Coverage counts the lines of the folders its `source` in `pyproject.toml` names that the tests run, the processes they start with the tests' own Python included. The total must reach `fail_under` in `pyproject.toml`, and no source file may have statements of which none ran (`caliper gate uncovered`). A line no test can reach is marked `# pragma: no cover - <reason>`.
- A hook is never skipped with `--no-verify`.
- **Record:** caliper/gate
- **Enforced by:** the hooks locally, on a clone where `caliper repo setup` or `start` has run and a branch that has `.githooks/`; the check `tests`, required by `protect-main` on PRs. Its run on a commit to `main` blocks nothing; a failure shows on the run and on the README's badge. The minimum and the file at 0% — the check `tests`; `caliper gate uncovered` — caliper's `tests/gate/test_uncovered.py`. `[gate]` and the variables `.githooks/pytest` clears — caliper's `tests/gate/test_gate.py`. Not skipping a hook — nothing (judgement).
