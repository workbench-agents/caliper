# What the plugin's scripts read of a repo's pin and keep in the user's cache; sourced by them, never run.

# The repo's settings, in one file with those of the workbench's other tools; caliper's are in the section [caliper].
# Before it, caliper's were in OLD_SETTINGS, which nothing reads any more.
SETTINGS=.workbench.toml
OLD_SETTINGS=.caliper.toml
SINCE=0.13.0  # the first version that reads SETTINGS; an earlier one finds no settings here

# The start of the awk programs below: passes over comments and the inside of multi-line strings, where a line that
# looks like a header is not one.
SKIP='
    !quoted && /^[ \t]*#/ { next }
    { was = quoted; if (gsub(/"""|\047\047\047/, "&") % 2) quoted = !quoted; if (was) next }'

# Whether a .workbench.toml has settings of caliper's: the table [caliper], or one beneath it such as [caliper.repo].
has_section() {
  [ -f "$1" ] && tr -d '\r' <"$1" | awk "$SKIP"'
    /^[ \t]*\[[ \t]*["\047]?caliper["\047]?[ \t]*[].]/ { found = 1; exit }
    END { exit !found }'
}

# The version a .workbench.toml pins: the version key of its [caliper] table, or nothing. That of another table, such as
# [caliper.release] or [level], is not it. caliper itself checks the file; this only picks the release to run. [ \t]
# rather than a character class, for old awks.
read_pin() {
  tr -d '\r' <"$1" | awk "$SKIP"'
    /^[ \t]*\[/ { inside = ($0 ~ /^[ \t]*\[[ \t]*["\047]?caliper["\047]?[ \t]*\][ \t]*(#.*)?$/); next }
    inside && /^[ \t]*version[ \t]*=/ {
      if (match($0, /["\047][0-9]+\.[0-9]+\.[0-9]+["\047]/)) { print substr($0, RSTART + 1, RLENGTH - 2); exit }
    }'
}

# older <version> <version>: whether the first comes before the second.
older() { [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -t . -k 1,1n -k 2,2n -k 3,3n | sed 1q)" = "$1" ]; }

# caliper's folder in the user's cache.
cache_dir() {
  case ${XDG_CACHE_HOME-} in
    /*) printf '%s\n' "$XDG_CACHE_HOME/caliper" ;;
    *) printf '%s\n' "${HOME:-/tmp}/.cache/caliper" ;;
  esac
}
