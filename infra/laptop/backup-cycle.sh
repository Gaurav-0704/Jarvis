#!/usr/bin/env bash
# One scheduled backup cycle (Phase 6 slice 3, #150, ADR 0037). Run in WSL,
# normally by the Windows scheduled task from schedule-backup.ps1:
#   bash infra/laptop/backup-cycle.sh
#
# 1. backup.sh (#148): the encrypted dump, the checkpoint file, checksums.
# 2. Shrink guard: a new dump much smaller than the largest backup kept
#    (JARVIS_BACKUP_SHRINK_PERCENT, default 50) is "suspect": maybe the
#    database was reset and is empty. Then NOTHING is pruned, here or
#    off-site, and the Guardian raises a backup_suspect finding. After
#    checking, accept the new size for one run with
#    JARVIS_BACKUP_ACCEPT_SHRINK=1 bash infra/laptop/backup-cycle.sh
# 3. Off-site copy, ONLY if JARVIS_BACKUP_OFFSITE_DIR is set (owner decision;
#    unset means nothing leaves the laptop): the new backup's three files are
#    copied to that folder and their checksums verified there. Whether a sync
#    client (OneDrive) then uploads them is not checked.
# 4. Retention, on every run (not only after a good backup), in both places:
#    every backup from the last JARVIS_BACKUP_KEEP_DAYS days (7), the newest
#    of each of the last JARVIS_BACKUP_KEEP_WEEKS weeks (4) and of the last
#    JARVIS_BACKUP_KEEP_MONTHS months (3), and always the newest complete
#    backup. Everything else, and partial files older than a day, is deleted.
#    So a backup can be up to about KEEP_MONTHS + 1 months old (ADR 0037 says
#    exactly how long deleted data can survive, OneDrive's recycle bin too).
# 5. status.json in JARVIS_BACKUP_DIR: times and fixed codes only, never a
#    path, a key or an error message. The core reads it (read-only mount).
#
# Exit code: 0 when the backup (and the off-site copy, if set up) succeeded
# and nothing was suspect; 1 otherwise; 2 for a configuration error; 3 when
# another backup, restore or check holds the lock.
set -uo pipefail
umask 077

