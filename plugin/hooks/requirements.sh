#!/bin/sh
# Claude Code runs this at the start of a session. It checks what caliper needs and, when something is missing,
# shows the user one note and tells Claude the same, each line with its fix; when all is well it prints nothing.
# In a repo pinned behind the newest caliper release it also says so, and tells Claude how the repo moves to it.
# It never fails the session: every exit is 0. It needs only the shell and POSIX tools, and reaches the network only
# inside a repo that uses caliper, for the gh token's scopes and the newest release, each at most once a day; a
# caliper on the PATH that is not the plugin's may reach it too. Each is given ASK_SECONDS, and once one was stopped the
# network is not asked again, so the hook ends inside the 15 seconds hooks.json gives it.
SOURCE_URL=https://github.com/workbench-agents/caliper
ASK_SECONDS=4
hung=  # set once an ask was stopped
problems=
update=
add() { problems="$problems
- $1"; }

# Claude Code sends the session's folder as "cwd" on standard input; without it, the hook's own.
cwd=$(sed -n 's/.*"cwd"[[:space:]]*:[[:space:]]*"\([^"\\]*\)".*/\1/p' | head -n 1)
[ -n "$cwd" ] && [ -d "$cwd" ] || cwd=$(pwd)
cwd=${cwd:-/}  # in a folder that is gone, pwd prints nothing
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR  # set inside a git hook, they name a repo in place of the folder
. "$(dirname -- "$0")/../lib/pin.sh"
. "$(dirname -- "$0")/../lib/bounded.sh"
cache=$(cache_dir caliper)

case $(uname -s) in
  Darwin | Linux) ;;
  *) add "this system is $(uname -s); caliper runs on macOS and Linux only." ;;
esac
command -v uvx >/dev/null 2>&1 || add "uv is not installed, so caliper cannot run: install it from https://docs.astral.sh/uv/."
git=
if command -v git >/dev/null 2>&1; then
  git=yes
  # git var asks git itself, which reads its config, includeIf among it, and GIT_AUTHOR_* and GIT_COMMITTER_*.
  (cd "$cwd" && git var GIT_AUTHOR_IDENT && git var GIT_COMMITTER_IDENT) >/dev/null 2>&1 ||
    add "git has no user.name or user.email, so commits fail: set them with git config --global user.name and user.email."
else
  add "git is not installed: install it."
fi
gh=
if command -v gh >/dev/null 2>&1; then
  if gh auth token >/dev/null 2>&1; then gh=yes; else add "gh is not logged in, so issues, PRs and the board cannot be reached: run gh auth login."; fi
else
  add "the GitHub CLI, gh, is not installed: install it from https://cli.github.com, then run gh auth login."
fi

# In a repo that uses caliper: the first .workbench.toml from the session's folder up, when it has a section [caliper].
root=$cwd
while [ ! -f "$root/$SETTINGS" ] && [ "$root" != / ]; do root=$(dirname -- "$root"); done
uses=
[ -f "$root/$SETTINGS" ] && has_section caliper <"$root/$SETTINGS" && uses=yes
if [ -n "$uses" ]; then
  if [ -n "$git" ] && [ "$(git -C "$root" config core.hooksPath)" != .githooks ]; then
    add "git does not run the repo's hooks, so commits go unchecked: run git config core.hooksPath .githooks in $root."
  fi
  # The pin, read as the plugin's caliper reads it.
  pin=$(pin_of caliper <"$root/$SETTINGS")
  # A caliper ahead of the plugin's on the PATH runs whatever version it is: only one at another version than the
  # repo pins makes a command refuse.
  found=$(command -v caliper 2>/dev/null)
  case $found in
    "" | "${CLAUDE_PLUGIN_ROOT:-/nonexistent}"/bin/caliper) ;;
    *)
      have=$(cd "$root" && bounded "$ASK_SECONDS" "$found" 2>/dev/null)
      if [ $? = 124 ]; then
        hung=yes
        add "the caliper first on the PATH ($found) gave no answer in $ASK_SECONDS seconds, so its commands may hang: remove it (uv tool uninstall caliper) and let the plugin's run the pin."
      fi
      have=$(printf '%s\n' "$have" | sed -n 's/^ *"version": "\([^"]*\)".*/\1/p' | head -n 1)
      if [ -z "$hung" ] && [ -n "$pin" ] && [ "$have" != "$pin" ]; then
        add "the caliper first on the PATH ($found) is ${have:-of unknown version}, and this repo pins $pin, so its commands refuse to run: remove it (uv tool uninstall caliper) and let the plugin's run the pin."
      fi ;;
  esac
  # A classic token lists its scopes; a fine-grained one lists none, and is not judged. Asked at most once a day; no answer,
  # from a missing or hanging network, counts as the day's too.
  if [ -n "$gh" ] && [ -z "$hung" ] && [ -z "$(find "$cache/scope-ok" -mtime -1 2>/dev/null)" ]; then
    scopes=$(bounded "$ASK_SECONDS" gh api -i user 2>/dev/null)
    [ $? = 124 ] && hung=yes
    scopes=$(printf '%s\n' "$scopes" | tr -d '\r' | sed -n 's/^[Xx]-[Oo][Aa]uth-[Ss]copes: *//p')
    case ", $scopes," in
      ", ," | *", project,"* | *" project,"*) mkdir -p "$cache" 2>/dev/null && { touch "$cache/scope-ok"; } 2>/dev/null ;;
      *) add "the gh token lacks the project scope, so the board cannot be read or moved: run gh auth refresh -s project." ;;
    esac
  fi
