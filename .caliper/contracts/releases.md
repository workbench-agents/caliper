<!-- caliper 0.10.0 wrote this file (caliper repo setup); to keep your own copy, edit it and delete this line. -->
# Contract: commits and release

The form of commits and PR titles, and how a release is made from them. Each rule: claim, how it is enforced, and the records that hold its reasons.

## E7. Every commit and every PR title is a Conventional Commit

- The form is `<type>(<scope>)!: <subject>`. The type is one of `feat`, `fix`, `refactor`, `docs`, `test`, `ci`, `chore`. The scope is optional and lowercase. `!` marks a breaking change. A merge commit is exempt.
- History only moves forward: a change is undone by a new commit in this form that says what it puts back, never by a `Revert "…"` commit.
- `feat` and `fix` describe the project: what its user or caller gets. A change that ships to no one (repo scripts, workflows, contracts) is never `feat` or `fix`.
- A PR is squash-merged under its title, so the title is the commit on `main`.
- **Record:** caliper/releases D001–D006
- **Enforced by:** `.githooks/commit-msg` locally, which runs `caliper commit check`, on a clone where `caliper repo setup` or `start` has run; the check `commit-format` (`.github/workflows/commit-format.yml`), required by `protect-main`, for the title, the PR's commits, and that a `feat` or `fix` PR changes the project, the paths `[release] paths` in `.caliper.toml` names. Choosing the right type — nothing (judgement).

## E8. The project's version changes only in a release PR, made by `caliper release`

- `caliper release prepare` computes the next version from the titles on `main` since the last release (`fix` patch, `feat` minor, `!` minor before `1.0.0` and major after), files the release's issue and opens its PR. The agent runs it only when the user asks for a release.
- The version is the one in the file and key `[release] version` in `.caliper.toml` names. Merging that PR tags the commit `<name>--v<version>`, with the name `[release] name` gives, moves the branch `release` to it and creates the GitHub release, once the `tests` run of that commit on `main` has passed. When that run fails or does not finish within 30 minutes, nothing is tagged or published: a rerun after the tests pass makes the release, and a version whose commit is broken is skipped by hand, with a PR titled `chore(release): <next version>`. Before `1.0.0` the GitHub release is a pre-release and never Latest. Users install from `release`, never from `main`.
- **Record:** caliper/releases D001, D002, D007–D012
- **Enforced by:** the check `commit-format` refuses a version change outside a `chore(release):` PR; `release.yml` does the tagging, after `caliper release publish` has waited for the tests; the wait, the refusals and the release's flags — caliper's `tests/releases/test_release.py`; that the path filter of `release.yml`, which cannot read `.caliper.toml`, names the file `[release] version` names — `caliper repo check`, as `repo setup` writes the filter from it. Running the script only on request — nothing (judgement).
