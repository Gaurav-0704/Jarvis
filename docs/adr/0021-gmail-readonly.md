# ADR 0021: Gmail read-only: connection, sync, inbox reader, disconnect = delete

Status: proposed in the Phase 3 slice 3 PR (2026-12-04), for the owner's review. Issues #161, #162, #163, #164. Builds on ADR 0014 (dual LLM), ADR 0017 (no Railway assumption), ADR 0020 (egress).

## Context
Slice 3 connects the owner's Gmail read-only (owner decisions 2026-12-04: no Calendar scope in this slice; the app-created calendar scope comes in slice 4). CLAUDE.md rule 3 allows read and compose only; rule 13 says every endpoint needs auth; rule 7 says untrusted content is read with no action tools.

## Decisions

### Connection (#161)
| # | Decision | Why |
|---|---|---|
| 1 | Scope is exactly `https://www.googleapis.com/auth/gmail.readonly`. A token response with any other scope (even a narrower-looking one) is **refused and revoked**, at connect and at every refresh. `include_granted_scopes` is never set | Rule 3, checked in code rather than trusted to the consent screen |
| 2 | Authorization code flow with **PKCE (S256)** and a 32-byte **state**, single use, 10 minutes, bound to the owner **and the session** that started it; only its hash is stored, the verifier is sealed. A state is spent on first use, whatever the outcome | Login CSRF and code injection; a stolen state can't be used from another session |
| 3 | Google redirects to **a static page of the app** (`/app/google-callback`); the page posts the code and state to `POST /google/callback` with the owner's session and DPoP proof, and clears them from the address bar | Rule 13: no unauthenticated callback route. The page holds no data |
| 4 | Connecting needs a **recent passkey proof** (step-up). Disconnecting doesn't | A stolen session token alone can't attach an inbox to an attacker's Google account; stopping access must be easy |
| 5 | One Google account per owner. Connecting a different account is refused until the owner disconnects (which deletes everything) | Mail from two accounts must never mix silently |
| 6 | Client id, secret and redirect URI are **configuration** (`JARVIS_GOOGLE_*`); the redirect URI must be on one of `JARVIS_ALLOWED_ORIGINS` and https when deployed. Tokens and the account address are **sealed** columns (ADR 0009) in the core's database | ADR 0017: nothing assumes Railway; on the laptop host the same settings point at the laptop's origin |
| 7 | A first-party REST client over the egress allowlist (ADR 0020); no Google client libraries | Rule 12, and one choke point for egress |

### Sync (#162)
- First sync: INBOX, the last `JARVIS_GMAIL_INITIAL_DAYS` (14) days, at most `JARVIS_GMAIL_INITIAL_MAX` (200) messages. The history id is read before listing. Then the History API every `JARVIS_GMAIL_SYNC_MINUTES` (15); an expired history id falls back to the bounded first sync, skipping stored mail.
- Each message: HTML and plain parts through the #67 converter (hidden text never stored), attachments skipped, header values cleaned and capped, the sender's domain extracted by code. Stored sealed: sender, sender domain, subject, visible text (capped at 20,000 characters). Flags are codes.
- **No transaction spans a Google call.** Writes re-lock the connection row and check it is the same connection, so a sync or reader run that ends after a disconnect writes nothing (tested).
- Google refusing the grant (`invalid_grant`, 401/403) marks the connection `needs_reconnect`, audits it, and sends one fixed push.

### The quarantined inbox reader (#163; ADR 0014's schema review)
- One call per email (department role, low effort, 512 output tokens), **no tools**, no memory, no access to records. It sees: arrival date, sender domain, subject and visible text, each URL replaced by `link to <host> (not opened)`, and a fixed sentence for converter flags. DLP runs in the gateway.
- Output schema: `items`, at most 3, each `{kind, date, time, amount, currency}`. `kind` ∈ bill, meeting, order, deadline; `date` ISO, within 60 days before and 400 after arrival; `time` HH:MM, meetings only; `amount` digits with up to 2 decimals, ≤ 10,000,000, bills and orders only, always with a `currency` from a fixed list. **No free-text field at all.** Any deviation refuses the whole answer (the email is marked `failed`).
- The checklist line is **rendered by code** from those fields and the code-extracted sender domain ("Bill from power.example: USD 84.20, due 2025-12-15 (flagged email)"). The daily brief model and the verifier see only that line, under the `email_item:` kind, which the verification desk treats as untrusted.
- At most `JARVIS_GMAIL_READER_DAILY_CAP` (40) reader calls per owner per UTC day, inside the existing $5/day spend cap; the policy gate (`agent:inbox_reader` / `email.read`, untrusted input) and the kill switch apply.
- The owner opens the source (`/email/<id>`): the stored visible text, plain text only, links not clickable.

### Disconnect = delete (#164)
- Revoke at Google first (best effort, no transaction open), then in one transaction with the connection row locked: delete tokens, emails, reader items, checklist lines that pointed at them, pending OAuth states and queued Google jobs.
- Append `google.disconnect` (counts, revocation outcome) to the hash-chained audit log, and store a **deletion receipt** (counts, revocation outcome, the audit entry's sequence number and hash). The receipt outlives the data; the app shows it.
- Briefs and nudges already posted to the Daily thread quote code-rendered email-item lines; on disconnect each such line is replaced with a fixed marker (counted on the receipt as `brief_messages_redacted`). Stored verifications hold only ids.
- Not covered: database backups (Phase 6 sets retention) and what Google keeps.

## Consequences and known limits
- **Google "Testing" OAuth apps get refresh tokens that expire after 7 days**, so until the OAuth app is verified (gmail.readonly is a restricted scope, which needs Google's security assessment for public use), the owner reconnects weekly. A Phase 11 decision for public release.
- Email items can't be marked done yet; bills and deadlines drop off 7 days after their date (#160).
- The reader uses the department model role; a separate role would need a new spend-ledger code (not done).
- Links are hosts only for the reader, so it can't tell two links on the same host apart; acceptable for the fields it returns.

## Alternatives considered
- **Free-text "what" field from the reader:** better lines, but a channel for injected text into the brief and verifier. Refused (ADR 0014 decision 2).
- **A public callback route that redirects into the app:** a new unauthenticated endpoint (rule 13). Refused.
- **Storing raw email:** not needed; the visible text is what the owner sees and the converter already chose it.
- **Google's Python client libraries:** larger dependency surface, their own HTTP stack outside the egress factory, and rule 12.
