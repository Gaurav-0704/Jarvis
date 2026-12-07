# ADR 0006: Web Push with fixed payloads, built-in crypto, and a push-host allowlist

Status: proposed (Phase 1, issue #32). Accepted when the Phase 1 PR merges.

## Context
Phase 1 needs push notifications. The owner decided (2026-11-22) that Phase 1 ships **web push only** and native push (FCM/APNs) moves to Phase 9. On iPhone, web push works only for a web app added to the Home Screen (iOS 16.4+). Pushes travel through third-party push services (Google, Mozilla, Apple, Microsoft).

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **Implement RFC 8291 (aes128gcm) and RFC 8292 (VAPID) on `cryptography`** (`jarvis_core/push/webpush.py`, about 100 lines) | `pywebpush` (pulls in `aiohttp` and `requests`); `http-ece` (only a source tarball, so an unpinned build step) | No new dependencies. Built from standard primitives (ECDH P-256, HKDF-SHA-256, AES-128-GCM, ES256). Verified against the RFC 8291 Appendix A vector, and cross-checked once against the reference `http_ece` (50 random round trips) |
| 2 | **Fixed payloads only:** a `Kind` enum (`approval_waiting`, `test`) maps to a constant title, body and path. There's no free-text parameter | Sending a summary of the approval | Push services are third parties. Nothing about the owner's data leaves in a push. The owner opens the app to see details |
| 3 | **Push-host allowlist:** an endpoint must be https, on port 443, with no userinfo, on `fcm.googleapis.com`, `updates.push.services.mozilla.com`, `*.push.apple.com` or `*.notify.windows.com`. Redirects are never followed, and the check runs again before every send | Any https URL | A stored subscription would otherwise let the server POST to arbitrary URLs (SSRF to cloud metadata or the private network) |
| 4 | **Subscriptions are envelope-encrypted** (endpoint and keys; AAD = owner and device). A SHA-256 of the endpoint de-duplicates them. They're deleted when their device is revoked or the push service returns 404/410 | Plaintext rows | An endpoint plus its keys is a capability to message the device |
| 5 | **Reminders:** a pending, unseen, unexpired approval is re-notified every 2 h, at most 5 times. Opening it (`GET /approvals/{id}`) marks it seen. Run with `python -m jarvis_core.push remind` | A scheduler service now | No real approvals exist until Phase 3. Scheduling (Railway cron or the Postgres job queue) is decided then |
| 6 | **The service worker** shows only the fixed fields, resolves paths inside its own scope (`/app/`), opens same-origin windows only, and caches nothing | A full PWA cache | Keeps it a small, auditable notification relay |

## Consequences
- The owner sets `JARVIS_VAPID_PRIVATE_KEY` and `JARVIS_VAPID_SUBJECT` on Railway (OWNER_ACTIONS #7). Push stays off until then.
- Native push (Expo, FCM credentials, APNs) comes with the native apps in Phase 9.

## Amendment 2026-12-06: daily use on the iPhone Home Screen app (Phase 9 re-plan, #313)
Native push is deferred (ADR 0024), so Web Push is how the phone gets alerts. These changes make it dependable:
- **Decision 5, scheduled.** The job worker runs the reminders on every pass (#197).
  - No reminder goes to an owner whose kill switch is on; their approvals keep their count.
  - One push per owner per pass, and each approval waits 2 h between reminders. So a laptop waking from sleep sends one reminder, not a backlog.
  - Nothing is sent or counted while push isn't set up, or when the reminder reached no device (none subscribed, or every send failed). So turning push on later still brings the reminders.
- **Renewal.**
  - The worker handles `pushsubscriptionchange`: it only re-subscribes with the same server key, because it has no session.
  - When the app opens or comes back, it compares its subscription's endpoint hash with the server's `endpoint_sha256` and sends the subscription again if they differ.
  - A subscription made with an old server key is replaced. When the server holds none (the push service answered "gone"), the browser's subscription is replaced too, because the browser can keep returning the same dead endpoint. The "Turn on" button always makes a fresh one.
  - Renewal never asks for permission. It never turns notifications back on where the owner turned them off, and never for someone else signed in on the same browser: the device keeps a local flag holding the id of the owner who turned them on, or "off", with no subscription data. Turning off asks the server first, so a failed request leaves both sides on.
- **Status in Settings.** `GET /push/config` adds three fields: `endpoint_sha256` (a hash, never the endpoint), `last_delivered_at` and `failing`. `POST /push/test` adds `this_device` (`sent`, `failed`, `removed` or `none`). So Settings can say whether the test reached this device, and when the last notification did. "Delivered" means the push service accepted it; the phone's own notification settings still decide whether it shows.
- **Signed-out devices (#255).** The unbound-session sweep (#117) stops push on a device whose sessions it revokes, as sign-out does, unless that device still has a live session (not revoked and not expired).
