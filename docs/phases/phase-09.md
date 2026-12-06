# Phase 9: Native apps

Status: **Step A (this file), decisions waiting for the owner.** Track A of the parallel build (`docs/ROADMAP.md`, ADR 0019). The roadmap approval (2026-12-04) is the word to start this phase. **No Phase 9 code starts until the owner has answered the decisions below.**
Milestone: `Phase 9 - Native Apps` (#10). Step A issue: #260.
Base: `main` at `23a8017`.
Release tag at completion: `v0.9.0` (proposed at the gate; the owner tags).

## How this phase is built
- Three slices, one PR each, from the latest `main`, targeting `main`, never stacked. Reports go in the PR description.
- Scope is frozen at Step A (this file). A new idea, or a review finding that isn't a real bug or a security hole, becomes an issue for a later phase.
- **File ownership.** This Step A PR creates this file and ADRs 0023 and 0024.
  - Slice 1 owns `apps/mobile` native config, the native module, the core hand-off routes and their migration.
  - Slice 2 owns the push-token migration and the FCM egress purpose.
  - Slice 3 owns `docs/native/` and the privacy policy draft.
  - Track A never edits `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md` or the master brief; it asks the coordinator.
  - ADR numbers 0023 and 0024 are used. Both were free on `main` and in every open PR at `23a8017`.
- **Protected paths.**
  - Slice 1 touches:
    - auth and approval code (the hand-off routes end in a linked device, a step-up or an approval);
    - `.github/workflows/ci.yml`: one added step, the Android bundle export with the secrets check (D11).
  - Slice 2 touches:
    - `packages/guardian/src/jarvis_guardian/egress.py` (the `push_fcm` purpose);
    - auth code: push tokens are removed on sign-out, device revoke and the #117 sweep.
  - Each PR says so at the top; the owner reviews.
- **No store account.** Owner decision 2026-12-05 (#186): no App Store or Play enrollment or submission now. The gate is "ready to submit".
  - Android is tested with a directly installed APK.
  - iOS native checks wait for enrollment and are listed as such at the gate.
  - The owner keeps using the web app on the iPhone (Add to Home Screen, Web Push).

## Goal
The same app as the web app, as installable iOS and Android apps that keep every security property the web app has:
- passkey sign-in and step-up;
- a session bound to a key that can't leave the device (ADR 0016);
- passkey-signed approvals (ADR 0022);
- no public port (rule 13).

Built far enough that submitting to both stores is a list of owner steps, not more engineering.

## Coverage: the brief's Phase 9 line, word by word
Master brief section 10, item 9 (quoted in full): "9. Native apps."

| Brief item | Slice | Issue | Notes |
|---|---|---|---|
| "Native" | 1, 2 | #261, #262, #263, #264, #265 | Native builds of the existing Expo app (one code base, ADR 0001). The web-only pieces get native counterparts: the DPoP key (#262), passkey ceremonies (#263), pairing (#264) and push (#265) |
| "apps" | 1, 3 | #261, #266 | iOS and Android, each built ready to submit: EAS profiles, bundle ids, icons, splash, permission texts (#261), and listing, screenshots, privacy policy, privacy labels, data-safety answers and a submission checklist (#266). Not submitted (owner decision 2026-12-05) |

Other brief and roadmap text that names this work:
| Text | Where | How this phase covers it |
|---|---|---|
| "App (Expo): web first, then iPhone, Android, desktop." | Brief section 5 | iPhone and Android: this phase. **Desktop: not in any slice; shown to the owner as D10** (recommendation: the web app installed as a desktop app, no wrapper) |
| "push" | Brief section 10, item 1; moved here by the owner in Phase 1 (`docs/phases/phase-01.md`, "Phase 1 ships Web Push only. Native push moves to Phase 9"; ADR 0006) | Slice 2 (#265): Android through FCM now; iOS through APNs, written but switched on at enrollment (D5) |
| "Notifications: push; repeated for approvals; phone call only for emergencies." | Brief section 6 | Native push carries the same notification kinds and the same fixed, content-free text as Web Push (ADR 0006); approval reminders unchanged |
| EAS build profiles, app icons, splash, bundle ids, permissions text, store listing text and screenshots, privacy policy, data-safety and privacy-label answers, a written submission checklist | `docs/ROADMAP.md`, owner decisions 2026-12-05 | #261 (profiles, icons, splash, bundle ids, permission texts) and #266 (the rest) |
| "privacy policy" | Brief section 10, item 11 (Phase 11, Track D) | Slice 3 writes the app's privacy policy (stores require one); Phase 11 reuses it for the public release. The coordinator is told so the two tracks don't write two |
| Passkey and DPoP on native | ADR 0016 ("Native apps (Phase 9) aren't covered yet … Native needs a key in the platform key store"; a bearer fallback was rejected) | #262 (device key), #263 (passkey ceremonies), ADR 0023 |
| Pairing with the laptop over Tailscale | ADR 0030 (tailnet path, no Funnel), ADR 0032 (linking with a QR or a typed code) | #264: the native app takes the server address from the link QR, and the link ceremony runs as in ADR 0032 |

## What the native apps need that the web app has (from the code, `main` at `23a8017`)
| Web-only today | Where | Native gap |
|---|---|---|
| DPoP key: non-extractable WebCrypto key in IndexedDB | `apps/mobile/src/api/dpop.ts` | `defaultProver()` returns null on native, so the core refuses every native request (by design, ADR 0016) |
| Passkeys: `navigator.credentials` | `apps/mobile/src/api/webauthn.ts`; `SignInScreen.tsx` says "This browser doesn't support passkeys" | No native passkey path. The core accepts only `https://` origins for the rp id (`settings.py`, `selfaudit/config.py`), so an Android `android:apk-key-hash:` origin is refused |
| Push: service worker + VAPID | `apps/mobile/src/push/webPush.ts`, `services/core/src/jarvis_core/push/` | No APNs or FCM anywhere |
| API address: same origin, or `EXPO_PUBLIC_API_URL` (default `http://localhost:8000`) | `apps/mobile/src/config.ts` | A native app has no origin: it needs the tailnet address |
| Link QR: `https://<tailnet name>/app/#link=<code>`, read from `window.location.hash` | ADR 0032 D7; `LinkDevice.tsx`, `SignInScreen.tsx` | No scanner, no deep link |
| Google connect: full-page redirect | `GoogleSettings.tsx` (native already says "Connect from the web app for now") | Stays web-only (D8) |
| Copy to clipboard: `navigator.clipboard` | `app/(tabs)/drafts.tsx` | `expo-clipboard` on native |
| Session token: sessionStorage (web) / SecureStore `WHEN_UNLOCKED_THIS_DEVICE_ONLY` (native) | `apps/mobile/src/auth/tokenStore.ts` | Already done |
| App config: no bundle id, no package, no `eas.json`, no splash block; an EAS project id exists | `apps/mobile/app.json` | #261 |

## The hard part: passkeys on a tailnet-only host
A passkey belongs to a domain (the rp id). The web app on the laptop uses the laptop's `*.ts.net` name (ADR 0030).

A native app can use passkeys for a domain only if the domain publishes an association file:
- Apple: `apple-app-site-association` (AASA), with the app's Associated Domains entitlement. Apple's servers fetch it from the public internet.
- Android: `assetlinks.json`. Google's Digital Asset Links service fetches it.

The laptop has no public port (rule 13), so neither fetch can reach it. Apple's developer mode can skip its servers, but only for development-signed builds. (Re-checked against Apple's and Google's current documentation at the start of slice 1; a different answer reopens D1.)

So a native passkey can't use the tailnet name directly. The options are in D1. The recommendation keeps everything on the tailnet:
- **The passkey ceremonies run in the system browser sheet.** That is ASWebAuthenticationSession on iOS and Chrome Custom Tabs on Android: the platform's own browser, on the `*.ts.net` origin, using the owner's synced passkeys. Three ceremonies use it: `link`, `step_up` and `approve:<id>`.
- **There is no stand-alone native sign-in.** A native app gets its first session only by linking (ADR 0032), which an already signed-in device confirms with the match number. Recovery codes stay in the web app; after recovering there, the owner links the phone. A "sign in" started by the app could be started by an attacker with their own key and finished by the owner's passkey on a phishing link. Linking already blocks that.
- **The browser sheet has no session**, so the ceremonies need hand-off-scoped routes:
  - options and verify for each kind;
  - a read-only view of the one proposal being approved.

  They reuse the existing WebAuthn verification and the existing approval hashing. They don't reuse the session-protected routes.
- **Step-up and approval hand-offs can be started only by the signed-in app** (its session and a proof from its bound key). A hand-off for linking is public, like `/auth/link/options`.
- **The result goes back like OAuth for native apps (RFC 8252):**
  - A one-time result code is sent only in the redirect to the app.
  - The app checks the `state` it chose.
  - The claim needs the result code, a PKCE-style verifier the app kept, and a proof from the same device key.

  Another app that catches the redirect lacks the verifier and the key. Someone who only holds the ceremony URL lacks the result code.

Approvals keep ADR 0022's exact format: the passkey assertion is over the same canonical proposal hash, made in the browser on the same origin. The executor needs no change. ADR 0023 records this.

## Scope

### Slice 1: native sign-in, pairing and an installable Android build (`phase-09/slice-1-native-core`)
1. **#261 Config and build profiles.**
   - Bundle id and Android package (D2). Display name "Assistant", as now: the assistant name is a user setting, never in the binary.
   - EAS profiles:
     - `development` (dev client);
     - `preview` (Android **APK** for direct install; iOS simulator build);
     - `production` (Android AAB and iOS archive, built but not submitted).
   - Icons and splash from one source image (D3).
   - Permission texts: camera for scanning the link QR; Face ID if the device key asks for it (D4). The default extra Android permissions are blocked.
   - **No over-the-air updates** (`expo-updates` off, D9).
   - The native JS bundle gets the same secrets check as the web bundle (`scripts/check-bundle.mjs`).
   - `expo-clipboard` for Copy.
2. **#262 Device key for DPoP** (ADR 0023). A first-party Expo native module in this repo:
   - Kotlin: Android Keystore, StrongBox when present.
   - Swift: Secure Enclave.
   - It makes a non-exportable P-256 key, returns its public JWK and signs proofs.
   - It plugs into the existing `Prover` interface, so `client.ts` (clock-skew retry included, #113) is unchanged.
   - A missing or broken key store means no proof and no session. No bearer fallback (ADR 0016).
   - Tested on Android (emulator and the owner's device). The iOS code compiles in the iOS build, but can't run on a device before enrollment.
3. **#263 Browser-sheet ceremonies** (ADR 0023, D1).
   - New core routes (protected path: auth and approvals):
     - **Hand-off start.**
       - Takes a ceremony kind (`link`, `step_up`, `approve:<id>`), the app's DPoP proof, a random `state` and the hash of a verifier the app keeps.
       - `link` needs no session, like `/auth/link/options`. `step_up` and `approve:<id>` need the app's session and a proof from its bound key.
       - Returns a one-time ceremony URL on the tailnet origin.
     - **Hand-off-scoped options and verify** for each kind, plus a read-only view of the one proposal being approved. The browser sheet has no session. These reuse the existing WebAuthn verification and approval hashing (ADR 0022). They do not reuse the session-protected routes.
     - **Claim.**
       - Takes the one-time result code from the redirect, the verifier and a DPoP proof from the same key.
       - Returns "linked" (then the ADR 0032 claim), "stepped up" or "approved".
   - **There is no stand-alone sign-in hand-off.** A native app's first session comes only from linking, confirmed with the match number on a signed-in device (ADR 0032).
   - **Hand-offs and result codes:**
     - Single use, live 5 minutes, stored hashed.
     - Rate-limited like link codes.
     - Every outcome is an audit entry (ids and codes only).
   - **The return to the app** is the `jarvis://` scheme, carrying the result code and the `state`. The app checks the `state`. Without the verifier and the key, the code is useless.
   - **The ceremony page says what is being done** ("Approve: Gmail draft to …", "Link a new device"). It ends with "Only continue if you started this in the app".
   - **Security evals:**
     - a claim with another key, without the verifier, or with a wrong `state`;
     - a replayed or expired hand-off or result code;
     - a step-up or approve hand-off started without a session, or by another owner's session;
     - a forged return link;
     - an approval whose proposal changed after the hand-off started.
4. **#264 Server address and pairing.**
   - First run: scan the link QR (`expo-camera`) or paste the link.
   - The app accepts only an `https://` origin (D6) and a link code, then runs the ADR 0032 link ceremony in the browser sheet.
   - It checks the server is reachable and says plainly when it isn't: "Can't reach your server. Is Tailscale on?"
   - The address is kept in SecureStore with the session token.
5. Core tests, app tests (jest native project), security evals, this file's Results.

### Slice 2: native push (`phase-09/slice-2-native-push`)
6. **#265 Push tokens and FCM** (ADR 0024, D5).
   - A native device registers its push token through a session route. One row per device, with `owner_id`. Tokens are sealed and removed on sign-out, device revoke and the #117 sweep.
   - The core sends through **FCM HTTP v1** over a new egress purpose `push_fcm`:
     - `oauth2.googleapis.com` (token);
     - `fcm.googleapis.com` (send, the project's messages path only).
   - Same payload policy as Web Push: a fixed title and text per kind, no content, the app fetches details after opening.
   - **APNs**: an adapter behind the same interface, off until enrollment (it needs an Apple key).
   - Android 13+ notification permission asked at the moment it is useful (Settings → Notifications), not at first launch.
   - Tests with a fake sender; one live push to the owner's Android device at the gate.

### Slice 3: store readiness and the gate (`phase-09/slice-3-store-ready`)
7. **#266 Everything needed to submit**, under `docs/native/`:
   - store listing text (name D7, subtitle, description, keywords, support URL);
   - screenshots from the Android build: phone sizes for Play, and the same screens at iPhone sizes from the Android build or web (D12);
   - privacy policy draft (shared with Phase 11);
   - App Store privacy-label answers and Play data-safety answers (D7);
   - age rating answers;
   - review notes;
   - **a submission checklist**: enroll, create the app records, upload, answer forms, request review, one step per line in the "Your checks" format.
8. Gate: the Android APK installed on the owner's device; the owner's checks; the iOS items listed as "waits for enrollment".

## Rules check (CLAUDE.md, all 13)
| # | Rule | This phase |
|---|---|---|
| 1 | Approval-first | Complies. Native approvals are the same passkey assertion over the same proposal hash (ADR 0022), made in the browser sheet. The executor is unchanged. A native app gets no new way to send anything |
| 2 | No banks, payments, purchases | Complies. No in-app purchases; the store records list the app as free |
| 3 | Gmail and Calendar scopes | Complies. Google connect stays in the web app (D8); no scope changes |
| 4 | Scope guard | Not affected: no agent changes |
| 5 | Activity log written by code | Complies. Hand-off start, claim and refusal, push-token register and remove are audit entries written by code |
| 6 | Provenance | Not affected |
| 7 | Untrusted content quarantine | Complies. Push payloads carry no content, so no email text reaches a notification |
| 8 | Secrets | **Applies.** The FCM service-account key is an environment variable on the host (name only in docs), never logged; the self-audit checks it is well-formed. Signing keys (D9) never enter the repo. The native bundle gets the same no-secrets check as the web bundle. `EXPO_PUBLIC_*` values are public by design and hold no secret |
| 9 | Data-loss filter | Complies. Push payloads are fixed text; nothing from the owner's data crosses FCM or APNs |
| 10 | Multi-user ready | Complies. Hand-offs and push tokens have `owner_id`; one owner's hand-off can't be claimed for another (eval) |
| 11 | Protected paths | **Applies.** Slice 1: auth and approval code (hand-off routes) and one step in `.github/workflows/ci.yml`. Slice 2: `packages/guardian/src/jarvis_guardian/egress.py` (new purpose) and auth code (token removal). Each PR says so at the top; the owner reviews |
| 12 | No third-party marketplaces | Complies. Expo's own modules (`expo-camera`, `expo-notifications`, `expo-web-browser`, `expo-clipboard`) and a first-party native module in this repo. **Expo's push service is not used** (D5); no third-party passkey library is needed (D1) |
| 13 | No public ports; auth everywhere | Complies. The phone reaches the laptop over the tailnet only; the app listens on nothing. Only a `link` hand-off can start without a session (like `/auth/link/options`: rate-limited, needs a DPoP proof, and ends only after a signed-in device confirms the match number). Step-up and approval hand-offs need the app's session. A claim needs the result code, the verifier and a proof from the same key. **D1 option (b) would add a public domain** for association files only (no app data); not recommended |

## Owner decisions needed
Recommendations first. The build follows them unless the owner says otherwise before slice 1 starts.
| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | How native apps use passkeys on a tailnet-only host | (a) **Browser sheet**: ceremonies in ASWebAuthenticationSession / Custom Tabs on the `*.ts.net` origin, result bound to the app's device key (ADR 0023). (b) **Public association domain**: the owner buys a domain; a static site serves only the AASA and `assetlinks.json` files; the core moves to a subdomain on the tailnet with its own certificate; rp id becomes that domain. Native passkey prompts appear in-app. (c) Native apps without passkeys (a device-key-only login) | **(a).** It needs no domain, no public file, no certificate change and no executor change, and the passkeys are the ones the owner already has. Cost: approving shows a browser sheet instead of an in-app prompt (one extra slide-up). (b) can follow at public release (Phase 11) if wanted. (c) breaks ADR 0022 (approvals are passkey assertions) |
| D2 | Bundle id and Android package (permanent once published) | (a) From the owner's GitHub Pages name `gaurav-0704.github.io`: iOS `io.github.gaurav-0704.jarvis` (a hyphen is allowed); Android `io.github.gaurav_0704.jarvis` (a hyphen isn't). (b) A domain the owner owns. Note: `gaurav0704` without the hyphen is a different GitHub account | **(a)**, read from `app.config` with an environment override, so someone forking the repo can build under their own id |
| D3 | Icon and splash | (a) A simple monogram icon made in the repo (SVG source, rendered to every size); the owner approves the look. (b) The owner supplies artwork | **(a)** now; replaceable any time before submission |
| D4 | Device key protection | (a) Key usable when the phone is unlocked (like the session token today). (b) Biometrics on every signing (every request needs a proof, so a prompt on every request; not workable). (c) (a) plus a biometric unlock of the app after it has been in the background for 5 minutes | **(a).** Passkeys already gate sign-in, step-up and approvals with biometrics; (c) can be an app setting later (an issue) |
| D5 | Native push route | (a) **Direct**: FCM HTTP v1 from the core (Firebase project, free; a service-account key on the host); APNs direct at enrollment. (b) Expo's push service (simplest; Expo's servers see every push token and payload, a third party in the path) | **(a).** One fewer party, and payloads stay fixed text either way. Needs one owner step: a Firebase project and its key (variable name only) |
| D6 | Server address on native | (a) Taken from the link QR or link text at first run (`https://` only); changeable by signing out. (b) Typed in Settings. (c) Built into the app at build time | **(a)**, with (b) as the fallback screen. (c) would tie one build to one person's laptop |
| D7 | Store name and privacy answers | Listing name: a neutral product name (working title "Chief of Staff: self-hosted assistant"). "Jarvis" in a store name risks a trademark rejection (Marvel's J.A.R.V.I.S.). The in-app and home-screen name stays "Assistant", and the assistant's name stays a user setting. Privacy label / data safety: the owner's data goes only to their own server and the providers they connect, but **the push SDK creates device identifiers** (Firebase installation ids, push tokens). So declare "device or other IDs, used only for app functionality (notifications), not shared, not for tracking", and nothing else. Final wording is checked against the stores' definitions at submission | **Accept both**; the listing name can change before submission |
| D8 | Google connect on native | (a) Stays in the web app (one-time setup; native says "Connect from the web app"). (b) Through the browser sheet as well | **(a)** for this phase; (b) as an issue if the owner wants it |
| D9 | Updates and signing | (a) **No over-the-air updates**: every change ships as a reviewed, built release (an OTA channel could push code outside PR review). (b) EAS Update. Android signing: EAS-managed keystore (simplest; Play App Signing re-signs at submission) or a keystore the owner keeps in a password manager | **(a), and an EAS-managed keystore** for the preview APK. Revisit signing at submission |
| D10 | Desktop (brief section 5: "then … desktop"; not in the Phase 9 line) | (a) The web app installed as a desktop app (Chrome or Edge "Install"), documented, no new code. (b) A desktop wrapper (Electron or Tauri) as a later phase | **(a)** now; (b) as an issue only if the owner wants a wrapper |
| D11 | Builds in CI | (a) CI keeps checking the native code without building binaries (jest native project, `tsc`, an `expo export` of the Android bundle with the secrets check). Binaries are built with EAS by the owner's account when needed. (b) EAS builds in CI (needs an Expo access token as a CI secret) | **(a).** No new CI secret. It needs one small `.github/workflows/ci.yml` change in slice 1 (the Android bundle export next to the web one), flagged for the owner |
| D13 | Push in builds that other people install (later, at public release) | FCM and APNs credentials belong to whoever publishes the app: one Firebase project and one Apple team are built in. (a) **Owner-only push now**: the build carries the owner's Firebase project, and anyone self-hosting builds the app with their own Firebase project (documented in Phase 11). (b) A push relay the owner runs for other people's servers (a hosted service, against the self-hosted model). (c) Native push only through the store build, with a relay (same as b) | **(a).** Only the owner uses the app until publishing; Phase 11 revisits with the public release |
| D12 | Screenshots for iOS before enrollment | (a) Taken from the Android build and web at iPhone sizes, replaced by real iOS shots at enrollment. (b) Left for enrollment | **(a)**, marked as provisional in the checklist |

## Out of scope for Phase 9
- Enrolling in the Apple Developer Program or Google Play Console, creating store records, uploading or submitting (owner decision 2026-12-05).
- Running the iOS app on a device (needs enrollment); iOS push in use (needs an APNs key).
- In-app passkey prompts through association files (D1 (b)); a public endpoint of any kind.
- A desktop wrapper (D10); a tablet layout beyond what the current screens give.
- Google connect on native (D8); offline use beyond what the app already does.
- Native widgets, watch apps, Siri or assistant integrations, share sheets.

## Definition of done
Every issue: the ten items of `BUILD_PROMPT.md` section 2a, reported pass / fail / n/a in its slice PR. In addition:

| # | Item | Slice |
|---|---|---|
| 1 | A native request without a proof from the device key is refused (no bearer fallback); the key is created non-exportable and in secure hardware where the device has it (checked on Android through the Keystore's key info, reported per device) | 1 |
| 2 | Hand-off security evals, each with a positive control, all refused: a claim with another key, without the verifier or with a wrong `state`; a replayed or expired hand-off or result code; a step-up or approve hand-off without a session or for another owner; a forged return link; a changed proposal. A correct hand-off links, steps up or approves. There is no hand-off that signs in without a confirming device | 1 |
| 3 | Approvals made from the native app verify in the unchanged executor (same assertion format, eval) | 1 |
| 4 | The Android preview APK installs on the owner's device; linking it from a signed-in device, a step-up and an approval work from it (owner, at the gate) | 1 (owner) |
| 5 | No secret in either native bundle (the same check as the web bundle); no over-the-air update channel configured | 1 |
| 6 | Push reaches the owner's Android device with the fixed text only; FCM is reached only through its egress purpose; tokens are removed on sign-out and revoke | 2 |
| 7 | `docs/native/` holds every store answer and a submission checklist an owner can follow without engineering; the privacy policy draft is shared with Phase 11 | 3 |
| 8 | iOS items that need enrollment are listed at the gate as "waits for enrollment", not as passed | 3 |
| 9 | CI green, full tests and security evals pass with counts, smoke passes, a fresh-context review per slice, no attribution lines | 1, 2, 3 |

## Owner actions
1. Decisions D1-D13, before slice 1.
2. Before slice 2: create a Firebase project and a service-account key for FCM, and put it in the host's environment (variable name in `docs/native/push.md`; never in chat). Free.
3. At the gate: install the Android APK on your Android phone (or tell us there isn't one: then an Android emulator on the laptop is used, and "on a real device" waits). Run the "Your checks" list.
4. Later, at enrollment (not this phase): the submission checklist in `docs/native/`.

## Owner decisions (2026-12-05)
- No App Store or Play Store enrollment or publishing now. Phase 9 builds everything needed to publish; the gate is "ready to submit". Android is tested with a directly installed APK; iOS native checks wait for enrollment (`docs/ROADMAP.md`, #186).

## Results
Written by slices 1-3.
