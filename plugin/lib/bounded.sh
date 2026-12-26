# Runs a command that may hang, for the plugin's hooks; sourced by them, never run.

# bounded <seconds> <command> [<argument>...]: the command, with its output and its status; when it is still running
# after that many seconds, it is stopped with every process that descends from it, and the status is 124. They are gone
# before this returns, a second later, so none keeps a lock or holds the pipe of a caller that reads the output. Two are
# out of its reach: a process that left the command's tree, as a daemon does, and, on a system without ps, any but the
# command itself.
bounded() {
  limit=$1
  shift
  {  # 2>/dev/null: a shell reports the processes it killed. The command keeps the caller's standard error, as 3.
    "$@" 2>&3 3>&- </dev/null &
    ran=$!
    (
      left=$limit  # a second at a time: killed, this leaves a sleep behind for a second at most
      while [ "$left" -gt 0 ]; do
        sleep 1
        left=$((left - 1))
      done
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
