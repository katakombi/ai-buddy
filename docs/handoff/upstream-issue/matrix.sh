#!/usr/bin/env bash
# Reproduction matrix for the sm_86 MTP sampling failure in gewell 0.3.0.
#
# Each configuration starts a fresh server on 127.0.0.1:8899, sends one greedy
# request and one sampled request, then shuts the server down again. Output is
# written to stdout; keep it as evidence:  ./matrix.sh 2>&1 | tee matrix.log
set -uo pipefail

GEWELL_HOME="${GEWELL_HOME:-/home/holu/gewell-0.3.0}"
BUNDLE="${GEWELL_MODEL_DIR:-/home/holu/models/gewell/gemma4-31b-g32}"
ASSISTANT="${GEWELL_ASSISTANT:-/home/holu/models/gewell/gemma4-31b-assistant-w8/model.safetensors}"
GPU="${GEWELL_GPU:-1}"
KV_MIB="${GEWELL_KV_GPU_MIB:-1024}"
PORT=8899

cd "$GEWELL_HOME"
export CUDA_VISIBLE_DEVICES="$GPU" CUDA_LAUNCH_BLOCKING=1
export LD_LIBRARY_PATH="$(echo .venv/lib/python*/site-packages/nvidia/cudnn/lib):${LD_LIBRARY_PATH:-}"

run_case() {
  local label="$1" depth="$2" kv="$3"
  echo
  echo "=== $label (mtp-depth=$depth kv=$kv) ==="
  ./build/gewell serve-http \
    --model-dir "$BUNDLE" --vision "$BUNDLE/vision.safetensors" --assistant "$ASSISTANT" \
    --mtp-depth "$depth" --kv-local-format "$kv" --kv-global-format "$kv" \
    --kv-cache-gpu-mib "$KV_MIB" --max-batch 1 \
    --model gemma-4-31b-g32 --host 127.0.0.1 --port "$PORT" > "/tmp/gewell-case.log" 2>&1 &
  local pid=$!
  for _ in $(seq 1 90); do curl -sf "http://127.0.0.1:$PORT/health" >/dev/null && break; sleep 1; done
  python3 - "$PORT" <<'PY'
import json, sys, urllib.request
port = int(sys.argv[1])
url = "http://127.0.0.1:%d/v1/chat/completions" % port
for label, temperature in (("greedy temperature=0", 0), ("sampled temperature=0.6", 0.6)):
    payload = {"model": "gemma-4-31b-g32", "temperature": temperature, "max_tokens": 40,
               "messages": [{"role": "user", "content": "What does a GPU do? One sentence."}]}
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        body = json.load(urllib.request.urlopen(request, timeout=180))
        print("  %-24s OK   completion_tokens=%s" % (label, body["usage"]["completion_tokens"]))
    except Exception as exc:
        print("  %-24s FAIL %s" % (label, getattr(exc, "read", lambda: b"")()[:150].decode()))
PY
  grep -i "guard\|no kernel image" "/tmp/gewell-case.log" | tail -2 | sed 's/^/  log: /'
  kill -TERM "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; sleep 2
}

run_case "A default MTP, fp8 KV"        5 fp8
run_case "B MTP depth 1, fp8 KV"        1 fp8
run_case "C MTP depth 2, fp8 KV"        2 fp8
run_case "D MTP depth 3, fp8 KV"        3 fp8
run_case "E default MTP, bf16 KV"       5 bf16
run_case "F no MTP (control)"           0 fp8
