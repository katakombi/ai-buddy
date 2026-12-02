#!/usr/bin/env bash
# Minimal reproducer for the sm_86 MTP sampling failure in gewell 0.3.0.
#
# Expected on an Ampere card (sm_86): the greedy request succeeds, the sampled
# request fails with
#   "guard batch MTP proposal: no kernel image is available for execution on the device"
# and the server process exits. Same at --mtp-depth 1..5 and with either bf16 or
# fp8 KV storage. Blackwell (sm_120a) is unaffected.
set -uo pipefail

GEWELL_HOME="${GEWELL_HOME:-/home/holu/gewell-0.3.0}"
BUNDLE="${GEWELL_MODEL_DIR:-/home/holu/models/gewell/gemma4-31b-g32}"
ASSISTANT="${GEWELL_ASSISTANT:-/home/holu/models/gewell/gemma4-31b-assistant-w8/model.safetensors}"
GPU="${GEWELL_GPU:-1}"
PORT=8899
LOG=/tmp/gewell-mtp-repro.log

cd "$GEWELL_HOME"
export CUDA_VISIBLE_DEVICES="$GPU"
export CUDA_LAUNCH_BLOCKING=1
export LD_LIBRARY_PATH="$(echo .venv/lib/python*/site-packages/nvidia/cudnn/lib):${LD_LIBRARY_PATH:-}"

./build/gewell serve-http \
  --model-dir "$BUNDLE" \
  --vision "$BUNDLE/vision.safetensors" \
  --assistant "$ASSISTANT" \
  --mtp-depth 5 \
  --kv-local-format fp8 --kv-global-format fp8 \
  --kv-cache-gpu-mib 2048 --max-batch 1 \
  --model gemma-4-31b-g32 --host 127.0.0.1 --port "$PORT" > "$LOG" 2>&1 &
pid=$!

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
        print("%-26s OK   completion_tokens=%s" % (label, body["usage"]["completion_tokens"]))
    except Exception as exc:
        print("%-26s FAIL %s" % (label, getattr(exc, "read", lambda: b"")()[:160].decode()))
PY

kill -TERM "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
echo "--- last server log lines ---"
tail -5 "$LOG"
