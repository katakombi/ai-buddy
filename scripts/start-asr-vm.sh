#!/usr/bin/env bash
# Start the Parakeet ASR service on the Uberspace VM (diphda) with memory-safe
# settings. The ORT/waitress thread caps keep the int8 sessions inside the
# shared-hosting memory budget; without them the process gets killed during
# model load. Nothing here deletes or modifies existing files.
#
# Usage: ./start-asr.sh [model-name]
#   model-name defaults to parakeet-primeline-de (German fine-tune).
set -euo pipefail

SERVICE_DIR="$HOME/parakeet/parakeet-tdt-0.6b-v3-fastapi-openai"
PYTHON="$HOME/.micromamba/envs/parakeet/bin/python"
LOG_DIR="$HOME/logs"
MODEL="${1:-${PARAKEET_DEFAULT_MODEL:-parakeet-primeline-de}}"

mkdir -p "$LOG_DIR"
cd "$SERVICE_DIR"

export PARAKEET_ORT_INTRA_THREADS=3
export PARAKEET_ORT_INTER_THREADS=1
export PARAKEET_WAITRESS_THREADS=1
export PARAKEET_USE_GPU=false
export PARAKEET_DEFAULT_MODEL="$MODEL"

echo "starting parakeet service with model=$MODEL (log: $LOG_DIR/parakeet.log)"
exec "$PYTHON" server.py >> "$LOG_DIR/parakeet.log" 2>&1