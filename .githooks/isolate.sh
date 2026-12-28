# caliper 0.13.2 wrote this file (caliper repo setup); to keep your own copy, edit it and delete this line.
# Sourced by the hooks and by .githooks/pytest. Every tool runs on the repo's own config only, exactly as in CI.
set -e
cd "$(git rev-parse --show-toplevel)"
# git hands a hook GIT_DIR and friends; a tool or test that runs git must not inherit them.
for name in $(env | sed -n 's/^\(GIT_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$name"; done
# An empty config home: no user-level ruff, ty or uv config (ty would merge ~/.config/ty/ty.toml).
XDG_CONFIG_HOME=$(mktemp -d)
export XDG_CONFIG_HOME
trap 'rm -rf "$XDG_CONFIG_HOME"' EXIT
# No local pytest options. .githooks/pytest also clears the repo's own variables, `[caliper.gate] unset` in .workbench.toml.
unset PYTEST_ADDOPTS PYTEST_DISABLE_PLUGIN_AUTOLOAD PYTEST_XDIST_AUTO_NUM_WORKERS
# The caliper the repo pins, run for this checkout alone, so two worktrees on different pins never meet
# (caliper's contract setup, E10). It is pinned by commit, so uvx fetches it once and then runs it from uv's cache.
caliper() { uvx --quiet --from "git+https://github.com/workbench-agents/caliper@e12c22879e27395fe9620fa447fd18ce318e0f5f" caliper "$@"; }
# No local coverage settings: its config is pyproject.toml's alone.
for name in $(env | sed -n 's/^\(COVERAGE_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$name"; done
