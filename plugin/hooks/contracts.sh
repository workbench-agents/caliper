#!/bin/sh
# caliper's contracts, those of the version the repo pins in .workbench.toml, put into the agent's context (#75).
#
#   contracts.sh <event> <part>
#
# Claude Code cuts one hook's text at about 10,000 characters, so the contracts go out in parts, a hook for each. The
# pinned caliper prints them (`caliper contract part`), so they always match the pin; uv keeps a version it has fetched,
# and only the first run of one takes the network. A part that cannot be loaded is told to the
# session by its own hook. In a repo that does not use caliper, it prints nothing.
export LC_ALL=C
SECONDS_TO_ANSWER=45  # less than the 60 hooks.json gives the hook, after which Claude Code stops it and says nothing

event=$1 part=$2
cat >/dev/null  # the hook's input, not needed

here=$(dirname -- "$0")
. "$here/../lib/pin.sh"
. "$here/../lib/bounded.sh"
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR  # set inside a git hook, they name a repo in place of the folder
root=$(git -C "${CLAUDE_PROJECT_DIR:-$(pwd)}" rev-parse --show-toplevel 2>/dev/null) || exit 0
[ -f "$root/$SETTINGS" ] && has_section caliper <"$root/$SETTINGS" || exit 0

# say <text>: what the hook puts into the context; the text is already escaped as JSON.
say() {
  printf '{"hookSpecificOutput": {"hookEventName": "%s", "additionalContext": "%s"}}\n' "$event" "$1"
  exit 0
}

# fail <what> <why>: says that contracts were not loaded. Only ASCII is kept: a tool's output may not be UTF-8, or may be
# cut inside a character.
fail() {
  say "$(printf '%s' "$1 not loaded into this session: $2 Tell the user." |
    tr -d '\000-\010\013-\037\200-\377' | awk -v RS='\001' '{
      gsub(/\\/, "\\\\"); gsub(/"/, "\\\""); gsub(/\t/, "\\t"); gsub(/\n/, "\\n"); print
    }')"
}

pin=$(pin_of caliper <"$root/$SETTINGS")
[ -n "$pin" ] || [ "$part" = 1 ] || exit 0  # the same for every part, so it is told once
[ -n "$pin" ] || fail "caliper's contracts, the rules of this repo's tooling, were" \
  "$SETTINGS pins no version of caliper that the plugin can read; caliper repo setup writes the pin."
reply=$(cd "$root" && bounded "$SECONDS_TO_ANSWER" "${CALIPER_IN_TESTS:-$here/../bin/caliper}" contract part "$part" 2>&1)
status=$?
# caliper's reply is JSON with a field on each line, so the text is taken as it is, escaped.
text=$(printf '%s\n' "$reply" | sed -n 's/^  "text": "\(.*\)",\{0,1\}$/\1/p')
[ -z "$text" ] || say "$text"
case $reply in *'"ok": true'*'"text": ""'*) exit 0 ;; esac  # there are fewer parts than hooks
did="did not print it"
[ "$status" = 124 ] && did="$did within $SECONDS_TO_ANSWER seconds and was stopped, as on a network that hangs"
# How many parts there are is not known here, so the hook past the last part speaks too.
fail "Part $part of caliper's contracts, the rules of this repo's tooling, if there is one, was" "caliper $pin $did. It printed: $(printf '%s' "${reply:-nothing}" | head -c 1000). A new session tries again. When the error is usage, that version is too old for this plugin: the repo has to move to a newer one."
