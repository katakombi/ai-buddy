#!/bin/sh
# Watchdog for the AI-Buddy STAGING monitor (Uberspace diphda).
# Runs from cron every minute plus @reboot. Restarts the staging monitor if
# it is not running; never touches production services, the production
# monitor, supervisord or any backend (task 15c).
#
# Mirrors monitoring/monitor-watchdog.sh but with staging-only paths and a
# staging-specific identity check, so the two monitors can never confuse each
# other or stomp on one process.
set -eu

HOME_DIR="${HOME}"
APP_DIR="${HOME_DIR}/ai-buddy-staging-monitor"
PYTHON=/usr/bin/python3.12
SCRIPT="${APP_DIR}/staging-monitor.py"
CONFIG="${HOME_DIR}/etc/ai-buddy-staging-monitor/config.json"
LOG_DIR="${HOME_DIR}/logs/ai-buddy-staging-monitor"
PID_FILE="${HOME_DIR}/tmp/ai-buddy-staging-monitor.pid"
WATCHDOG_LOG="${LOG_DIR}/watchdog.log"
HEARTBEAT="${LOG_DIR}/last-check"

mkdir -p "${LOG_DIR}" "${HOME_DIR}/tmp"

stamp() { date '+%Y-%m-%dT%H:%M:%S%z'; }

is_running() {
    [ -f "${PID_FILE}" ] || return 1
    local pid
    pid="$(cat "${PID_FILE}" 2>/dev/null || true)"
    [ -n "${pid}" ] || return 1
    kill -0 "${pid}" 2>/dev/null || return 1
    # confirm it is actually the staging monitor, not a recycled pid
    ps -p "${pid}" -o args= 2>/dev/null | grep -q "staging-monitor.py" || return 1
    return 0
}

if is_running; then
    echo "$(stamp) status=running pid=$(cat "${PID_FILE}")" > "${HEARTBEAT}"
    exit 0
fi

echo "$(stamp) action=restart reason=not-running" >> "${WATCHDOG_LOG}"
# keep the watchdog log bounded (tail-kept by size)
if [ -f "${WATCHDOG_LOG}" ] && [ "$(wc -c < "${WATCHDOG_LOG}")" -gt 262144 ]; then
    tail -n 200 "${WATCHDOG_LOG}" > "${WATCHDOG_LOG}.tmp" && mv "${WATCHDOG_LOG}.tmp" "${WATCHDOG_LOG}"
fi

setsid nohup "${PYTHON}" "${SCRIPT}" --config "${CONFIG}" --log-dir "${LOG_DIR}" \
    >> "${LOG_DIR}/server.log" 2>&1 &
echo $! > "${PID_FILE}"
sleep 1
if is_running; then
    echo "$(stamp) status=running pid=$(cat "${PID_FILE}")" > "${HEARTBEAT}"
else
    echo "$(stamp) action=failed reason=process-died" >> "${WATCHDOG_LOG}"
    rm -f "${PID_FILE}"
    echo "$(stamp) status=stopped pid=none" > "${HEARTBEAT}"
fi