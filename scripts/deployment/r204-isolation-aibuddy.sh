#!/usr/bin/env bash
# R204 aibuddy nftables isolation preparation.
#
# This script prepares the AI-Buddy interface isolation ruleset for aibuddy.
# It is secret-free and never executes sudo. Privileged installation steps are
# only printed by --sudo-commands. The ruleset protects TCP 8886, 5092 and 8188
# so they are reachable only over aibuddy_backend from the gateway hub
# 10.78.0.1. Loopback remains allowed and there is no default deny.
#
# Modes:
#   --check           read-only state check (default)
#   --sudo-commands   print exact privileged commands for the operator
#
# Optional:
#   REPO_DIR          AI-Buddy repository root
#                     (default: /home/holu/src/ai-buddy-repo)
set -euo pipefail

MODE=check
REPO_DIR="${REPO_DIR:-/home/holu/src/ai-buddy-repo}"
ISO_DIR="$REPO_DIR/adapter/deploy/isolation"
NFT_FILE="$ISO_DIR/aibuddy-isolation.nft"
APPLY_FILE="$ISO_DIR/aibuddy-isolation-apply"
SERVICE_FILE="$ISO_DIR/aibuddy-isolation.service"

usage() {
  sed -n '1,20p' "$0"
}

require_file() {
  [[ -f "$1" ]] || {
    echo "missing required file: $1" >&2
    exit 1
  }
}

check() {
  echo "mode: $MODE"
  echo "repo_dir: $REPO_DIR"
  require_file "$NFT_FILE"
  require_file "$APPLY_FILE"
  require_file "$SERVICE_FILE"
  echo "isolation_files: present"
  for port in 8886 5092 8188; do
    grep -qF "tcp dport $port" "$NFT_FILE" || {
      echo "ruleset missing TCP $port" >&2
      exit 1
    }
  done
  grep -qF 'meta iifname "lo" accept' "$NFT_FILE" || {
    echo "ruleset missing loopback accept" >&2
    exit 1
  }
  grep -qF '10.78.0.1' "$NFT_FILE" || {
    echo "ruleset missing gateway hub source" >&2
    exit 1
  }
  grep -qF 'table inet aibuddy_isolation' "$NFT_FILE" || {
    echo "ruleset missing inet table" >&2
    exit 1
  }
  echo "ruleset_ports: 8886 5092 8188"
  echo "ipv6: inet family rules apply to IPv4 and IPv6; backend interface is IPv4-only"
  echo "atomic: apply script installs delete+create as one nft transaction"
}

sudo_commands() {
  cat <<EOF
# R204 privileged isolation steps for aibuddy. Execute only after operator
# approval. These commands install the versioned isolation ruleset and do not
# touch foreign firewall tables or global rules.

# 1. Install the versioned artifacts.
sudo install -m 0644 -o root -g root $NFT_FILE /etc/aibuddy-isolation.nft
sudo install -m 0755 -o root -g root $APPLY_FILE /usr/local/sbin/aibuddy-isolation-apply
sudo install -m 0644 -o root -g root $SERVICE_FILE /etc/systemd/system/aibuddy-isolation.service

# 2. Enable the system unit. The apply script installs the rules atomically
# and sets /run/aibuddy-isolation.active only after signature verification.
sudo systemctl daemon-reload
sudo systemctl enable --now aibuddy-isolation.service

# 3. Verify rules, marker and counters without exposing secrets.
sudo systemctl is-active aibuddy-isolation.service
test -e /run/aibuddy-isolation.active && echo isolation_marker_present
sudo nft list table inet aibuddy_isolation
sudo nft list chain inet aibuddy_isolation input

# 4. Rollback if needed: stopping the unit removes only the marker and keeps
# the protection rules active.
sudo systemctl stop aibuddy-isolation.service
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) MODE=check; shift ;;
    --sudo-commands) MODE=sudo-commands; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 1 ;;
  esac
done

case "$MODE" in
  check) check ;;
  sudo-commands) sudo_commands ;;
  *) usage; exit 1 ;;
esac