HERE=$(cd "$(dirname "$0")" && pwd)
ENV_FILE=$(realpath -m "${JARVIS_ENV_FILE:-$HOME/.jarvis/laptop.env}")
setting() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | tail -n 1; }
number() {  # a whole number >= 1, read as decimal ("08" is eight)
  local name=$1 value=$2
  [[ "$value" =~ ^[0-9]+$ ]] && [ $((10#$value)) -ge 1 ] || {
    echo "$name must be a whole number, 1 or more" >&2; exit 2; }
  echo $((10#$value))
}
DIR=${JARVIS_BACKUP_DIR:-$(setting JARVIS_BACKUP_DIR)}
OFFSITE=${JARVIS_BACKUP_OFFSITE_DIR:-$(setting JARVIS_BACKUP_OFFSITE_DIR)}
opt() {  # environment first, then laptop.env, then the default
  local value=${!1:-}
  [ -n "$value" ] || value=$(setting "$1")
  echo "${value:-$2}"
}
KEEP_DAYS=$(number JARVIS_BACKUP_KEEP_DAYS "$(opt JARVIS_BACKUP_KEEP_DAYS 7)") || exit 2
KEEP_WEEKS=$(number JARVIS_BACKUP_KEEP_WEEKS "$(opt JARVIS_BACKUP_KEEP_WEEKS 4)") || exit 2
KEEP_MONTHS=$(number JARVIS_BACKUP_KEEP_MONTHS "$(opt JARVIS_BACKUP_KEEP_MONTHS 3)") || exit 2
SHRINK=$(number JARVIS_BACKUP_SHRINK_PERCENT "$(opt JARVIS_BACKUP_SHRINK_PERCENT 50)") || exit 2
ACCEPT_SHRINK=${JARVIS_BACKUP_ACCEPT_SHRINK:-0}
NOW=${JARVIS_BACKUP_NOW:-$(date -u +%s)}
# The cycle's own log stays inside WSL, never in the backup folder (which
# may be synced, for example when Documents is redirected to OneDrive).
LOG=${JARVIS_BACKUP_LOG:-$HOME/.jarvis/backup-cycle.log}
LOCK=${JARVIS_BACKUP_LOCK:-$HOME/.jarvis/backup.lock}

[ -n "$DIR" ] || { echo "set JARVIS_BACKUP_DIR" >&2; exit 2; }
DIR=$(realpath -m "$DIR")
if [ -n "$OFFSITE" ]; then
  OFFSITE=$(realpath -m "$OFFSITE")
  case "$OFFSITE/" in
    "$DIR"/*)
      echo "JARVIS_BACKUP_OFFSITE_DIR must not be the backup folder or inside it" >&2
      exit 2 ;;
  esac
fi
mkdir -p "$DIR" "$(dirname "$LOG")" "$(dirname "$LOCK")"
export JARVIS_BACKUP_DIR=$DIR

# One backup, restore or check at a time: backup.sh, restore.sh and
# verify-backup.sh take the same lock (backup.sh skips it when the cycle
# already holds it).
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "another backup, restore or check is running" >&2
  exit 3
fi
export JARVIS_BACKUP_LOCK_HELD=1

iso() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }
json_or_null() { if [ -n "$1" ]; then printf '"%s"' "$1"; else printf 'null'; fi; }
previous() {  # a field from the last status.json (fixed format, written below)
  sed -n "s/^  \"$1\": \"\([^\"]*\)\".*/\1/p" "$DIR/status.json" 2>/dev/null | head -n 1
}
LAST_OK=$(previous last_success)
LAST_OFFSITE_OK=$(previous last_offsite_success)
STAMP_RE='^jarvis-[0-9]{8}T[0-9]{6}Z'

stamps() {  # every complete backup's stamp, newest first
  local dir=$1 f stamp
  for f in $(ls -1 "$dir" 2>/dev/null | grep -E "$STAMP_RE"'\.sha256$' | sort -r); do
    stamp=${f#jarvis-}; stamp=${stamp%.sha256}
    [ -f "$dir/jarvis-$stamp.dump.age" ] && [ -f "$dir/jarvis-$stamp.checkpoints.age" ] \
      && echo "$stamp"
  done
}
newest() { stamps "$1" | head -n 1; }
secs_of() {
  local s=$1
  date -u -d "${s:0:4}-${s:4:2}-${s:6:2}T${s:9:2}:${s:11:2}:${s:13:2}Z" +%s
}
# The shrink guard's baseline: the dump size of the last good run that wasn't
# suspect (or that the owner accepted), kept inside WSL. Old weekly and
# monthly copies don't count, so after one accepted reset the next nights
# compare with the new size and pruning resumes. Before any baseline exists,
# the previous complete backup's size is used.
BASELINE_FILE=${JARVIS_BACKUP_BASELINE:-$(dirname "$LOCK")/backup-baseline}
baseline_of() {
  local saved
  saved=$(head -c 32 "$BASELINE_FILE" 2>/dev/null | tr -dc '0-9')
  if [ -n "$saved" ]; then echo $((10#$saved)); return; fi
  if [ -n "$1" ]; then stat -c %s "$DIR/jarvis-$1.dump.age" 2>/dev/null || echo 0
  else echo 0; fi
}

# Retention (see the header): the stamps to keep, one per line.
keep_list() {
  local dir=$1 s secs cutoff week month weeks="" months="" nw=0 nm=0 first=1
  cutoff=$((NOW - KEEP_DAYS * 86400))
  for s in $(stamps "$dir"); do
    secs=$(secs_of "$s") || continue
    week=$(date -u -d "@$secs" +%G-%V)
    month=$(date -u -d "@$secs" +%Y-%m)
    if [ "$first" = 1 ]; then echo "$s"; first=0; fi   # the newest, always
    [ "$secs" -ge "$cutoff" ] && echo "$s"
    if [ "$nw" -lt "$KEEP_WEEKS" ] && [[ " $weeks " != *" $week "* ]]; then
      weeks="$weeks $week"; nw=$((nw + 1)); echo "$s"
    fi
    if [ "$nm" -lt "$KEEP_MONTHS" ] && [[ " $months " != *" $month "* ]]; then
      months="$months $month"; nm=$((nm + 1)); echo "$s"
    fi
  done
}

prune() {
  local dir=$1 keep f stamp secs cutoff
  [ -d "$dir" ] || return 0
  keep=$(keep_list "$dir" | sort -u)
  [ -n "$keep" ] || return 0   # no complete backup at all: delete nothing
  cutoff=$((NOW - KEEP_DAYS * 86400))
  for f in $(ls -1 "$dir" 2>/dev/null | grep -E "$STAMP_RE"'\.(dump\.age|checkpoints\.age|sha256)$'); do
    stamp=${f#jarvis-}; stamp=${stamp%%.*}
    grep -qx -- "$stamp" <<<"$keep" && continue
    secs=$(secs_of "$stamp") || continue
    # An incomplete set within the daily window may still be being written.
    if ! grep -qx -- "$stamp" <<<"$(stamps "$dir")" && [ "$secs" -ge "$cutoff" ]; then
      continue
    fi
    rm -f -- "$dir/$f"
  done
  # Partial files left by an interrupted backup or copy, older than a day.
  find "$dir" -maxdepth 1 -type f -name 'jarvis-*.partial' -mmin +1440 -delete 2>/dev/null || true
}

ok=false
error=""
offsite="off"
before=$(newest "$DIR")
baseline=$(baseline_of "$before")
if bash "$HERE/backup.sh" >"$LOG" 2>&1; then
  stamp=$(newest "$DIR")
  if [ -n "$stamp" ] && [ "$stamp" != "$before" ] \
    && (cd "$DIR" && sha256sum --check --quiet "jarvis-$stamp.sha256"); then
    ok=true
    LAST_OK=$(iso "$NOW")
    size=$(stat -c %s "$DIR/jarvis-$stamp.dump.age")
    if [ "$baseline" -gt 0 ] && [ $((size * 100)) -lt $((baseline * SHRINK)) ] \
      && [ "$ACCEPT_SHRINK" != "1" ]; then
      error="backup_suspect"
    else
      echo "$size" >"$BASELINE_FILE"   # a good (or accepted) size is the new baseline
    fi
  else
    error="backup_incomplete"
  fi
else
  error="backup_failed"
fi

if $ok && [ -n "$OFFSITE" ]; then
  offsite="failed"
  if mkdir -p "$OFFSITE" \
    && cp -- "$DIR/jarvis-$stamp.dump.age" "$DIR/jarvis-$stamp.checkpoints.age" \
         "$DIR/jarvis-$stamp.sha256" "$OFFSITE/" \
    && (cd "$OFFSITE" && sha256sum --check --quiet "jarvis-$stamp.sha256"); then
    offsite="ok"
    LAST_OFFSITE_OK=$(iso "$NOW")
  fi
elif [ -n "$OFFSITE" ]; then
  offsite="failed"   # set up, but there was no good backup to copy
fi

# Retention runs on every cycle, except while a backup is suspect.
if [ "$error" != "backup_suspect" ]; then
  prune "$DIR"
  [ -n "$OFFSITE" ] && prune "$OFFSITE"
fi

kept=$(stamps "$DIR" | grep -c . || true)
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
  echo "  \"keep_weeks\": $KEEP_WEEKS,"
  echo "  \"keep_months\": $KEEP_MONTHS,"
  echo "  \"backups_kept\": $kept"
  echo "}"
} >"$tmp" && mv "$tmp" "$DIR/status.json"
# Times and codes only (no secrets): readable by the core's user (uid 10001)
# through its read-only mount, whatever this script's umask 077.
chmod 644 "$DIR/status.json"

if $ok && [ -z "$error" ] && [ "$offsite" != "failed" ]; then
  echo "backup cycle done: jarvis-$stamp (off-site folder: $offsite, kept: $kept)"
  exit 0
fi
echo "backup cycle FAILED (${error:-offsite_failed}); details in $LOG" >&2
exit 1
