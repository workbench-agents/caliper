#!/bin/sh
# caliper's contracts, loaded into the agent's context in slots (#75), as level's plugin/hooks/rules.sh loads its rules.
#
#   contracts.sh <event> <slot> <slots>
#
# Claude Code cuts one hook's text at about 10,000 characters, so the rules go out in parts: each hook entry runs this
# script with its own slot number, and slot k prints part k of the expanded rules, cut at a rule's boundary (a line
# starting "## ") and under BUDGET bytes. The parts arrive in no fixed order; the rules do not depend on order. When
# there are more parts than slots, the last slot says which were not loaded.
#
# The contracts are those of the version the repo pins in .caliper.toml. They are read from the user's cache, a folder
# for each version, which `caliper contract write` fills the first time (blueprint/caliper/plugin). A repo pinned to a
# version that wrote them into the repo still has .caliper/CONTRACTS.md, and they load from there; when its CLAUDE.md
# also imports that index, this prints nothing, so they never load twice. Writing them takes the network: it is given
# FETCH_SECONDS, less than the 60 hooks.json gives the hook, and one that fails is not tried again by any session or
# subagent for RETRY_MINUTES, which are told why meanwhile. In the index each "@<path>" line is replaced
# by that file, and the mark line caliper wrote on each file is dropped. When they cannot be loaded, the first slot says
# so. Outside a repo with .caliper.toml it prints nothing.
export LC_ALL=C
INDEX=.caliper/CONTRACTS.md
NAME="caliper's contracts"
MARK="wrote this file (caliper repo setup)"
BUDGET=9000
FETCH_SECONDS=45
RETRY_MINUTES=5

event=$1 slot=$2 slots=$3
cat >/dev/null  # the hook's input, not needed

