#!/usr/bin/env bash
# R204 aibuddy WireGuard enrollment preparation.
#
# This script prepares the aibuddy backend WireGuard peer without starting it.
# It is secret-free: the private key is written to a 0600 file and never
# printed. Privileged installation steps are only printed by --sudo-commands;
# the script never invokes sudo itself.
#
# Modes:
#   --check           read-only state check (default)
#   --prepare         create or verify the home keypair and wg-quick config
#   --sudo-commands   print exact privileged commands for the operator
#
# Required environment for --prepare when the config is missing:
#   WG_HUB_PUBLIC_KEY  Flint 2 aibuddy_backend interface public key
# Optional:
#   WG_HOME            preparation directory (default: $HOME/r204-wireguard)
#   WG_ADDRESS         backend address (default: 10.78.0.11/24)
#   WG_LISTEN_PORT     local UDP port (default: 51822)
#   WG_HUB_ENDPOINT    hub endpoint (default: 192.168.0.76:51821)
#   WG_HUB_ALLOWED     hub AllowedIPs (default: 10.78.0.1/32)
set -euo pipefail

MODE=check
WG_HOME="${WG_HOME:-$HOME/r204-wireguard}"
WG_IFACE=aibuddy_backend
WG_ADDRESS="${WG_ADDRESS:-10.78.0.11/24}"
WG_LISTEN_PORT="${WG_LISTEN_PORT:-51822}"
WG_HUB_PUBLIC_KEY="${WG_HUB_PUBLIC_KEY:-}"
WG_HUB_ENDPOINT="${WG_HUB_ENDPOINT:-192.168.0.76:51821}"
WG_HUB_ALLOWED="${WG_HUB_ALLOWED:-10.78.0.1/32}"

KEY_FILE="$WG_HOME/${WG_IFACE}.key"
PUB_FILE="$WG_HOME/${WG_IFACE}.pub"
CONF_FILE="$WG_HOME/${WG_IFACE}.conf"

usage() {
  sed -n '1,24p' "$0"
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "missing required command: $1" >&2
    exit 1
  }
}

generate_keypair() {
  # Generate an independent X25519 keypair without printing private material.
  if command -v wg >/dev/null 2>&1; then
    wg genkey > "$KEY_FILE"
    wg pubkey < "$KEY_FILE" > "$PUB_FILE"
  else
    python3 - "$KEY_FILE" "$PUB_FILE" <<'PY'
import base64
import os
import sys
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

key_path, pub_path = sys.argv[1], sys.argv[2]
private = X25519PrivateKey.generate()
private_raw = private.private_bytes(
    encoding=serialization.Encoding.Raw,
    format=serialization.PrivateFormat.Raw,
    encryption_algorithm=serialization.NoEncryption(),
)
public_raw = private.public_key().public_bytes(
    encoding=serialization.Encoding.Raw,
    format=serialization.PublicFormat.Raw,
)
with open(key_path, "w", encoding="utf-8") as fh:
    fh.write(base64.b64encode(private_raw).decode() + "\n")
with open(pub_path, "w", encoding="utf-8") as fh:
    fh.write(base64.b64encode(public_raw).decode() + "\n")
PY
  fi
  chmod 600 "$KEY_FILE"
  chmod 644 "$PUB_FILE"
}

write_config() {
  # Write the wg-quick config from the existing key file. The private key is
  # read inside Python and never exposed through shell variables or argv.
  require_cmd python3
  WG_HUB_PUBLIC_KEY="$WG_HUB_PUBLIC_KEY" \
  WG_HUB_ENDPOINT="$WG_HUB_ENDPOINT" \
  WG_HUB_ALLOWED="$WG_HUB_ALLOWED" \
  WG_ADDRESS="$WG_ADDRESS" \
  WG_LISTEN_PORT="$WG_LISTEN_PORT" \
  KEY_FILE="$KEY_FILE" \
  CONF_FILE="$CONF_FILE" \
  python3 <<'PY'
import os
from pathlib import Path

key_file = Path(os.environ["KEY_FILE"])
conf_file = Path(os.environ["CONF_FILE"])
private_key = key_file.read_text(encoding="utf-8").strip()
config = f"""# AI-Buddy backend WireGuard peer for aibuddy (R204).
# Hub: Flint 2. No default route: AllowedIPs limited to the hub address.
[Interface]
Address = {os.environ["WG_ADDRESS"]}
ListenPort = {os.environ["WG_LISTEN_PORT"]}
PrivateKey = {private_key}

[Peer]
PublicKey = {os.environ["WG_HUB_PUBLIC_KEY"]}
Endpoint = {os.environ["WG_HUB_ENDPOINT"]}
AllowedIPs = {os.environ["WG_HUB_ALLOWED"]}
PersistentKeepalive = 25
"""
conf_file.write_text(config, encoding="utf-8")
os.chmod(conf_file, 0o600)
PY
}

