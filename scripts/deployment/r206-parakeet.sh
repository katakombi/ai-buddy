#!/usr/bin/env bash
# R206 idempotent installer for the Parakeet ASR service on aibuddy.
#
# Rebuilds the CPU-only speech-to-text service fully from versioned sources:
# repo asr/ code, a pinned Hugging Face model revision, a dedicated Python
# venv, and a boot-persistent holu user unit bound to the aibuddy backend
# WireGuard address 10.78.0.11:5092 with a fail-closed start gate.
#
# This script is sudo-free and secret-free. It never touches gpu25, the
# production gateway routes or Uberspace, and never prints secrets.
#
# Modes:
#   --check    read-only state check (default)
#   --apply    build venv, download model if missing, write+enable unit (no start)
#   --start    start the enabled user unit
#   --verify   verify listening socket, unit state and /health
set -euo pipefail

MODE=check
REPO_DIR="${REPO_DIR:-$HOME/src/ai-buddy-repo}"
VENV_DIR="${VENV_DIR:-$HOME/venvs/parakeet}"
MODELS_DIR="${MODELS_DIR:-$HOME/parakeet/models}"
BACKEND_ADDR=10.78.0.11
BACKEND_IFACE=aibuddy_backend
ASR_PORT=5092
MODEL_HF_ID="Buttermilk03/parakeet-primeline-onnx"
MODEL_REVISION="2e2f9169c7030984cf0e9e35c0a68eadfac376e4"
USER_UNIT_DIR="$HOME/.config/systemd/user"

usage() { sed -n '1,22p' "$0"; }

check() {
  echo "mode: $MODE"
  echo "repo_dir: $REPO_DIR"
  [ -f "$REPO_DIR/asr/server.py" ] && echo "asr_code: present" || echo "asr_code: MISSING"
  [ -x "$VENV_DIR/bin/python" ] && echo "venv: present" || echo "venv: MISSING"
  [ -d "$MODELS_DIR" ] && echo "models_dir: present" || echo "models_dir: MISSING"
  [ -f "$USER_UNIT_DIR/parakeet.service" ] && echo "unit: present" || echo "unit: MISSING"
  ss -4tln 2>/dev/null | grep -q ":$ASR_PORT " && echo "listening: yes" || echo "listening: no"
}

build_venv() {
  mkdir -p "$HOME/venvs"
  if [ ! -x "$VENV_DIR/bin/python" ]; then
    python3 -m venv "$VENV_DIR"
    "$VENV_DIR/bin/pip" install --disable-pip-version-check -q --upgrade pip
    "$VENV_DIR/bin/pip" install --disable-pip-version-check -q -r "$REPO_DIR/asr/requirements.txt"
    echo "venv_created: $VENV_DIR"
  else
    echo "venv_exists: $VENV_DIR"
  fi
}

download_model() {
  mkdir -p "$MODELS_DIR"
  if [ ! -d "$MODELS_DIR/models--Buttermilk03--parakeet-primeline-onnx" ]; then
    HF_HOME="$MODELS_DIR" HF_HUB_CACHE="$MODELS_DIR" "$VENV_DIR/bin/python" - <<PY
from huggingface_hub import snapshot_download
snapshot_download("$MODEL_HF_ID", revision="$MODEL_REVISION")
PY
    echo "model_downloaded: $MODEL_HF_ID@$MODEL_REVISION"
  else
    echo "model_exists: $MODEL_HF_ID"
  fi
}

write_unit() {
  mkdir -p "$USER_UNIT_DIR"
  cat > "$USER_UNIT_DIR/parakeet.service" <<EOF
# Parakeet ASR service (aibuddy, R206). CPU-only, bound to the aibuddy
# backend WireGuard address $BACKEND_ADDR:$ASR_PORT. Fail-closed start gate
# waits for the exact backend address and the isolation marker.
[Unit]
Description=Parakeet ASR service (aibuddy, German primeline, CPU)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$REPO_DIR/asr
Environment=PARAKEET_HOST=$BACKEND_ADDR
Environment=PARAKEET_PORT=$ASR_PORT
Environment=PARAKEET_ORT_INTRA_THREADS=4
Environment=PARAKEET_ORT_INTER_THREADS=1
Environment=PARAKEET_USE_GPU=false
Environment=PARAKEET_DEFAULT_MODEL=parakeet-primeline-de
Environment=PARAKEET_MODELS_DIR=$MODELS_DIR
ExecStart=$VENV_DIR/bin/python server.py
Restart=always
RestartSec=5
ExecStartPre=/bin/sh -c 'for i in \$(seq 1 30); do ip -4 -o addr show dev $BACKEND_IFACE 2>/dev/null | awk '"'"'\$4 == "$BACKEND_ADDR/24" { found=1 } END { exit !found }'"'"' && [ -e /run/aibuddy-isolation.active ] && exit 0; sleep 1; done; echo "WireGuard backend $BACKEND_ADDR/24 or isolation marker not ready after 30s - refusing to start" >&2; exit 1'

[Install]
WantedBy=default.target
EOF
  chmod 644 "$USER_UNIT_DIR/parakeet.service"
}

apply() {
  build_venv
  download_model
  write_unit
  systemctl --user daemon-reload
  systemctl --user enable parakeet.service
  echo "apply_done: venv/model/unit ready and enabled (not started)"
}

start() {
  systemctl --user start parakeet.service
  echo "start_done"
}

verify() {
  systemctl --user is-active parakeet.service
  ss -4tln | grep ":$ASR_PORT " || true
  timeout 10 curl -s "http://$BACKEND_ADDR:$ASR_PORT/health" | head -c 80 || true
  echo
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