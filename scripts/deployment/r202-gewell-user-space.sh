#!/usr/bin/env bash
# R202 reproducible user-space gewell installation for the aibuddy VM.
# This script never invokes sudo, installs system packages, changes drivers,
# changes the kernel or gpu_unlock, reboots, or performs a production cutover.

set -euo pipefail

if (( EUID == 0 )); then
    printf '%s\n' 'ERROR: run this script as holu without sudo' >&2
    exit 1
fi

MODE="check"
HOME_DIR="${HOME:?HOME must be set}"
SRC_ROOT="$HOME_DIR/src"
BUILD_ROOT="$HOME_DIR/build"
VENV_ROOT="$HOME_DIR/venvs"
MODEL_ROOT="$HOME_DIR/models/gewell"
LOG_ROOT="$HOME_DIR/logs/r202-install"
REPO_SRC="$SRC_ROOT/ai-buddy-repo"
ENGINE_SRC="$SRC_ROOT/gewell"
UPSTREAM_SRC="$SRC_ROOT/gewell-upstream-305b28c"
BUILD_DIR="$BUILD_ROOT/gewell"
VENV_DIR="$VENV_ROOT/gewell"
START_SCRIPT="$SRC_ROOT/start-gewell.sh"
UNIT_FILE="$HOME_DIR/.config/systemd/user/gewell.service"
MANIFEST_OUT="$MODEL_ROOT/r202-manifest.json"
CUDA_HOME="${R202_CUDA_HOME:-/usr/local/cuda-13.5}"
JOBS="${R202_JOBS:-4}"

REPO_URL="https://github.com/katakombi/ai-buddy.git"
REPO_COMMIT="e1f2af658c49950fcd9c036def67613f3cd9867b"
UPSTREAM_URL="https://github.com/leDissolution/gewell.git"
UPSTREAM_COMMIT="305b28caf7c54c0161c7f5730de3c0f43e32081f"
EXPECTED_CMAKE_SHA256="679cf8f1c154f2ee164ce39470f2cd75adc011314f4f5b9b4c33e3036da04350"
G32_REPO="LeDissolution/Gemma-4-31B-it-Gewell_G32"
G32_REV="20e3cbde5656556cdc36a9506a7e64abc145df6a"
ASSISTANT_REPO="LeDissolution/Gemma-4-31B-it-assistant-Gewell_W8"
ASSISTANT_REV="853a605c0cf4bc4cef1711b439cced9920be4704"
G32_PAYLOAD_SHA256="a3503349ddf9597444ab9d8a1bcef385d010a57bd76e679133f3768fcd6d960d"
MIN_FREE_BYTES=$((30 * 1024 * 1024 * 1024))

usage() {
    printf '%s\n' 'Usage: r202-gewell-user-space.sh [--check|--dry-run|--apply|--start-service|--verify|--help]'
    printf '%s\n' '  --check         Read-only inventory and validation (default).'
    printf '%s\n' '  --dry-run       Print the installation plan without changes.'
    printf '%s\n' '  --apply         Install missing user-space dependencies, sources, models, build and unit.'
    printf '%s\n' '  --start-service Enable and start the user service, then check loopback health.'
    printf '%s\n' '  --verify        Run model inspect/verify and a read-only health check.'
    printf '%s\n' 'Environment: R202_CUDA_HOME (default /usr/local/cuda-13.5), R202_JOBS (default 4).'
    printf '%s\n' 'Optional: GEWELL_GPU_UUID selects a specific RTX 3090 UUID.'
}

say() {
    printf '%s\n' "$*"
}

fail() {
    printf 'ERROR: %s\n' "$*" >&2
    return 1
}

require_tools() {
    local tool
    for tool in "$@"; do
        if ! command -v "$tool" >/dev/null 2>&1; then
            fail "required tool is missing: $tool"
            return 1
        fi
    done
}

check_free_space() {
    local available
    available="$(df -B1 --output=avail "$HOME_DIR" | tail -n 1 | tr -dc '0-9')"
    if (( available < MIN_FREE_BYTES )); then
        fail "insufficient free space: ${available} bytes available, ${MIN_FREE_BYTES} bytes required"
        return 1
    fi
    say "free_space_bytes=$available"
}

