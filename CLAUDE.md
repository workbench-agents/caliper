# caliper

A repo's own tooling for working with an AI coding agent, installed by version. Repo: https://github.com/workbench-agents/caliper. Blueprint (https://github.com/workbench-agents/blueprint) runs on it.

**No backward compatibility while caliper is young.** It has one user, its author. A change may break the files and replies an earlier version made, with no migration path, and such a break is not a breaking change in E7's sense. Until the user says otherwise.

caliper runs on a released version of itself: `[caliper] version` in `.caliper.toml` pins it, as in any repo that uses it. Install it with `uv tool install git+https://github.com/workbench-agents/caliper@caliper--v<version>`; the code in `src/` is what the tests run.

Agent contracts are numbered rules, each binding the agent in one area; a contract caliper ships names the Blueprint records that hold its reasons. They add to the agent's usual way of working and to any personal configuration it runs with, and win where they disagree. Where a rule departs from a practice the agent might otherwise follow, its **Departs from:** line names it.

caliper's own rules are in `.claude/rules/code.md`, which Claude Code loads by itself.

The way-of-working rules, how the agent decides with the user, reviews and splits work, come from level (https://github.com/workbench-agents/level): `level repo setup` writes them into `.level/`, pinned in `.level.toml`, and level's plugin loads them into every session and subagent.

The rules caliper ships are in `src/caliper/files/contracts/`; the caliper plugin loads those of the version `.caliper.toml` pins into every session and subagent, as in any repo.
