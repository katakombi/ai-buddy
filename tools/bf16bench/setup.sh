#!/usr/bin/env bash
# One-time setup for the bf16 microbenchmark on gpu25.
# Creates ~/bf16bench/.venv (Python 3.12) and installs the CUDA 12.6 torch
# wheel into it. Idempotent: re-running only reinstalls when torch is missing.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="$DIR/.venv"

if [[ ! -x "$VENV/bin/python" ]]; then
  echo "creating venv at $VENV"
  python3.12 -m venv "$VENV"
fi

if ! "$VENV/bin/python" -c "import torch" 2>/dev/null; then
  echo "installing torch (cu126 wheel, a few GB download)"
  "$VENV/bin/pip" install --upgrade pip
  "$VENV/bin/pip" install torch --index-url https://download.pytorch.org/whl/cu126
fi

"$VENV/bin/python" - <<'EOF'
import torch
print("torch", torch.__version__, "cuda", torch.version.cuda)
print("devices:", torch.cuda.device_count())
for i in range(torch.cuda.device_count()):
    print(f"  gpu{i}: {torch.cuda.get_device_name(i)}")
EOF
echo "setup done; run: $VENV/bin/python $DIR/bench.py --gpu 0"