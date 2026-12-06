# ADR 0024: Native push direct to FCM and APNs; releases only as reviewed builds

Status: **accepted by the owner, 2026-12-05** ("accept D1-D13 as recommended"), from the Phase 9 Step A PR (D5, D9, D11 and D13 in `docs/phases/phase-09.md`). Issues #261 and #265. Extends ADR 0006 (Web Push) and ADR 0020 (egress allowlist). **Amended 2026-12-06:** the owner enrolled in the Apple Developer Program, so the APNs adapter (`push_apns`, `api.push.apple.com`) is switched on in slice 3 rather than at a later enrollment; everything else stands. **Amended again 2026-12-06 (#313):** the owner withdrew enrollment; no paid accounts and no publishing now. Native push (FCM and APNs) is **not built in Phase 9**: it is deferred with the native app, and the decisions below apply when it is built. Until then the iPhone and the laptop use Web Push (ADR 0006). Decisions 6-8 (no OTA, CI without binaries, EAS-managed keystore) still shape the store-ready config in the last Phase 9 slice.

## Context
- Phase 1 shipped Web Push only. Native push moved to Phase 9 (ADR 0006).
- **Native push routes:**
  - Android delivers push through Firebase Cloud Messaging (FCM). iOS delivers it through APNs, which needs an Apple Developer account, and enrollment is deferred (owner decision 2026-12-05).
  - Expo offers a push service that sits in front of both. It holds the FCM and APNs credentials, and it sees every token and payload.
- **Updates and CI:**
  - Expo also offers over-the-air (OTA) JavaScript updates. Those reach installed apps without a store build.
  - EAS builds can run in CI with an Expo access token.

## Decisions
| # | Decision | Why |
|---|---|---|
| 1 | **The core sends native push directly**: FCM HTTP v1 for Android now, and an APNs adapter (token-based, `.p8` key) behind the same interface, switched on at enrollment. Expo's push service is not used | One fewer party sees the owner's device tokens and the timing of their notifications. Payloads are fixed text either way |
| 2 | **A new egress purpose `push_fcm`**: `oauth2.googleapis.com` for the access token, and `fcm.googleapis.com` `POST` on the project's `messages:send` path only. At enrollment, `push_apns` adds `api.push.apple.com` | ADR 0020: one purpose per destination with the narrowest host and path list |
| 3 | **Same payload policy as Web Push**: a fixed title and text per notification kind, no content, no ids an outsider could use; the app fetches details after opening | Rules 7 and 9: nothing from email or the owner's data crosses Google or Apple |
| 4 | **Tokens:** one row per device with `owner_id`, sealed at rest, registered through a session route, removed on sign-out, device revoke and the unbound-session sweep (#117). An FCM "unregistered" answer deletes the row | Rule 10; no pushes to a device that no longer belongs to the owner |
| 5 | **Credentials**: the FCM service-account key is a host environment variable, never logged or committed, and checked as well-formed by the self-audit. The APNs key follows the same rule at enrollment | Rule 8 |
| 6 | **No over-the-air updates.** `expo-updates` is off; every change reaches the phone as a built release from reviewed code on `main` | An OTA channel can change app code outside PR review and outside the store review. That doesn't fit protected paths (rule 11) |
| 7 | **CI checks native code without building binaries**: the jest native project, `tsc`, and an `expo export` of the Android bundle with the same no-secrets check as the web bundle (one added step in `.github/workflows/ci.yml`, flagged for the owner in slice 2). Binaries are built with EAS from the owner's account when needed; no Expo token in CI | No new CI secret; the binaries come from the same reviewed commit |
| 8 | **Android signing for the preview APK** uses an EAS-managed keystore. It is reviewed again at Play submission, where Play App Signing takes over the release key | Simplest path to a directly installed APK; the choice is revisited before anything is published |
| 9 | **Push credentials belong to the publisher.** The build carries the owner's Firebase project (and, at enrollment, the owner's Apple team), so only the owner's server can push to it. Anyone else self-hosting builds the app with their own Firebase project; Phase 11 documents that (D13) | No hosted push relay, which would go against the self-hosted model |

## Alternatives
- **Expo push service**: less code, and it handles both platforms. Rejected for now because it adds a third party to the path (decision 1). It could be reconsidered if the direct APNs adapter proves costly at enrollment.
- **EAS Update for fast fixes**: rejected (decision 6). A fix goes out as a new build.
- **EAS builds in CI**: rejected for now (decision 7). It would need an Expo token as a CI secret, which can be added later in a reviewed `.github/` change.

## Consequences
- **Owner step before slice 3:** a Firebase project (free) and a service-account key on the host. Only the variable name is in the docs.
- **iOS push waits** for enrollment and an APNs key. Until then the iPhone keeps Web Push through the Home Screen web app.
- **Every app change means a new build** and a reinstall of the APK, or a store update later. That's slower, and deliberate.
