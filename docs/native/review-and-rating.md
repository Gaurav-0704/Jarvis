# Age rating and review notes (#266)

## Age rating
Answers for the App Store age-rating questions and the Google Play (IARC) questionnaire:

| Question | Answer |
|---|---|
| Violence, sexual content, nudity, profanity, horror, drugs, alcohol, tobacco, gambling, contests | None |
| Medical or treatment information | None |
| User-generated content shared with other users | No. The app has no social features; content stays on the user's own server |
| Unrestricted web access (an in-app browser) | No. The app shows no web pages; email text is plain text, and links are not followable |
| Chat with other people | No |
| Location sharing | No |
| Digital purchases | No |
| AI-generated content (chat with an AI model) | Yes: the assistant's replies come from an AI model. Answer any AI or chatbot question the store asks with this |

- The privacy policy says the app is not meant for children under 13. Pick at least the **13+ / Teen** tier, even if the questionnaire alone would allow a lower one.
- Check the questionnaires again at submission: Apple and IARC both changed their questions recently.

## Review notes (for the reviewer)
Paste into App Store Connect "Notes" and the Play Console "App access" section:

```text
This app is the phone client for a self-hosted assistant server that the user runs on their own computer. It has no account system of its own: on first launch it links to the user's own server with a passkey.

To review it you need a running server. Sign-in details and the server address for a review instance are below.

[server address]
[how to sign in: the link code, and the passkey step]

Nothing the app does sends anything to anyone without a passkey approval on the device. It does not send email: Gmail access is read and draft only.
```

## Open decision: review access (needed before submission)
Store review needs a working app (App Store guideline 2.1, and Play "App access"). Today the server has no public port and is reachable only over the owner's tailnet (CLAUDE.md rule 13), so a reviewer can't reach it. The options, for the owner at submission:
1. A demo instance on a host the reviewer can reach, with demo data only. This means a public endpoint, which needs its own security review, and it probably costs money.
2. A demo mode inside the app, with canned data and no server. This is new engineering, but it costs nothing to run.
3. Sharing a tailnet node with the reviewer. Tailscale sharing invites a specific account, and reviewers generally can't accept that, so this is not recommended.

Recommendation: (2). It is free, and it keeps rule 13 intact.
