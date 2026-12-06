#!/usr/bin/env bash
# Tests for install.sh and update.sh (Phase 11 slice 1, #274), with
# throwaway secrets, settings, keys and git repositories, and its own Compose
# project, port and subnet (so it runs next to a live stack):
#   JARVIS_IMAGE=jarvis-core:laptop bash infra/laptop/test-install-update.sh
#
# Part 1, install.sh: a fresh install brings up a healthy core with the
#   settings file written, the secrets made (0400) and the self-audit run;
#   running it again changes nothing.
# Part 2, update.sh --check-only (git and gpg, no Docker): a signed release on
#   main and newer than what runs is accepted; refused are an unsigned tag, a
#   tag signed by an unknown key, a tag whose own commit pins the attacker's
#   key, a tag not on main, a downgrade, a malformed tag name, local changes,
#   and an empty key list.
set -euo pipefail
cd "$(dirname "$0")"
HERE=$(pwd)

IMAGE=${JARVIS_IMAGE:-jarvis-core:laptop}
PROJECT=jarvis-install-test
TMP=$(mktemp -d)
pass=0
ok() { pass=$((pass + 1)); echo "ok $pass - $*"; }
fail() { echo "FAIL - $*" >&2; exit 1; }
export JARVIS_IMAGE=$IMAGE JARVIS_ENV_FILE=$TMP/laptop.env JARVIS_SECRETS_DIR=$TMP/secrets
export JARVIS_COMPOSE_ARGS="-p $PROJECT" JARVIS_INSTALL_NO_BUILD=1
export JARVIS_TAILNET_DOMAIN=tail0000.ts.net
# Shell values win over the env file in Compose: a free port and subnet.
export JARVIS_CORE_PORT=18810 JARVIS_TAILNET_PREFIX=172.30.49
export JARVIS_BACKUP_DIR=$TMP/backups JARVIS_BACKUP_LOCK=$TMP/backup.lock
mkdir -p "$JARVIS_BACKUP_DIR"
COMPOSE=(docker compose -f compose.yaml --env-file "$JARVIS_ENV_FILE" -p "$PROJECT")
cleanup() {
  "${COMPOSE[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  docker run --rm --user 0 -v "$TMP:/t" --entrypoint rm "$IMAGE" -rf /t/secrets >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT

# --- Part 1: install.sh ------------------------------------------------------
if [ "${SKIP_INSTALL:-}" != 1 ]; then
  docker image inspect "$IMAGE" >/dev/null || fail "build $IMAGE first"
  # A well-formed dummy Anthropic key, typed at the hidden prompt.
  key="sk-ant-api03-$(head -c 60 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40)"
  out=$(printf '%s\n' "$key" | bash install.sh 2>&1) || { echo "$out" | tail -40 >&2; fail "install.sh failed"; }
  grep -q '^JARVIS_RP_ID=jarvis.tail0000.ts.net$' "$JARVIS_ENV_FILE" || fail "settings file not written"
  grep -q 'https://jarvis.tail0000.ts.net' "$JARVIS_ENV_FILE" || fail "origin not written"
  curl -fsS "http://127.0.0.1:$JARVIS_CORE_PORT/health" | grep -q '"status":"ok"' || fail "core not healthy"
  echo "$out" | grep -q "Security self-audit" || fail "the self-audit didn't run"
  echo "$out" | grep -q "Summary:" || fail "no self-audit summary"
  modes=$(docker run --rm --user 0 -v "$TMP/secrets:/s:ro" --entrypoint sh "$IMAGE" -c \
    'for f in /s/*; do stat -c "%a" "$f"; done' | sort -u)
  [ "$modes" = 400 ] || fail "a secret file isn't 0400"
  # No secret's value reached the output: each file's exact contents.
  leaked=0
  while IFS= read -r value; do
    [ "${#value}" -ge 8 ] || continue
    case "$out" in *"$value"*) leaked=1 ;; esac
  done < <(docker run --rm --user 0 -v "$TMP/secrets:/s:ro" --entrypoint sh "$IMAGE" -c \
    'for f in /s/*; do cat "$f"; echo; done')
  [ "$leaked" = 0 ] || fail "a secret's value reached the output"
  docker run --rm --user 0 -v "$TMP/secrets:/s:ro" --entrypoint cat "$IMAGE" /s/anthropic_api_key \
    | grep -qx -- "$key" || fail "the typed key wasn't stored"
  ok "install: settings written, secrets 0400, core healthy, self-audit run, no secret printed"

  sums() { docker run --rm --user 0 -v "$TMP/secrets:/s:ro" --entrypoint sh "$IMAGE" -c 'sha256sum /s/*'; }
  before=$(sums; sha256sum "$JARVIS_ENV_FILE")
  printf '\n' | bash install.sh >/dev/null 2>&1 || fail "second install.sh failed"
  [ "$(sums; sha256sum "$JARVIS_ENV_FILE")" = "$before" ] || fail "a second run changed a secret or the settings"
  ok "install again: no secret or setting changed"

  JARVIS_ENV_FILE=$TMP/other.env JARVIS_TAILNET_DOMAIN="not a name" bash install.sh >/dev/null 2>&1 \
    && fail "install accepted a malformed tailnet name"
  [ -e "$TMP/other.env" ] && fail "a malformed name still wrote settings"
  ok "install refuses a malformed tailnet name"
