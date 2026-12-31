#!/usr/bin/env bash
# R201 administrative bootstrap for the aibuddy target VM.
# This script never executes sudo, installs packages, reboots, changes network
# configuration, downloads models, or deploys the application stack.

set -u
set -o pipefail

MODE="check"
TARGET_USER="$(id -un)"
HOME_DIR="$HOME"
CUDA_HOME_DEFAULT="/usr/local/cuda-13.1"

usage() {
    printf '%s\n' "Usage: r201-administrative-bootstrap.sh [--check|--dry-run|--apply|--sudo-plan|--help]"
    printf '%s\n' "  --check     Read-only inventory (default)."
    printf '%s\n' "  --dry-run   Read-only inventory; no changes."
    printf '%s\n' "  --apply     Create home directories and ensure the CUDA profile entries."
    printf '%s\n' "              Privileged commands are only printed, never executed."
    printf '%s\n' "  --sudo-plan Print privileged commands for operator review only."
}

say() {
    printf '%s\n' "$*"
}

command_exists() {
    command -v "$1" >/dev/null 2>&1
}

print_package_versions() {
    if ! command_exists dpkg-query; then
        say "dpkg-query: unavailable"
        return 0
    fi
    local package
    for package in \
        build-essential cmake ninja-build patch pkg-config python3-venv \
        libssl-dev libpng-dev libjpeg-dev libavformat-dev libavcodec-dev \
        libavutil-dev libswscale-dev libswresample-dev; do
        if dpkg-query -W -f='${Package}\t${Version}\t${Status}\n' "$package" >/dev/null 2>&1; then
            dpkg-query -W -f='${Package}\t${Version}\t${Status}\n' "$package" 2>/dev/null
        else
            say "package $package: not installed or not visible"
        fi
    done
}

print_cuda_profile_entries() {
    local profile="$HOME_DIR/.profile"
    if [ -f "$profile" ]; then
        grep -E '^(export CUDA_HOME=|export PATH=.*(CUDA_HOME|cuda))' "$profile" 2>/dev/null || true
    else
        say "profile: $profile is absent"
    fi
}

inventory() {
    say "R201 read-only inventory"
    say "user=$(id -un) home=$HOME_DIR"
    say "hostname=$(hostname)"
    say "kernel=$(uname -r)"
    if [ -r /etc/os-release ]; then
        grep -E '^(NAME|VERSION)=' /etc/os-release | tr '\n' ' ' || true
        printf '\n'
    fi
    say "cpu_count=$(getconf _NPROCESSORS_ONLN 2>/dev/null || printf unknown)"
    if command_exists free; then
        free -h | awk '/^Mem:/ {print "ram_total=" $2} /^Swap:/ {print "swap_total=" $2}'
    fi
    df -h "$HOME_DIR" /tmp 2>/dev/null || true
    stat -c 'home_permissions=%a owner=%U:%G' "$HOME_DIR" 2>/dev/null || true
    if [ -w "$HOME_DIR" ]; then
        say "home_writable=yes"
    else
        say "home_writable=no"
    fi

    if command_exists nvidia-smi; then
        nvidia-smi --query-gpu=name,uuid,persistence_mode,power.limit,driver_version \
            --format=csv,noheader 2>/dev/null || true
    else
        say "nvidia-smi: unavailable"
    fi
    if command_exists dkms; then
        dkms status 2>/dev/null || true
    else
        say "dkms: unavailable"
    fi
    if [ -r /proc/cmdline ]; then
        grep -o 'gpu_unlock.targets=[^ ]*' /proc/cmdline 2>/dev/null || true
    fi
    if command_exists lsmod; then
        lsmod 2>/dev/null | grep -E '^gpu_unlock' || true
    fi

    say "CUDA_HOME=${CUDA_HOME:-}"
    print_cuda_profile_entries
    if command_exists nvcc; then
        nvcc --version 2>/dev/null | grep -E 'release|V[0-9]' || true
    elif [ -x "$CUDA_HOME_DEFAULT/bin/nvcc" ]; then
        say "nvcc: not on PATH; checking $CUDA_HOME_DEFAULT/bin/nvcc directly"
        "$CUDA_HOME_DEFAULT/bin/nvcc" --version 2>/dev/null | grep -E 'release|V[0-9]' || true
    else
        say "nvcc: unavailable"
    fi
    if command_exists gcc; then
        gcc --version 2>/dev/null | head -n 1
    fi
    if command_exists cmake; then
        cmake --version 2>/dev/null | head -n 1
    fi
    if command_exists ninja; then
        say "ninja=$(ninja --version 2>/dev/null)"
    fi
    if command_exists ffmpeg; then
        ffmpeg -version 2>/dev/null | head -n 1
    fi
    if command_exists pkg-config; then
        say "pkg-config=$(pkg-config --version 2>/dev/null)"
    fi
    if command_exists python3; then
        python3 --version 2>&1
        python3 -c 'import ensurepip; print("ensurepip=" + ensurepip.version())' 2>/dev/null || true
    fi

    say "Required package versions:"
    print_package_versions

    if command_exists loginctl; then
        loginctl show-user "$TARGET_USER" -p Linger --no-pager 2>/dev/null || true
    fi
    if command_exists systemctl; then
        systemctl is-enabled gpu-powerlimit.service 2>/dev/null || true
        systemctl is-active gpu-powerlimit.service 2>/dev/null || true
    fi
    say "LVM detail note: pvs, vgs, and lvs require sudo; they are not run by this script."
    return 0
}