prepare() {
  mkdir -p "$WG_HOME"
  chmod 700 "$WG_HOME"
  if [[ ! -f "$KEY_FILE" || ! -f "$PUB_FILE" ]]; then
    generate_keypair
    echo "prepared keypair in $WG_HOME"
  else
    echo "keypair already present in $WG_HOME"
  fi
  chmod 600 "$KEY_FILE"
  chmod 644 "$PUB_FILE"
  if [[ ! -f "$CONF_FILE" ]]; then
    if [[ -z "$WG_HUB_PUBLIC_KEY" ]]; then
      echo "WG_HUB_PUBLIC_KEY is required to create $CONF_FILE" >&2
      exit 1
    fi
    write_config
    echo "prepared config $CONF_FILE"
  else
    echo "config already present: $CONF_FILE"
  fi
  validate_files
}

validate_files() {
  [[ -f "$KEY_FILE" ]] || { echo "missing key file: $KEY_FILE" >&2; exit 1; }
  [[ -f "$PUB_FILE" ]] || { echo "missing public key file: $PUB_FILE" >&2; exit 1; }
  [[ -f "$CONF_FILE" ]] || { echo "missing config file: $CONF_FILE" >&2; exit 1; }
  local key_mode pub_mode conf_mode
  key_mode=$(stat -c '%a' "$KEY_FILE")
  pub_mode=$(stat -c '%a' "$PUB_FILE")
  conf_mode=$(stat -c '%a' "$CONF_FILE")
  [[ "$key_mode" == 600 ]] || { echo "key file mode must be 600, got $key_mode" >&2; exit 1; }
  [[ "$pub_mode" == 644 ]] || { echo "public key file mode must be 644, got $pub_mode" >&2; exit 1; }
  [[ "$conf_mode" == 600 ]] || { echo "config file mode must be 600, got $conf_mode" >&2; exit 1; }
  grep -qF "Address = $WG_ADDRESS" "$CONF_FILE" || { echo "config address mismatch" >&2; exit 1; }
  grep -qF "AllowedIPs = $WG_HUB_ALLOWED" "$CONF_FILE" || { echo "config AllowedIPs mismatch" >&2; exit 1; }
  if grep -qE 'PrivateKey = .*' "$CONF_FILE"; then
    echo "config contains a private key line; expected for wg-quick, file mode must stay 600"
  fi
}

check() {
  echo "mode: $MODE"
  echo "wg_home: $WG_HOME"
  if [[ ! -d "$WG_HOME" ]]; then
    echo "status: not prepared"
    return 0
  fi
  ls -la "$WG_HOME"
  if [[ -f "$CONF_FILE" ]]; then
    echo "config address: $(grep -m1 '^Address =' "$CONF_FILE" || true)"
    echo "config allowedips: $(grep -m1 '^AllowedIPs =' "$CONF_FILE" || true)"
    echo "config listenport: $(grep -m1 '^ListenPort =' "$CONF_FILE" || true)"
  fi
  if command -v wg >/dev/null 2>&1; then
    echo "wg interfaces:"
    wg show interfaces || true
  else
    echo "wg command not installed"
  fi
  if ip -4 addr | grep -qF "${WG_ADDRESS%%/*}"; then
    echo "target address is assigned"
  else
    echo "target address is not assigned"
  fi
}

sudo_commands() {
  cat <<EOF
# R204 privileged steps for aibuddy. Execute only after operator approval.
# These commands install WireGuard tooling, the wg-quick config and the
# backend interface. They do not change gateway routes or gpu25.

# 1. Install required system packages.
sudo apt-get update
sudo apt-get install -y wireguard-tools nftables

# 2. Install the wg-quick config as root with restrictive permissions.
sudo install -d -m 0700 -o root -g root /etc/wireguard
sudo install -m 0600 -o root -g root $WG_HOME/${WG_IFACE}.conf /etc/wireguard/${WG_IFACE}.conf

# 3. Enable and start the backend interface. This is the activation step and
# requires explicit operator approval.
sudo systemctl enable --now wg-quick@${WG_IFACE}.service

# 4. Verify without exposing private keys.
sudo wg show ${WG_IFACE}
ping -c 3 10.78.0.1
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) MODE=check; shift ;;
    --prepare) MODE=prepare; shift ;;
    --sudo-commands) MODE=sudo-commands; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 1 ;;
  esac
done

case "$MODE" in
  check) check ;;
  prepare) prepare ;;
  sudo-commands) sudo_commands ;;
  *) usage; exit 1 ;;
esac