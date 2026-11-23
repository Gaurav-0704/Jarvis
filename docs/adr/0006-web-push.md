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
