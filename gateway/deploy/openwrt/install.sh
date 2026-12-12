#!/bin/sh
# Install the AI-Buddy Gateway on OpenWrt. Idempotent and safe to re-run.
#
# Usage: sh install.sh [source-dir]
#   source-dir  directory holding the binary "ai-buddy-gateway", the init
#               script "ai-buddy-gateway.init" and optionally "config.json"
#               and "keys.json". Defaults to this script's directory.
#
# An existing /etc/ai-buddy-gateway/config.json and keys.json are NEVER
# overwritten (only created when missing). Autostart is NOT enabled; start
# the service manually or enable it yourself.
set -eu

SRC="${1:-$(dirname "$0")}"
PROG=/usr/bin/ai-buddy-gateway
INITD=/etc/init.d/ai-buddy-gateway
CONFDIR=/etc/ai-buddy-gateway
# The service runs unprivileged as nobody:nogroup (see the init script).
SVC_GROUP=nogroup

log() { echo "ai-buddy-gateway install: $*"; }

# 1. Binary.
if [ ! -f "$SRC/ai-buddy-gateway" ]; then
	echo "ai-buddy-gateway install: missing binary $SRC/ai-buddy-gateway" >&2
	exit 1
fi
cp "$SRC/ai-buddy-gateway" "$PROG"
chmod 755 "$PROG"
log "installed $PROG"

# 2. Config directory: root-owned, group nogroup may traverse and read.
mkdir -p "$CONFDIR"
chown root:"$SVC_GROUP" "$CONFDIR"
chmod 750 "$CONFDIR"
log "prepared $CONFDIR"

# 3. Config and key store: create only when missing, never overwrite.
for f in config.json keys.json; do
	if [ -f "$SRC/$f" ]; then
		if [ ! -f "$CONFDIR/$f" ]; then
			cp "$SRC/$f" "$CONFDIR/$f"
			chmod 640 "$CONFDIR/$f"
			chown root:"$SVC_GROUP" "$CONFDIR/$f"
			log "installed $CONFDIR/$f"
		else
			log "kept existing $CONFDIR/$f (not overwritten)"
		fi
	elif [ ! -f "$CONFDIR/$f" ]; then
		log "WARNING: $CONFDIR/$f is missing; provide it before starting"
	fi
done

# 4. Init script.
if [ ! -f "$SRC/ai-buddy-gateway.init" ]; then
	echo "ai-buddy-gateway install: missing $SRC/ai-buddy-gateway.init" >&2
	exit 1
fi
cp "$SRC/ai-buddy-gateway.init" "$INITD"
chmod 755 "$INITD"
log "installed $INITD"

log "done. Autostart is NOT enabled."
log "start with: /etc/init.d/ai-buddy-gateway start"