here=$(dirname -- "$0")
. "$here/../lib/pin.sh"
. "$here/../lib/bounded.sh"
dir=${CLAUDE_PROJECT_DIR:-$(pwd)}
root=$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null) || exit 0
[ -f "$root/.caliper.toml" ] || exit 0
# A memory file that imports the index: an "@" path to it, outside a code block, read from the file's own folder.
imports() {
  [ -f "$1" ] && awk -v want="$2" '
    { sub(/\r$/, "") }
    /^[[:space:]]*(```|~~~)/ { fenced = !fenced; next }
    !fenced { for (i = 1; i <= NF; i++) if ($i == "@" want || $i == "@./" want) found = 1 }
    END { exit !found }
  ' "$1"
}

# Says in the first slot that the contracts were not loaded, and why; the other slots say nothing. Only ASCII is kept:
# a tool's output may not be UTF-8, or may be cut inside a character.
fail() {
  [ "$slot" = 1 ] || exit 0
  printf '%s' "caliper's contracts, the rules of this repo's tooling, were not loaded into this session: $1 Tell the user." |
    tr -d '\000-\010\013-\037\200-\377' | awk -v event="$event" -v RS='\001' '{
      gsub(/\\/, "\\\\"); gsub(/"/, "\\\""); gsub(/\t/, "\\t"); gsub(/\n/, "\\n")
      printf "{\"hookSpecificOutput\": {\"hookEventName\": \"%s\", \"additionalContext\": \"%s\"}}\n", event, $0
    }'
  exit 0
}

# Every file the index names is there: a cache some cleaner went through is written again.
complete() {
  [ -f "$index" ] || return 1
  missing=$(tr -d '\r' <"$index" | sed -n 's/^@[[:space:]]*//p' | sed 's/[[:space:]]*$//' |
    while IFS= read -r path; do [ -f "$folder/$path" ] || echo "$path"; done)
  [ -z "$missing" ]
}

# Whether the last try failed within RETRY_MINUTES. A time still to come, from a clock set back, does not count.
# Seconds and not ISO-8601, as sh cannot reckon with the latter.
failed_lately() {
  since=$(sed 1q "$failed" 2>/dev/null) now=$(date +%s)
  case $since in "" | 0* | *[!0-9]*) return 1 ;; esac
  [ "$since" -le "$now" ] && [ "$now" -lt $((since + RETRY_MINUTES * 60)) ]
}

# A repo on a version before 0.12.0 holds its contracts, marked. An index without the mark is the repo's own file.
if [ -f "$root/$INDEX" ] && sed 1q "$root/$INDEX" | grep -qF "$MARK"; then
  imports "$root/CLAUDE.md" "$INDEX" || imports "$root/CLAUDE.local.md" "$INDEX" ||
    imports "$root/.claude/CLAUDE.md" "../$INDEX" && exit 0
  index=$root/$INDEX
  shown=$INDEX
else
  pin=$(read_pin "$root/.caliper.toml")
  [ -n "$pin" ] || fail ".caliper.toml pins no version of caliper that the plugin can read; caliper repo setup writes the pin."
  folder=$(cache_dir)/contracts/caliper--v$pin
  index=$folder/CONTRACTS.md
  shown=$index
  failed=$folder.failed  # when the last try failed, in seconds since 1970, and from the second line why
  if complete; then
    [ ! -f "$failed" ] || rm -f "$failed"
  else
    if ! failed_lately; then
      reply=$(cd "$root" && bounded "$FETCH_SECONDS" "${CALIPER:-$here/../bin/caliper}" contract write "$folder" 2>&1)
      status=$?
      if complete; then
        rm -f "$failed"
      else
        case $reply in
          *'"error": "usage"'*) fail "caliper $pin is older than 0.12.0 and cannot give its contracts to this plugin; move the repo to a newer caliper." ;;
        esac
        did="did not write them into $folder"
        [ "$status" = 124 ] && did="$did within $FETCH_SECONDS seconds and was stopped, as on a network that hangs"
        why="at $(date -u +%Y-%m-%dT%H:%M:%SZ), caliper $pin $did. It printed: $(printf '%s' "${reply:-nothing}" | head -c 3000)."
        # Only a failed fetch is remembered. Without uv nothing was fetched, and a refusal of caliper's own, such as
        # bad_settings, is about this repo, while the file is read in every repo on the version.
        command -v uvx >/dev/null 2>&1 || fail "$why"
        case $reply in *'"error": "environment"'*) ;; *'"ok": false'*) fail "$why" ;; esac
        # The slots run side by side, and one that fetched may be about to finish: its files serve them all. Each writes
        # a file of its own and moves it into place, so none reads half a reason.
        sleep 2
        if complete; then
          rm -f "$failed"
        else
          { mkdir -p "$(dirname -- "$failed")" && printf '%s\n%s\n' "$(date +%s)" "$why" >"$failed.$$" && mv -f "$failed.$$" "$failed"; } 2>/dev/null ||
            fail "$why"
        fi
      fi
    fi
    complete || fail "$(sed 1d "$failed") It is not tried again for $RETRY_MINUTES minutes from then; to try sooner, delete $failed and start a session."
  fi
fi
base=$(dirname -- "$index")

# The index, with each "@<path>" line replaced by that file in its folder and caliper's mark lines dropped. A path
# that leaves the folder or names no readable file is not loaded, and a line says so. Carriage returns and control characters
# other than tab and newline are dropped, so the text is always valid JSON once escaped.
body() {
  sed "1{/$MARK/d;}" "$1"
  echo
}

expand() {
  body "$index" | while IFS= read -r line || [ -n "$line" ]; do
    line=$(printf '%s' "$line" | tr -d '\r')
    case $line in
      @*)
        path=$(printf '%s' "${line#@}" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
        case /$path/ in
          */../*) echo "(caliper: $path, named in $shown, leaves its folder and was not loaded.)" ;;
          *) if [ -f "$base/$path" ] && [ -r "$base/$path" ]; then body "$base/$path"
             else echo "(caliper: $path, named in $shown, could not be read and was not loaded.)"; fi ;;
        esac ;;
      *) printf '%s\n' "$line" ;;
    esac
  done | tr -d '\000-\010\013-\037'
}

expand | awk -v want="$slot" -v slots="$slots" -v budget="$BUDGET" -v event="$event" -v name="$NAME" -v idx="$shown" '
  function flush() { if (cur != "") { parts[++n] = cur; cur = "" } }
  function add(block,   room) {
    # A rule goes whole into the next part when it fits one; a rule larger than a part fills parts as it goes.
    if (cur != "" && length(cur) + length(block) > budget && length(block) <= budget) flush()
    while (length(cur) + length(block) > budget) {
      room = budget - length(cur)
      # Never cut inside a UTF-8 character: back off while the next byte continues one.
      while (room > 1 && substr(block, room + 1, 1) >= "\200" && substr(block, room + 1, 1) < "\300") room--
      parts[++n] = cur substr(block, 1, room); cur = ""; block = substr(block, room + 1)
    }
    cur = cur block
  }
  function json(s) {
    gsub(/\\/, "\\\\", s); gsub(/"/, "\\\"", s); gsub(/\t/, "\\t", s); gsub(/\r/, "\\r", s); gsub(/\n/, "\\n", s)
    return s
  }
  /^## / { add(block); block = "" }
  { block = block $0 "\n" }
  END {
    add(block); flush()
    if (want > n) exit 0
    text = name ", part " want " of " n ":\n\n" parts[want]
    if (want == slots && n > slots)
      text = text "\nParts " (slots + 1) " to " n " of " name " did not fit the hook slots: read " idx " and the files it names."
    printf "{\"hookSpecificOutput\": {\"hookEventName\": \"%s\", \"additionalContext\": \"%s\"}}\n", event, json(text)
  }
'
