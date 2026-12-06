# ADR 0023: Native sign-in: passkey ceremonies in the system browser sheet, DPoP with a hardware device key

Status: **accepted by the owner, 2026-12-05** ("accept D1-D13 as recommended"), from the Phase 9 Step A PR (D1, D4 in `docs/phases/phase-09.md`). Issues #262, #263, #264. Extends ADR 0016 (session binding) and ADR 0032 (device linking) to native apps; leaves ADR 0022 (signed approvals) unchanged.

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
| 1 | **Passkey ceremonies on native run in the system browser sheet**: ASWebAuthenticationSession (iOS) and Chrome Custom Tabs (Android), on the tailnet origin, with the same rp id. The browser sheet has no session, so it uses **hand-off-scoped options and verify routes** (and a read-only view of the one proposal being approved). They reuse the existing WebAuthn verification and the ADR 0022 proposal hashing; they don't reuse the session-protected routes | The passkeys the owner already has keep working, no association file or public domain is needed, and the executor's assertion check (ADR 0022) is untouched |
| 2 | **Three kinds only: `link`, `step_up`, `approve:<id>`. There is no stand-alone sign-in.** A native app's first session comes only from linking (ADR 0032), which a signed-in device confirms with the match number. Recovery stays in the web app. `step_up` and `approve:<id>` can be started only by the app's session, with a proof from its bound key | A sign-in hand-off could be started by an attacker with their own key and finished by the owner's passkey on a phishing link, giving the attacker a session. Linking's confirmation on another device blocks that; step-up and approval need a session the attacker doesn't have |
| 3 | **The result returns as in OAuth for native apps (RFC 8252, with PKCE):** the app starts a hand-off with a random `state` and the hash of a verifier it keeps, plus its DPoP proof. A one-time result code goes back only in the `jarvis://` redirect. The app checks the `state`. The claim needs the result code, the verifier and a proof from the same key. Hand-offs and result codes are single use, 5 minutes, stored hashed and rate-limited like link codes; start, claim and every refusal are audit entries (ids and codes only) | Another app registering the same URL scheme can catch the code but has neither the verifier nor the key; someone holding only the ceremony URL has no result code |
| 3a | **The ceremony page says what is being done** ("Link a new device", "Approve: Gmail draft to …") and "Only continue if you started this in the app" | The passkey prompt alone doesn't tell the owner what they are confirming |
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
- **Signing in on a phone means linking it from a signed-in device** (the web app on the iPhone or the laptop). There is no stand-alone native sign-in screen.
- **New core routes** are a protected-path change (auth and approvals): hand-off start, the hand-off-scoped options and verify, and the claim. They come with security evals:
  - another key, a missing verifier, a wrong `state`;
  - replay and expiry;
  - a step-up or approve start without a session, or for another owner;
  - a forged return link;
  - a changed proposal.
- **Testing:**
  - Android is tested on the emulator and the owner's device with a directly installed APK.
  - The iOS module compiles but can't run on a device until enrollment.
  - The Secure Enclave isn't available in the iOS simulator.
- **To re-check at the start of slice 2** against Apple's and Google's documentation:
  - whether ASWebAuthenticationSession and Custom Tabs offer the platform's passkeys;
  - the association-file requirement this ADR depends on.

  A different answer brings D1 back to the owner.

## Notes from the slice 2a security review (2026-12-06, #263)
- **Step-up and approve take effect at the page's verify, not at the claim.** The step-up is applied to the app's session, or the approval is signed, when the owner's passkey checks out in the browser sheet. The claim only tells the app. So for these two kinds, security rests on the hand-off token:
  - it is 256 bits, stored hashed and single use;
  - it lives 5 minutes;
  - it is handed only to the session that started it, in the fragment of the URL it opens;
  - and the owner's passkey is still required.

  The verifier and key check (PKCE) is what protects the **link** kind, where the claim hands over the link id and match number.
- **Link with an attacker-made URL.** The link page takes the app's key thumbprint and verifier hash from the fragment, with no proof. A crafted URL works only if all of the following happen:
  - the owner types a link code they started themselves into it;
  - an attacker's app on the owner's own phone catches the custom-scheme redirect (possible on Android);
  - the owner then types the attacker's match number on their signed-in device.

  The typed match number (ADR 0032) is the last check. Showing a short fingerprint of the app's key on both the page and the app is a follow-up (#301).
- **A caught code can end a hand-off.** An app that catches the redirect can send a bad claim, which ends the hand-off (a refused claim is final). That is a denial of service only: the owner starts the step, approval or link again. A replayed claim proof ends it the same way.
- **Browser history.** The page removes the fragment from the address bar after reading it. A Custom Tab shares the browser profile's history, so the first entry may still hold the token. It is single use and dies in 5 minutes.
- **The page signs only what it showed.** If the payload `options` returns differs from the one `view` displayed, the page refuses before the passkey prompt.
