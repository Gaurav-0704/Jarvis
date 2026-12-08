# Jarvis

A self-hosted personal chief of staff. It keeps track of your promises and the people in your life, reads your inbox for bills and deadlines, drafts replies and calendar events for you to approve, and watches its own security. It runs on **your own computer**, uses **your own AI key**, and **never acts outside the system without your passkey approval**.

The assistant's name is yours to choose (Settings). "Jarvis" is only the project's name.

## What it never does
- **Send anything on its own.** Agents propose; you approve each outbound action with your passkey, and only a separate executor runs it after checking that approval. Gmail access is read and drafts only: it can't send email.
- **Touch money.** No banking, payments or purchases, by design.
- **Phone home.** Your instance never contacts this project: no telemetry, no update checks. Updates are signed releases you apply yourself.
- **Open a public port.** Your phone reaches your computer over your own private Tailscale network.

Security is enforced in code, not in prompts:
- a default-deny policy gate;
- a data-loss filter before every model call, log or outbound message;
- a hash-chained activity log written only by code;
- a kill switch, and a "stop all outbound" switch;
- a Guardian that watches and alerts;
- a self-audit command.

## What you need
- **An always-on computer:** Windows 11 with WSL2, or Linux, with Docker. It is the server; alerts happen only while it is on.
- **[Tailscale](https://tailscale.com)** on that computer and your phone (free for personal use).
- **An Anthropic Console API key**, with your own spend limit. The app adds its own daily and monthly caps.
- **Optional:**
  - a Google Cloud project for Gmail and calendar (your own OAuth client; step-by-step in the docs);
  - a Twilio account, only if you turn on emergency phone calls (built, off by default; push alerts are the default).

**What it costs:** your Anthropic usage, under the caps you set. Everything else above has a free tier for one person; Twilio is paid, and only needed if you turn calls on.

## Install
**There is no installable signed release yet.** No release key is pinned (`infra/release/allowed_signers` is empty), so `infra/laptop/update.sh` refuses every tag. Until the first signed release, you can install from `main` at your own risk: it is work in progress and not reviewed for outside use.

In WSL (or a Linux shell), with Docker running:
```bash
git clone https://github.com/Gaurav-0704/Jarvis.git
cd Jarvis
bash infra/laptop/install.sh
```
It asks for your tailnet name and your Anthropic key, starts everything, and runs the self-audit. It then lists the next steps:
- join your tailnet;
- create your passkey;
- link your phone;
- set up backups.

The full guide is [docs/self-hosting/](docs/self-hosting/README.md).

## Docs
- [Self-hosting guide](docs/self-hosting/README.md): install, phone, updates, your AI key, Google, push, backups, safety switches
- [Privacy policy](docs/privacy-policy.md)
- [Security policy](SECURITY.md): reporting a vulnerability, how fixes ship
- [Contributing](CONTRIBUTING.md)
- [docs/master-brief.md](docs/master-brief.md): what this is and why
- [docs/adr/](docs/adr/): architecture decisions
- [docs/security/threat-model.md](docs/security/threat-model.md)

AI tools are used in building this project; every change is reviewed by the maintainer.

## License
MIT. See [LICENSE](LICENSE).
