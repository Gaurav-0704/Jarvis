# Backups

The database is backed up nightly, encrypted to **your own `age` public key** (ADR 0037). The private key stays offline, in your password manager: a backup can't be read on this computer, and losing that key loses the backups. The server's own keyrings (from `~/.jarvis/secrets`) are not in the backup; keep them in your password manager too, or a restored database is unreadable.

## Set up
1. Install `age` in WSL: `sudo apt install age`.
2. Make a backup key pair on a trusted machine (`age-keygen`). Store the private key in your password manager. Put the public key (`age1…`) in `~/.jarvis/laptop.env` as `JARVIS_BACKUP_RECIPIENT`.
3. Choose the backup folder, a Windows folder so it survives a WSL reset. For example, set `JARVIS_BACKUP_DIR=/mnt/c/Users/<you>/Documents/JarvisBackups` in `~/.jarvis/laptop.env`.
4. Optional, recommended: an **off-site copy** to a cloud-synced folder, for example OneDrive: `JARVIS_BACKUP_OFFSITE_DIR=/mnt/c/Users/<you>/OneDrive/JarvisBackups`. Only the encrypted files go there.
5. Schedule the nightly run (`infra/laptop/schedule-backup.ps1`) and check it once. The exact commands are in [infra/laptop/README.md](../../infra/laptop/README.md), "Scheduled backups, off-site copy, alerts".

## What you get
- **What is kept:** every backup from the last 7 days, the newest of each of the last 4 weeks, and the newest of each of the last 3 months.
- **Shrink guard:** a backup much smaller than usual (was the database reset?) pauses all deletion and raises a finding.
- **Alerts:** a failed or stale backup is a Guardian finding with a notification, and the self-audit checks backups.
- **Monthly drill:** `infra/laptop/verify-backup.sh` checks that a backup decrypts and reads completely, without writing anything out.

## Restoring
`infra/laptop/restore.sh` restores into a **fresh** stack and refuses a database that isn't empty. The steps are in [infra/laptop/README.md](../../infra/laptop/README.md), "Restore".

## How long deleted data can survive
When you delete something (for example by disconnecting Gmail), it is gone from the live database at once. Encrypted backups that may still hold it are deleted by date, **within about 4 months**, plus up to about 30 days in OneDrive's recycle bin if you use it. While the shrink guard has paused deletion, it can be longer.