fi

# --- Part 2: update.sh --check-only --------------------------------------------
G=$TMP/git
mkdir -p "$G"
export GIT_CONFIG_NOSYSTEM=1 HOME=$G/home
mkdir -p "$HOME"
cd "$G"
git config --global user.name Release
git config --global user.email release@example.test
git config --global init.defaultBranch main
git config --global advice.detachedHead false
ssh-keygen -q -t ed25519 -N '' -C release -f "$G/release" >/dev/null
ssh-keygen -q -t ed25519 -N '' -C attacker -f "$G/attacker" >/dev/null
signer() { printf 'release@example.test namespaces="git" %s\n' "$(cat "$1.pub")"; }
tag() { # tag NAME KEY|none
  if [ "$2" = none ]; then git tag -a "$1" -m "$1"
  else git -c gpg.format=ssh -c user.signingkey="$G/$2" tag -s "$1" -m "$1"; fi
}

git init -q --bare "$G/remote.git"
git clone -q "$G/remote.git" "$G/dev" 2>/dev/null
cd "$G/dev"
mkdir -p infra/laptop infra/release
cp "$HERE/update.sh" infra/laptop/update.sh
# Stubs for the full update run (part 3): the steps log their order.
printf '#!/bin/sh\necho backup >>"$UPDATE_LOG"\n' >infra/laptop/backup.sh
printf '#!/bin/sh\necho init-secrets >>"$UPDATE_LOG"\n' >infra/laptop/init-secrets.sh
echo "services: {}" >infra/laptop/compose.yaml
signer "$G/release" >infra/release/allowed_signers
echo 1 >version && git add -A && git commit -qm one && tag v0.0.1 release
echo 2 >version && git commit -qam two && tag v0.0.2 release
echo 3 >version && git commit -qam three && tag v0.0.3 none
echo 4 >version && git commit -qam four && tag v0.0.4 attacker
signer "$G/attacker" >>infra/release/allowed_signers
echo 5 >version && git commit -qam five && tag v0.0.5 attacker
# A PGP-signed tag: a key in some local gpg keyring must not stand in.
export GNUPGHOME=$G/gnupg && mkdir -m 700 "$GNUPGHOME"
gpg --batch --quiet --passphrase '' --quick-gen-key pgp@example.test ed25519 sign never 2>/dev/null
echo 7 >version && git commit -qam seven
git -c gpg.format=openpgp -c user.signingkey=pgp@example.test tag -s v0.0.7 -m v0.0.7
echo 9 >version && git commit -qam nine && tag v0.0.9 release
# Signed by the release key but not at a commit: a tag of a tag, and a tree.
git -c advice.nestedTag=false -c gpg.format=ssh -c user.signingkey="$G/release" tag -s v0.0.10 -m v0.0.10 v0.0.2
git -c gpg.format=ssh -c user.signingkey="$G/release" tag -s v0.0.11 -m v0.0.11 "$(git rev-parse 'HEAD^{tree}')"
# First served signed by the attacker; the genuine tag comes later.
tag v0.0.12 attacker
git push -q origin main --tags
git checkout -q -b side v0.0.2 && echo side >version && git commit -qam side && tag v0.0.6 release
git push -q origin side --tags
# The remote serves the genuinely signed v0.0.2 under another name.
git -C "$G/remote.git" update-ref refs/tags/v0.0.8 "$(git -C "$G/remote.git" rev-parse refs/tags/v0.0.2)"
git clone -q "$G/remote.git" "$G/host" 2>/dev/null
cd "$G/host"
git checkout -q --detach v0.0.1
git tag -l | xargs -r git tag -d >/dev/null  # the host fetches each tag itself

