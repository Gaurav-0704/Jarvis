#!/usr/bin/env bash
# One scheduled backup cycle (Phase 6 slice 3, #150, ADR 0037). Run in WSL,
# normally by the Windows scheduled task from schedule-backup.ps1:
#   bash infra/laptop/backup-cycle.sh
#
# 1. backup.sh (#148): the encrypted dump, the checkpoint file, checksums.
# 2. Retention: backups older than JARVIS_BACKUP_KEEP_DAYS (default 7) are
#    deleted; the newest complete backup is always kept.
# 3. Off-site copy, ONLY if JARVIS_BACKUP_OFFSITE_DIR is set (owner decision;
#    unset means nothing leaves the laptop): the new backup's three files are
#    copied there, their checksums verified in place, and the same retention
#    applied.
# 4. status.json in JARVIS_BACKUP_DIR: times and fixed codes only, never a
#    path, a key or an error message. The core reads it (read-only mount) and
#    the Guardian monitor raises a finding on a failed or stale backup.
#
# Exit code: 0 when the backup (and the off-site copy, if set up) succeeded.
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ENV_FILE=$(realpath -m "${JARVIS_ENV_FILE:-$HOME/.jarvis/laptop.env}")
setting() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | tail -n 1; }
DIR=${JARVIS_BACKUP_DIR:-$(setting JARVIS_BACKUP_DIR)}
OFFSITE=${JARVIS_BACKUP_OFFSITE_DIR:-$(setting JARVIS_BACKUP_OFFSITE_DIR)}
KEEP_DAYS=${JARVIS_BACKUP_KEEP_DAYS:-$(setting JARVIS_BACKUP_KEEP_DAYS)}
KEEP_DAYS=${KEEP_DAYS:-7}
# TEST ONLY (tests/repo/test_backup_cycle.py): replaces the backup step with
# a script path (no arguments). Never set it on a real laptop.
TEST_BACKUP=${JARVIS_BACKUP_TEST_SCRIPT:-}
NOW=${JARVIS_BACKUP_NOW:-$(date -u +%s)}
# The cycle's own log stays inside WSL, never in the backup folder (which
# may be synced, for example when Documents is redirected to OneDrive).
LOG=${JARVIS_BACKUP_LOG:-$HOME/.jarvis/backup-cycle.log}

[ -n "$DIR" ] || { echo "set JARVIS_BACKUP_DIR" >&2; exit 2; }
[[ "$KEEP_DAYS" =~ ^[0-9]+$ ]] && [ "$KEEP_DAYS" -ge 1 ] || {
  echo "JARVIS_BACKUP_KEEP_DAYS must be a whole number of days, 1 or more" >&2; exit 2; }
