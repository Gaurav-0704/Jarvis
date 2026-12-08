# Store listing text (#266)

Draft text for the App Store and Google Play records. Nothing is submitted: there is no enrollment or publishing for now (owner, 2026-12-06).
- The name follows D7, a neutral product name. "Jarvis" in a store name risks a trademark rejection.
- The home-screen name stays "Assistant", and the assistant's name stays a user setting.
- Each field gives its limit in brackets. `tests/repo/test_store_listing.py` checks the limits, so edit the text inside the blocks only.

### App name (max 30)
```text
Chief of Staff
```

### Subtitle, App Store (max 30)
```text
Self-hosted personal assistant
```

### Short description, Google Play (max 80)
```text
Your own AI chief of staff, on your own computer. Nothing is sent unapproved.
```

### Keywords, App Store (max 100)
```text
assistant,self-hosted,chief of staff,tasks,approvals,email,calendar,privacy,passkey
```

### Promotional text, App Store (max 170)
```text
An assistant that runs on your own computer: it reads, plans and drafts, and nothing leaves without your passkey approval.
```

### Description (max 4000)
```text
Chief of Staff is the phone app for a personal assistant you host yourself. The assistant runs on your own computer, with your own keys. This app connects to it over your private network.

What it does
- Chat with your assistant and hand it tasks.
- Approvals: anything that would leave your computer (an email draft, a calendar event) waits for you. You approve it with your passkey, and nothing goes out without that.
- Tasks, commitments and the people you work with, kept in one place.
- Email: if you connect Gmail, it reads your inbox and finds bills, due dates, orders and invites. It can prepare reply drafts, but it can't send email.
- Calendar: it proposes events on its own calendar, for you to approve.
- A decision log and an activity log of everything the system did.

Private by design
- Self-hosted: your data stays in your own database, on your own computer.
- The app's makers receive nothing: no analytics, no tracking and no ads.
- Before any text reaches the AI model, a filter removes card numbers, account numbers, passwords and one-time codes.
- Sign in with passkeys, so there are no passwords.

What you need
- A computer running the server (free and open source), with your own Anthropic API key.
- Tailscale, so your phone can reach your computer privately. There is no public port.
- Setup instructions are in the project's repository.
```

Native notifications aren't built yet (#265, deferred), so the description doesn't mention alerts. Add "Alerts: notifications for approvals, reminders and security problems." back when #265 ships.

### Category
- App Store: Productivity (primary), Business (secondary).
- Google Play: Productivity.

### Price
- Free, with no in-app purchases and no ads.
- CLAUDE.md rule 2: there are no payment or purchase code paths.

### URLs
- Support URL: the GitHub repository's Issues page.
- Privacy policy URL: the GitHub Pages copy of `docs/privacy-policy.md` (Phase 11, D9).
- Both need the repository to be public before submission (checklist step 2).
