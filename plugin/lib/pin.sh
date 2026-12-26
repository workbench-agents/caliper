# What the plugin's scripts read of a repo's pin and keep in the user's cache; sourced by them, never run.

# The version a .caliper.toml pins: the version key of its [caliper] table, or nothing. caliper itself checks the file;
# this only picks the release to run. [ \t] rather than a character class, for old awks.
read_pin() {
  tr -d '\r' <"$1" | awk '
    /^[ \t]*\[/ { inside = ($0 ~ /^[ \t]*\[[ \t]*"?caliper"?[ \t]*\][ \t]*(#.*)?$/); next }
    inside && /^[ \t]*version[ \t]*=/ {
      if (match($0, /["\047][0-9]+\.[0-9]+\.[0-9]+["\047]/)) { print substr($0, RSTART + 1, RLENGTH - 2); exit }
    }'
}

# caliper's folder in the user's cache.
cache_dir() {
  case ${XDG_CACHE_HOME-} in
    /*) printf '%s\n' "$XDG_CACHE_HOME/caliper" ;;
    *) printf '%s\n' "${HOME:-/tmp}/.cache/caliper" ;;
  esac
}