ensure_git_commit() {
    local url="$1"
    local commit="$2"
    local destination="$3"
    local actual
    if [[ -d "$destination/.git" ]]; then
        actual="$(git -C "$destination" rev-parse HEAD)"
        if [[ "$actual" != "$commit" ]]; then
            fail "$destination has commit $actual instead of pinned $commit"
            return 1
        fi
        say "pinned checkout present: $destination"
        return 0
    fi
    if [[ -e "$destination" ]]; then
        fail "$destination exists but is not a git checkout"
        return 1
    fi
    mkdir -p "$destination"
    git -C "$destination" init -q
    git -C "$destination" remote add origin "$url"
    git -C "$destination" fetch -q --depth 1 origin "$commit"
    git -C "$destination" checkout -q --detach FETCH_HEAD
    say "pinned checkout created: $destination"
}

copy_missing_files() {
    local source_root="$1"
    local destination_root="$2"
    local mode="${3:-all}"
    local file
    local relative
    while IFS= read -r -d '' file; do
        relative="${file#./}"
        if [[ "$mode" == "upstream" && ( "$relative" == .git/* || "$relative" == "CMakeLists.txt" ) ]]; then
            continue
        fi
        if [[ ! -e "$destination_root/$relative" ]]; then
            mkdir -p "$(dirname "$destination_root/$relative")"
            cp -p "$source_root/$relative" "$destination_root/$relative"
        fi
    done < <(cd "$source_root" && find . -type f -print0)
}

ensure_engine_source() {
    local stage
    local actual
    ensure_git_commit "$REPO_URL" "$REPO_COMMIT" "$REPO_SRC"
    ensure_git_commit "$UPSTREAM_URL" "$UPSTREAM_COMMIT" "$UPSTREAM_SRC"
    mkdir -p "$ENGINE_SRC"
    stage="$(mktemp -d "$SRC_ROOT/.r202-export.XXXXXX")"
    git -C "$REPO_SRC" archive "$REPO_COMMIT" engine | tar -x -C "$stage" --strip-components=1
    copy_missing_files "$stage" "$ENGINE_SRC" all
    rm -r -- "$stage"
    copy_missing_files "$UPSTREAM_SRC" "$ENGINE_SRC" upstream
    actual="$(sha256sum "$ENGINE_SRC/CMakeLists.txt" | awk '{print $1}')"
    if [[ "$actual" != "$EXPECTED_CMAKE_SHA256" ]]; then
        fail "engine CMakeLists.txt hash mismatch: $actual"
        return 1
    fi
    say "engine source ready; existing files preserved and missing files filled from pinned upstream"
}

ensure_venv() {
    if [[ ! -x "$VENV_DIR/bin/python" ]]; then
        python3 -m venv "$VENV_DIR"
    fi
    if ! "$VENV_DIR/bin/python" -m pip --version >/dev/null 2>&1; then
        "$VENV_DIR/bin/python" -m ensurepip --upgrade
    fi
    cat >"$VENV_DIR/requirements-r202.txt" <<'REQUIREMENTS'
PyYAML==6.0.5
anyio==4.17.0
click==8.5.1
filelock==4.7.0
fsspec==2026.9.0
h11==0.16.0
hf-xet==1.8.2
httpcore2==2.18.4
httpx2==2.18.4
huggingface_hub==2.9.0
idna==3.22
nvidia-cublas==13.5.1.27
nvidia-cuda-nvrtc==13.5.79
nvidia-cudnn-cu13==9.29.0.40
packaging==26.4
tqdm==4.70.2
truststore==0.10.5
typing_extensions==4.16.0
REQUIREMENTS
    "$VENV_DIR/bin/python" -m pip install --no-deps -r "$VENV_DIR/requirements-r202.txt"
    "$VENV_DIR/bin/python" -m pip check
    "$VENV_DIR/bin/python" -m pip freeze | sort >"$VENV_DIR/requirements-freeze.txt"
    say "user-space dependencies ready: $VENV_DIR"
}

check_size() {
    local path="$1"
    local expected="$2"
    local actual
    actual="$(stat -c '%s' "$path")"
    if [[ "$actual" != "$expected" ]]; then
        fail "size mismatch for $path: $actual instead of $expected"
        return 1
    fi
}

download_models() {
    local g32_dir="$MODEL_ROOT/gemma4-31b-g32"
    local assistant_dir="$MODEL_ROOT/gemma4-31b-assistant-w8"
    if [[ ! -f "$g32_dir/weights.gwt" || ! -f "$g32_dir/vision.safetensors" || ! -f "$g32_dir/tokenizer.json" || ! -f "$g32_dir/manifest.json" ]]; then
        mkdir -p "$g32_dir"
        if "$VENV_DIR/bin/python" -c 'import hf_transfer' >/dev/null 2>&1; then
            export HF_HUB_ENABLE_HF_TRANSFER=1
        else
            export HF_HUB_ENABLE_HF_TRANSFER=0
        fi
        "$VENV_DIR/bin/hf" download "$G32_REPO" weights.gwt vision.safetensors tokenizer.json manifest.json \
            --revision "$G32_REV" --local-dir "$g32_dir"
    else
        say "G32 model files already present; download skipped"
    fi
    if [[ ! -f "$assistant_dir/model.safetensors" || ! -f "$assistant_dir/tokenizer.json" ]]; then
        mkdir -p "$assistant_dir"
        "$VENV_DIR/bin/hf" download "$ASSISTANT_REPO" --revision "$ASSISTANT_REV" --local-dir "$assistant_dir"
    else
        say "assistant model files already present; download skipped"
    fi
    check_size "$g32_dir/weights.gwt" 20231729152
    check_size "$g32_dir/vision.safetensors" 603492576
    check_size "$g32_dir/tokenizer.json" 32169626
    check_size "$g32_dir/manifest.json" 2018
    check_size "$assistant_dir/model.safetensors" 482084088
    check_size "$assistant_dir/tokenizer.json" 32169440
    say "model sizes match the pinned revisions"
}

patch_start_script() {
    if [[ ! -f "$START_SCRIPT" ]]; then
        cp "$REPO_SRC/proxy/start-gewell.sh" "$START_SCRIPT"
    fi
    python3 - "$START_SCRIPT" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
old_bin = 'GEWELL_BIN="$GEWELL_HOME/build/gewell"'
new_bin = 'GEWELL_BIN="${GEWELL_BIN:-$GEWELL_HOME/build/gewell}"'
old_gpu = 'GPU_ID="${GEWELL_GPU:-1}"'
new_gpu = old_gpu + '''
if [[ -n "${GEWELL_GPU_UUID:-}" ]]; then
  GPU_ID="$(nvidia-smi --query-gpu=index,uuid --format=csv,noheader | awk -F', ' -v uuid="$GEWELL_GPU_UUID" '$2 == uuid {print $1; exit}')"
  if [[ -z "$GPU_ID" ]]; then
    echo "ERROR: GPU UUID not found: $GEWELL_GPU_UUID" >&2
    exit 1
  fi
fi'''
if new_bin not in text:
    if old_bin in text:
        text = text.replace(old_bin, new_bin, 1)
    else:
        raise SystemExit("unexpected GEWELL_BIN assignment")
if new_gpu not in text:
    if old_gpu in text:
        text = text.replace(old_gpu, new_gpu, 1)
    else:
        raise SystemExit("unexpected GPU_ID assignment")
path.write_text(text, encoding="utf-8")
PY
    chmod 750 "$START_SCRIPT"
    bash -n "$START_SCRIPT"
    say "start script ready: $START_SCRIPT"
}

detect_gpu_uuid() {
    local uuid
    uuid="$(nvidia-smi --query-gpu=name,uuid --format=csv,noheader 2>/dev/null | awk -F', ' '$1 ~ /RTX 3090/ {print $2; exit}')"
    if [[ -z "$uuid" ]]; then
        fail "no RTX 3090 UUID found; set GEWELL_GPU_UUID explicitly"
        return 1
    fi
    printf '%s\n' "$uuid"
}

write_unit() {
    local gpu_uuid
    local python_lib
    if [[ -n "${GEWELL_GPU_UUID:-}" ]]; then
        gpu_uuid="$GEWELL_GPU_UUID"
    else
        gpu_uuid="$(detect_gpu_uuid)"
    fi
    python_lib="$("$VENV_DIR/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
    mkdir -p "$(dirname "$UNIT_FILE")"
    cat >"$UNIT_FILE" <<UNIT
[Unit]
Description=AIBuddy gewell engine (gemma-4-31b-g32 on RTX 3090, loopback 8889)

[Service]
Type=simple
Environment=GEWELL_HOME=$ENGINE_SRC
Environment=GEWELL_BIN=$BUILD_DIR/gewell
Environment=GEWELL_VENV=$VENV_DIR
Environment=GEWELL_MODEL_DIR=$MODEL_ROOT/gemma4-31b-g32
Environment=GEWELL_VISION=$MODEL_ROOT/gemma4-31b-g32/vision.safetensors
Environment=GEWELL_ASSISTANT=$MODEL_ROOT/gemma4-31b-assistant-w8/model.safetensors
Environment=GEWELL_GPU_UUID=$gpu_uuid
Environment=GEWELL_HOST=127.0.0.1
Environment=GEWELL_PORT=8889
Environment=GEWELL_KV_GPU_MIB=3072
Environment=GEWELL_KV_CPU_MIB=8192
Environment=GEWELL_MAX_BATCH=2
Environment=GEWELL_MTP_DEPTH=5
Environment=GEWELL_MODE=mtp
Environment=GEWELL_MODEL_ID=gemma-4-31b-g32
Environment=CUDA_HOME=$CUDA_HOME
Environment=PATH=$CUDA_HOME/bin:/usr/local/bin:/usr/bin:/bin
Environment=LD_LIBRARY_PATH=$python_lib/nvidia/cudnn/lib:$CUDA_HOME/targets/x86_64-linux/lib
ExecStart=$START_SCRIPT --supervise
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
UNIT
    chmod 644 "$UNIT_FILE"
    systemctl --user daemon-reload
    say "user unit ready: $UNIT_FILE"
}

write_manifest() {
    if [[ -f "$MANIFEST_OUT" ]]; then
        say "model manifest already present: $MANIFEST_OUT"
        return 0
    fi
    python3 - "$MODEL_ROOT" "$MANIFEST_OUT" "$REPO_COMMIT" "$UPSTREAM_COMMIT" <<'PY'
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

model_root = Path(sys.argv[1])
out = Path(sys.argv[2])
repo_commit = sys.argv[3]
upstream_commit = sys.argv[4]
models = [
    {
        "local_dir": str(model_root / "gemma4-31b-g32"),
        "repo": "LeDissolution/Gemma-4-31B-it-Gewell_G32",
        "revision": "20e3cbde5656556cdc36a9506a7e64abc145df6a",
        "files": ["weights.gwt", "manifest.json", "tokenizer.json", "vision.safetensors"],
        "reference_payload_sha256": "a3503349ddf9597444ab9d8a1bcef385d010a57bd76e679133f3768fcd6d960d",
    },
    {
        "local_dir": str(model_root / "gemma4-31b-assistant-w8"),
        "repo": "LeDissolution/Gemma-4-31B-it-assistant-Gewell_W8",
        "revision": "853a605c0cf4bc4cef1711b439cced9920be4704",
        "files": ["model.safetensors", "tokenizer.json", "config.json", "generation_config.json", "tokenizer_config.json", "README.md", ".gitattributes"],
    },
]
result = []
for model in models:
    files = []
    for name in model["files"]:
        path = Path(model["local_dir"]) / name
        if not path.is_file():
            continue
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                digest.update(block)
        files.append({"path": name, "size_bytes": path.stat().st_size, "sha256": digest.hexdigest()})
    item = {key: value for key, value in model.items() if key != "files"}
    item["files"] = files
    result.append(item)
document = {
    "schema_version": 1,
    "created_at": datetime.now(timezone.utc).isoformat(),
    "source": {
        "repository": "https://github.com/katakombi/ai-buddy",
        "branch": "develop",
        "head": repo_commit,
        "upstream_completion_commit": upstream_commit,
        "copy_policy": "existing repository files preserved; missing files supplied from the pinned upstream commit",
    },
    "models": result,
    "notes": "File SHA256 values are file-level hashes; the G32 payload SHA256 is the full payload hash reported by gewell verify.",
}
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(document, indent=2), encoding="utf-8")
PY
    say "model manifest written: $MANIFEST_OUT"
}

check_inventory() {
    say "R202 read-only inventory"
    say "user=$(id -un) home=$HOME_DIR"
    require_tools git cmake ninja python3 nvidia-smi || true
    if [[ -x "$CUDA_HOME/bin/nvcc" ]]; then
        "$CUDA_HOME/bin/nvcc" --version | grep -E 'release|V[0-9]' || true
    else
        say "CUDA compiler pending: $CUDA_HOME/bin/nvcc"
    fi
    nvidia-smi --query-gpu=name,uuid,memory.used,power.limit,persistence_mode --format=csv,noheader || true
    df -h "$HOME_DIR"
    for path in "$ENGINE_SRC" "$BUILD_DIR/gewell" "$VENV_DIR" "$MODEL_ROOT" "$START_SCRIPT" "$UNIT_FILE"; do
        if [[ -e "$path" ]]; then
            say "present: $path"
        else
            say "pending: $path"
        fi
    done
    if [[ -f "$START_SCRIPT" ]]; then
        bash -n "$START_SCRIPT" || true
    fi
    if [[ -f "$UNIT_FILE" ]]; then
        systemd-analyze --user verify "$UNIT_FILE" || true
        systemctl --user is-active gewell.service || true
        systemctl --user is-enabled gewell.service || true
    fi
}

apply_install() {
    local python_lib
    local cuda_version
    require_tools git cmake ninja python3 nvidia-smi
    if [[ ! -x "$CUDA_HOME/bin/nvcc" ]]; then
        fail "CUDA compiler is missing: $CUDA_HOME/bin/nvcc"
        return 1
    fi
    cuda_version="$("$CUDA_HOME/bin/nvcc" --version | grep -o 'release [0-9.]*' | awk '{print $2}')"
    if [[ "$cuda_version" != "13.5" ]]; then
        fail "unexpected CUDA toolchain: $cuda_version; operator decision required"
        return 1
    fi
    check_free_space
    mkdir -p "$SRC_ROOT" "$BUILD_ROOT" "$VENV_ROOT" "$MODEL_ROOT" "$LOG_ROOT"
    ensure_venv
    python_lib="$("$VENV_DIR/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
    ensure_engine_source
    if [[ -x "$BUILD_DIR/gewell" ]]; then
        say "existing gewell binary retained: $BUILD_DIR/gewell"
    else
        cmake -S "$ENGINE_SRC" -B "$BUILD_DIR" -G Ninja \
            -DCMAKE_BUILD_TYPE=Release \
            -DCMAKE_CUDA_COMPILER="$CUDA_HOME/bin/nvcc" \
            -DCMAKE_CUDA_HOST_COMPILER=/usr/bin/g++ \
            -DCUDNN_ROOT="$python_lib/nvidia/cudnn" \
            -DGEWELL_ENABLE_CUDA=ON -DBUILD_TESTING=OFF -DGEWELL_BUILD_DIAGNOSTICS=OFF
        cmake --build "$BUILD_DIR" --target gewell --parallel "$JOBS"
    fi
    download_models
    patch_start_script
    write_unit
    write_manifest
    say "R202 user-space installation complete; no service start was requested"
}

start_service() {
    if [[ ! -x "$BUILD_DIR/gewell" || ! -f "$UNIT_FILE" ]]; then
        fail "run --apply before --start-service"
        return 1
    fi
    env -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY systemctl --user enable --now gewell.service
    curl -fsS --retry 60 --retry-delay 2 --retry-connrefused --max-time 2 http://127.0.0.1:8889/health
    env -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY systemctl --user is-active gewell.service
    env -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY systemctl --user is-enabled gewell.service
}

verify_models() {
    if [[ ! -x "$BUILD_DIR/gewell" ]]; then
        fail "gewell binary is missing"
        return 1
    fi
    "$BUILD_DIR/gewell" inspect "$MODEL_ROOT/gemma4-31b-g32/weights.gwt"
    local output
    output="$("$BUILD_DIR/gewell" verify "$MODEL_ROOT/gemma4-31b-g32/weights.gwt" 2>&1)"
    printf '%s\n' "$output"
    if ! grep -Fq "$G32_PAYLOAD_SHA256" <<<"$output"; then
        fail "payload SHA256 mismatch"
        return 1
    fi
    curl -fsS http://127.0.0.1:8889/health
}

print_plan() {
    say "R202 dry-run plan; no changes will be made"
    say "1. Check free space and create user-space directories"
    say "2. Ensure the pinned Python venv and requirements"
    say "3. Export pinned repository engine and fill missing files from pinned upstream"
    say "4. Configure and build only if the binary is absent"
    say "5. Download missing models at pinned revisions"
    say "6. Install the adapted start script and user unit"
    say "7. Write the model manifest if absent"
    say "Use --start-service separately for an explicit service start"
}

while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --check)
            MODE="check"
            shift
            ;;
        --dry-run)
            MODE="dry-run"
            shift
            ;;
        --apply)
            MODE="apply"
            shift
            ;;
        --start-service)
            MODE="start-service"
            shift
            ;;
        --verify)
            MODE="verify"
            shift
            ;;
        --help|-h)
            usage
            exit 0
            ;;
        *)
            usage
            exit 2
            ;;
    esac
done

case "$MODE" in
    check)
        check_inventory
        ;;
    dry-run)
        print_plan
        ;;
    apply)
        apply_install
        ;;
    start-service)
        start_service
        ;;
    verify)
        verify_models
        ;;
esac