fi

# The releases, from the tags of caliper's repo, one a line, the newest last: git, not the GitHub API, so it spends no API budget. Asked at
# most once a day, failed or not, so a slow or missing network never holds the session; a failed ask keeps the
# releases cached before it.
if [ -n "$uses" ] && [ -n "$git" ] && [ -n "$pin" ]; then
  if [ -z "$hung" ] && [ -z "$(find "$cache/releases" -mtime -1 2>/dev/null)" ] && mkdir -p "$cache" 2>/dev/null && [ -w "$cache" ]; then
    tags=$(bounded "$ASK_SECONDS" env GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND='ssh -oBatchMode=yes' \
      git ls-remote --tags "$SOURCE_URL" 'caliper--v*' 2>/dev/null) || tags=
    found=$(printf '%s\n' "$tags" | sed -n 's|.*refs/tags/caliper--v\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)$|\1|p' |
      sort -t . -k 1,1n -k 2,2n -k 3,3n)
    # A write that fails is let be (a file the user cannot write): touch, not a redirection on ':', whose failure
    # would end the shell. A folder that cannot be written is never asked from, so it cannot ask every session.
    if [ -n "$found" ]; then
      { printf '%s\n' "$found" >"$cache/releases"; } 2>/dev/null
    else
      { touch "$cache/releases"; } 2>/dev/null
    fi
  fi
  # Those newer than the pin, oldest first: the repo moves past each of them.
  newer=$(sed -n '/^[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*$/p' "$cache/releases" 2>/dev/null | awk -v pin="$pin" -F . '
    BEGIN { split(pin, p, ".") }
    $1 + 0 > p[1] + 0 || $1 + 0 == p[1] + 0 && ($2 + 0 > p[2] + 0 || $2 + 0 == p[2] + 0 && $3 + 0 > p[3] + 0)')
  if [ -n "$newer" ]; then
    latest=$(printf '%s\n' "$newer" | tail -n 1)
    between=$(printf '%s\n' "$newer" | awk 'NR > 1 { printf ", " } { printf "%s", $0 }')
    update="$latest is out, and this repo pins $pin: ask Claude to move the repo to it, in a PR of its own."
  fi
fi

[ -n "$problems$update" ] || exit 0
# Into JSON: escape backslashes, quotes and tabs, and join the lines with \n.
json() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g; s/	/\\t/g' | awk 'NR > 1 { printf "\\n" } { printf "%s", $0 }'; }
message=
context=
if [ -n "$problems" ]; then
  message="caliper: some of what it needs is missing.$problems"
  context="$message
The user was shown this note when the session started; help them fix it before work that needs caliper."
fi
if [ -n "$update" ]; then
  message="${message:+$message
}caliper: $update"
  context="${context:+$context
}caliper: $update
The user was shown this note when the session started. Moving to $latest rewrites the files caliper wrote into the repo and changes the contracts the plugin loads into its sessions, so when is the user's to decide: tell them once, where it fits, and do not set aside the task this session was started for, nor start the move unasked. When they say to move, that covers the issue, the commit, the push and the PR below; in the repo's main checkout:
1. File a chore issue for it, as the repo's contracts say, and start it: caliper issue start <n> <slug>.
2. Before you run anything of the new version, read the notes of each release the repo moves past, in this order: $between. For each: gh release view caliper--v<version> --repo ${SOURCE_URL#https://github.com/}. A section \"Upgrading\" says what the repo must change by hand for that release: do all of them, oldest first, in this PR.
3. In its worktree: uvx --from git+$SOURCE_URL@caliper--v$latest caliper repo setup
4. Read git diff. Most files change only their first line, which names the caliper that wrote them, and the commit caliper runs at; read past those to the rest. The contracts are not in the diff: read what changed in them, under src/caliper/files/contracts, at $SOURCE_URL/compare/caliper--v$pin...caliper--v$latest (setup's reply names it as changes). Tell the user what the new version changes in the rules.
5. Commit it all as chore: runs on caliper $latest, push, and open its PR as the repo's contracts say. Quote each changed rule in the PR's body, with the link: the user approves the rules' wording there."
fi
printf '{"systemMessage": "%s", "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "%s"}}\n' \
  "$(json "$message")" "$(json "$context")"
exit 0
