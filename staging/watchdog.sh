#!/bin/sh
# ai-buddy-staging watchdog — run from cron every minute (and @reboot).
# Restarts the staging backend when it is not running. Staging-only paths;
# never touches production services, supervisord or the production backends.
#
# task 15b hardening:
#  - R40: the running check is process-based (pgrep on the backend's full
#    path). The cmdline pattern doubles as the identity check, so a recycled
#    PID is never mistaken for the backend, and a missing/stale pidfile cannot
#    cause a duplicate start.
#  - R41: an flock prevents parallel watchdog runs from double-starting. The
#    backend is started with fd 9 closed (9>&-) so it does NOT inherit the
#    lock fd, which would otherwise keep the lock held forever.
#  - R42: server.log is kept bounded like watchdog.log.
#
# Note: `ss` does not reliably report this host's user listeners, so the
# listener PID is discovered via the process table (pgrep), not `ss`.
set -u
APP="$HOME/ai-buddy-staging"
LOGDIR="$HOME/logs/ai-buddy-staging"
PIDFILE="$HOME/tmp/ai-buddy-staging.pid"
LOCKFILE="$HOME/tmp/ai-buddy-staging.watchdog.lock"
PY=/usr/bin/python3.12
# Matches the backend's full path; specific enough not to match unrelated
# processes, and immune to PID reuse (a recycled PID lacks this cmdline).
PROC_PATTERN="ai-buddy-staging/serve-staging.py"

mkdir -p "$LOGDIR" "$HOME/tmp"
NOW=$(date -Is 2>/dev/null || date)

# R41: only one watchdog instance may run at a time.
if command -v flock >/dev/null 2>&1; then
	exec 9>"$LOCKFILE"
	if ! flock -n 9; then
		echo "$NOW watchdog: another instance holds the lock, skipping" >> "$LOGDIR/watchdog.log"
		exit 0
	fi
fi

# R40: process-based running check (also keeps the pidfile in sync).
RUNNING_PID=$(pgrep -f "$PROC_PATTERN" 2>/dev/null | head -1)
if [ -n "$RUNNING_PID" ]; then
	STATUS=running
	PID=$RUNNING_PID
	echo "$PID" > "$PIDFILE"
else
	STATUS=stopped
	PID=""
	[ -f "$PIDFILE" ] && rm -f "$PIDFILE"
fi

# heartbeat for cron verification (overwritten, never appended)
echo "$NOW status=$STATUS pid=${PID:-none}" > "$LOGDIR/last-check"

if [ "$STATUS" = running ]; then
	exit 0
fi

# LLM forwarding is only enabled while the gateway chain is meant to be up:
# the flag file ~/etc/ai-buddy-staging/llm-forward.enabled gates it, so a
# teardown that removes the flag (and lets the watchdog restart) leaves the
# status page reachable but /llm/* forwarding disabled (task 15b).
LLM_FLAG="$HOME/etc/ai-buddy-staging/llm-forward.enabled"
LLM_UPSTREAM="127.0.0.1:18889"
[ -f "$LLM_FLAG" ] || LLM_UPSTREAM=""

# 9>&- so the backend does not inherit the lock fd (R41).
setsid nohup "$PY" "$APP/serve-staging.py" --llm-upstream "$LLM_UPSTREAM" 9>&- >> "$LOGDIR/server.log" 2>&1 &

# Discover the real backend PID via the process table (poll briefly).
NEWPID=""
i=0
while [ $i -lt 5 ]; do
	NEWPID=$(pgrep -f "$PROC_PATTERN" 2>/dev/null | head -1)
	[ -n "$NEWPID" ] && break
	sleep 1
	i=$((i + 1))
done
[ -n "$NEWPID" ] && echo "$NEWPID" > "$PIDFILE"
echo "$NOW watchdog: started serve-staging.py (pid ${NEWPID:-unknown})" >> "$LOGDIR/watchdog.log"

# R42: keep both logs bounded (last 500 lines once past 1000).
for LOG in "$LOGDIR/watchdog.log" "$LOGDIR/server.log"; do
	if [ -f "$LOG" ]; then
		LINES=$(wc -l < "$LOG" 2>/dev/null || echo 0)
		if [ "$LINES" -gt 1000 ]; then
			tail -n 500 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
		fi
	fi
done

exit 0