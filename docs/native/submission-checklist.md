# Submission checklist (#266)

This is the full list of steps for **when the owner decides to publish**. Nothing here is done now (owner decision, 2026-12-06: no enrollment, no publishing, no paid accounts). Paid steps are marked **(paid)**.

## Before any of the steps: engineering that is still deferred
The native app can't sign in yet. These issues were closed as deferred and are reopened when the owner decides to publish (`docs/phases/phase-09.md`, "Re-plan"):
- [ ] #262: the native device key (Android Keystore, Secure Enclave). Without it there is no proof and no session (ADR 0016).
- [ ] #263, native half: the claim client and its deep-link route.
- [ ] #264: native pairing and the server address.
- [ ] #265: native push (FCM and APNs), plus its privacy-answer change (`privacy-answers.md`) and the Alerts line in the description (`store-listing.md`).
- [ ] Review access: choose an option in `review-and-rating.md`. The recommendation is the free in-app demo mode.
- [ ] Run `npm run check:native` and the native config tests. Add a CI step for `check:native` (D11; a `.github` change).

## Your checks: Google Play
1. **(paid)** Create a Google Play developer account (a one-time fee) and verify your identity.
2. Make the repository public, so the support and privacy-policy URLs work. Turn on GitHub Pages for `docs/` (Phase 11, D9).
3. Build the release bundle: `docs/native/building.md`, production profile. Run it locally (`eas build --local --profile production --platform android`, or prebuild plus `gradlew bundleRelease`) with an upload key you keep in a password manager.
4. In Play Console, create the app. Name and descriptions come from `store-listing.md`; set free, no ads.
5. Fill in Data safety from `privacy-answers.md`.
6. Fill in the content rating questionnaire from `review-and-rating.md`.
7. Fill in App access with the review notes and the demo details.
8. Upload the screenshots (`screenshots.md`) and the icon (`apps/mobile/assets/icon.png`).
9. Upload the bundle to the internal testing track and install it on your Android phone. Check linking, step-up, an approval and push.
10. Run a closed test if Play asks for it. New personal accounts must run one with testers for a set period before production.
11. Promote to production and send for review.

## Your checks: App Store
1. **(paid)** Enroll in the Apple Developer Program (a yearly fee).
2. Register your iPhone, then build with EAS internal distribution or Xcode. Check linking, step-up, an approval and APNs push. The native iOS checks are listed as "waits for enrollment" until now.
3. In App Store Connect, create the app with the bundle id `io.github.gaurav-0704.jarvis` (`app.config.ts`).
4. Name, subtitle, keywords, description and URLs come from `store-listing.md`.
5. Fill in App Privacy from `privacy-answers.md`.
6. Fill in the age rating from `review-and-rating.md`.
7. Upload the screenshots (`screenshots.md`).
8. Archive and upload the build (Xcode, or `eas build --local --profile production --platform ios` on a Mac). Export compliance needs no form: `usesNonExemptEncryption` is false.
9. Add the review notes and demo details, then submit for review.

## After either store
- The bundle id and package are permanent from the first upload.
- Every update is a new reviewed build. There are no over-the-air updates (D9).
