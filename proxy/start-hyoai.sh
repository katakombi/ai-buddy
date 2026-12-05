#!/usr/bin/env bash
#
# HYOAI chat UI for gewell: serves the static build from /home/holu/hyoai/out
# and pairs /llm on the same origin with the gewell server, which is needed
# because gewell sends no CORS headers (a cross-origin browser call would fail).
#
# Usage:
#   ./start-hyoai.sh              detached, like start-gewell.sh
#   ./start-hyoai.sh --supervise  internal restart loop (used by the detached run)
#
# HYOA_STREAM_PACE_MS re-times the token stream onto an even clock. It is off by
# default: the chunky look was mostly the proxy's own read stall (fixed), the
# remaining MTP bursts are only about 2 tokens each, and pacing costs about 0.5 s
# on a 5.5 s answer. Set it to 20 to try the even rhythm.
# HYOA_SLOTS reports gewell's --max-batch in /props, HYOA_CTX overrides the
# context size reported there (0 derives it from gewell's own KV metrics).
# HYOA_AUDIO reports audio input in /props; with HYOA_MIC=1 the proxy also
# transcribes audio attachments via parakeet, so the report is honest again
# (HYOA_AUDIO=0 for the truthful answer without transcription).
# HYOA_MIC=1 (default) injects the voice-input mic button, serves the key-gated
# /asr route and /mic assets, and enables attachment transcription.
# Tunables (environment): HYOA_HOST, HYOA_PORT, HYOA_SITE, HYOA_CONFIG,
#   HYOA_KEYS_FILE, HYOA_MIC, HYOA_ASR_URL, HYOA_MIC_MAX_SECONDS,
#   HYOA_IMAGE_GEN, HYOA_IMAGE_BACKEND, HYOA_MCP_RATE, HYOA_MCP_EXEMPT,
#   GEWELL_HOST, GEWELL_PORT, HYOA_RESTART_DELAY, HYOA_LOG_DIR
set -euo pipefail

HYOA_HOME="$(cd "$(dirname "$0")" && pwd)"
HYOA_HOST="${HYOA_HOST:-0.0.0.0}"
HYOA_PORT="${HYOA_PORT:-8888}"
HYOA_SITE="${HYOA_SITE:-/home/holu/hyoai/out}"
HYOA_CONFIG="${HYOA_CONFIG:-/home/holu/hyoai/public/config.json}"
UPSTREAM_HOST="${GEWELL_HOST:-127.0.0.1}"
UPSTREAM_PORT="${GEWELL_PORT:-8889}"
RESTART_DELAY="${HYOA_RESTART_DELAY:-5}"
LOG_DIR="${HYOA_LOG_DIR:-/home/holu/logs}"
PIDFILE=/tmp/hyoai-server.pid

mkdir -p "$LOG_DIR"

