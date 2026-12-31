#!/usr/bin/env bash
#
# gewell - Gemma 4 31B G32 (convrot + GPTQ) on one RTX 3090 (GPU1).
# OpenAI-compatible HTTP server on 0.0.0.0:8889, no auth.
#
# Default tree: /home/holu/gewell-main (upstream main, includes the fix
# 305b28ca "Fix copy_safe_token ODR fatbin mismatch on non-SM120 MTP
# proposals", which is what made sampled + MTP crash on sm_86 in the 0.3.0
# release; see /home/holu/gewell-setup/README.md). The 0.3.0 release tree stays
# available through GEWELL_HOME plus GEWELL_MODE=legacy.
#
# VRAM budget on GPU1 (24576 MiB total). The server prints the real numbers at
# startup (event "server_kv_capacity" + memory accounting):
#   G32 text weights on device   ~16609 MiB   (embed_tokens stays in host RAM)
#   vision W8 + projector           ~576 MiB
#   MTP assistant W8                ~460 MiB
#   executor scratch (2048 rows)    ~740 MiB
#   attention/logits/sampling       ~150 MiB
#   CUDA context + cuBLAS           ~400-600 MiB
#   KV pool fp8/fp8 (--kv-cache-gpu-mib 2048)  -> ~64.5k token horizon
#   ---------------------------------------------------------------
#   headroom left for a second CUDA process: ~3.0-3.5 GiB
#
# Context math (fp8 KV, max-batch 1, mtp-depth 5):
#   tokens = (kv_mib - 425 ring - 5 MTP staging) * 1024 / 26.24
#   1024 MiB -> ~24k | 2048 -> ~64k | 3072 -> ~105k | 4096 -> ~146k
#
# Tunables (environment):
#   GEWELL_HOME, GEWELL_GPU, GEWELL_HOST, GEWELL_PORT, GEWELL_MODEL_ID,
#   GEWELL_MAX_BATCH, GEWELL_MAX_CONNECTIONS, GEWELL_KV_GPU_MIB, GEWELL_KV_CPU_MIB,
#   GEWELL_MTP_DEPTH, GEWELL_PREFILL_BATCH_TOKENS, GEWELL_LOG_FORMAT,
#   GEWELL_IMAGE_MAX_SOFT_TOKENS, GEWELL_MODE
set -euo pipefail

# Prefer the fixed tree, fall back to the 0.3.0 release tree.
if [[ -z "${GEWELL_HOME:-}" ]]; then
  if [[ -x /home/holu/gewell-main/build/gewell ]]; then
    GEWELL_HOME=/home/holu/gewell-main
  else
    GEWELL_HOME=/home/holu/gewell-0.3.0
  fi
fi
GEWELL_BIN="$GEWELL_HOME/build/gewell"
VENV="${GEWELL_VENV:-$GEWELL_HOME/.venv}"
if [[ ! -d "$VENV" ]]; then VENV=/home/holu/gewell-0.3.0/.venv; fi

MODEL_DIR="${GEWELL_MODEL_DIR:-/home/holu/models/gewell/gemma4-31b-g32}"
VISION_PATH="${GEWELL_VISION:-$MODEL_DIR/vision.safetensors}"
ASSISTANT_PATH="${GEWELL_ASSISTANT:-/home/holu/models/gewell/gemma4-31b-assistant-w8/model.safetensors}"

GPU_ID="${GEWELL_GPU:-1}"
# Mode:
#   mtp         : MTP on (--mtp-depth 5), real concurrency (--max-batch 2),
#                   any sampling parameters. ~46-49 tok/s for one request,
#                   ~50 tok/s total for two concurrent.
#   mtp1 (default): MTP on, --max-batch 1 -> the full ~64k token horizon per
#                   request, matching the old llama.cpp single-slot setup.
#   batch         : MTP off, --max-batch 2. ~32 tok/s per request, ~60 total.
#   legacy        : the 0.3.0 release build workaround - MTP on but only
#                   reachable through the greedy-forcing serializing proxy.
MODE="${GEWELL_MODE:-mtp}"
# gewell has no authentication at all, so it binds to loopback by default: the
# only port meant to be reachable from outside is the UI proxy port (8888),
# which hyoai-serve.py fronts. Set GEWELL_HOST=0.0.0.0 to expose the API
# directly to the network, at your own risk.
HOST="${GEWELL_HOST:-127.0.0.1}"
PORT="${GEWELL_PORT:-8889}"
UPSTREAM_HOST="127.0.0.1"
UPSTREAM_PORT="${GEWELL_UPSTREAM_PORT:-8890}"
MODEL_ID="${GEWELL_MODEL_ID:-gemma-4-31b-g32}"
MAX_BATCH="${GEWELL_MAX_BATCH:-2}"
MAX_CONNECTIONS="${GEWELL_MAX_CONNECTIONS:-8}"
KV_GPU_MIB="${GEWELL_KV_GPU_MIB:-3072}"   # measured ceiling for this card: 4096 OOMs on image prefill
KV_CPU_MIB="${GEWELL_KV_CPU_MIB:-8192}"
MTP_DEPTH="${GEWELL_MTP_DEPTH:-5}"
PREFILL_BATCH_TOKENS="${GEWELL_PREFILL_BATCH_TOKENS:-2048}"
IMAGE_MAX_SOFT_TOKENS="${GEWELL_IMAGE_MAX_SOFT_TOKENS:-1120}"
LOG_FORMAT="${GEWELL_LOG_FORMAT:-human}"
RESTART_DELAY="${GEWELL_RESTART_DELAY:-5}"

