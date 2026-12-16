# The laptop host

v1.0 runs on the owner's laptop (ADR 0017). This folder holds the stack and
its scripts (Phase 4 slices 1 and 2). Phones and the laptop's own browser
reach it through the owner's private Tailscale tailnet (ADR 0030, ADR 0032):
nothing is reachable from the internet or the local network.

Everything runs **in a WSL shell (Ubuntu)**, from the repo checkout. Docker
Desktop with the WSL backend must be running.

## What runs

| Service | What | Reachable from |
|---|---|---|
| `db` | Postgres 17 + pgvector, data in the Docker volume `db-data` (inside WSL's disk) | the core only (internal network, no published port) |
| `migrate` | Runs once per start: migrations as the database owner, grants, the app role's login | nothing |
| `core` | API, agents, scheduler, the web app | the tailnet sidecar; `127.0.0.1:8000` on the laptop for checks |
| `tailscale` | A node on your private tailnet that serves the core over HTTPS on its tailnet name (`tailscale serve`) | your own devices on your tailnet, nothing else |

The core connects to Postgres as `jarvis_app` (it can't rewrite the audit
log, ADR 0015) and refuses to start as anything stronger. Only `migrate`
holds the owner's database URL.

## Install in one command (Phase 11, #274)
In WSL, with Docker Desktop running, install **from a signed release tag**, not from `main`:
```bash
git clone https://github.com/Gaurav-0704/Jarvis.git && cd Jarvis
git checkout v0.11.0      # the latest release
git -c gpg.format=ssh -c gpg.ssh.allowedSignersFile=infra/release/allowed_signers verify-tag v0.11.0
bash infra/laptop/install.sh
```
`verify-tag` should print `Good "git" signature for release@…`. On a first install the key list comes from the same download, so also compare the key's fingerprint (`ssh-keygen -lf` on the key in `infra/release/allowed_signers`) with the one published in the release notes. Later updates are checked against the key you installed.

Why a tag: `update.sh` refuses any release that isn't newer than the commit you run. An install from `main`'s tip is usually *ahead* of the latest release, so every later release up to that point is refused as a downgrade until a newer one is out. Installed from a tag, the next release applies normally.
It asks for two things:
- your tailnet name (Tailscale admin console > DNS, for example `tail1234.ts.net`);
- your own Anthropic key (hidden; Enter leaves model calls off).

It then writes `~/.jarvis/laptop.env`, builds the image locally, makes the secrets, starts the stack, runs the self-audit and prints the next steps. Running it again changes nothing. The manual steps below are what it does.

## Updating to a release
```bash
bash infra/laptop/update.sh v0.11.0              # or --check-only first
```
It applies a release only if all of these hold:
- the tag is signed by a key in `infra/release/allowed_signers` (read from the version you run now);
- its commit is on `main`;
- it is newer than what runs now.

Then it backs up first (backups must be set up), checks out the tag, builds locally, adds any new secret files, restarts and runs the self-audit. Run it from a checkout used only for the laptop host, not one you edit: it checks out the tag there and refuses local changes.

## Upgrading an existing install
After pulling a new version, run `bash infra/laptop/init-secrets.sh` once
before `up`. It only adds secret files a new version needs (for example the
empty `twilio_api_key_secret`, Phase 8) and never replaces an existing one.
Without it, `docker compose up` stops with "secret file not found".
`update.sh` does this itself; it is needed only when you update by hand.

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
   Set `JARVIS_RP_ID` and `JARVIS_ALLOWED_ORIGINS` to the sidecar's tailnet name
   (see "The tailnet" below for how to read it).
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
in your password manager.

## Scheduled backups, off-site copy, alerts (Phase 6, #150, ADR 0037)

`backup-cycle.sh` runs `backup.sh`, copies the new backup to
`JARVIS_BACKUP_OFFSITE_DIR` **only if you set it** (checksums verified in that
folder; whether OneDrive then uploads it is not checked), prunes old backups,
and writes `status.json` (times and fixed codes only).

Retention, in both places, on every run: the last 7 days, the newest of each
of the last 4 weeks and of the last 3 months, and always the newest backup.
So a backup can be up to about 4 months old, or longer after gaps (ADR 0037).
If a new dump is less than half the size of the last good one (was the
database reset?), nothing is pruned and the app shows a "backup suspect"
finding. After checking your data, accept the new size once (later nights
then compare with it):
```bash
JARVIS_BACKUP_ACCEPT_SHRINK=1 bash infra/laptop/backup-cycle.sh
```
 The core reads that file (read-only) and the Guardian alerts on a
failed or stale backup; Settings, Security shows the last good backup. The
cycle's log is `~/.jarvis/backup-cycle.log` (inside WSL); one cycle runs at a
time.

**Where backups go:** if `JARVIS_BACKUP_DIR` is under `Documents` and Windows
redirects Documents to OneDrive, the encrypted backups sync to the cloud even
without an off-site setting. Choose a folder outside OneDrive to keep them
local.

Schedule it once, from your **main checkout** (not a temporary worktree), in
your own PowerShell (no admin; one task for your user):
```powershell
powershell -ExecutionPolicy Bypass -File infra\laptop\schedule-backup.ps1
```
It runs daily at 03:00, and as soon as it can after a missed start. Remove
it with `Unregister-ScheduledTask -TaskName "Jarvis backup" -Confirm:$false`.

Monthly restore drill (no plaintext written; key on a RAM disk, delete after):
```bash
bash infra/laptop/verify-backup.sh /mnt/c/.../jarvis-20261205T030000Z /dev/shm/jarvis-backup.key
rm /dev/shm/jarvis-backup.key
```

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

## After a reboot (#608)

Docker Desktop restarts the containers itself, but on WSL2 it often does so
before WSL has shared the bind mounts (secrets, config) again. Each start
then fails: `docker ps -a` shows `Exited (127)`, and `docker inspect` shows
`failed to fulfil mount request: ... docker-desktop-bind-mounts/...: no such
file or directory`. Docker doesn't retry a start that failed, so
`restart: unless-stopped` can't help, and the host stays down: no backup,
no phone access.

Schedule the fix once, from your **main checkout**, in your own PowerShell
(no admin; one task for your user):
```powershell
powershell -ExecutionPolicy Bypass -File infra\laptop\schedule-autostart.ps1 -Distro Ubuntu
```
`-Distro` is the WSL distro your stack runs in (`wsl -l -v`; "Ubuntu" is the
default). The start has to come from that distro, which owns the mounts, not
from whichever distro is the default. If it runs elsewhere, the log warns.
At every sign-in, the "Jarvis start" task runs `infra/laptop/autostart.sh` in
WSL. The script waits for Docker Desktop, then starts only the Jarvis
containers Docker meant to restart but couldn't, the database first. A start
from inside WSL shares the mounts again. It never recreates or reconfigures
a container, and a container you stopped yourself stays stopped. What it did
is in `~/.jarvis/autostart.log`. Check it without starting anything:
```bash
bash infra/laptop/autostart.sh --dry-run
```
After your next restart, sign in, wait two or three minutes, and check that
`docker ps` lists the `jarvis-laptop` containers as Up. Remove the task with
`Unregister-ScheduledTask -TaskName "Jarvis start" -Confirm:$false`.

By hand, the same fix is, in WSL, from the folder your stack runs from (not
the main checkout, whose `compose.yaml` may be newer):
```bash
cd ~/jarvis-host
docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d
```

## Test

`bash infra/laptop/test-laptop-stack.sh` runs the whole cycle with throwaway
secrets in its own Compose project:
- secrets;
- startup as `jarvis_app`;
- loopback-only ports;
- backup, wipe and restore;
- the audit check and sealed data after restore;
- controls: wrong key, restore over data, the core as the owner role.

## The tailnet (phones, ADR 0030 Design B)

One-time, in the Tailscale admin console (https://login.tailscale.com/admin):
- **Settings > Device management > Device approval**: on. New devices wait
  for you to approve them.
- **Settings > Device management > Tailnet Lock**: on (follow its steps on
  the laptop and phone apps). Tailscale's servers then can't add a device on
  their own.
- **DNS > MagicDNS** and **DNS > HTTPS Certificates**: both on (the sidecar
  needs them to serve HTTPS on its name).

Then:
1. Start the stack (above). The sidecar prints a login link once:
   ```bash
   docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env logs tailscale | grep -m1 https://login.tailscale.com
   ```
   Open it, sign in, then approve the machine `jarvis` in the admin console.
2. Read its name: Admin console > Machines > `jarvis` > the domain under its
   name, for example `jarvis.tail1234.ts.net`. Put it in `~/.jarvis/laptop.env`:
   `JARVIS_RP_ID=jarvis.tail1234.ts.net`,
   `JARVIS_ALLOWED_ORIGINS=["https://jarvis.tail1234.ts.net"]`, then restart
   with `up -d`.
3. Install the Tailscale app on the phone (and on the laptop, for its
   browser), sign in with the same account, approve each in the admin console.
4. Open `https://jarvis.tail1234.ts.net/app/` on the laptop and create the
   first passkey (first-time setup with the bootstrap token).
5. Check per-device rate limits are on:
   ```bash
   docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env logs core | grep "trusted proxy client address"
   ```
   It should show `"x_forwarded_for_present": true`.

## Linking the phone (#45)

1. On the laptop: Settings > Devices > **Link a new device** (a passkey check).
   It shows a QR code and a code like `ABCD-EFGH-JKMN` (10 minutes, once).
2. On the phone, with Tailscale on: scan the QR code (or open the app and
   choose **I have a link code**). Name the phone, create its passkey.
3. The phone shows a six-digit number. The laptop shows the phone's name and
   asks for that number: type it and **Confirm new device** (a passkey check).
   The laptop is never sent the number, so only the device you hold can be
   confirmed. If the phone shows no number, or says the code was already
   used, **Refuse** and start again.
4. The phone signs in by itself.

## Secrets you type later

```bash
bash infra/laptop/set-secret.sh anthropic_api_key
bash infra/laptop/set-secret.sh google_client_secret
bash infra/laptop/set-secret.sh twilio_api_key_secret   # emergency calls, docs/emergency-calls.md
bash infra/laptop/set-secret.sh bootstrap_token   # Enter alone empties it after setup
```
Only these four can be set this way; keyrings and database passwords are
never replaced. The file is rewritten in place, and if the core is running
the script recreates it so it reads the new value (it prints `recreated the
core`); if the core isn't running it prints the command to start it. Don't
replace a secret file by hand (`mv` over it, or an editor that saves by rename): Docker
Desktop then keeps a stale mount, and `restart core` or `up -d` fails with
`error mounting ... no such file or directory` (#605). If that happens,
`docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d --force-recreate --no-deps core`
fixes it. Google also needs, in `~/.jarvis/laptop.env`,
`JARVIS_GOOGLE_CLIENT_ID=...` and
`JARVIS_GOOGLE_REDIRECT_URI=https://jarvis.tail1234.ts.net/app/google-callback`
(the same URI in the Google Cloud OAuth client).

## The local redaction model (#155, ADR 0033)

The core sends every text bound for a model through a second redaction layer, a small local model (GLiNER edge) in the `redactor` container. That container has no route out and no published port, and every request needs the shared token. If it is down, model calls are refused, never sent unredacted.

Fetch the model once (about 50 MB, checked against pinned SHA-256 values; the container checks them again at every start):
```bash
bash infra/redactor/fetch-model.sh
```
It lands in `~/.jarvis/models/gliner-pii-edge`, read-only. Then build and start as usual (`docker compose ... up -d --build`).

## The local embedding model (Phase 13, ADR 0046)

Memory search finds things by meaning as well as by words, through a small multilingual model (multilingual-e5-small; English, Hindi and Telugu, including romanised text) in the `embedder` container. Like the redactor, it has no route out and no published port, and every request needs the shared token. If it is down or not fetched, nothing breaks: memory searches by keyword, and new memories wait to be embedded until it is back.

Fetch the model once (about 135 MB, checked against pinned SHA-256 values; the container checks them again at every start):
```bash
bash infra/embedder/fetch-models.sh
```
It lands in `~/.jarvis/models/embedder/e5-small`, read-only. Then build and start the container (the update script builds only the core, so do this once, and again after an update that changes `services/embedder`):
```bash
docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d --build embedder
```
It uses about 0.5 GB of RAM. Autostart restarts it with the rest after a reboot.

## Federation: talking to a friend's assistant (Phase 10, ADR 0034)

Off by default. When you turn it on, a second tailnet node, `jarvis-fed`, serves **only** the federation inbox and the public agent card; never the app or sign-in. That node is the one you share with a friend (Tailscale's "Share" in the admin console), so they can reach those two routes and nothing else. They share theirs with you, so replies can arrive. Pairing itself comes with Phase 10 slice 3.

1. In `~/.jarvis/laptop.env`, set `JARVIS_FEDERATION_ORIGIN=https://jarvis-fed.<your tailnet>.ts.net`.
2. Start with the federation profile:
   ```bash
   docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env --profile federation up -d
   ```
3. Sign `jarvis-fed` in once, from the login link in its log, and approve it in the admin console, as for the first node.

Every message you send needs your passkey. Messages that arrive are kept sealed and treated as untrusted: no agent acts on them.

### Pairing with a friend (Phase 10 slice 3)
1. You: **Peers > Invite** (a passkey check). Send the invite string, or show its QR code, by any channel you like. It works once, for 10 minutes.
2. Your friend: **Peers > Add**, paste or scan it, and approve with their passkey. Their app then shows a **6-digit number**.
3. Your friend reads the number to you **on a call or in person**, never in the same chat as the invite. You type it, choose Friend or Partner, and approve with your passkey.
4. Both of you are paired. Unpairing is one tap and deletes their messages on your side. "Tell them" is a separate, approved send.