KEEP_DAYS=$((10#$KEEP_DAYS))  # "08" is eight, not an invalid octal number
DIR=$(realpath -m "$DIR")
mkdir -p "$DIR" "$(dirname "$LOG")"
export JARVIS_BACKUP_DIR=$DIR

# One cycle at a time (a manual run during the scheduled one would share the
# status file and could pick up the other run's backup).
exec 9>"$(dirname "$LOG")/backup-cycle.lock"
if ! flock -n 9; then
  echo "another backup cycle is running" >&2
  exit 3
fi

iso() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }
json_or_null() { if [ -n "$1" ]; then printf '"%s"' "$1"; else printf 'null'; fi; }
previous() {  # a field from the last status.json (fixed format, written below)
  sed -n "s/^  \"$1\": \"\([^\"]*\)\".*/\1/p" "$DIR/status.json" 2>/dev/null | head -n 1
}
LAST_OK=$(previous last_success)
LAST_OFFSITE_OK=$(previous last_offsite_success)

# The newest complete backup's stamp (all three files present).
newest() {
  local dir=$1 stamp
  for f in $(ls -1 "$dir" 2>/dev/null | grep -E '^jarvis-[0-9]{8}T[0-9]{6}Z\.sha256$' | sort -r); do
    stamp=${f#jarvis-}; stamp=${stamp%.sha256}
    if [ -f "$dir/jarvis-$stamp.dump.age" ] && [ -f "$dir/jarvis-$stamp.checkpoints.age" ]; then
      echo "$stamp"; return 0
    fi
  done
  return 1
}

# Delete backups older than KEEP_DAYS, never the newest complete one.
prune() {
  local dir=$1 keep stamp secs cutoff
  keep=$(newest "$dir") || return 0
  cutoff=$((NOW - KEEP_DAYS * 86400))
  for f in $(ls -1 "$dir" 2>/dev/null | grep -E '^jarvis-[0-9]{8}T[0-9]{6}Z\.(dump\.age|checkpoints\.age|sha256)$'); do
    stamp=${f#jarvis-}; stamp=${stamp%%.*}
    [ "$stamp" = "$keep" ] && continue
    secs=$(date -u -d "${stamp:0:4}-${stamp:4:2}-${stamp:6:2}T${stamp:9:2}:${stamp:11:2}:${stamp:13:2}Z" +%s) || continue
    [ "$secs" -lt "$cutoff" ] && rm -f -- "$dir/$f"
  done
}

ok=false
error=""
offsite="off"
before=$(newest "$DIR" || true)
run_backup() {
  if [ -n "$TEST_BACKUP" ]; then bash "$TEST_BACKUP"; else bash "$HERE/backup.sh"; fi
}
if run_backup >"$LOG" 2>&1; then
  stamp=$(newest "$DIR" || true)
  if [ -n "$stamp" ] && [ "$stamp" != "$before" ] \
    && (cd "$DIR" && sha256sum --check --quiet "jarvis-$stamp.sha256"); then
    ok=true
    LAST_OK=$(iso "$NOW")
  else
    error="backup_incomplete"
  fi
else
  error="backup_failed"
fi
# The log may name paths: owner-only, inside WSL, never read by the core.
chmod 600 "$LOG" 2>/dev/null || true

if $ok; then
  prune "$DIR"
  if [ -n "$OFFSITE" ]; then
    offsite="failed"
    target=$(realpath -m "$OFFSITE")
    if mkdir -p "$target" \
      && cp -- "$DIR/jarvis-$stamp.dump.age" "$DIR/jarvis-$stamp.checkpoints.age" \
           "$DIR/jarvis-$stamp.sha256" "$target/" \
      && (cd "$target" && sha256sum --check --quiet "jarvis-$stamp.sha256"); then
      offsite="ok"
      LAST_OFFSITE_OK=$(iso "$NOW")
      prune "$target"
    fi
  fi
fi

kept=$(ls -1 "$DIR" 2>/dev/null | grep -cE '^jarvis-[0-9]{8}T[0-9]{6}Z\.sha256$')
tmp="$DIR/.status.json.partial"
{
  echo "{"
  echo "  \"version\": 1,"
  echo "  \"last_attempt\": \"$(iso "$NOW")\","
  echo "  \"ok\": $ok,"
  echo "  \"error\": $(json_or_null "$error"),"
  echo "  \"last_success\": $(json_or_null "$LAST_OK"),"
  echo "  \"offsite\": \"$offsite\","
  echo "  \"last_offsite_success\": $(json_or_null "$LAST_OFFSITE_OK"),"
  echo "  \"keep_days\": $KEEP_DAYS,"
  echo "  \"backups_kept\": $kept"
  echo "}"
} >"$tmp" && mv "$tmp" "$DIR/status.json"

if $ok && [ "$offsite" != "failed" ]; then
  echo "backup cycle done: jarvis-$stamp (off-site: $offsite, kept: $kept)"
  exit 0
fi
echo "backup cycle FAILED (${error:-offsite_failed}); details in $LOG" >&2
exit 1
