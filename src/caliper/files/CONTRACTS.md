# caliper's contracts

The rules caliper ships, each numbered, binding the agent in one area of the repo's tooling. The reasons behind them are in caliper's design records (https://github.com/workbench-agents/caliper/tree/main/blueprint/caliper), which each rule's **Record:** line names, by folder and unit: `caliper/issues D005` is unit D005 in `blueprint/caliper/issues/`, `caliper D007` is unit D007 in `blueprint/caliper/`, and a folder alone, such as `caliper/gate`, means all its units. A line names the decided units (D); the rejected approaches (R) sit under them. In caliper's own repo, `blueprint record show <the folder's last part> --unit <unit>` shows one. The caliper plugin loads this index, with the files it names, into every session and subagent, at the version `.workbench.toml` pins; the repo holds no copy, and `caliper contract show <name>` shows one, such as `core`. The repo's own rules are kept wherever the repo keeps them. How the agent works with the user (deciding, reviewing, splitting work) is not caliper's: a repo brings its own rules for it, or uses level (https://github.com/workbench-agents/level).

Loaded in every session:

@contracts/core.md
@contracts/issues.md
@contracts/releases.md
@contracts/gate.md

Read on demand:
- `setup`, with `caliper contract show setup` — before changing a setting in `.workbench.toml`, a file caliper wrote, or the version of caliper the repo runs on.
- `issue-forms`, with `caliper contract show issue-forms` — before filing or editing an issue.
