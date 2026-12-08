# App Store privacy label and Google Play data safety (#266)

These are draft answers for the native app as it is built today (#261). Check each one against the stores' current definitions when you submit (D7).

## The facts the answers rest on
- **Self-hosted.** The app talks only to the operator's own server, over their private network (Tailscale). The publisher of the store listing runs no server for other users and receives nothing from them: no analytics, crash reporting, advertising or tracking SDK. See `docs/privacy-policy.md`.
- **No native push yet.** Native push (#265: FCM and APNs) is deferred, so the app contains no Firebase or other push SDK and creates no push token or installation id.
- **Permissions** (#261): Android has `INTERNET` only. iOS shows no permission prompt: no camera, microphone, location, contacts, photos or Face ID.
  - The native device key (#262, deferred) may need a biometric permission (Face ID text on iOS, `USE_BIOMETRIC` on Android) if it ever asks for biometrics (D4 says it doesn't). If it does, add the permission and update both answers here in the same PR.
- **On the device:** the session token, in the iOS Keychain or Android Keystore through `expo-secure-store`. Nothing else is stored.

## App Store: App Privacy ("nutrition label")
**Answer: Data Not Collected.**

Apple counts data as "collected" when it is sent off the device in a way the developer, or the developer's third-party partners, can access. Here, everything the app sends goes to the user's own server, which the developer can't access. So no data type is collected:
- Contact info, Health, Financial, Location, Contacts, User content, Browsing and search history, Identifiers, Purchases, Usage data, Diagnostics, Sensitive info and Other: **not collected**.
- **Tracking:** No.

Two things change this answer:
- **Native push (#265) ships.** Declare **Identifiers → Device ID**, used for App Functionality only, not linked to identity and not used for tracking (D7). In "What it gets", list Apple Push Notification service and FCM.
- **The listing is published for others to use against a server the publisher runs** (for example a hosted demo). Then that server's data is collected, and the label must list it. Today no such server exists.

## Google Play: Data safety
**Answer: No data collected, and no data shared.**
- **Does your app collect or share any of the required user data types?** No. Same reasoning as Apple: the data goes to the user's own server, which the developer can't access.
- **Is all of the user data collected by your app encrypted in transit?** Yes. The app reaches the server over HTTPS on the tailnet, and Tailscale encrypts the traffic as well.
- **Do you provide a way for users to request that their data is deleted?**
  - The operator can delete the whole instance.
  - Disconnecting Gmail deletes everything synced from it, with a receipt.
  - See the privacy policy, "Keeping and deleting".
- **Data shared with third parties:** none by the developer. The providers that receive data are the operator's own accounts or the user's own setup, all described in the privacy policy, "What leaves the computer":
  - Anthropic, Google and Twilio, under the operator's own accounts;
  - Tailscale, the private network the app uses to reach the server. Its coordination service sees device names and addresses, not content;
  - the browser's push service (Google, Apple, Mozilla or Microsoft), for Web Push only. It gets an encrypted notification with fixed text. The native app sends no push until #265.

When native push (#265) ships, declare **Device or other IDs: collected, for App functionality, not shared, processed ephemerally: no** (D7).

## Google API data (if the store asks)
Gmail and Calendar are connected from the web app, not the native app (D8). The privacy policy's "Google user data" section covers Limited Use.