if [[ "${1:-}" != "--supervise" ]]; then
  if [[ -f "$PIDFILE" ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "HYOAI already running (pid $(cat "$PIDFILE"))." >&2
    exit 1
  fi
  if ss -ltn "sport = :$HYOA_PORT" 2>/dev/null | grep -q LISTEN; then
    echo "ERROR: port $HYOA_PORT is already in use." >&2
    exit 1
  fi
  if [[ ! -f "$HYOA_SITE/index.html" ]]; then
    echo "ERROR: no build in $HYOA_SITE (run: cd /home/holu/hyoai && npm run build)." >&2
    exit 1
  fi
  stamp="$(date +%F_%H-%M-%S)"
  setsid nohup "$0" --supervise >> "$LOG_DIR/hyoai-server-$stamp.log" 2>&1 < /dev/null &
  echo $! > "$PIDFILE"
  sleep 2
  echo "HYOAI UI  http://$HYOA_HOST:$HYOA_PORT/   (pid $(cat "$PIDFILE"))"
  echo "  upstream gewell: $UPSTREAM_HOST:$UPSTREAM_PORT via /llm"
  echo "  log: $LOG_DIR/hyoai-server-$stamp.log"
  exit 0
fi

# Optional switches, expanded as an array so an empty list disappears. They are
# read once here: a running supervisor never re-reads arguments, so changing
# them needs a full stop-hyoai.sh plus start-hyoai.sh.
extra_flags=()
if [[ "${HYOA_SYSTEM_PROMPT_IF_ABSENT:-0}" == "1" ]]; then
  extra_flags+=(--system-prompt-if-absent)
fi

# HYOA_AUDIO reports audio input in /props and opens the audio attachment UI.
# gewell itself cannot hear; with HYOA_MIC=1 the proxy transcribes input_audio
# attachments via parakeet before forwarding, so the attachment path works.
# With HYOA_MIC=0 and HYOA_AUDIO=1 the flag remains a deliberate lie that lets
# the UI be tested. HYOA_AUDIO=0 reports the truth.
if [[ "${HYOA_AUDIO:-1}" != "0" ]]; then
  extra_flags+=(--audio)
fi

# Voice input: the mic button is injected into the served HTML, /asr forwards
# to the parakeet service on the web host behind the same key gate as /llm, and
# /mic serves the button assets. HYOA_MIC=0 rolls the whole feature back.
if [[ "${HYOA_MIC:-1}" != "0" ]]; then
  extra_flags+=(--mic
                --asr-url "${HYOA_ASR_URL:-http://127.0.0.1:5092}"
                --mic-max-seconds "${HYOA_MIC_MAX_SECONDS:-60}")
fi

# Image generation: the proxy exposes the generate_image tool over MCP at /mcp
# and injects the lightbox viewer for /img links. The frontend picks the tool
# up through the mcp.servers entry of config.json pointing at /mcp. The flux
# backend orchestrates the strata elastic VRAM around each image (see fluxctl
# .py); HYOA_IMAGE_BACKEND=stub falls back to the placeholder image, and
# HYOA_IMAGE_GEN=0 rolls the whole feature back. /mcp is open (no key possible
# in browser-visible config), so tools/call is rate limited per IP:
# HYOA_MCP_RATE=6 by default, HYOA_MCP_RATE=0 disables it, and HYOA_MCP_EXEMPT
# lists IPs that skip the limit (default: the maintainer's egress IP for tests).
if [[ "${HYOA_IMAGE_GEN:-1}" != "0" ]]; then
  extra_flags+=(--image-gen)
  extra_flags+=(--image-backend "${HYOA_IMAGE_BACKEND:-flux}")
  extra_flags+=(--mcp-rate "${HYOA_MCP_RATE:-6}")
  extra_flags+=(--mcp-exempt "${HYOA_MCP_EXEMPT:-92.209.213.197}")
fi

# Api keys gate the /llm API for anyone reaching this port from outside. The
# store lives outside the repository (mode 0600) and is re-read by mtime, so
# "buddy-keys.py add|remove" takes effect on the next request. HYOA_KEYS_FILE=none
# switches the gate off.
# AI_BUDDY_KEYS is the name buddy-keys.py uses, so one variable rules both sides.
KEYS_FILE="${HYOA_KEYS_FILE:-${AI_BUDDY_KEYS:-$HOME/ai-buddy/auth/keys.json}}"
if [[ "$KEYS_FILE" != "none" ]]; then
  if [[ -f "$KEYS_FILE" ]]; then
    extra_flags+=(--keys-file "$KEYS_FILE")
  else
    echo "WARNING: no key store at $KEYS_FILE, the api gate stays off." >&2
    echo "         create one: $(dirname "$0")/buddy-keys.py add primary --default" >&2
  fi
fi

# Restart loop: a crashed server is replaced after RESTART_DELAY seconds.
while true; do
  python3 "$HYOA_HOME/hyoai-serve.py" \
    --listen-host "$HYOA_HOST" --listen-port "$HYOA_PORT" \
    --site "$HYOA_SITE" --config "$HYOA_CONFIG" \
    --upstream-host "$UPSTREAM_HOST" --upstream-port "$UPSTREAM_PORT" \
    --max-tokens "${HYOA_MAX_TOKENS:-4096}" \
    --props --slots "${HYOA_SLOTS:-1}" --ctx "${HYOA_CTX:-0}" \
    --stream-pace-ms "${HYOA_STREAM_PACE_MS:-0}" "${extra_flags[@]}" &
  child=$!
  echo "$child" > /tmp/hyoai-server-child.pid
  echo "===== hyoai-serve start $(date -Is) site=$HYOA_SITE port=$HYOA_PORT upstream=$UPSTREAM_HOST:$UPSTREAM_PORT ====="
  rc=0
  wait "$child" || rc=$?
  echo "hyoai-serve exited rc=$rc, restarting in ${RESTART_DELAY}s"
  sleep "$RESTART_DELAY"
done
