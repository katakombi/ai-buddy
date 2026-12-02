#!/usr/bin/env bash
# Stop the HYOAI chat UI server started by start-hyoai.sh.
set -uo pipefail

PIDFILE=/tmp/hyoai-server.pid
CHILD_PIDFILE=/tmp/hyoai-server-child.pid

stop_pid() {
  local label="$1" file="$2" pid
  [[ -f "$file" ]] || { echo "no pid file: $file ($label)"; return; }
  pid="$(cat "$file")"
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "$label: stale pid $pid"
    rm -f "$file"
    return
  fi
  kill -TERM "$pid"
  for _ in $(seq 1 10); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
  done
  if kill -0 "$pid" 2>/dev/null; then
    echo "$label: still alive after SIGTERM -> SIGKILL"
    kill -KILL "$pid"
  else
    echo "$label: stopped (pid $pid)"
  fi
  rm -f "$file"
}

# Supervisor first, so the restart loop cannot start a new server.
stop_pid "hyoai supervisor" "$PIDFILE"
stop_pid "hyoai server" "$CHILD_PIDFILE"

# Fallback for an orphaned run started by hand. The pattern is anchored on the
# interpreter plus the absolute script path: an unanchored name match also hits
# any shell whose command line merely mentions the file (which killed the
# caller's own shell once), so anchoring is what keeps this safe.
PATTERN='^python3 /home/holu/gewell-setup/hyoai-serve\.py'
leftover=$(pgrep -f "$PATTERN" || true)
if [[ -n "$leftover" ]]; then
  echo "fallback: killing leftover hyoai-serve processes: $leftover"
  pkill -TERM -f "$PATTERN"
fi
