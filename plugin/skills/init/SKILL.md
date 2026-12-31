---
name: init
description: "Set up a repo to use caliper, step by step with the user: check what caliper needs, make the repo a uv project with the gate's tools and a first test, write .workbench.toml, run caliper repo setup, check the plugin loads the contracts, push main, then set the GitHub side (labels, merge settings, the Actions policy, the rulesets) and file the first issue. Use it when the user wants to start using caliper in a repo, or a repo's caliper setup is incomplete."
---

# Setting up a repo for caliper

Walk the user through these steps in order, one at a time. Say what each step does before you run it, and skip a step the repo already meets. Anything that changes GitHub (a Project, labels, settings, a policy, a ruleset) waits for the user's yes. The order matters: the rulesets come last, after `main` holds what caliper wrote, or nothing can merge.

## 1. What caliper needs

- uv (`uvx --version`), git with an identity (`git config user.name` and `user.email`), and gh logged in (`gh auth status`), its token with the `project` scope (`gh auth refresh -s project` adds it).
- A GitHub repo, owned by a user or an organization, and its board, a GitHub Project of that same owner: caliper finds an issue's card by asking the issue for its items, and an organization's issue was seen not to list its card on a user's Project. `gh repo view --json nameWithOwner,visibility,defaultBranchRef,isEmpty` shows it. The default branch must be `main`, which caliper's commands and workflows name; an empty repo gets it from the first push in step 7.
- A private repo needs a paid GitHub plan for rulesets (step 8).
- caliper acts on the repo whose root holds `.workbench.toml`, and refuses a repo nested in another.

## 2. A uv project with the gate's tools, and a first test

caliper's gate runs ruff, ty, pytest and coverage through `uv run --locked`, on each commit and in CI, and CI fails while pytest finds no test.

- If the repo has no `pyproject.toml`: `uv init`. Then `uv add --dev ruff ty pytest pytest-xdist coverage`; with pytest-xdist, `.githooks/pytest` runs the tests in parallel, and without it one at a time.
- Their settings go in `pyproject.toml` and nowhere else: ruff's rules and line length, `[tool.pytest.ini_options]`, `[tool.coverage.run]` with `source` (the code's folder), `patch = ["subprocess"]` and `parallel = true` (or the lines the parallel tests run are not counted), and `[tool.coverage.report]` with `fail_under`, which the gate enforces, and `include_namespace_packages = true` (or a file that no test runs is not counted when its folder has no `__init__.py`). Offer caliper's own as a start, https://github.com/workbench-agents/caliper/blob/main/pyproject.toml, and agree the coverage minimum with the user. Pin the Python with `.python-version`.
- A first test, such as `tests/test_<package>.py` that imports the package and calls something in it, so pytest passes, the total reaches the minimum and no source file is left at 0%. Run it: `uv run --locked pytest`.
- If the repo has code in another language, a test that runs its build, so a broken build fails CI: https://github.com/workbench-agents/caliper/blob/main/docs/setup.md#code-that-is-not-python shows it. In a repo with no Python code, that test is the first test, and the same page says how to make the uv project and what coverage counts.
- A `.gitignore` if there is none (`uv init` in an existing git repo writes none): at least `.venv/`, `__pycache__/`, `.coverage*`, `coverage.json`.

## 3. A GitHub Project for the board

Issues live on a GitHub Project of the repo's own owner, a user or an organization (E3). Ask whether to use one or create one: `gh project create --owner <owner> --title "<title>"` gives its number; link it with `gh project link <number> --owner <owner> --repo <owner>/<repo>`. On a public repo, make the Project public too (`gh project edit <number> --owner <owner> --visibility PUBLIC`), or the links to it lead nowhere.

## 4. `.workbench.toml`

Write it at the repo's root, or add to the one that is there, which the workbench's tools share, using https://github.com/workbench-agents/caliper/blob/main/.workbench.example.toml as the guide to its keys, with the user's answers. `caliper contract show setup`, which runs before the file exists, says what the settings mean and what `repo setup` writes: read it first. Leave out the table `[caliper]` itself, which holds only the pin: `repo setup` writes it, at its own version.

- `[caliper.repo]`: the Project's owner and number.
- `[caliper.release]`: the project's name (tags are `<name>--v<version>`), the paths that ship (what a `feat` or `fix` must change), and the file and key of the version, such as `pyproject.toml` and `project.version`. A repo has one release, which all its paths share. A repo that releases nothing leaves the table out; ask the user.

## 5. `caliper repo setup`

It writes the hooks, the workflows, the issue forms and the PR template, pins its version in `.workbench.toml`, and points git at `.githooks/`. Read what it wrote with the user.

## 6. The contracts

Nothing goes into `CLAUDE.md`: this plugin's hooks load the contracts of the version `.workbench.toml` pins into every session and subagent of the repo, so anyone working in it needs the plugin. Check it in a new session (or after `/clear`): ask the agent to quote the heading of E1.

