<p align="center"><img src="assets/banner.jpg" alt="caliper: a vernier caliper drawn as a blueprint" width="280"></p>

# caliper

**Your AI agent ships through issues, reviewed PRs and releases. No step skipped.**

<div align="center">

[![Tests](https://github.com/workbench-agents/caliper/actions/workflows/tests.yml/badge.svg?branch=main&event=push)](https://github.com/workbench-agents/caliper/actions/workflows/tests.yml?query=branch%3Amain) [![Coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fworkbench-agents%2Fcaliper%2Fbadges%2Fcoverage.json)](https://github.com/workbench-agents/caliper/actions/workflows/tests.yml?query=branch%3Amain) [![Release](https://img.shields.io/badge/dynamic/toml?url=https%3A%2F%2Fraw.githubusercontent.com%2Fworkbench-agents%2Fcaliper%2Frelease%2Fpyproject.toml&query=%24.project.version&prefix=v&label=release&color=blue)](https://github.com/workbench-agents/caliper/releases) [![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/workbench-agents/caliper/badge)](https://scorecard.dev/viewer/?uri=github.com/workbench-agents/caliper)<br>
[![Units](https://github.com/workbench-agents/caliper/raw/badges/units.svg)](blueprint) [![Spec coverage](https://github.com/workbench-agents/caliper/raw/badges/spec.svg)](blueprint)<br>
![macOS](https://img.shields.io/badge/macOS-supported-success?logo=apple) ![Linux](https://img.shields.io/badge/Linux-supported-success?logo=linux)<br>
[![License](https://img.shields.io/github/license/workbench-agents/caliper)](LICENSE) [![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/dimalurie)

</div>

caliper is a Claude Code plugin that gives your agent a fixed path from an issue to a release. The agent runs one command for each stage, and the repo's hooks and checks hold it to the path.

## Try it

1. **Install the plugin.** Paste into [Claude Code](https://code.claude.com/docs/en/overview):

   ```
   /plugin marketplace add workbench-agents/workbench
   /plugin install caliper@workbench
   ```

2. **Set up your repo.** Open it in Claude Code and run `/caliper:init`. It walks you through every step, and asks before it changes your GitHub settings.

3. **Ask for work.** "Start the next issue."

## What you get

- **A board** that says what to build next.
- **One branch for each issue.** A Claude Code session claims the issue it starts, so two agents don't take the same one.
- **Checks**: lint and types on every commit, tests and coverage on every PR.
- **A protected `main`**: only a PR that passes the checks gets in.
- **Releases**: merge the release PR, and the tag and the GitHub release are made.
- **[Rules for your agent](src/caliper/files/contracts/)**, loaded into every session by the plugin, with no copy in your repo.

Needs macOS or Linux, [uv](https://docs.astral.sh/uv/), git and the GitHub CLI. Your repo must be on GitHub and a uv project: the checks are Python's, and [code in another language](docs/setup.md#code-that-is-not-python) is checked by a test that builds it.

## More

- [The commands, setup by hand, and moving to a new version](docs/setup.md)
- [Every setting in `.workbench.toml`](.workbench.example.toml), the file that sets caliper up in your repo
- The other workbench tools: [Blueprint](https://github.com/workbench-agents/blueprint) for design records, [level](https://github.com/workbench-agents/level) for how the agent works with you.
- Proposals and bug reports are welcome as issues, pull requests are not: [CONTRIBUTING.md](CONTRIBUTING.md). Report a vulnerability privately: [SECURITY.md](SECURITY.md).

caliper is young. It has one user, its author, and no backward compatibility yet.

## License

Apache-2.0.
