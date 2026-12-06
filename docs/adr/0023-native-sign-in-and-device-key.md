# ADR 0023: Native sign-in: passkey ceremonies in the system browser sheet, DPoP with a hardware device key

Status: **proposed** in the Phase 9 Step A PR (2026-12-05), for the owner's decision (D1, D4 in `docs/phases/phase-09.md`). Issues #262, #263, #264. Extends ADR 0016 (session binding) and ADR 0032 (device linking) to native apps; leaves ADR 0022 (signed approvals) unchanged.

## Context
- **The web app has two guarantees.**
  - A session is bound to a non-extractable WebCrypto key: every request carries a proof (ADR 0016).
  - Approvals and step-up are WebAuthn assertions on the server's origin (ADR 0022).
- **What blocks native apps:**
  - ADR 0016 says native apps need a key in the platform key store, and rejected a bearer fallback.
  - The v1.0 host is the owner's laptop on a private tailnet, with no public port (ADR 0017, ADR 0030, rule 13). Its origin is a `*.ts.net` name.
  - A native app can use passkeys for a domain only when that domain publishes an association file (AASA for iOS, `assetlinks.json` for Android), and Apple's and Google's servers must fetch that file from the public internet. A tailnet-only name can't serve it.
  - The core also accepts only `https://` origins, so the Android app origin (`android:apk-key-hash:…`) is refused today.

## Decisions
| # | Decision | Why |
|---|---|---|
| 1 | **Passkey ceremonies on native run in the system browser sheet**: ASWebAuthenticationSession (iOS) and Chrome Custom Tabs (Android), on the tailnet origin. The page is the existing web app route; the WebAuthn code and rp id don't change | The passkeys the owner already has keep working, no association file or public domain is needed, and the executor's assertion check (ADR 0022) is untouched |
| 2 | **A hand-off binds the ceremony to the app's device key.** The app starts a hand-off with a DPoP proof (thumbprint `jkt`), a kind (`sign_in`, `link`, `step_up`, `approve:<id>`) and a random state, and gets a one-time ceremony URL. After the page finishes, the app claims the result with a proof from the same key. A session made this way is bound to that `jkt` | Same pattern as ADR 0032's link claim: whoever catches the return link or the URL has nothing usable without the key |
| 3 | **Hand-off ids are single use, 5 minutes, stored hashed, rate-limited like link codes**; start, claim and every refusal are audit entries (ids and codes only). The return link (`jarvis://…`) carries only the hand-off id | A custom URL scheme can be registered by another app; the id alone is worthless (decision 2) |
| 4 | **An approval made through a hand-off is the same assertion over the same canonical proposal hash** (ADR 0022). If the proposal changes between start and finish, it is refused as today (`payload_changed`) | No new approval format, so no new attack surface in the executor |
| 5 | **The DPoP key on native is a non-exportable P-256 key in the platform key store** (Android Keystore, StrongBox when present; iOS Secure Enclave), made and used by a first-party Expo native module in this repo, behind the existing `Prover` interface. It is usable while the phone is unlocked; biometrics stay with the passkey ceremonies (D4) | Matches the web key's guarantee (can't be copied out), with no third-party library (rule 12) and no change to the client or the core's DPoP check |
| 6 | **No fallback.** No key store or a failed key means no proof and no session; no bearer tokens on native | ADR 0016: a fallback would be a bypass |
| 7 | **The server address comes from the link QR or link text** (`https://` only) at first run; the app keeps it with the session token | One app build works for any owner's laptop; nothing about a person's server is built in |

## Alternatives
- **In-app passkey prompts via a public association domain**: the owner owns a domain, a static site serves only the two association files, and the core moves to a subdomain on the tailnet with its own certificate. It gives a nicer prompt, but it adds a domain, a certificate set-up and a public site, and it changes the rp id, so every existing passkey must be re-created. A possible later step for the public release (Phase 11).
- **A device-key-only login on native** (no passkeys): approvals would need a second signature format in the executor. Rejected: it weakens ADR 0022 and widens a protected path.
- **A JavaScript key in SecureStore** (Keychain/Keystore-encrypted at rest, but readable by the app's code): simpler, but weaker than the web key's non-extractable guarantee. Rejected.

## Consequences
- **Approving on the phone** shows a short browser sheet with the system's passkey prompt instead of an in-app prompt.
- **New core routes** (hand-off start and claim) are a protected-path change (auth and approvals). They come with security evals: another key, replay, expiry, another owner, a forged return link, a changed proposal.
- **Testing:**
  - Android is tested on the emulator and the owner's device with a directly installed APK.
  - The iOS module compiles but can't run on a device until enrollment.
  - The Secure Enclave isn't available in the iOS simulator.
- **To re-check at the start of slice 1** against Apple's and Google's documentation:
  - whether ASWebAuthenticationSession and Custom Tabs offer the platform's passkeys;
  - the association-file requirement this ADR depends on.

  A different answer brings D1 back to the owner.
