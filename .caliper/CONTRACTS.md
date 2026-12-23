<!-- caliper 0.10.0 wrote this file (caliper repo setup); to keep your own copy, edit it and delete this line. -->
# caliper's contracts

The rules caliper ships, each numbered, binding the agent in one area of the repo's tooling. The reasons behind them are in caliper's design records (https://github.com/workbench-agents/caliper/tree/main/blueprint/caliper), which each rule's **Record:** line names, by folder and unit: `caliper/issues D005` is unit D005 in `blueprint/caliper/issues/`, `caliper D007` is unit D007 in `blueprint/caliper/`, and a folder alone, such as `caliper/gate`, means all its units. A line names the decided units (D); the rejected approaches (R) sit under them. In caliper's own repo, `blueprint record show <the folder's last part> --unit <unit>` shows one. `caliper repo setup` writes them into `.caliper/contracts/`, and the caliper plugin loads this index, with the files it names, into every session and subagent. The repo's own rules are kept wherever the repo keeps them, never under `.caliper/`. How the agent works with the user (deciding, reviewing, splitting work) is not caliper's: a repo brings its own rules for it, or uses level (https://github.com/workbench-agents/level).

Loaded in every session:

@contracts/core.md
@contracts/issues.md
@contracts/releases.md
@contracts/gate.md

Read on demand:
- `.caliper/contracts/issue-forms.md` — before filing or editing an issue.