The repo's own rules are not caliper's: they stay wherever the repo keeps them (in `CLAUDE.md`, in `.claude/rules/`). Tell the user that caliper says nothing about how the agent works with them, such as how it decides, reviews or splits work: the repo brings its own rules for that, or they can install level (`/plugin install level@workbench`, then `/level:init`). This session has not loaded caliper's contracts: run `caliper contract show issues` and `caliper contract show issue-forms` now, before step 9.

## 7. The first commit, on `main`

Commit everything as one Conventional Commit, such as `chore: set the repo up for caliper`; the hooks check it (format, lint, types, `caliper repo check`, the message). If a hook fails, fix what it names; never skip it with `--no-verify`. In an empty repo, commit on `main` and push it: that makes `main` the default branch. In a repo that has history, ask how changes land there today; before the rulesets exist, a direct push to `main` or a PR both work. Check that the run of `tests` on `main` passes (`gh run list --workflow tests.yml --branch main`); on a new repo GitHub sometimes asks the owner to enable Actions in the Actions tab first.

Then `caliper project sync` sets the board's fields and views, and lists what only the web UI sets.

## 8. GitHub

With the user's yes, for `<owner>/<repo>`, in this order:

- **Labels** the forms and the flow use: `gh label create <name> --repo <owner>/<repo> --color <hex> --description "<what>" --force` for `ask`, `chore`, `phase`, `proposal`, `bug` and `pr:contract-change`.
- **Merges**: squash only, branches deleted on merge: `gh repo edit <owner>/<repo> --enable-squash-merge --enable-merge-commit=false --enable-rebase-merge=false --delete-branch-on-merge`. Then make the squash take the title of the PR, which the release reads: `gh api -X PATCH repos/<owner>/<repo> -f squash_merge_commit_title=PR_TITLE -f squash_merge_commit_message=COMMIT_MESSAGES`. By default GitHub gives a PR of one commit the message of that commit.
- **On a public repo**, GitHub blocks `pull_request_target` by default, and `issue-link` and `commit-format` run on it; neither runs code from the PR. Allow it for those two workflows only: `gh api -X POST repos/<owner>/<repo>/actions/policies --input <file>`, from

  ```json
  {"name": "pull_request_target for the two checks that never run PR code", "enforcement": "active",
   "conditions": {"workflow_path": {"include": [".github/workflows/commit-format.yml", ".github/workflows/issue-link.yml"],
     "exclude": []}},
   "rules": [{"type": "restrict_action_events", "parameters": {"allowed_events": ["pull_request_target"]}}]}
  ```

- **The ruleset `protect-main`**, last: no deletion, no force push, changes only through a squash-merged pull request, and the checks `issue-link`, `commit-format` and `tests` required, from GitHub Actions. `gh api -X POST repos/<owner>/<repo>/rulesets --input <file>`, from

  ```json
  {"name": "protect-main", "target": "branch", "enforcement": "active",
   "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
   "rules": [{"type": "deletion"}, {"type": "non_fast_forward"},
     {"type": "pull_request", "parameters": {"required_approving_review_count": 0, "dismiss_stale_reviews_on_push": false,
       "require_code_owner_review": false, "require_last_push_approval": false,
       "required_review_thread_resolution": false, "allowed_merge_methods": ["squash"]}},
     {"type": "required_status_checks", "parameters": {"strict_required_status_checks_policy": false,
       "required_status_checks": [{"context": "issue-link", "integration_id": 15368},
         {"context": "commit-format", "integration_id": 15368}, {"context": "tests", "integration_id": 15368}]}}]}
  ```

- **The ruleset `protect-release-tags`**, in a repo that releases, so a release's tag never moves (the job `release` tags `<name>--v<version>`): `{"name": "protect-release-tags", "target": "tag", "enforcement": "active", "conditions": {"ref_name": {"include": ["refs/tags/<name>--v*"], "exclude": []}}, "rules": [{"type": "deletion"}, {"type": "update"}, {"type": "non_fast_forward"}]}`, with `<name>` from `[caliper.release] name`.
- **The ruleset `protect-release`**, in a repo that releases, so the branch `release`, which users install from, is never deleted or rewritten (the job `release` only fast-forwards it): `{"name": "protect-release", "target": "branch", "enforcement": "active", "conditions": {"ref_name": {"include": ["refs/heads/release"], "exclude": []}}, "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}]}`. It can be set before the first release creates the branch.

## 9. The first issue

From here on every change starts from an issue (E1), and lands through a PR from its branch. File it as `caliper contract show issue-forms` says: the form's headings in order, its label, and `--project <the Project's title>`; give it a Priority and a Size on the board (E3), then `caliper project sync`. Then `caliper issue start <n> <slug>` creates its branch and worktree.
