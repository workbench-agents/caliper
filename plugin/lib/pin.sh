# How a workbench tool's plugin reads the version a repo pins, and where the tool's folder in the user's cache is;
# sourced by the plugin's scripts, never run. caliper, level and Blueprint each carry this file, the same in all three, as
# one plugin cannot read another's files; caliper's is the original.

# The repo's settings, in one file for the workbench's tools, with a section for each.
SETTINGS=.workbench.toml

# pin_of <tool>: the version in the tool's section of the settings on standard input, or nothing. It reads one form
# only, the one repo setup writes: the header [<tool>], and below it, before the next header, the line
# version = "<x.y.z>". The tool itself reads the file as TOML, and refuses one whose pin is not the one read here.
pin_of() {
  tr -d '\r' | awk -v header="[$1]" '
    /^[ \t]*\[/ { inside = ($1 == header); next }
    inside && /^version = "[0-9]+\.[0-9]+\.[0-9]+"/ { split($0, part, "\""); print part[2]; exit }'
}

# has_section <tool>: whether the settings on standard input have a header of the tool's section, or of a table beneath
# it, however it is spaced or quoted, so that one pin_of cannot read is told to the user rather than taken for a repo
# without the tool.
has_section() {
  tr -d '\r' | awk -v header="^[ \t]*[[][ \t]*[\"']?$1[\"']?[ \t]*([.]|[]][ \t]*(#.*)?$)" '
    $0 ~ header { found = 1; exit }
    END { exit !found }'
}

# older <version> <version>: whether the first comes before the second.
older() { [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -t . -k 1,1n -k 2,2n -k 3,3n | sed 1q)" = "$1" ]; }

# cache_dir <tool>: the tool's folder in the user's cache.
cache_dir() {
  case ${XDG_CACHE_HOME-} in
    /*) printf '%s\n' "$XDG_CACHE_HOME/$1" ;;
    *) printf '%s\n' "${HOME:-/tmp}/.cache/$1" ;;
  esac
}
