#!/bin/sh
# ai-buddy-staging watchdog — run from cron every minute (and @reboot).
# Restarts the staging backend when it is not running. Staging-only paths;
# never touches production services, supervisord or the production backends.
set -u
APP="$HOME/ai-buddy-staging"
LOGDIR="$HOME/logs/ai-buddy-staging"
PIDFILE="$HOME/tmp/ai-buddy-staging.pid"
PY=/usr/bin/python3.12

mkdir -p "$LOGDIR" "$HOME/tmp"
NOW=$(date -Is 2>/dev/null || date)

STATUS=stopped
if [ -f "$PIDFILE" ]; then
	PID=$(cat "$PIDFILE" 2>/dev/null)
	if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
		STATUS=running
	fi
fi

# heartbeat for cron verification (overwritten, never appended)
echo "$NOW status=$STATUS pid=${PID:-none}" > "$LOGDIR/last-check"

if [ "$STATUS" = running ]; then
	exit 0
fi

setsid nohup "$PY" "$APP/serve-staging.py" >> "$LOGDIR/server.log" 2>&1 &
echo $! > "$PIDFILE"
echo "$NOW watchdog: started serve-staging.py (pid $!)" >> "$LOGDIR/watchdog.log"

# keep the watchdog log bounded (last 500 lines)
if [ -f "$LOGDIR/watchdog.log" ]; then
	LINES=$(wc -l < "$LOGDIR/watchdog.log" 2>/dev/null || echo 0)
	if [ "$LINES" -gt 1000 ]; then
		tail -n 500 "$LOGDIR/watchdog.log" > "$LOGDIR/watchdog.log.tmp" && mv "$LOGDIR/watchdog.log.tmp" "$LOGDIR/watchdog.log"
	fi
fi