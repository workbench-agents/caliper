# caliper 0.18.0 wrote this file (caliper repo setup); to keep your own copy, edit it and delete this line.
# Sourced by the hooks and by .githooks/pytest. Every tool runs on the repo's own config only, exactly as in CI.
set -e
cd "$(git rev-parse --show-toplevel)"
# git hands a hook GIT_DIR and friends; a tool or test that runs git must not inherit them.
for name in $(env | sed -n 's/^\(GIT_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$name"; done
# The one folder a hook removes when it ends, with the only rm in the hooks; a hook's own temporary files go in it.
# It is made and marked for deletion on one line, so that the deletion never outlives the making: a path from the
# environment, such as the user's own XDG_CONFIG_HOME, is never deleted.
caliper_scratch=$(mktemp -d); trap 'rm -rf "$caliper_scratch"' EXIT
# Stopped, as by Ctrl-C, it ends the same way: Linux's sh skips what is set for EXIT when a signal ends it.
trap 'exit 1' HUP INT TERM
# An empty config home: no user-level ruff, ty or uv config (ty would merge ~/.config/ty/ty.toml).
mkdir "$caliper_scratch/config"
export XDG_CONFIG_HOME="$caliper_scratch/config"
unset TY_CONFIG_FILE UV_CONFIG_FILE
# No local pytest options.
unset PYTEST_ADDOPTS PYTEST_PLUGINS PYTEST_DISABLE_PLUGIN_AUTOLOAD PYTEST_XDIST_AUTO_NUM_WORKERS
# The caliper the repo pins, run for this checkout alone, so two worktrees on different pins never meet
# (caliper's contract setup, E10). It is pinned by commit, so uvx fetches it once and then runs it from uv's cache.
caliper() { uvx --quiet --from "git+https://github.com/workbench-agents/caliper@86e1355780bcfb6f6506dc6c0608f2e0e73fb20d" caliper "$@"; }
# No local coverage settings: its config is pyproject.toml's alone.
for name in $(env | sed -n 's/^\(COVERAGE_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$name"; done
