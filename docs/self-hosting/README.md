# Self-hosting guide

Everything runs on **your own computer**: your data, your keys, your accounts. Nobody else's server is in the path, and your instance never contacts this project (ADR 0039).

| Page | What it covers |
|---|---|
| [Install, phone, updates](install.md) | One-command install, your tailnet, your first passkey, linking your phone, updating to a signed release |
| [Your AI key and spend caps](ai-key.md) | The Anthropic key: where it lives, the caps, changing it |
| [Gmail and calendar](google.md) | Your own Google Cloud project and OAuth client, step by step, and the 7-day limit in Testing mode |
| [Notifications](push.md) | Web Push to the installed app (the default), and building your own native app |
| [Backups](backups.md) | Encrypted nightly backups, the off-site folder, restoring |
| [Safety switches and the self-audit](safety.md) | Kill switch, stop all outbound, the Guardian, the self-audit |
| [Emergency calls](../emergency-calls.md) | Your own Twilio account, so the server can phone you when a serious alert goes unanswered |
| [A public address (optional, not live yet)](relay.md) | Your own relay on a small VPS, so assistants outside your tailnet can reach you; costs first |

## Before you start
- **A computer that stays on:** Windows 11 with WSL2 (Ubuntu) and Docker Desktop, or Linux with Docker Engine and Compose v2. The assistant only works, and only alerts you, while it is on and awake.
- **Tailscale** on that computer and your phone, signed in to the same account.
- **An Anthropic Console account and API key.** Set a spend limit in the Console as well.
- **Optional:** a Google account for Gmail and calendar; a Twilio account for emergency calls.

## What each piece costs
| Piece | Cost |
|---|---|
| This software | Free (MIT licence) |
| Tailscale | Free personal plan |
| Anthropic API | Pay as you go; capped by your Console limit and by the app's own daily and monthly caps |
| Google Cloud project | Free for this use (Gmail and Calendar APIs) |
| Twilio (only for emergency calls) | A monthly number fee plus per-minute calls; check the current prices first |

Prices are the providers'. Check their sites; nothing here is a quote.
