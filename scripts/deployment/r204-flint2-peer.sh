#!/bin/sh
# R204 Flint 2 aibuddy_backend peer preparation and rollback.
#
# POSIX sh for OpenWrt. This script adds one additional WireGuard peer for
# aibuddy without changing existing peers or gateway routes. It is secret-free:
# only public keys are handled. Private keys are never read or printed.
#
# Modes:
#   --check     read-only state check (default)
#   --backup    create a host-local backup of /etc/config/network
#   --apply     add the aibuddy peer after operator approval
#   --rollback  remove the added peer by description
#
# Required environment for --apply:
#   AIBUDDY_WG_PUBLIC_KEY  aibuddy backend WireGuard public key
# Optional:
#   BACKUP_DIR   backup directory (default: /root/backups-r204-<timestamp>)
set -eu

MODE=check
IFACE=aibuddy_backend
TARGET_IP=10.78.0.11
TARGET_ALLOWED="${TARGET_IP}/32"
PEER_DESCRIPTION=aibuddy-r204
AIBUDDY_WG_PUBLIC_KEY="${AIBUDDY_WG_PUBLIC_KEY:-}"
BACKUP_DIR="${BACKUP_DIR:-/root/backups-r204-$(date +%Y%m%d-%H%M%S)}"

usage() {
  sed -n '1,22p' "$0"
}

have_peer() {
  wg show "$IFACE" allowed-ips 2>/dev/null | grep -q "$TARGET_ALLOWED" && return 0
  return 1
}

peer_count() {
  n=0
  while :; do
    pk=$(uci -q get network.@wireguard_aibuddy_backend[$n].public_key 2>/dev/null || true)
    [ -n "$pk" ] || break
    n=$((n + 1))
  done
  echo "$n"
}

check() {
  echo "mode: $MODE"
  echo "interface: $IFACE"
  wg show "$IFACE" 2>/dev/null || true
  if have_peer; then
    echo "target_peer: present"
  else
    echo "target_peer: absent"
  fi
  echo "backup_dir: $BACKUP_DIR"
  if [ -d "$BACKUP_DIR" ]; then
    echo "backup: present"
  else
    echo "backup: absent"
  fi
}

backup() {
  mkdir -p "$BACKUP_DIR"
  chmod 700 "$BACKUP_DIR"
  cp -p /etc/config/network "$BACKUP_DIR/network"
  chmod 600 "$BACKUP_DIR/network"
  echo "backup_created: $BACKUP_DIR/network"
}

apply() {
  if [ -z "$AIBUDDY_WG_PUBLIC_KEY" ]; then
    echo "AIBUDDY_WG_PUBLIC_KEY is required for --apply" >&2
    exit 1
  fi
  if have_peer; then
    echo "peer_already_present: $TARGET_ALLOWED"
    return 0
  fi
  if [ ! -d "$BACKUP_DIR" ]; then
    backup
  fi
  count=$(peer_count)
  uci add network wireguard_aibuddy_backend
  uci set network.@wireguard_aibuddy_backend[$count].public_key="$AIBUDDY_WG_PUBLIC_KEY"
  uci set network.@wireguard_aibuddy_backend[$count].allowed_ips="$TARGET_ALLOWED"
  uci set network.@wireguard_aibuddy_backend[$count].route_allowed_ips='1'
  uci set network.@wireguard_aibuddy_backend[$count].description="$PEER_DESCRIPTION"
  uci commit network
  ifup "$IFACE"
  echo "peer_added: $TARGET_ALLOWED"
}

rollback() {
  n=0
  while [ "$n" -lt 8 ]; do
    desc=$(uci -q get network.@wireguard_aibuddy_backend[$n].description 2>/dev/null || true)
    if [ "$desc" = "$PEER_DESCRIPTION" ]; then
      uci del network.@wireguard_aibuddy_backend[$n]
      uci commit network
      ifup "$IFACE"
      echo "peer_removed: $TARGET_ALLOWED"
      return 0
    fi
    n=$((n + 1))
  done
  echo "peer_not_found: $PEER_DESCRIPTION" >&2
  return 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE=check; shift ;;
    --backup) MODE=backup; shift ;;
    --apply) MODE=apply; shift ;;
    --rollback) MODE=rollback; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 1 ;;
  esac
done

case "$MODE" in
  check) check ;;
  backup) backup ;;
  apply) apply ;;
  rollback) rollback ;;
  *) usage; exit 1 ;;
esac