ensure_cuda_profile() {
    local profile="$HOME_DIR/.profile"
    local marker="# R201 CUDA environment"
    local cuda_line="export CUDA_HOME=$CUDA_HOME_DEFAULT"
    local path_line='export PATH="$CUDA_HOME/bin:$PATH"'

    if [ -f "$profile" ] && grep -Fq "$marker" "$profile" 2>/dev/null; then
        if grep -Fq "$cuda_line" "$profile" && grep -Fq "$path_line" "$profile"; then
            say "CUDA profile marker already present and correct"
            return 0
        fi
        say "CUDA profile marker present with different values; manual review required"
        return 1
    fi
    if [ -f "$profile" ] && grep -Fq "$cuda_line" "$profile" && grep -Fq "$path_line" "$profile"; then
        say "Existing CUDA profile entries are sufficient"
        return 0
    fi

    {
        printf '\n%s\n%s\n%s\n' "$marker" "$cuda_line" "$path_line"
    } >>"$profile"
    say "Appended R201 CUDA profile entries"
}

apply_unprivileged() {
    local directory
    umask 027
    for directory in models src build venvs logs; do
        if ! mkdir -p "$HOME_DIR/$directory"; then
            say "Could not create $HOME_DIR/$directory"
            return 1
        fi
    done
    ensure_cuda_profile || return 1
    say "Unprivileged home layout is ready; no sudo or package operation was performed."
    return 0
}

print_sudo_plan() {
    cat <<'PLAN'
R201 privileged command plan: print only; do not execute from this script.

Optional read-only LVM inventory for the operator:
  sudo pvs
  sudo vgs
  sudo lvs

GPU power limit and persistence mode:
  sudo nvidia-smi -pm 1
  sudo nvidia-smi -pl 250

Persistent user login session:
  sudo loginctl enable-linger holu

Optional root-controlled unit; review and approve before installation:
  sudo tee /etc/systemd/system/gpu-powerlimit.service >/dev/null <<'UNIT'
[Unit]
Description=AI-Buddy GPU power limit and persistence mode (R201)
After=nvidia-persistenced.service
Wants=nvidia-persistenced.service
ConditionPathExists=/dev/nvidia0

[Service]
Type=oneshot
ExecStart=/usr/bin/nvidia-smi -pm 1
ExecStart=/usr/bin/nvidia-smi -pl 250
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
UNIT
  sudo systemctl daemon-reload
  sudo systemctl enable --now gpu-powerlimit.service

No package installation, reboot, network change, or application deployment is
performed by this script. Any package installation requires separate approval.
PLAN
}

while [ "$#" -gt 0 ]; do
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
        --sudo-plan)
            MODE="sudo-plan"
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
    check|dry-run)
        if [ "$MODE" = "dry-run" ]; then
            say "Dry-run mode: no changes will be made."
        fi
        inventory
        ;;
    apply)
        apply_unprivileged || exit 1
        print_sudo_plan
        ;;
    sudo-plan)
        print_sudo_plan
        ;;
esac

exit 0
