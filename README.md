<p align="center"><img src="assets/banner.jpg" alt="caliper: a vernier caliper drawn as a blueprint" width="280"></p>

# caliper

**Your AI agent ships through issues, reviewed PRs and releases. No step skipped.**

<div align="center">

[![Tests](https://github.com/workbench-agents/caliper/actions/workflows/tests.yml/badge.svg?branch=main&event=push)](https://github.com/workbench-agents/caliper/actions/workflows/tests.yml?query=branch%3Amain) [![Coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fworkbench-agents%2Fcaliper%2Fbadges%2Fcoverage.json)](https://github.com/workbench-agents/caliper/actions/workflows/tests.yml?query=branch%3Amain) [![Release](https://img.shields.io/badge/dynamic/toml?url=https%3A%2F%2Fraw.githubusercontent.com%2Fworkbench-agents%2Fcaliper%2Frelease%2Fpyproject.toml&query=%24.project.version&prefix=v&label=release&color=blue)](https://github.com/workbench-agents/caliper/releases) [![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/workbench-agents/caliper/badge)](https://scorecard.dev/viewer/?uri=github.com/workbench-agents/caliper)<br>
![macOS](https://img.shields.io/badge/macOS-supported-success?logo=apple) ![Linux](https://img.shields.io/badge/Linux-supported-success?logo=linux)<br>
[![License](https://img.shields.io/github/license/workbench-agents/caliper)](LICENSE) [![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/dimalurie)

</div>

## Try it

1. **Install the plugin.** Paste into Claude Code:

   ```
   /plugin marketplace add workbench-agents/workbench
   /plugin install caliper@workbench
   ```

2. **Set up your repo.** Open it in Claude Code and run:

   ```
   /caliper:init
   ```

   It walks you through every step, the GitHub settings included, and asks before it changes anything there.

3. **Ask for work.** "Start the next issue."

You now have:

- **A board** with a build order, and a Status, Priority and Size for each issue.
- **Issue forms and a PR template**, so every ask reads the same.
- **Git hooks**: ruff, ty and the commit message, checked on every commit.
- **CI on every PR**: tests, coverage, the issue link and the commit format.
- **A protected `main`**: only a squash-merged PR that passes the checks gets in.
- **A release workflow**: merge the release PR, get the tag and the GitHub release.
- **Rules for your agent**, loaded into every session by the plugin, with no copy in your repo.

Needs macOS or Linux, [uv](https://docs.astral.sh/uv/), git and the GitHub CLI. The repo is a Python project on GitHub, owned by a user or an organization, with its board a GitHub Project of the same owner.

## The loop

| You run | You get |
|---|---|
| `caliper issue next` | The next issue: a P0 first, then the phases in order, then what is in none. |
| `caliper issue start 12 fix-login` | A branch, a worktree, and the issue In Progress, claimed by your session. |
| `caliper issue ready 12` | The PR marked reviewed and ready to merge, and the issue In Review. |
| `caliper issue finish 12` | The branch and worktree removed, and the issue closed. |
| `caliper release prepare` | A release PR, its version computed from the commits on `main`. |

`caliper` alone lists every command.

## Why it works

- **No step is skipped.** A sequence of steps is one command, so none is forgotten.
- **Built for an agent.** Every command replies with one JSON object. A refusal carries a hint that says what to do instead.
- **One issue, one session.** A session claims the issue it starts. A second one is refused, and told who holds it.
- **One gate, everywhere.** ruff, ty, pytest and coverage run on the same config on your laptop and in CI.
- **Pinned by version.** A repo runs the caliper release it pins. A change reaches it when you move the pin.
- **Rules with reasons.** Each rule says what it claims and what enforces it, and names the design records that hold its reasons.

## More

- [Setup by hand, without Claude Code, and moving to a new version](docs/setup.md)
- [Every setting of caliper's in `.workbench.toml`](.workbench.example.toml)
- [Blueprint](https://github.com/workbench-agents/blueprint), a design-record system, runs on caliper and is in the same marketplace, [workbench](https://github.com/workbench-agents/workbench).
- Proposals and bug reports are welcome as issues, pull requests are not: [CONTRIBUTING.md](CONTRIBUTING.md). Report a vulnerability privately: [SECURITY.md](SECURITY.md).

caliper is young. It has one user, its author, and no backward compatibility yet.

## License

Apache-2.0.
