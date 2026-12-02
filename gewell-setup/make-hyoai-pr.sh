#!/usr/bin/env bash
# Create the fork, commit the German locale, push a branch and open the upstream PR.
#
# Requires an authenticated gh (gh auth status) and a clean intent: run with
# --dry-run first to see every command without changing anything.
#
#   ./make-hyoai-pr.sh --login <github-user> --email <git-commit-email> [--dry-run]
#
# Safe to re-run: the branch is reused, the commit is amended, the push updates
# the existing PR.
set -euo pipefail

UPSTREAM="zenetys/hyoai"
REPO="${HYOAI_REPO:-$HOME/hyoai}"
FORK="${PR_FORK:-katakombi/hyoai}"      # the existing fork of zenetys/hyoai
BRANCH="${BRANCH:-add-german-locale}"
TITLE="${PR_TITLE:-I18N: Add German locale}"
BODY_FILE="${PR_BODY:-$HOME/gewell-setup/pr-hyoai-german-locale.md}"
LOGIN="katakombi"
EMAIL="${GIT_EMAIL:-5052427+katakombi@users.noreply.github.com}"
DRY=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --login) LOGIN="$2"; shift 2 ;;
    --email) EMAIL="$2"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

[[ -n "$LOGIN" && -n "$EMAIL" ]] || { echo "usage: $0 --login <github-user> --email <email> [--dry-run]" >&2; exit 1; }
[[ -f "$BODY_FILE" ]] || { echo "PR body not found: $BODY_FILE" >&2; exit 1; }
cd "$REPO"

run() { if [[ "$DRY" == "1" ]]; then echo "  would run: $*"; else echo "  running:   $*"; "$@"; fi; }

echo "== preflight =="
command -v gh >/dev/null || { echo "gh is not installed" >&2; exit 1; }
if [[ "$DRY" == "0" ]]; then
  gh api user --jq '"authenticated as \(.login) (id \(.id))"'
else
  echo "  would check: gh api user"
fi
git diff --quiet -- lib/i18n.ts lib/url.ts types/plugin.ts types/settings.ts \
  || echo "  modified tracked files found (expected: the four locale edits)"
[[ -f messages/de.json ]] || { echo "messages/de.json is missing" >&2; exit 1; }

echo "== fork =="
if [[ "$DRY" == "1" ]]; then
  echo "  would check: gh api repos/$FORK (create it only if missing)"
elif gh api "repos/$FORK" --jq '.full_name' >/dev/null 2>&1; then
  echo "  fork exists: $FORK"
else
  echo "  fork missing, creating it"
  gh repo fork "$UPSTREAM" --clone=false
fi

echo "== remote =="
FORK_URL="https://github.com/$FORK"
if git remote get-url fork >/dev/null 2>&1; then
  run git remote set-url fork "$FORK_URL"
else
  run git remote add fork "$FORK_URL"
fi

echo "== identity (repository local) =="
run git config user.name "${GIT_NAME:-$LOGIN}"
run git config user.email "$EMAIL"

echo "== branch and commit =="
run git checkout -B "$BRANCH"
run git add messages/de.json lib/i18n.ts lib/url.ts types/plugin.ts types/settings.ts
if git diff --cached --quiet; then
  echo "  nothing staged"
else
  msg='I18N: Add German locale

Register a German UI locale: messages/de.json plus the type and catalog wiring
that makes it selectable. de is appended to LOCALES, so the fallback locale
stays fr and existing fr/en behaviour is unchanged.

The catalog keeps every {placeholder}, ICU plural/select form and # sign of the
English source; technical terms stay English where the French catalog does the
same.'
  # amend only when the tip is already our own commit, never an upstream commit
  if [[ "$(git log -1 --format=%s)" == "$TITLE" ]]; then
    run git commit --amend -m "$msg"
  else
    run git commit -m "$msg"
  fi
fi
run git log --stat -1 --oneline

echo "== push =="
run git push -u fork "$BRANCH"

echo "== pull request =="
if [[ "$DRY" == "1" ]]; then
  echo "  would run: gh pr create -R $UPSTREAM --head $LOGIN:$BRANCH --title \"$TITLE\" --body-file $BODY_FILE"
else
  existing="$(gh pr list -R "$UPSTREAM" --head "$LOGIN:$BRANCH" --state open --json number --jq '.[0].number // ""')"
  if [[ -n "$existing" ]]; then
    echo "  PR #$existing already open, body updated:"
    gh pr edit "$existing" -R "$UPSTREAM" --body-file "$BODY_FILE"
    gh pr view "$existing" -R "$UPSTREAM" --json url --jq '.url'
  else
    gh pr create -R "$UPSTREAM" --head "$LOGIN:$BRANCH" --title "$TITLE" --body-file "$BODY_FILE"
  fi
fi
