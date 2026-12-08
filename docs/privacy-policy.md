# Privacy policy

Last updated: 2026-12-07.

This policy covers the **Jarvis software** (this repository and the apps built from it) and the instance its maintainer runs for their own use. Jarvis is **self-hosted**:
- Each instance runs on its operator's own computer, with the operator's own keys and accounts.
- **The project and its maintainer receive no data from your instance**: no telemetry, no analytics, no crash reports, no update checks.

The person who runs an instance (the **operator**) is responsible for the data in it. If you use an instance someone else runs, ask them about it; this policy describes what the software does.

## What the software stores, and where
Everything below is stored **on the operator's computer**, in its database, and nowhere else unless listed under "What leaves the computer":
- **Your account:**
  - a display name;
  - the assistant's name you chose, your time zone and settings;
  - your devices, with their passkeys' **public** keys (the private keys never leave your devices);
  - sessions and recovery-code hashes.
- **What you give it:** chat messages, tasks, commitments, notes about people (what they mentioned, dates, open promises), and the drafts and events you approve or reject.
- **From Gmail, if you connect it:**
  - for synced emails, the visible text, the sender's address and domain, the subject and Google's message id (to show you the source of each item), and your Google account's address;
  - the items found in them (bills, due dates, invites, orders, deadlines);
  - the Google tokens.
- **For emergency calls, if you set them up:** your phone number and a record of each call (time and outcome). Verification codes are kept only as hashes.
- **For notifications:** each device's push subscription address.
- **The activity log:** an append-only, tamper-evident record of what the system did (ids and fixed codes, not message content), and a ledger of model-call costs.

Sensitive fields are **encrypted in the database** with keys only the operator holds: Google tokens, email text, names and the phone number among them.

## What leaves the computer, and only when you turn it on
| Recipient | What it gets | When |
|---|---|---|
| **Anthropic** (the AI model provider) | The text a task needs, **after a filter removes** card and account numbers, SSNs, passwords and one-time codes. It goes under the **operator's own API key and account** | When the assistant does a task that needs the model |
| **Google** | Requests to read your Gmail, and to create drafts and events on the app's own calendar if you allow those. Under the **operator's own Google OAuth client** | Only after you connect Gmail |
| **Your browser's push service** (Google, Apple, Mozilla or Microsoft, depending on the browser) | An encrypted notification with a **fixed generic text**, never content. Each push also carries the instance's contact address (`JARVIS_VAPID_SUBJECT`: its own `https://` address by default, or an email address if the operator sets one), as Web Push requires | Only on devices where you turned notifications on |
| **Twilio** | Your phone number and a fixed sentence to speak ("there is an urgent security alert"; or a verification code; or a test message) | Only if the operator set up emergency calls and you turned them on |
| **Tailscale** | The private network between your devices. Traffic is encrypted end to end; Tailscale's coordination service sees device names and addresses, not content. The HTTPS certificate for the server's name means that name (for example `jarvis.tail1234.ts.net`, which includes the tailnet name) appears in public certificate-transparency logs | Always (it is how your phone reaches the computer) |
| **A cloud-synced folder** (for example OneDrive) | **Encrypted** backup files. The provider sees file names, sizes and times, not content | Only if the operator sets an off-site backup folder |

**Nothing is sent without your approval:** no email, message, booking or call goes to anyone without your passkey approval. The one exception is the emergency call to your own number, which you approve once, in advance, as a standing approval. Gmail access can't send email.

**Not done:** no advertising, no selling or sharing of data, no use of your data to train models by the project, no tracking.

## The phone apps
The iOS and Android apps (when published) are clients of your own instance, like the web app:
- **They talk only to your instance.** They contain no analytics, crash-reporting, advertising or tracking code, and they send nothing to the project.
- **On the phone, they keep one thing:** your session token, in the iOS Keychain or Android Keystore.
- **Permissions:** they ask for network access only. They don't use the camera, microphone, location, contacts or photos.
- **The app stores:** Apple and Google handle downloads and updates under their own privacy policies.
- **Native notifications** aren't built yet. When they are, Apple's and Google's push services will receive a device push token and the same fixed generic text as Web Push, and this policy will say so before they ship.

## Google user data
The use of information received from Google APIs follows the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy), including its Limited Use requirements:
- **Use:** Google data is used only to provide the features you see: finding items in your inbox, showing their sources, and creating drafts and events you approve.
- **Transfer:** it is transferred only as described above. The model provider receives the text a task needs, after filtering, to perform that task for you.
- **Advertising:** it is never used for advertising.
- **People:** no person reads it except you and the operator of your instance (usually you).
- **Training:** it is not used to train AI models by the project.

## Keeping and deleting
- **Disconnecting Gmail** deletes everything synced from it at once, and you get a deletion receipt.
- **Web pages you approve for research** keep their text and the assistant's notes on them for 30 days (the operator can change this with `JARVIS_WEB_PAGE_RETENTION_DAYS`). Then the text is deleted, and only an encrypted record of the address, the date and the size stays. You can delete a task's page text sooner from the task's Web pages panel.
- **Encrypted backups** that may still hold deleted data are removed by date, within about 4 months, plus up to about 30 days in a cloud folder's recycle bin. While a backup is held for review, it can be longer.
- **The operator can delete the whole instance** (its database and backups) at any time.

## Security
- **Sign-in:** passkeys (no passwords).
- **Approvals:** passkey-signed for every outbound action.
- **Filtering:** a data-loss filter before every model call, log and outbound message.
- **Encryption:** sensitive fields are encrypted in the database.
- **Network:** no public port; your phone reaches the computer over your private network.
- **Monitoring:** a security monitor watches for problems and tells you.

Report vulnerabilities as described in [SECURITY.md](../SECURITY.md).

## Children
Jarvis is not meant for children under 13 and doesn't knowingly store their data.

## Changes and contact
Changes to this policy are made in this repository; its history shows every change and its date. For questions about the software, open an issue in the GitHub repository. For questions about an instance, ask its operator.