check() { bash infra/laptop/update.sh --check-only "$1" >/dev/null 2>&1; }
refused() { # refused TAG REASON: refused, and for the stated reason
  local out
  out=$(bash infra/laptop/update.sh --check-only "$1" 2>&1) && fail "$1 was accepted ($2)"
  echo "$out" | grep -q "$2" || fail "$1 refused for another reason: $out"
}
check v0.0.2 || fail "a signed release on main was refused"
ok "update accepts a release signed by the pinned key, on main, newer"
refused v0.0.3 "not signed by a pinned release key"
refused v0.0.4 "not signed by a pinned release key"
refused v0.0.5 "not signed by a pinned release key"
refused v0.0.6 "is not on origin/main"
refused v0.0.7 "no SSH signature"
refused v0.0.8 "names another tag"
refused main "is not a release tag"
ok "update refuses unsigned, unknown-key, self-pinning, PGP-signed, renamed, off-main and malformed tags"
refused v0.0.10 "doesn't point at a commit"
refused v0.0.11 "doesn't point at a commit"
ok "update refuses a tag of a tag and a tag of a tree"
# A tag already here and the same as the remote's is fine.
git fetch -q --no-tags origin refs/tags/v0.0.2:refs/tags/v0.0.2
check v0.0.2 || fail "a matching local tag was refused"
# A different local tag of that name: refused and removed; the next run works.
git tag v0.0.9 HEAD  # a lightweight local tag, not the remote's object
refused v0.0.9 "removed now, run again"
git rev-parse -q --verify refs/tags/v0.0.9 >/dev/null && fail "the refused local tag was kept"
check v0.0.9 || fail "the genuine tag was blocked after a refused local one"
# A bad tag served once is removed, so the genuine one gets through later.
refused v0.0.12 "not signed by a pinned release key"
git rev-parse -q --verify refs/tags/v0.0.12 >/dev/null && fail "a refused tag was kept"
(cd "$G/dev" && git tag -d v0.0.12 >/dev/null && git -c gpg.format=ssh -c user.signingkey="$G/release" tag -s v0.0.12 -m v0.0.12 main && git push -q -f origin refs/tags/v0.0.12)
check v0.0.12 || fail "the genuine tag was blocked by a bad one served earlier"
ok "update keeps a matching local tag, and drops refused ones so the genuine tag gets through"

# --- Part 3: the full update run, with stub docker, backup and secrets --------
mkdir -p "$G/bin"
cat >"$G/bin/docker" <<'STUB'
#!/bin/sh
echo "docker $*" >>"$UPDATE_LOG"
case " $* " in
  *" up "*) [ "${FAKE_UP_FAIL:-}" = 1 ] && exit 1 ;;
  *" exec "*) [ "${FAKE_AUDIT_FAIL:-}" = 1 ] && exit 1 ;;
esac
exit 0
STUB
chmod +x "$G/bin/docker"
export UPDATE_LOG=$G/update.log JARVIS_ENV_FILE=$G/laptop.env
: >"$JARVIS_ENV_FILE"
old=$(git rev-parse HEAD)
for failing in FAKE_UP_FAIL FAKE_AUDIT_FAIL; do
  : >"$UPDATE_LOG"
  out=$(env "$failing=1" PATH="$G/bin:$PATH" bash infra/laptop/update.sh v0.0.2 2>&1) \
    && fail "$failing: a failed update reported success"
  echo "$out" | grep -q "update incomplete" || fail "$failing: no 'update incomplete': $out"
  echo "$out" | grep -q "updated to" && fail "$failing: said 'updated'"
  [ "$(git rev-parse HEAD)" = "$old" ] || fail "$failing: the checkout moved after a failed update"
done
backup_at=$(grep -n '^backup$' "$UPDATE_LOG" | cut -d: -f1)
up_at=$(grep -n ' up ' "$UPDATE_LOG" | cut -d: -f1)
[ -n "$backup_at" ] && [ -n "$up_at" ] && [ "$backup_at" -lt "$up_at" ] \
  || fail "the backup didn't come before the restart (migrations)"
: >"$UPDATE_LOG"
out=$(PATH="$G/bin:$PATH" bash infra/laptop/update.sh v0.0.2 2>&1) || fail "the update failed: $out"
echo "$out" | grep -q "updated to v0.0.2" || fail "no 'updated to': $out"
[ "$(git rev-parse HEAD)" = "$(git rev-parse 'v0.0.2^{commit}')" ] || fail "the checkout didn't move to the release"
ok "update backs up before migrating, reports a failed restart or self-audit as incomplete, moves the checkout only on success"
git checkout -q --detach v0.0.2
refused v0.0.1 "downgrades are refused"
ok "update refuses a downgrade"
echo x >>version
refused v0.0.2 "local changes"
git checkout -q -- version
git checkout -q --detach "$old"  # v0.0.1 (its refused tag was dropped)
: >infra/release/allowed_signers
git -c user.name=x commit -qam "no keys"
refused v0.0.2 "no release key is pinned"
ok "update refuses local changes and an empty key list"

echo "all $pass checks passed"