case "$MODE" in
  mtp)   SERVER_HOST="$HOST"; SERVER_PORT="$PORT" ;;
  mtp1)  SERVER_HOST="$HOST"; SERVER_PORT="$PORT"; MAX_BATCH="${GEWELL_MAX_BATCH:-1}" ;;
  batch) SERVER_HOST="$HOST"; SERVER_PORT="$PORT"; MTP_DEPTH=0
         MAX_BATCH="${GEWELL_MAX_BATCH:-2}" ;;
  legacy) SERVER_HOST="$UPSTREAM_HOST"; SERVER_PORT="$UPSTREAM_PORT"
          MAX_BATCH="${GEWELL_MAX_BATCH:-1}" ;;
  *) echo "ERROR: GEWELL_MODE must be 'mtp', 'mtp1', 'batch' or 'legacy'" >&2; exit 1 ;;
esac
LOG_DIR="${GEWELL_LOG_DIR:-/home/holu/logs}"
STAMP="$(date +%F_%H-%M-%S)"
LOG="$LOG_DIR/gewell-server-$STAMP.log"
MTP_STATS="$LOG_DIR/gewell-mtp-stats-$STAMP.jsonl"
METRICS_CSV="$LOG_DIR/gewell-metrics-$STAMP.csv"
SUPERVISOR_PIDFILE=/tmp/gewell-server.pid
SERVER_PIDFILE=/tmp/gewell-server-child.pid
SAMPLER_PIDFILE=/tmp/gewell-metrics.pid
PROXY_PIDFILE=/tmp/gewell-proxy.pid

export CUDA_VISIBLE_DEVICES="$GPU_ID"
CUDNN_LIB="$(echo "$VENV"/lib/python*/site-packages/nvidia/cudnn/lib)"
export LD_LIBRARY_PATH="$CUDNN_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

ARGS=(
  serve-http
  --model-dir "$MODEL_DIR"
  --vision "$VISION_PATH"
  --assistant "$ASSISTANT_PATH"
  --mtp-depth "$MTP_DEPTH"
  --kv-local-format fp8
  --kv-global-format fp8
  --kv-cache-gpu-mib "$KV_GPU_MIB"
  --kv-cache-cpu-mib "$KV_CPU_MIB"
  --prefill-batch-tokens "$PREFILL_BATCH_TOKENS"
  --image-max-soft-tokens "$IMAGE_MAX_SOFT_TOKENS"
  --max-batch "$MAX_BATCH"
  --max-connections "$MAX_CONNECTIONS"
  --model "$MODEL_ID"
  --host "$SERVER_HOST"
  --port "$SERVER_PORT"
  --mtp-stats "$MTP_STATS"
)

# Supervised mode: keep the server up, log the exit code of every attempt.
if [[ "${1:-}" == "--supervise" ]]; then
  while true; do
    echo "===== gewell start $(date -Is) (gpu=$GPU_ID port=$SERVER_PORT kv=${KV_GPU_MIB}MiB batch=$MAX_BATCH mtp=$MTP_DEPTH) ====="
    "$GEWELL_BIN" --log-format "$LOG_FORMAT" "${ARGS[@]}" &
    child=$!
    echo "$child" > "$SERVER_PIDFILE"
    rc=0
    wait "$child" || rc=$?
    echo "===== gewell exit code $rc at $(date -Is) ====="
    sleep "$RESTART_DELAY"
  done
fi

