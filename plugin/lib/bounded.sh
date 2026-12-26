# Runs a command that may hang, for the plugin's hooks; sourced by them, never run.

# bounded <seconds> <command> [<argument>...]: the command, with its output and its status; when it is still running
# after that many seconds, it is stopped with everything it started, and the status is 124. All of them are gone before
# this returns, at most a second later, so none holds the caller's pipe open or keeps a lock.
bounded() {
  limit=$1
  shift
  {  # 2>/dev/null: a shell reports the processes it killed. The command keeps the caller's standard error, as 3.
    "$@" 2>&3 3>&- </dev/null &
    ran=$!
    (
      sleep "$limit" &
      nap=$!
      trap 'kill "$nap"' TERM
      wait "$nap" || exit 1
      trap '' TERM  # once it stops the command, it finishes
      stop "$ran"
      exit 0
    ) >/dev/null 3>&- &
    timer=$!
    wait "$ran"
    status=$?
    kill "$timer"
    wait "$timer" && status=124
  } 3>&2 2>/dev/null
  return "$status"
}

# stop <pid>: ends the process and all that descend from it, first asked to, so git and uv clean up, then killed.
stop() {
  pids="$1 $(ps -A -o pid= -o ppid= | awk -v top="$1" '
    { parent[$1] = $2 }
    END { for (pid in parent) { up = parent[pid]; while (up != top && up in parent) up = parent[up]; if (up == top) print pid } }
  ' | tr '\n' ' ')"
  kill $pids
  sleep 1
  kill -9 $pids
}
