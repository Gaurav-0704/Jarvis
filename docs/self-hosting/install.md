# Install, phone, updates

All commands run in a **WSL (Ubuntu) shell** or a Linux shell, from your checkout of this repository, with Docker running. Use a checkout you keep only for running the assistant, not one you edit: updates check it out at each release.

## 1. Tailscale, once
In the Tailscale admin console (login.tailscale.com/admin):
- **Settings > Device management:**
  - turn on **Device approval**: new devices wait for you;
  - turn on **Tailnet Lock** and follow its steps on your devices.
- **DNS:** turn on **MagicDNS** and **HTTPS Certificates**.
- **DNS:** note your **tailnet name**, for example `tail1234.ts.net`.

## 2. Install
```bash
git clone https://github.com/Gaurav-0704/Jarvis.git
cd Jarvis
git checkout <latest release tag>
bash infra/laptop/install.sh
```
It asks for:
- **your tailnet name** (from step 1);
- **your Anthropic key**, typed hidden. Enter leaves model calls off; you can add it later.

Then it:
- writes `~/.jarvis/laptop.env`;
- builds the image on your computer;
- makes every secret in `~/.jarvis/secrets` (owner-only files);
- starts the stack and runs the security self-audit.

On a new install the self-audit reports one failure, **backups**, until the first backup exists (step 6). Running `install.sh` again changes nothing.

## 3. Save your secrets
Copy every file in `~/.jarvis/secrets` into your password manager. **Lost keys mean lost data**: the database is encrypted with them, and backups don't contain them. Copy through the clipboard, never the terminal. The exact command is in [infra/laptop/README.md](../../infra/laptop/README.md), "First start", step 3. It pipes into `clip.exe`, which exists only under WSL. On plain Linux, pipe into `xclip -selection clipboard` (X11) or `wl-copy` (Wayland) instead.

## 4. Join your tailnet
```bash
docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d tailscale
docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env logs tailscale | grep -m1 https://login.tailscale.com
```
Open the link, sign in, and approve the machine `jarvis` in the admin console. Install the Tailscale app on your phone (and this computer, for its browser), sign in with the same account, and approve each device.

## 5. Your first passkey, then your phone
1. On this computer, open `https://jarvis.<your tailnet name>/app/`.
2. Choose **First-time setup**. It asks for the bootstrap token, which is in `~/.jarvis/secrets/bootstrap_token` (copy it the same way as step 3). Then create your passkey.
3. Link the phone: **Settings > Devices > Link a new device** (a passkey check) shows a QR code. Scan it on the phone with Tailscale on, then name the phone and create its passkey.
4. The phone shows a six-digit number. Type it on the computer and choose **Confirm new device**. Full steps: [infra/laptop/README.md](../../infra/laptop/README.md), "Linking the phone".

On an iPhone, **Share > Add to Home Screen** installs the app. Notifications then work too (iOS 16.4 or later).

## 6. Backups
Set them up before you rely on the assistant: [backups.md](backups.md).

## Updating
Watch this repository's **Releases** (and security advisories). To update:
```bash
bash infra/laptop/update.sh --check-only v0.11.0   # verify only
bash infra/laptop/update.sh v0.11.0
```
It applies a release only if all of these hold:
- the tag is signed by the release key pinned in the version you run now;
- the tag's commit is on `main`;
- it is newer than what you run.

It refuses local changes in the checkout. It backs up first, builds from the verified commit, adds any new secret files, restarts (database migrations run first) and runs the self-audit. There is no automatic update.

To go back after a failed update, restore the backup it just made ([backups.md](backups.md)).
