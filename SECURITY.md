# Security policy

Jarvis handles email, calendar, and personal memory. Security issues are treated as top priority.

## Reporting
Do not open a public issue for vulnerabilities. Contact the maintainer privately through GitHub (private vulnerability reporting will be enabled when the repo becomes public).

## Design commitments
- Approval-first executor; agents cannot act outside the system on their own.
- No email send scope; no payments or purchases.
- Default-deny policy gate on every tool call.
- Hash-chained, append-only activity log written by code.
- Secrets never committed; tokens encrypted at rest.
- No third-party plugin marketplace.
