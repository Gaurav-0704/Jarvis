# Security policy

Jarvis reads your email and calendar and keeps notes about the people in your life, so security problems come first.

## Reporting a vulnerability
**Don't open a public issue.** Use GitHub's private vulnerability reporting: the repository's **Security** tab > **Report a vulnerability**. Include what you found, how to reproduce it, and what an attacker could do with it. If you can't use that form, open an issue that says only "security contact requested", with no details.

## What happens next (targets for a single maintainer, not guarantees)
| Step | Target |
|---|---|
| Acknowledge your report | within **3 days** |
| Fix a **critical** issue (remote compromise, approval bypass, data exposure) | within **7 days** |
| Fix a **high** issue | within **30 days** |
| Fix anything else | in the next release |

You'll be told the assessment and the fix. You'll be credited in the advisory if you want.

## Supported versions
Only the **latest release** gets fixes. Each fix is published as:
- a **GitHub security advisory**, naming the issue and the **minimum safe version**;
- a **release**, an owner-signed tag whose notes name the fix.

## How a fix reaches your instance
Your instance never contacts this project: no telemetry, no update check, no auto-update (ADR 0039). To get fixes:
1. **Watch** this repository for releases and security advisories (Watch > Custom > Releases, Security alerts).
2. **Update** with `bash infra/laptop/update.sh <tag>`. It applies a release only if:
   - it is signed by the release key pinned in your installed version;
   - it is on `main`;
   - it is newer than what you run.

   It backs up first.

## Design commitments
- **Approval-first:** agents only propose. Every outbound action needs your passkey approval, and only the executor runs it after checking that approval.
- **Narrow Google access:** read and drafts only, no send scope. Calendar is limited to the calendar the app creates.
- **No money:** no payments or purchases.
- **Checks before every action:** a default-deny policy gate on every tool call, and a data-loss filter before every model call, log and outbound message.
- **Activity log written by code:** append-only and hash-chained, never written by the AI.
- **Secrets:** never committed, and tokens are encrypted at rest. Each instance has its own keys and credentials.
- **No public port:** phones connect over your own tailnet.
- **First-party integrations only:** no third-party plugin marketplace.
