#!/bin/sh
# caliper's contracts, those of the version the repo pins in .workbench.toml, put into the agent's context (#75).
#
#   contracts.sh <event> <part>
#
# Claude Code cuts one hook's text at about 10,000 characters, so the contracts go out in parts, a hook for each. The
# pinned caliper prints them (`caliper contract part`), so they always match the pin; uv keeps a version it has fetched,
# and only the first run of one takes the network. A part that cannot be loaded is told to the
# session by its own hook. In a repo that does not use caliper, it prints nothing.
#
# The repo is the one the agent is in, which Claude Code runs the hook in; when that is none that uses caliper, the one
# the session started in. A session may move to another after it starts, so the hook also runs after each tool that can
# move it (PostToolUse), and loads the contracts when the repo pins a version the session does not have yet.
export LC_ALL=C
SECONDS_TO_ANSWER=45  # less than the 60 hooks.json gives the hook, after which Claude Code stops it and says nothing

event=$1 part=$2
input=$(cat)

here=$(dirname -- "$0")
. "$here/../lib/pin.sh"
. "$here/../lib/bounded.sh"

# The versions this session has this part of, a line each. A session that starts, or is compacted, has none. A subagent
# is loaded at its start and cannot move: each of its commands begins in the folder it started in.
session=$(printf '%s\n' "$input" | grep -oE '"session_id": *"[A-Za-z0-9_-]+"' | head -n 1 | cut -d '"' -f 4)
loaded=$(cache_dir caliper)/loaded
case $event in
  SessionStart)
    find "$loaded" -type f -mtime +7 -exec rm -f {} + 2>/dev/null  # those of sessions long gone
    rm -f "$loaded/$session.$part" ;;
  PostToolUse)
    [ -n "$session" ] || exit 0
    case $input in *'"agent_id":'*) exit 0 ;; esac ;;
esac

root=
for folder in . "${CLAUDE_PROJECT_DIR:-.}"; do
  root=$(git -C "$folder" rev-parse --show-toplevel 2>/dev/null) &&
    [ -f "$root/$SETTINGS" ] && has_section caliper <"$root/$SETTINGS" && break
  root=
done
[ -n "$root" ] || exit 0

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
moved=
if [ "$event" = PostToolUse ]; then
  ! grep -qxF "${pin:-none}" "$loaded/$session.$part" 2>/dev/null || exit 0
  moved="This session is now in a repo that pins caliper $pin. There, these contracts hold, and not those of another version.\\n\\n"
fi
# Written before the contracts are loaded, so that a failure is told once. When it cannot be written, a move loads
# nothing, as every command after it would load them again.
if [ "$event" != SubagentStart ] && [ -n "$session" ]; then
  mkdir -p "$loaded" 2>/dev/null
  { printf '%s\n' "${pin:-none}" >>"$loaded/$session.$part"; } 2>/dev/null || [ "$event" = SessionStart ] || exit 0
fi
[ -n "$pin" ] || [ "$part" = 1 ] || exit 0  # the same for every part, so it is told once
[ -n "$pin" ] || fail "caliper's contracts, the rules of this repo's tooling, were" \
  "$SETTINGS pins no version of caliper that the plugin can read; caliper repo setup writes the pin."
reply=$(cd "$root" && bounded "$SECONDS_TO_ANSWER" "${CALIPER:-$here/../bin/caliper}" contract part "$part" 2>&1)
status=$?
# caliper's reply is JSON with a field on each line, so the text is taken as it is, escaped.
text=$(printf '%s\n' "$reply" | sed -n 's/^  "text": "\(.*\)",\{0,1\}$/\1/p')
[ -z "$text" ] || say "$moved$text"
case $reply in *'"ok": true'*'"text": ""'*) exit 0 ;; esac  # there are fewer parts than hooks
did="did not print it"
[ "$status" = 124 ] && did="$did within $SECONDS_TO_ANSWER seconds and was stopped, as on a network that hangs"
# How many parts there are is not known here, so the hook past the last part speaks too.
fail "Part $part of caliper's contracts, the rules of this repo's tooling, if there is one, was" "caliper $pin $did. It printed: $(printf '%s' "${reply:-nothing}" | head -c 1000). A new session tries again. When the error is usage, that version is too old for this plugin: the repo has to move to a newer one."
