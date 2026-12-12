#!/bin/sh
# Remove the AI-Buddy Gateway from OpenWrt.
#
# Usage: sh uninstall.sh [--purge]
#   --purge  also remove /etc/ai-buddy-gateway (config + key store).
#            Without this flag the config directory is kept.
#
# The service is stopped and disabled first. The unprivileged nobody/nogroup
# accounts are pre-existing system accounts and are not touched.
set -eu

PROG=/usr/bin/ai-buddy-gateway
INITD=/etc/init.d/ai-buddy-gateway
CONFDIR=/etc/ai-buddy-gateway
PURGE=0
[ "${1:-}" = "--purge" ] && PURGE=1

log() { echo "ai-buddy-gateway uninstall: $*"; }

# Stop and disable the service if it is installed.
if [ -x "$INITD" ]; then
	"$INITD" stop 2>/dev/null || true
	"$INITD" disable 2>/dev/null || true
	rm -f "$INITD"
	log "removed $INITD"
fi

if [ -f "$PROG" ]; then
	rm -f "$PROG"
	log "removed $PROG"
fi

if [ "$PURGE" = "1" ]; then
	rm -rf "$CONFDIR"
	log "removed $CONFDIR (config + key store)"
else
	log "kept $CONFDIR (pass --purge to remove it)"
fi

log "done"