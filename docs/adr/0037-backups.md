# ADR 0037: Backup schedule, off-site copy and monitoring

Status: proposed in the Phase 6 slice 3 PR `phase-06/slice-3-backups` (2026-12-06), for the owner's review. Issue #150. It builds on the dump and restore from Phase 4 slice 1 (#148, `infra/laptop/backup.sh`, `restore.sh`; ADR 0031). **Off-site destination: owner decision, open** (below). Until the owner picks one, nothing leaves the laptop.

## Context
ADR 0017 puts the v1.0 data on the owner's laptop. Phase 4 D4 and D8 (owner decisions, 2026-12-05) gave Track C the encrypted dump and the tested restore, and Track D the schedule, the off-site copy and monitoring. Backups are encrypted to an age public key whose private key stays offline in the owner's password manager. The keyrings are never in a backup.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **A cycle script on the host** (`infra/laptop/backup-cycle.sh`): `backup.sh`, then retention, then the off-site copy, then `status.json`. | A backup container inside Compose | `backup.sh` already runs on the host with `age` and `docker compose exec`. A container would need `age` in an image and access to the Docker socket, which is a much larger privilege |
| 2 | **Scheduled by Windows Task Scheduler** (`schedule-backup.ps1`, which the owner runs once): daily at 03:00, *run as soon as possible after a missed start* (the laptop slept), current user only, no stored password, no admin | cron in WSL (doesn't run unless WSL is up and systemd is on); a loop in the core (the core has no key and shouldn't drive host commands) | Survives sleep and reboots, needs no new privileges, and is visible in the Windows UI |
| 3 | **Retention: 7 days by default** (`JARVIS_BACKUP_KEEP_DAYS`), applied locally and off-site after each good backup. The newest complete backup is never deleted, and nothing is deleted after a failed backup | Keep forever | Bounds how long deleted data survives in backups: master brief rule 6 (disconnect = delete). A deletion receipt can say "backups holding this data expire within 7 days" |
| 4 | **The off-site copy is a folder path** (`JARVIS_BACKUP_OFFSITE_DIR`). The three encrypted files are copied there, their checksums verified in place, and retention applied. Unset means no copy. **Nothing leaves the laptop until the owner sets it** | Built-in uploaders for each cloud | Every option below reduces to "a folder", except object storage, which can be added later as its own decision. No credentials enter Jarvis |
| 5 | **Monitoring through a status file**: the cycle writes `status.json` (times and fixed codes only), and the core mounts the backup folder read-only. The Guardian monitor (ADR 0036) reads it every pass and records keyed entries on the **first owner's** log (instance-wide results, D2): `guardian.backup.ok` or `.failed` once per cycle, and `guardian.backup.stale` at most once a day while no good backup is newer than 36 hours (`JARVIS_BACKUP_MAX_AGE_HOURS`). Failed and stale backups are findings with the usual fixed push | The core running or checking backups itself | The core has no key and can't write the backup folder. A file the core only reads keeps it that way |
| 6 | **The status file is read strictly**: version 1, known keys, ISO times, codes from fixed lists, at most 4 KB. Anything else is "unreadable", which raises a stale finding. No text from the file reaches the log, a push or the app | Trusting the file | It is written outside the core: treat it like any external input (rule 9) |
| 7 | **The self-audit checks backups** (`config.backups`): recent, readable, and the off-site copy working. No off-site copy is a warning | — | Visible in the command, in the daily run and in Settings |
| 8 | **Restore drill without restoring** (`verify-backup.sh`): checksums, then the dump decrypted straight into `pg_restore --list` and the checkpoint file decrypted to a line count. No plaintext is written. The owner runs it monthly with the key from the password manager. The full restore stays `restore.sh` on a fresh stack | An automatic drill | Needs the private key, which by design never sits on the laptop |

## Off-site destination (owner decision; recommendation first)
| Option | What leaves the laptop | Protects against | Cost and effort |
|---|---|---|---|
| **A. A cloud-synced folder** (OneDrive, which ships with Windows 11), for example `/mnt/c/Users/<you>/OneDrive/JarvisBackups` | The age-encrypted files only. The provider sees file names (timestamps), sizes and times, not content | Laptop loss, theft or a dead disk. OneDrive's version history and recycle bin help against deletion or ransomware for a while | $0 within the free quota (a few MB a day at today's size). One setting. **Recommended** |
| B. An external drive | Nothing over the network | A dead disk; not a fire or theft if the drive lives with the laptop | A drive; the copy only happens while it is plugged in (otherwise the cycle reports "off-site failed") |
| C. S3-compatible object storage with object lock (Backblaze B2, Cloudflare R2) | Encrypted files, to a bucket you own | Everything above, plus deletion by malware (object lock) | About $0-1 a month (Phase 4 D7), an account, a key on the laptop, and a small upload step. A later slice if wanted |
| D. None | — | Nothing beyond the laptop | The self-audit and Settings keep warning |

**Recommendation: A now**, with B as an occasional extra if you have a drive. Consider C later for immutability. In every case the copies are encrypted before they leave, with a key that never leaves your password manager.

## What this does not protect against
- **A stolen, unlocked laptop**: it holds the live database and the keyrings (Phase 4 D5). Backups don't change that.
- **Losing the age private key or the keyrings**: the backups become unreadable. Both live in the password manager (Phase 4 D4, D5).
- **The laptop being off for days**: no cycle runs. The stale finding appears when the core next runs, and the self-audit fails.
- **Up to 24 hours of data** since the last cycle.
- **A faked status file.** `status.json` isn't signed: any Windows program that can write the backup folder can write "ok". The core treats a success time in the future as stale, and the self-audit and Settings show the last good time. A program with that much access to the laptop can do worse anyway.
- **"Nothing leaves" depends on where the backup folder is.** If `JARVIS_BACKUP_DIR` is under `Documents` and Windows redirects Documents to OneDrive (common on Windows 11), the encrypted backups sync to the cloud even with no off-site setting. The cycle's own log is kept inside WSL (`~/.jarvis/backup-cycle.log`), not in that folder. Pick a folder outside OneDrive if you want backups to stay local.
- **The scripts run on the host every night** with Docker access. `infra/laptop/` isn't a protected path (CLAUDE.md rule 11), so a change there isn't owner-reviewed by rule. **Recommendation for the owner:** add `infra/laptop/backup*.sh`, `verify-backup.sh` and `schedule-backup.ps1` to the protected paths (a CLAUDE.md and CODEOWNERS change, the owner's own PR).
- **The default mount folder.** If `JARVIS_BACKUP_DIR` isn't set, Docker creates `~/.jarvis/backups` owned by root for the core's read-only mount; set `JARVIS_BACKUP_DIR` before the first `compose up` (the README's setup does).

## Consequences
- New settings: `JARVIS_BACKUP_STATUS_PATH` (set by `infra/laptop/compose.yaml`), `JARVIS_BACKUP_MAX_AGE_HOURS` (36). New laptop variables: `JARVIS_BACKUP_KEEP_DAYS` (7), `JARVIS_BACKUP_OFFSITE_DIR` (unset).
- The core gets a read-only bind mount of the backup folder.
- New findings: `backup_failed`, `backup_stale`. New self-audit check: `config.backups`.
- Tests:
  - `tests/repo/test_backup_cycle.py` (the cycle with a fake backup step: status, retention, off-site copy and its checksum check, failures as fixed codes);
  - `guardian_monitor.json` backup cases;
  - `self_audit.json` backup cases;
  - `test_backups.py` (the strict reader).

  `test-laptop-stack.sh` (#148) remains the end-to-end backup and restore test.
