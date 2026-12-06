#!/usr/bin/env bash
# Update the laptop host to a signed release (Phase 11 slice 1, #274; ADR
# 0039, owner decision D3). Run in WSL from the checkout the host runs from:
#   bash infra/laptop/update.sh v0.11.0
#   bash infra/laptop/update.sh --check-only v0.11.0   # verify, change nothing
#
# It applies a release tag only if:
# - the tag is a release name (vX.Y.Z) and its commit is on the remote's main;
# - the tag is signed by a release key in infra/release/allowed_signers, read
#   from the version installed NOW, before anything changes (a new tag can't
#   bring its own key);
# - the release is newer than what runs now (no downgrade: a database
#   migrated forward can't run older code);
# - the signature is an SSH signature (PGP and X.509 verification are
#   switched off, so a key in some gpg keyring can't stand in), and the
#   signed tag's own name is the one asked for (a remote can't serve another
#   signed tag under this name);
# - the working tree has no local changes.
# Then: an encrypted backup (backup.sh) first; the verified commit is
# exported with `git archive` and everything after runs from that export
# (build, new secret files, restart, self-audit), so a stray or planted file
# in this checkout never reaches the image. The checkout then moves to the
# verified commit (by id, not by name) for the next update's checks.
# Nothing is fetched except this repository's git objects: no registry, no
# update server, and nothing runs on its own (no auto-update).
#
# Tests may set JARVIS_UPDATE_REMOTE (default origin) and the same overrides
# as install.sh.
set -euo pipefail
umask 077
die() { echo "update: $*" >&2; exit 1; }
step() { printf '\n== %s\n' "$*"; }

CHECK_ONLY=0
if [ "${1:-}" = --check-only ]; then CHECK_ONLY=1; shift; fi
TAG=${1:?usage: update.sh [--check-only] vX.Y.Z}
[[ $TAG =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "$TAG is not a release tag (vX.Y.Z)"
REMOTE=${JARVIS_UPDATE_REMOTE:-origin}
LAPTOP=$(cd "$(dirname "$0")" && pwd)
ROOT=$(git -C "$LAPTOP" rev-parse --show-toplevel)
cd "$ROOT"

step "Checking $TAG"
git diff --quiet && git diff --cached --quiet || die "this checkout has local changes: commit or remove them first"
# The trusted keys come from the installed version, copied before checkout.
SIGNERS=$(mktemp)
EXPORT=
VERIFIED=0
DROP_TAG=0
# A tag that was fetched but refused is deleted again, so a bad tag once
# served can't block the genuine one on the next run.
cleanup() {
  rm -f "$SIGNERS"
  [ -z "$EXPORT" ] || rm -rf "$EXPORT"
  if [ "$DROP_TAG" = 1 ] && [ "$VERIFIED" != 1 ]; then
    git tag -d "$TAG" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT
cp infra/release/allowed_signers "$SIGNERS" 2>/dev/null || die "infra/release/allowed_signers is missing"
grep -qv '^\s*\(#\|$\)' "$SIGNERS" || die "no release key is pinned yet (infra/release/allowed_signers is empty): releases can't be verified"

git fetch --quiet --no-tags "$REMOTE" "+refs/heads/main:refs/remotes/$REMOTE/main"
# A tag already here that differs from the remote's is refused, never
# replaced in place; it is deleted on the way out (above), so run again.
DROP_TAG=1
git fetch --quiet --no-tags "$REMOTE" "refs/tags/$TAG:refs/tags/$TAG" \
  || die "can't fetch $TAG (missing on $REMOTE, or a different local $TAG was here: it is removed now, run again)"
REF=refs/tags/$TAG
[ "$(git cat-file -t "$REF")" = tag ] || die "$TAG is not an annotated, signed tag"
body=$(git cat-file tag "$REF")
[ "$(printf '%s\n' "$body" | sed -n 's/^tag //p' | head -n 1)" = "$TAG" ] \
  || die "the signed tag served as $TAG names another tag"
[ "$(printf '%s\n' "$body" | sed -n 's/^type //p' | head -n 1)" = commit ] \
  || die "$TAG doesn't point at a commit"
printf '%s\n' "$body" | grep -qx -- '-----BEGIN SSH SIGNATURE-----' \
  || die "$TAG is not signed by a pinned release key (no SSH signature)"
target=$(git rev-parse "$REF^{commit}")
git merge-base --is-ancestor "$target" "$REMOTE/main" || die "$TAG is not on $REMOTE/main"
git -c gpg.format=ssh -c gpg.ssh.allowedSignersFile="$SIGNERS" \
  -c gpg.program=/bin/false -c gpg.openpgp.program=/bin/false -c gpg.x509.program=/bin/false \
  verify-tag "$REF" >/dev/null 2>&1 \
  || die "$TAG is not signed by a pinned release key"
current=$(git rev-parse HEAD)
if [ "$current" = "$target" ]; then
  VERIFIED=1
  echo "already on $TAG: nothing to do"
  exit 0
fi
git merge-base --is-ancestor "$current" "$target" \
  || die "$TAG is older than (or not after) what runs now: downgrades are refused"
VERIFIED=1
echo "ok: $TAG is signed, on main, and newer than $(git rev-parse --short HEAD)"
[ "$CHECK_ONLY" = 1 ] && exit 0

ENV_FILE=$(realpath -m "${JARVIS_ENV_FILE:-$HOME/.jarvis/laptop.env}")
[ -f "$ENV_FILE" ] || die "missing $ENV_FILE: run install.sh first"
export JARVIS_IMAGE=${JARVIS_IMAGE:-jarvis-core:laptop}
export JARVIS_SECRETS_DIR=${JARVIS_SECRETS_DIR:-$HOME/.jarvis/secrets}

step "Backup before updating (before any migration runs)"
bash infra/laptop/backup.sh || die "the backup failed, so nothing was changed (set up backups: infra/laptop/README.md)"
# From here on a failure may leave the database migrated forward: say so.
incomplete() {
  echo "update: update incomplete ($*). This checkout still names the old version." >&2
  echo "update: restore from the pre-update backup just made (infra/laptop/README.md, \"Restore\"), or fix the cause and run this again." >&2
  exit 1
}

step "Exporting the verified commit"
# Everything from here runs from an export of the verified commit, so a
# stray or planted file in this checkout never reaches the image. The
# export's compose file sits in a folder named "laptop", like the checkout's,
# so Compose keeps the running stack's project name.
EXPORT=$(mktemp -d)
git archive "$target" | tar -x -C "$EXPORT"
# shellcheck disable=SC2206  # extra compose flags, split on spaces on purpose
COMPOSE=(docker compose -f "$EXPORT/infra/laptop/compose.yaml" --env-file "$ENV_FILE" ${JARVIS_COMPOSE_ARGS:-})

step "Building the image"
"${COMPOSE[@]}" build core || die "the build failed; nothing running was changed"

step "New secret files, if this release needs any"
bash "$EXPORT/infra/laptop/init-secrets.sh" </dev/null || die "init-secrets failed; nothing running was changed"

step "Restarting (migrations run first)"
"${COMPOSE[@]}" up -d --wait --wait-timeout 300 core || incomplete "the stack didn't come up healthy"

step "Security self-audit"
"${COMPOSE[@]}" exec -T core python -m jarvis_core.selfaudit --no-probe \
  || incomplete "the self-audit failed: read it above"
git checkout --quiet --detach "$target"
echo "updated to $TAG"
