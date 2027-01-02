#!/bin/sh
# ai-buddy-prod watchdog — run from cron every minute (and @reboot).
# Restarts the production proxy instance (release 0.1.0-3) when it is not
# running. Mirrors the staging watchdog (R40-R42) but only touches the
# ai-buddy-prod paths; it never touches the staging backend, the production
# backends on gpu25 or the old autossh chain.
set -u
APP="$HOME/ai-buddy-prod"
LOGDIR="$HOME/logs/ai-buddy-prod"
PIDFILE="$HOME/tmp/ai-buddy-prod.pid"
LOCKFILE="$HOME/tmp/ai-buddy-prod.watchdog.lock"
PY=/usr/bin/python3.12
# R110: request log rotation limits, configurable per host via environment.
LOG_MAX_BYTES="${AIBUDDY_LOG_MAX_BYTES:-5242880}"
LOG_BACKUPS="${AIBUDDY_LOG_BACKUPS:-5}"
# Matches the backend's full path; specific enough not to match unrelated
# processes, and immune to PID reuse (a recycled PID lacks this cmdline).
PROC_PATTERN="serve-prod\.py.*--port 8888"

mkdir -p "$LOGDIR" "$HOME/tmp"
NOW=$(date -Is 2>/dev/null || date)

if command -v flock >/dev/null 2>&1; then
	exec 9>"$LOCKFILE"
	if ! flock -n 9; then
		echo "$NOW watchdog: another instance holds the lock, skipping" >> "$LOGDIR/watchdog.log"
		exit 0
	fi
fi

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

echo "$NOW status=$STATUS pid=${PID:-none}" > "$LOGDIR/last-check"

if [ "$STATUS" = running ]; then
	exit 0
fi

# LLM forwarding is gated by the flag file, mirroring the staging pattern:
# removing the flag lets the watchdog keep the status page reachable while
# /llm/* forwarding stays disabled.
LLM_FLAG="$HOME/etc/ai-buddy-prod/llm-forward.enabled"
LLM_UPSTREAM="127.0.0.1:18888"
[ -f "$LLM_FLAG" ] || LLM_UPSTREAM=""

# 9>&- so the backend does not inherit the lock fd (R41).
setsid nohup "$PY" "$APP/serve-prod.py" --env prod --service aibuddy-prod --port 8888 --llm-upstream "$LLM_UPSTREAM" \
	--hyoai-dir "$APP/hyoai" --config-file "$APP/hyoai-config.json" \
	--keys-file "$APP/keys.json" --mic-dir "$APP/mic" \
	--log-file "$LOGDIR/server.log" --log-max-bytes "$LOG_MAX_BYTES" \
	--log-backups "$LOG_BACKUPS" 9>&- >> "$LOGDIR/proxy-stderr.log" 2>&1 &

NEWPID=""
i=0
while [ $i -lt 5 ]; do
	NEWPID=$(pgrep -f "$PROC_PATTERN" 2>/dev/null | head -1)
	[ -n "$NEWPID" ] && break
	sleep 1
	i=$((i + 1))
done
[ -n "$NEWPID" ] && echo "$NEWPID" > "$PIDFILE"
echo "$NOW watchdog: started serve-prod.py (pid ${NEWPID:-unknown})" >> "$LOGDIR/watchdog.log"

# R42/R110: keep watchdog.log bounded; the request log rotates inside the
# backend. The stderr overflow file is trimmed in place (cat > keeps the
# inode the running writer uses), so no truncation can freeze a writer.
if [ -f "$LOGDIR/watchdog.log" ]; then
	LINES=$(wc -l < "$LOGDIR/watchdog.log" 2>/dev/null || echo 0)
	if [ "$LINES" -gt 1000 ]; then
		tail -n 500 "$LOGDIR/watchdog.log" > "$LOGDIR/watchdog.log.tmp" \
			&& mv "$LOGDIR/watchdog.log.tmp" "$LOGDIR/watchdog.log"
	fi
fi
if [ -f "$LOGDIR/proxy-stderr.log" ]; then
	LINES=$(wc -l < "$LOGDIR/proxy-stderr.log" 2>/dev/null || echo 0)
	if [ "$LINES" -gt 1000 ]; then
		tail -n 500 "$LOGDIR/proxy-stderr.log" > "$LOGDIR/proxy-stderr.tmp" \
			&& cat "$LOGDIR/proxy-stderr.tmp" > "$LOGDIR/proxy-stderr.log" \
			&& rm -f "$LOGDIR/proxy-stderr.tmp"
	fi
fi

exit 0