# ---- Preflight ----
[[ -x "$GEWELL_BIN" ]] || { echo "ERROR: binary missing: $GEWELL_BIN" >&2; exit 1; }
[[ -f "$MODEL_DIR/weights.gwt" ]] || { echo "ERROR: model bundle missing: $MODEL_DIR/weights.gwt" >&2; exit 1; }
[[ -f "$MODEL_DIR/manifest.json" ]] || { echo "ERROR: manifest missing: $MODEL_DIR/manifest.json" >&2; exit 1; }
[[ -f "$ASSISTANT_PATH" ]] || { echo "ERROR: MTP assistant missing: $ASSISTANT_PATH" >&2; exit 1; }
[[ -f "$VISION_PATH" ]] || { echo "ERROR: vision weights missing: $VISION_PATH" >&2; exit 1; }
[[ -d "$CUDNN_LIB" ]] || { echo "ERROR: cuDNN runtime libs missing: $CUDNN_LIB" >&2; exit 1; }

if [[ -f "$SUPERVISOR_PIDFILE" ]] && kill -0 "$(cat "$SUPERVISOR_PIDFILE")" 2>/dev/null; then
  echo "ERROR: gewell already running (supervisor PID $(cat "$SUPERVISOR_PIDFILE"))." >&2
  echo "       stop it first: $(dirname "$0")/stop-gewell.sh" >&2
  exit 1
fi

if ss -ltn "sport = :$SERVER_PORT" 2>/dev/null | grep -q LISTEN; then
  echo "ERROR: gewell port $SERVER_PORT is already in use." >&2
  echo "       holder: $(ss -ltnp "sport = :$SERVER_PORT" 2>/dev/null | tail -n +2)" >&2
  exit 1
fi
if [[ "$MODE" == "legacy" ]] && ss -ltn "sport = :$PORT" 2>/dev/null | grep -q LISTEN; then
  echo "ERROR: proxy port $PORT is already in use." >&2
  exit 1
fi

mkdir -p "$LOG_DIR"
FREE_MIB="$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits -i "$GPU_ID" 2>/dev/null || echo '?')"
echo "Starting gewell on GPU$GPU_ID (free: ${FREE_MIB} MiB), mode=$MODE"
echo "  gewell: $SERVER_HOST:$SERVER_PORT   client: $HOST:$PORT   model id '$MODEL_ID'"
echo "  kv gpu ${KV_GPU_MIB} MiB (~$(( (KV_GPU_MIB - 430) * 1024 * 1024 / 26870 / 1000 ))k token horizon), kv cpu ${KV_CPU_MIB} MiB, max-batch $MAX_BATCH, max-connections $MAX_CONNECTIONS, mtp-depth $MTP_DEPTH"
echo "  log:      $LOG"
echo "  metrics:  $METRICS_CSV"
echo "  mtp stats: $MTP_STATS"

setsid nohup "$0" --supervise >> "$LOG" 2>&1 < /dev/null &
echo $! > "$SUPERVISOR_PIDFILE"
sleep 1
if ! kill -0 "$(cat "$SUPERVISOR_PIDFILE")" 2>/dev/null; then
  echo "ERROR: supervisor died immediately, see $LOG" >&2
  tail -20 "$LOG" >&2
  exit 1
fi

setsid nohup "$(dirname "$0")/gewell-metrics-sampler.py" \
  --port "$SERVER_PORT" --interval "${GEWELL_SAMPLE_INTERVAL:-10}" --out "$METRICS_CSV" \
  --gpu "$GPU_ID" \
  >> "$LOG_DIR/gewell-metrics-sampler.log" 2>&1 < /dev/null &
echo $! > "$SAMPLER_PIDFILE"

if [[ "$MODE" == "legacy" ]]; then
  setsid nohup "$(dirname "$0")/gewell-serialize.py" \
    --listen-host "$HOST" --listen-port "$PORT" \
    --upstream-host "$UPSTREAM_HOST" --upstream-port "$UPSTREAM_PORT" --force-greedy \
    >> "$LOG_DIR/gewell-proxy.log" 2>&1 < /dev/null &
  echo $! > "$PROXY_PIDFILE"
  echo "Greedy-forcing proxy PID $(cat "$PROXY_PIDFILE"): $HOST:$PORT -> $UPSTREAM_HOST:$UPSTREAM_PORT"
fi

echo "Started. supervisor PID $(cat "$SUPERVISOR_PIDFILE"), sampler PID $(cat "$SAMPLER_PIDFILE")."
echo "Readiness:  curl -s http://127.0.0.1:$PORT/health"
echo "Follow log: tail -f $LOG"
echo "Stop:       $(dirname "$0")/stop-gewell.sh"
