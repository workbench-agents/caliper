# Contract: commits and release

The form of commits and PR titles, and how a release is made from them. Each rule: claim, how it is enforced, and the records that hold its reasons.

## E7. Every commit and every PR title is a Conventional Commit

- The form is `<type>(<scope>)!: <subject>`. The type is one of `feat`, `fix`, `refactor`, `docs`, `test`, `ci`, `chore`. The scope is optional and lowercase. `!` marks a breaking change. A commit whose subject is the one git writes for a merge of a branch, a tag or a commit is exempt.
- History only moves forward: a change is undone by a new commit in this form that says what it puts back, never by a `Revert "…"` commit.
- `feat` and `fix` describe the project: what its user or caller gets. A change that ships to no one (repo scripts, workflows, contracts) is never `feat` or `fix`.
- A PR is squash-merged under its title, a setting of the repo on GitHub (`squash_merge_commit_title`), so the title is the commit on `main`. The commits of its branch never reach `main`: one with a wrong message, already pushed, is left as it is.
- **Record:** caliper/releases D001–D006, D015
- **Enforced by:** `.githooks/commit-msg` locally, which runs `caliper commit check`, on a clone where `caliper repo setup` or `start` has run, but not for a git command that replays a commit, such as `git revert` or `git cherry-pick`, which runs no such hook; the check `commit-format` (`.github/workflows/commit-format.yml`), required by `protect-main`, for the title, and that a `feat` or `fix` PR changes the project, the paths `[caliper.release] paths` in `.workbench.toml` names; in a repo that releases nothing (E8), for the title alone. Choosing the right type — nothing (judgement).

## E8. The project's version changes only in a release PR, made by `caliper release`

- `caliper release prepare` computes the next version from the titles on `main` since the last release (`fix` patch, `feat` minor, `!` minor before `1.0.0` and major after), files the release's issue and opens its PR. The agent runs it only when the user asks for a release.
- When a title since the last release is breaking (`!`), the release's notes have a section `## Upgrading` that says what a repo must change by hand to move to it. `prepare` refuses with `no_upgrading`, before it files anything, until `--upgrading <file>` gives that text, which it puts in the PR's body; the agent writes it from the breaking PRs and shows it to the user. The notes take the section from the body as it is when the release is made, and a breaking release whose PR lacks it is not tagged or published: once the section is in the merged PR's body, a rerun of the job makes the release. A release with no breaking change, and a first release, have none.
- The version is the one in the file and key `[caliper.release] version` in `.workbench.toml` names. Merging that PR tags the commit `<name>--v<version>`, with the name `[caliper.release] name` gives, moves the branch `release` to it and creates the GitHub release, in the job `release` of `.github/workflows/tests.yml`, which runs once the tests of that commit on `main` have passed. When they fail, nothing is tagged or published: a rerun of the tests that passes goes on to the release, and a version whose commit is broken is skipped by hand, with a PR titled `chore(release): <next version>`. The first push of a new repo, which brings a version but is no release PR, releases nothing. Before `1.0.0` the GitHub release is a pre-release and never Latest. Users install from `release`, never from `main`.
- A repo has one release: one name and one version, for all that `paths` names. caliper gives no project in a repo a version of its own.
- A repo that releases nothing leaves `[caliper.release]` out of `.workbench.toml`. `prepare` then refuses with `no_releases`, and the job `release` passes and does nothing.
- **Record:** caliper/releases D001, D002, D007–D011, D013, D015, R003
- **Enforced by:** the check `commit-format` refuses a version change outside a `chore(release):` PR; the job `release` needs the tests; what the commands compute and refuse — caliper's tests. Running the script only on request, and showing the user the text on upgrading — nothing (judgement).
