#!/usr/bin/env bash
# Stop the gewell server (and its metrics sampler) started by start-gewell.sh.
set -uo pipefail

SUPERVISOR_PIDFILE=/tmp/gewell-server.pid
SERVER_PIDFILE=/tmp/gewell-server-child.pid
SAMPLER_PIDFILE=/tmp/gewell-metrics.pid
PROXY_PIDFILE=/tmp/gewell-proxy.pid

stop_pid() {
  local label="$1" file="$2" pid
  [[ -f "$file" ]] || { echo "no pid file: $file ($label)"; return; }
  pid="$(cat "$file")"
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "$label: stale pid $pid"
    rm -f "$file"
    return
  fi
  # SIGTERM first: gewell cancels pending work and releases GPU memory cleanly.
  kill -TERM "$pid"
  for _ in $(seq 1 15); do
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

# Supervisor first, so the restart loop does not spawn a new attempt.
stop_pid "supervisor" "$SUPERVISOR_PIDFILE"
stop_pid "gewell server" "$SERVER_PIDFILE"
stop_pid "metrics sampler" "$SAMPLER_PIDFILE"
stop_pid "serializing proxy" "$PROXY_PIDFILE"

# Fallback for an orphaned gewell process from a manual run. Matching the
# process name (not the command line) avoids killing the caller of this script.
leftover=$(pgrep -x gewell || true)
if [[ -n "$leftover" ]]; then
  echo "fallback: killing leftover gewell processes: $leftover"
  pkill -TERM -x gewell
fi
leftover=$(pgrep -f "[g]ewell-(serialize|metrics-sampler)" || true)
if [[ -n "$leftover" ]]; then
  echo "note: helper processes still running (stop manually if needed): $leftover"
fi
