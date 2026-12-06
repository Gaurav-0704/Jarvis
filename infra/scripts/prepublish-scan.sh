#!/usr/bin/env bash
# Pre-publication scan of EVERY ref of the GitHub repository (Phase 11 slice 3,
# #276; ADR 0039, owner decisions D10, D11). Run in WSL or Linux before making
# the repository public:
#   bash infra/scripts/prepublish-scan.sh [owner/repo]
#   bash infra/scripts/prepublish-scan.sh --mirror PATH   # a mirror you cloned
# Without `gh` in this shell, clone the mirror where `gh` is signed in (for
# example Windows PowerShell: gh repo clone owner/repo jarvis-mirror.git --
# --mirror) and pass its path (/mnt/c/...).
#
# 1. Mirror-clones the repository into a temp dir: every branch, tag and
#    refs/pull/*, including closed and unmerged PRs (GitHub keeps serving them).
#    Uses `gh` (signed in) for a private repository.
# 2. gitleaks over all of them (the pinned image), with the repository's
#    reviewed .gitleaksignore from main.
# 3. infra/scripts/prepublish_scan.py: paths that should never have been
#    committed, personal data, your own values from
#    ~/.jarvis/prepublish-personal.txt, and author emails by kind.
# Nothing matched is printed: digests, paths and blob ids only. The temp dir
# is deleted at the end. Exit 1 if anything needs review.
#
# Its limit: a commit that no ref points at any more (a deleted PR branch, a
# web edit) can still be served by GitHub by its id, and no ref scan sees it.
set -euo pipefail
MIRROR=
if [ "${1:-}" = --mirror ]; then
  MIRROR=$(realpath "${2:?usage: prepublish-scan.sh --mirror PATH}")
  REPO="(mirror at $MIRROR)"
else
  REPO=${1:-Gaurav-0704/Jarvis}
  [[ $REPO =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || { echo "usage: prepublish-scan.sh owner/repo | --mirror PATH" >&2; exit 2; }
fi
HERE=$(cd "$(dirname "$0")" && pwd)
# gitleaks v8.30.1 (the version CI pins), by digest.
GITLEAKS=zricethezav/gitleaks@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

echo "== Mirror of $REPO (every ref)"
if [ -n "$MIRROR" ]; then
  git clone --mirror --quiet "$MIRROR" "$TMP/mirror.git"  # a copy: the original is untouched
elif command -v gh >/dev/null; then
  gh repo clone "$REPO" "$TMP/mirror.git" -- --mirror --quiet
else
  git clone --mirror --quiet "https://github.com/$REPO.git" "$TMP/mirror.git"
fi
git -C "$TMP/mirror.git" for-each-ref --format='%(refname)' \
  | sed -E 's#^refs/(heads|tags|pull)/.*#\1#' | sort | uniq -c \
  | awk '{printf "  %s %s\n", $1, $2}'

echo "== gitleaks over every ref"
git -C "$TMP/mirror.git" show main:.gitleaksignore >"$TMP/gitleaksignore" 2>/dev/null || : >"$TMP/gitleaksignore"
status=0
docker run --rm -v "$TMP:/w" -w /w/mirror.git "$GITLEAKS" git --redact --no-banner \
  --exit-code 1 --log-opts=--all --gitleaks-ignore-path /w/gitleaksignore . || status=1

echo "== Paths and personal data"
python3 "$HERE/prepublish_scan.py" "$TMP/mirror.git" || status=1

[ "$status" = 0 ] && echo "== Clean in every ref" || echo "== Needs review (above)"
exit "$status"
