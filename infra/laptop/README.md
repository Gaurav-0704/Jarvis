# The laptop host

v1.0 runs on the owner's laptop (ADR 0017). This folder holds the stack and
its scripts (Phase 4 slice 1: #136, #139, #142, #145, #148). Phones reach it
in slice 2, through a private Tailscale tailnet (ADR 0030). Until then the
stack is reachable from the laptop only.

Everything runs **in a WSL shell (Ubuntu)**, from the repo checkout. Docker
Desktop with the WSL backend must be running.

## What runs

| Service | What | Reachable from |
|---|---|---|
| `db` | Postgres 17 + pgvector, data in the Docker volume `db-data` (inside WSL's disk) | the core only (internal network, no published port) |
| `migrate` | Runs once per start: migrations as the database owner, grants, the app role's login | nothing |
| `core` | API, agents, scheduler, the web app | `127.0.0.1:8000` on the laptop only |

The core connects to Postgres as `jarvis_app` (it can't rewrite the audit
log, ADR 0015) and refuses to start as anything stronger. Only `migrate`
holds the owner's database URL.

## First start

1. Build the image (from the repo root):
   ```bash
   docker compose -f infra/laptop/compose.yaml build
   ```
2. Make the secrets. You type one thing: your Anthropic API key (hidden; Enter
   leaves it empty and model calls stay off):
   ```bash
   bash infra/laptop/init-secrets.sh
   ```
   Files land in `~/.jarvis/secrets`, mode 0400. Nothing is printed.
3. Copy every secret into your password manager through the Windows
   clipboard (never printed in the terminal); paste, then clear the clipboard.
   **Lost keys mean lost data**
   (ADR 0009). For each file name in `~/.jarvis/secrets`:
   ```bash
   docker run --rm --user 0 -v ~/.jarvis/secrets:/s:ro --entrypoint cat jarvis-core:laptop /s/encryption_keys | clip.exe
   ```
4. Settings that aren't secret:
   ```bash
   cp infra/laptop/laptop.env.example ~/.jarvis/laptop.env
   ```
   Set `JARVIS_RP_ID` and `JARVIS_ALLOWED_ORIGINS` to the laptop's tailnet name
   (slice 2 gives the exact value).
5. Start:
   ```bash
   docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d
   ```
   `restart: unless-stopped` brings it back after a reboot once Docker Desktop
   starts (Docker Desktop > Settings > General > "Start Docker Desktop when you
   sign in").

## Backups (#148)

One-time setup:
1. `sudo apt install age`.
2. `age-keygen -o /dev/shm/jarvis-backup.key`. It prints the public key
   (`age1...`).
3. Put the **private** key file's content in your password manager, then
   delete the file: `rm /dev/shm/jarvis-backup.key`.
4. In `~/.jarvis/laptop.env`, set `JARVIS_BACKUP_RECIPIENT=age1...` and
   `JARVIS_BACKUP_DIR` (a Windows folder, for example
   `/mnt/c/Users/<you>/Documents/JarvisBackups`).

Each backup:
```bash
bash infra/laptop/backup.sh
```
It writes the encrypted database dump and the signed audit checkpoint file.
No plaintext touches the disk. The keyrings are not in the backup; they are
in your password manager. Scheduling, an off-site copy and alerts are
Phase 6.

## Restore (into a fresh stack)

1. Put the same secrets back in `~/.jarvis/secrets` (from the password
   manager).
2. Put the backup private key in `/dev/shm/jarvis-backup.key` (RAM only).
3. Run, with the backup's path without its extension:
   ```bash
   bash infra/laptop/restore.sh /mnt/c/.../jarvis-20261205T030000Z /dev/shm/jarvis-backup.key
   rm /dev/shm/jarvis-backup.key
   ```

It refuses a database that already has tables. It ends with a read-only
check of every owner's audit chain against the restored checkpoint file
(`python -m jarvis_core.audit_verify`).

## When the laptop sleeps (#145)

- Phones show "*{assistant name}* is offline", with the time it was last
  seen. The app shell opens from the browser's cache; no data is stored on
  the phone.
- On wake the scheduler catches up, each job once:
  - the day's checklist, until midnight;
  - a missed morning brief, until 12:00;
  - the evening wrap-up, until midnight.
- Missed nudges are dropped.
- Avoid it: Windows Settings > System > Power > "When plugged in, put my
  device to sleep after: Never".

## Test

`bash infra/laptop/test-laptop-stack.sh` runs the whole cycle with throwaway
secrets in its own Compose project:
- secrets;
- startup as `jarvis_app`;
- loopback-only ports;
- backup, wipe and restore;
- the audit check and sealed data after restore;
- controls: wrong key, restore over data, the core as the owner role.
