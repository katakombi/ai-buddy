#!/usr/bin/env bash
# Place the archived files into their tree and apply the HyoAI locale patch.
#
# This script copies files and verifies checksums. It builds nothing, downloads
# nothing and starts nothing; HANDOFF.md holds the ordered procedure.
set -uo pipefail

ARCHIVE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Target locations; override to match the new machine.
SETUP_DIR="${SETUP_DIR:-$HOME/gewell-setup}"   # ops scripts and tools
HYOAI_DIR="${HYOAI_DIR:-$HOME/hyoai}"          # git clone of zenetys/hyoai
HYOAI_PATCH_REF="a6c12c9a215e4822483eb81614cac5dd705a55bb"   # version 1.7.3
APPLY_PATCH="${APPLY_PATCH:-1}"

fail=0
note() { printf '%s\n' "$*"; }
err()  { printf 'ERROR: %s\n' "$*" >&2; fail=1; }

[[ -d "$ARCHIVE_DIR/files/gewell-setup" ]] || { err "run from inside the extracted archive"; exit 1; }

note "archive: $ARCHIVE_DIR"
note "setup  -> $SETUP_DIR"
note "hyoai  -> $HYOAI_DIR"

# ---------- checksums ----------
if command -v sha256sum >/dev/null && [[ -f "$ARCHIVE_DIR/MANIFEST.sha256" ]]; then
  if (cd "$ARCHIVE_DIR" && sha256sum -c --quiet MANIFEST.sha256 2>/dev/null); then
    note "checksums: all files match the manifest"
  else
    err "checksum mismatch, the extraction may be incomplete"
  fi
else
  note "checksums: skipped (sha256sum or MANIFEST.sha256 missing)"
fi

# ---------- ops scripts ----------
mkdir -p "$SETUP_DIR"
count=0
for f in "$ARCHIVE_DIR"/files/gewell-setup/*; do
  base="$(basename "$f")"
  if [[ -e "$SETUP_DIR/$base" ]] && ! cmp -s "$f" "$SETUP_DIR/$base"; then
    cp -p "$SETUP_DIR/$base" "$SETUP_DIR/$base.pre-restore.$(date +%s)"
    note "  backup: $base -> $base.pre-restore.*"
  fi
  cp -p "$f" "$SETUP_DIR/$base"
  case "$base" in *.sh|*.py) chmod +x "$SETUP_DIR/$base" ;; esac
  count=$((count+1))
done
note "ops scripts installed: $count"

# ---------- hyoai: config, catalog, patch ----------
if [[ ! -d "$HYOAI_DIR/.git" ]]; then
  err "$HYOAI_DIR is not a git clone of HyoAI; clone it first (HANDOFF.md section 8)"
else
  head_now="$(git -C "$HYOAI_DIR" rev-parse HEAD)"
  if [[ "$head_now" != "$HYOAI_PATCH_REF"* ]]; then
    note "note: HyoAI HEAD is $head_now, the patch was made against $HYOAI_PATCH_REF (1.7.3)."
    note "      git apply may reject hunks; the four edits are listed in HANDOFF.md section 9."
  fi

  mkdir -p "$HYOAI_DIR/public" "$HYOAI_DIR/messages"
  for pair in "files/hyoai/public/config.json:public/config.json" \
              "files/hyoai/messages/de.json:messages/de.json"; do
    src="$ARCHIVE_DIR/${pair%%:*}"; dst="$HYOAI_DIR/${pair##*:}"
    if [[ -e "$dst" ]] && ! cmp -s "$src" "$dst"; then
      cp -p "$dst" "$dst.pre-restore.$(date +%s)"
      note "  backup: ${pair##*:}"
    fi
    cp -p "$src" "$dst"
    note "installed: ${pair##*:}"
  done

  if [[ "$APPLY_PATCH" == "1" ]]; then
    patch="$ARCHIVE_DIR/patches/hyoai-locale-de.patch"
    if git -C "$HYOAI_DIR" apply --check -p1 "$patch" 2>/dev/null; then
      git -C "$HYOAI_DIR" apply -p1 "$patch" && note "patch applied: German locale (4 files, 7 lines)"
    elif git -C "$HYOAI_DIR" apply --reverse --check -p1 "$patch" 2>/dev/null; then
      note "patch already applied, nothing to do"
    else
      err "patch does not apply cleanly; apply the four edits by hand (HANDOFF.md section 9)"
    fi
  else
    note "patch skipped (APPLY_PATCH=0)"
  fi
fi

# ---------- what to do next ----------
note ""
note "Next steps (details in HANDOFF.md):"
note "  1. build gewell            section 4  (CUDA 13.x that compiles, cuDNN 9 via a venv)"
note "  2. fetch and verify models section 5  (hf_xet is required, both repos use Xet storage)"
note "  3. edit defaults in $SETUP_DIR/start-gewell.sh   (GEWELL_GPU, KV pool, model paths)"
note "  4. ./start-gewell.sh, then read the KV accounting block in the log"
note "  5. build HyoAI with npm 11 (distro npm 9 crashes), then ./start-hyoai.sh"
note "  6. run the checklist in HANDOFF.md section 12"
exit "$fail"
