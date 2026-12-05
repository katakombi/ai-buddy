#!/usr/bin/env bash
# Run the gewell benchmark and keep a timestamped markdown record plus a GPU snapshot.
set -uo pipefail

BASE_URL="${GEWELL_BASE_URL:-http://127.0.0.1:${GEWELL_PORT:-8889}}"
MODEL="${GEWELL_MODEL_ID:-gemma-4-31b-g32}"
GPU="${GEWELL_GPU:-1}"
PROMPT_TOKENS="${GEWELL_BENCH_PROMPT_TOKENS:-4000}"
MAX_TOKENS="${GEWELL_BENCH_MAX_TOKENS:-256}"
LOG_DIR="${GEWELL_LOG_DIR:-/home/holu/logs}"
STAMP="$(date +%F_%H-%M-%S)"
REPORT="$LOG_DIR/gewell-perf-$STAMP.md"

mkdir -p "$LOG_DIR"

MODE="${GEWELL_MODE:-mtp1}"
case "$MODE" in
  batch)  EFFECTIVE="mtp-depth 0, max-batch ${GEWELL_MAX_BATCH:-2}" ;;
  mtp1)   EFFECTIVE="mtp-depth ${GEWELL_MTP_DEPTH:-5}, max-batch ${GEWELL_MAX_BATCH:-1}" ;;
  legacy) EFFECTIVE="mtp-depth ${GEWELL_MTP_DEPTH:-5}, greedy forced by proxy, max-batch ${GEWELL_MAX_BATCH:-1}" ;;
  *)      EFFECTIVE="mtp-depth ${GEWELL_MTP_DEPTH:-5}, max-batch ${GEWELL_MAX_BATCH:-2}" ;;
esac

{
  echo "# gewell benchmark $STAMP"
  echo
  echo "- endpoint: \`$BASE_URL\`  model: \`$MODEL\`  GPU: $GPU  mode: $MODE ($EFFECTIVE)"
  echo "- kv gpu MiB: ${GEWELL_KV_GPU_MIB:-2048}"
  echo
  echo '```'
  python3 "$(dirname "$0")/gewell-bench.py" \
    --base-url "$BASE_URL" --model "$MODEL" \
    --prompt-tokens "$PROMPT_TOKENS" --max-tokens "$MAX_TOKENS"
  echo '```'
  echo
  echo "## GPU state"
  echo '```'
  nvidia-smi -i "$GPU" --query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw \
    --format=csv,noheader
  echo '```'
  echo
  echo "## Key metrics"
  echo '```'
  curl -s "${BASE_URL}/metrics" | grep -E "^(vllm:(prompt_tokens_total|generation_tokens_total|num_requests_(running|waiting)|time_to_first_token_seconds_(sum|count)|request_time_per_output_token_seconds_(sum|count)|spec_decode_num_(draft|accepted)_tokens_total)|gewell:execution_gpu_seconds_total)"
  echo '```'
} | tee "$REPORT"

echo
echo "report: $REPORT"
