#!/usr/bin/env bash
# R205 idempotent installer for the AI-Buddy inference adapter and the R110
# syslog receiver on aibuddy, fully from versioned sources.
#
# This script is sudo-free and secret-free: it never prints private keys or
# secrets and never touches gpu25, the production gateway routes or Uberspace.
# It installs the adapter and syslog receiver as holu user units bound to the
# aibuddy backend WireGuard address 10.78.0.11 with the local gewell upstream
# 127.0.0.1:8889.
#
# Modes:
#   --check      read-only state check (default)
#   --apply      install missing files and units, enable them (no start)
#   --start      start the enabled user units
#   --verify     verify listening sockets and unit state
set -euo pipefail

MODE=check
REPO_DIR="${REPO_DIR:-$HOME/src/ai-buddy-repo}"
BACKEND_ADDR=10.78.0.11
BACKEND_IFACE=aibuddy_backend
ADAPTER_PORT=8886
UPSTREAM_HOST=127.0.0.1
UPSTREAM_PORT=8889
TRUSTED_GATEWAY=10.78.0.1
SECRET_DIR="${SECRET_DIR:-$HOME/r205-secrets}"
SECRET_FILE="$SECRET_DIR/gateway-auth.txt"
USER_UNIT_DIR="$HOME/.config/systemd/user"
LOG_DIR="$HOME/logs"
SYSLOG_PORT=5514

usage() { sed -n '1,20p' "$0"; }

require() {
  command -v "$1" >/dev/null 2>&1 || { echo "missing command: $1" >&2; exit 1; }
}

check() {
  echo "mode: $MODE"
  echo "repo_dir: $REPO_DIR"
  [ -f "$REPO_DIR/adapter/inference_adapter.py" ] && echo "adapter_code: present" || echo "adapter_code: MISSING"
  [ -f "$REPO_DIR/syslog-receiver/ai-buddy-syslog-receiver.py" ] && echo "syslog_code: present" || echo "syslog_code: MISSING"
  [ -f "$SECRET_FILE" ] && echo "secret: present ($(stat -c %a "$SECRET_FILE"))" || echo "secret: MISSING"
  [ -f "$USER_UNIT_DIR/ai-buddy-adapter.service" ] && echo "adapter_unit: present" || echo "adapter_unit: MISSING"
  [ -f "$USER_UNIT_DIR/ai-buddy-syslog-receiver.service" ] && echo "syslog_unit: present" || echo "syslog_unit: MISSING"
  ss -4tln 2>/dev/null | grep -q ":$ADAPTER_PORT " && echo "adapter_listening: yes" || echo "adapter_listening: no"
  ss -4ulp 2>/dev/null | grep -q ":$SYSLOG_PORT " && echo "syslog_listening: yes" || echo "syslog_listening: no"
}

ensure_secret() {
  mkdir -p "$SECRET_DIR"
  chmod 700 "$SECRET_DIR"
  if [ ! -f "$SECRET_FILE" ]; then
    python3 -c "import secrets;open('$SECRET_FILE','w').write(secrets.token_hex(24))"
    echo "secret_created: $SECRET_FILE"
  else
    echo "secret_exists: $SECRET_FILE"
  fi
  chmod 600 "$SECRET_FILE"
}

write_adapter_unit() {
  cat > "$USER_UNIT_DIR/ai-buddy-adapter.service" <<EOF
# AI-Buddy inference adapter (aibuddy, R205).
[Unit]
Description=AI-Buddy inference adapter (aibuddy: gateway to local gewell)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$REPO_DIR/adapter
ExecStartPre=/bin/sh -c 'for i in \$(seq 1 30); do ip -4 -o addr show dev $BACKEND_IFACE 2>/dev/null | awk '"'"'\$4 == "$BACKEND_ADDR/24" { found=1 } END { exit !found }'"'"' && [ -e /run/aibuddy-isolation.active ] && exit 0; sleep 1; done; echo "WireGuard backend $BACKEND_ADDR/24 or isolation marker not ready after 30s - refusing to start" >&2; exit 1'
ExecStart=/usr/bin/python3 $REPO_DIR/adapter/inference_adapter.py --listen-host $BACKEND_ADDR --listen-port $ADAPTER_PORT --upstream-host $UPSTREAM_HOST --upstream-port $UPSTREAM_PORT --trusted-gateway $TRUSTED_GATEWAY --gateway-secret-file $SECRET_FILE --required-privilege service.llm --max-connections 8 --max-tokens 4096 --budget-mode cap --budget-ceiling -1 --budget-margin 1024 --budget-fallback 4096
Restart=always
RestartSec=5
MemoryMax=512M
TasksMax=64

[Install]
WantedBy=default.target
EOF
  chmod 644 "$USER_UNIT_DIR/ai-buddy-adapter.service"
}

write_syslog_unit() {
  cat > "$USER_UNIT_DIR/ai-buddy-syslog-receiver.service" <<EOF
# AI-Buddy gateway syslog receiver (aibuddy, R110/R205).
[Unit]
Description=AI-Buddy gateway syslog receiver (aibuddy)

[Service]
UMask=0077
Environment=AIBUDDY_SYSLOG_HOST=$BACKEND_ADDR
Environment=AIBUDDY_SYSLOG_PORT=$SYSLOG_PORT
Environment=AIBUDDY_SYSLOG_LOG=$LOG_DIR/ai-buddy-gateway-syslog.log
Environment=AIBUDDY_SYSLOG_MAX_BYTES=8388608
Environment=AIBUDDY_SYSLOG_BACKUPS=3
Environment=AIBUDDY_SYSLOG_ALLOW_IPS=$TRUSTED_GATEWAY,127.0.0.1
ExecStart=/usr/bin/python3 $REPO_DIR/syslog-receiver/ai-buddy-syslog-receiver.py
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
  chmod 644 "$USER_UNIT_DIR/ai-buddy-syslog-receiver.service"
}

apply() {
  require python3
  mkdir -p "$USER_UNIT_DIR" "$LOG_DIR"
  ensure_secret
  write_adapter_unit
  write_syslog_unit
  systemctl --user daemon-reload
  systemctl --user enable ai-buddy-adapter.service ai-buddy-syslog-receiver.service
  echo "apply_done: units installed and enabled (not started)"
}

start() {
  systemctl --user start ai-buddy-adapter.service ai-buddy-syslog-receiver.service
  echo "start_done"
}

verify() {
  systemctl --user is-active ai-buddy-adapter.service ai-buddy-syslog-receiver.service
  ss -4tln | grep ":$ADAPTER_PORT " || true
  ss -4ulp | grep ":$SYSLOG_PORT " || true
}

while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE=check; shift ;;
    --apply) MODE=apply; shift ;;
    --start) MODE=start; shift ;;
    --verify) MODE=verify; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 1 ;;
  esac
done

case "$MODE" in
  check) check ;;
  apply) apply ;;
  start) start ;;
  verify) verify ;;
  *) usage; exit 1 ;;
esac