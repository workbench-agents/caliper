# Contract: the tooling's core

caliper, the repo's tooling, installed by version; its settings, `[caliper]` in `.workbench.toml`; and the files it writes into the repo. Each rule: claim, how it is enforced, and the records that hold its reasons.

## E2. Standard tools are used directly; multi-step sequences are commands of one CLI, `caliper`, pinned by version

- git and gh are run as-is. Contracts state only the project-specific parts (labels, project, form headings).
- A sequence of several steps that must run in order — starting or finishing work on an issue, making a release — is one command of `caliper`, so no step is skipped.
- `caliper <noun> <verb>` is the way in; `caliper` with no arguments lists the commands, the form of the JSON that some read on standard input, and its version; `--help` after a command gives only that command's. Every command prints one JSON object; a refusal is `{"ok": false, "error", "message", "hint"}`, which leaves `hint` out when it has nothing to add. The commands the hooks and CI run (`caliper commit check`, `caliper pr check`, `caliper gate …`, `caliper release publish`) are commands like the others.
- `[caliper] version` in `.workbench.toml` pins the version of caliper the repo runs on. The agent runs `caliper` through the Claude Code plugin, whose `caliper` runs that version, or with `uvx`; the hooks and the workflows run the same one. Every command but `caliper repo setup` refuses with `version_mismatch` to run as another version, and its hint says how to run the pinned one.
- caliper acts on the repo it is run in: the first folder from there up that holds `.workbench.toml`. With none, it refuses with `no_repo`, all but `caliper contract show`, which acts on no repo: it prints the text of the version that runs, so the contract `setup` can be read before a repo has the file. When that folder is not the root of the git repo it is run in, every command refuses with `nested_repo`, as repos do not nest. A refusal runs nothing, so it never acts on a repo it was not made for.
- A setting caliper cannot use is refused with `bad_settings` and a `field` that names the key.
- A file that carries caliper's mark, `caliper <version> wrote this file`, at its top is never edited by hand: the pre-commit hook runs `caliper repo check`, which refuses with `drift` one that is not as the pinned version writes it.
- Before changing a setting or the pinned version, or making a marked file the repo's own, the agent reads the contract `setup` (E10, `caliper contract show setup`).
- caliper's contracts are not in the repo: the pinned version prints them, and the caliper plugin's hooks put them into every session and subagent. Their index, `CONTRACTS.md`, says which are read on demand, with `caliper contract show <name>`. When they cannot be loaded, the session is told so and why, and the agent tells the user.
- The repo keeps its own rules where it likes, in `CLAUDE.md` or in `.claude/rules/` among others; caliper neither checks nor changes them.
- **Record:** caliper D004, D005, D007–D009, D012, caliper/core D001, D002, D004–D009, D012, D013, D015, D019, D023, caliper/plugin D008, D010, D011, caliper/plugin/launcher D001, D006
- **Departs from:** a Makefile or task runner as the way into caliper's steps — here they are one CLI, which replies in JSON and is tested; rules kept as files in the repo that they bind — here the pin in `.workbench.toml` says which rules hold, and the plugin brings them.
- **Enforced by:** the commands, their refusals and what the plugin loads — caliper's tests; that marked files are as written — `caliper repo check`, locally and in the check `tests`. Reading `setup` first, and telling the user of rules that were not loaded — nothing (judgement).
