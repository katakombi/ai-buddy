#!/usr/bin/env bash
# R209 Teveration image service cold rebuild on aibuddy (holu-only, sudo-free).
# Idempotent. Modes: --check (default, read-only), --apply, --start, --verify.
# Engine: prebuilt GitHub release teveration-2.0.0-linux-x64-cpu.zip (v2.0.0).
# Model: Hugging Face DmitrofNET/Teveration-2 Teveration-2.gguf at a pinned revision.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TEV_HOME="$HOME/teveration"
ENGINE_DIR="$TEV_HOME/engine"
MODEL_DIR="$TEV_HOME/models"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/teveration-serve.service"

ENGINE_ZIP_URL="https://github.com/DmitrofNETDev/Teveration-2/releases/download/v2.0.0/teveration-2.0.0-linux-x64-cpu.zip"
MODEL_REVISION="27870733589995971673070eb0490a3c03f9be74"
MODEL_URL="https://huggingface.co/DmitrofNET/Teveration-2/resolve/${MODEL_REVISION}/Teveration-2.gguf"
MODEL_BYTES=1828939744
LISTEN_HOST="10.78.0.11"
LISTEN_PORT=8188
THREADS=4

log() { printf '[r209] %s\n' "$*"; }

write_unit() {
  cat > "$UNIT" <<UNIT
[Unit]
Description=AI-Buddy Teveration image service (CPU, low priority, R209)
Documentation=https://github.com/DmitrofNETDev/Teveration-2
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=%h/teveration/engine
ExecStartPre=/bin/sh -c 'for i in $(seq 1 30); do ip -4 -o addr show dev aibuddy_backend 2>/dev/null | awk '"'"'$4 == "${LISTEN_HOST}/24" { found=1 } END { exit !found }'"'"' && [ -e /run/aibuddy-isolation.active ] && exit 0; sleep 1; done; echo "WireGuard backend ${LISTEN_HOST}/24 or isolation marker not ready after 30s - refusing to start" >&2; exit 1'
ExecStart=%h/teveration/engine/teveration serve --model %h/teveration/models/Teveration-2.gguf --cpu --threads ${THREADS} --host ${LISTEN_HOST} --port ${LISTEN_PORT}
Restart=always
RestartSec=5
Nice=19
CPUWeight=1
IOSchedulingClass=idle
IOWeight=1

[Install]
WantedBy=default.target
UNIT
  chmod 644 "$UNIT"
}

check() {
  log "mode=check (read-only)"
  [ -d "$ENGINE_DIR" ] && log "engine_dir=present" || log "engine_dir=MISSING"
  [ -x "$ENGINE_DIR/teveration" ] && log "engine_binary=ok" || log "engine_binary=MISSING"
  if [ -f "$MODEL_DIR/Teveration-2.gguf" ]; then
    local sz; sz=$(stat -c %s "$MODEL_DIR/Teveration-2.gguf")
    [ "$sz" = "$MODEL_BYTES" ] && log "model=ok (${sz} bytes)" || log "model=SIZE_MISMATCH (${sz})"
  else
    log "model=MISSING"
  fi
  [ -f "$UNIT" ] && log "unit=present" || log "unit=MISSING"
  if systemctl --user is-active --quiet teveration-serve.service 2>/dev/null; then
    log "service=active"
  else
    log "service=inactive"
  fi
  if ss -4tln 2>/dev/null | grep -q ":${LISTEN_PORT} "; then
    log "listening=yes (${LISTEN_HOST}:${LISTEN_PORT})"
  else
    log "listening=no"
  fi
}

apply() {
  mkdir -p "$ENGINE_DIR" "$MODEL_DIR" "$UNIT_DIR"
  if [ ! -x "$ENGINE_DIR/teveration" ]; then
    log "downloading engine release v2.0.0 linux-x64-cpu"
    curl -sL -o "$TEV_HOME/teveration-2.0.0-linux-x64-cpu.zip" "$ENGINE_ZIP_URL"
    unzip -o -q "$TEV_HOME/teveration-2.0.0-linux-x64-cpu.zip" -d "$ENGINE_DIR"
    chmod +x "$ENGINE_DIR/teveration"
  else
    log "engine already present, skip"
  fi
  if [ ! -f "$MODEL_DIR/Teveration-2.gguf" ]; then
    log "downloading model at pinned revision ${MODEL_REVISION}"
    curl -sL -o "$MODEL_DIR/Teveration-2.gguf" "$MODEL_URL"
    local sz; sz=$(stat -c %s "$MODEL_DIR/Teveration-2.gguf")
    [ "$sz" = "$MODEL_BYTES" ] || { log "model size mismatch (${sz})"; exit 1; }
    log "model size verified (${sz} bytes)"
  else
    log "model already present, skip"
  fi
  write_unit
  log "unit written"
  systemctl --user daemon-reload
  systemctl --user enable teveration-serve.service
  log "apply complete (service not started; use --start)"
}

start() {
  systemctl --user daemon-reload
  systemctl --user enable --now teveration-serve.service
  sleep 6
  log "service state: $(systemctl --user is-active teveration-serve.service)"
}

verify() {
  log "mode=verify"
  check
  local pid; pid=$(systemctl --user show -p MainPID --value teveration-serve.service 2>/dev/null || echo 0)
  if [ "$pid" != "0" ]; then
    local cg; cg=$(sed -n 's/^0:://p' "/proc/$pid/cgroup")
    local base="/sys/fs/cgroup$cg"
    [ -f "$base/cpu.weight" ] && log "cpu.weight=$(cat "$base/cpu.weight")"
    [ -f "$base/cpu.max" ] && log "cpu.max=$(cat "$base/cpu.max")"
    log "nice=$(ps -o nice= -p "$pid")"
  fi
  log "gpu_compute_apps:"; nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader 2>/dev/null || true
}

case "${1:-}" in
  --check|"") check ;;
  --apply) apply ;;
  --start) start ;;
  --verify) verify ;;
  *) echo "usage: $0 [--check|--apply|--start|--verify]" >&2; exit 2 ;;
esac