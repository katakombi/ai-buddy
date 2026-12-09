#!/usr/bin/env bash
# Sync the mirrored sources from this repo back to the production AI server (gpu25).
#
# Targets (working-tree copy of the ai-buddy repo, never models or keys):
#   proxy/   -> gpu25:~/ai-buddy/gewell-setup/
#   config/  -> gpu25:~/ai-buddy/hyoai/
#
# The live deployment reads config.json from ~/hyoai/public/config.json; use
# --with-live-config to also refresh that copy (takes effect on the next request,
# no proxy restart needed). The frontend source is NOT deployed by this script:
# frontend/ is a git subtree of zenetys/hyoai, so a release is a subtree pull,
# a local next build and an rsync of frontend/out to gpu25:~/hyoai/out.
#
# Nothing is deleted on the remote; rsync runs without --delete.
#
# Usage:
#   scripts/sync-to-gpu25.sh [--dry-run] [--with-live-config]

set -euo pipefail

REMOTE="holu@192.168.0.37"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

DRY_RUN=""
WITH_LIVE_CONFIG=0

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN="--dry-run" ;;
        --with-live-config) WITH_LIVE_CONFIG=1 ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

RSYNC_OPTS=(-az --itemize-changes ${DRY_RUN})

echo "== Syncing proxy/ -> ${REMOTE}:~/ai-buddy/gewell-setup/ =="
rsync "${RSYNC_OPTS[@]}" --exclude='__pycache__/' \
    "${REPO_ROOT}/proxy/" "${REMOTE}:ai-buddy/gewell-setup/"

echo "== Syncing config/ -> ${REMOTE}:~/ai-buddy/hyoai/ =="
rsync "${RSYNC_OPTS[@]}" "${REPO_ROOT}/config/" "${REMOTE}:ai-buddy/hyoai/"

if [[ "${WITH_LIVE_CONFIG}" -eq 1 ]]; then
    echo "== Syncing config/config.json -> ${REMOTE}:~/hyoai/public/config.json =="
    rsync "${RSYNC_OPTS[@]}" "${REPO_ROOT}/config/config.json" \
        "${REMOTE}:hyoai/public/config.json"
fi

if [[ -n "${DRY_RUN}" ]]; then
    echo "Dry run finished; nothing was changed."
else
    echo "Done. Remind: restarting the proxy on gpu25 is a separate step (proxy/start-hyoai.sh)."
fi