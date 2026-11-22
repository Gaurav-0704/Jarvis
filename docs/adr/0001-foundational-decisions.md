# ADR 0001: Foundational decisions

Status: accepted (Nov 21, 2026)

## Context
Jarvis must be a personal tool, a portfolio project, and later an open-source product others self-host with their own AI keys.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | Own code, not a configured framework | Hermes Agent, OpenClaw | Control over verification, approvals, security; portfolio value. Borrow patterns, not code |
| 2 | Hybrid hosting: always-on cloud core on Railway + Windows laptop worker | Laptop only, fully cloud, home mini PC | Works when the laptop sleeps; heavy jobs and local model on the laptop |
| 3 | Approval-first: agents propose, a separate executor runs approved actions only | Prompt-based "ask first" | Prompts can be bypassed by injection; code cannot |
| 4 | Gmail read + drafts only, no send scope | Send scope behind approval | Strongest guarantee; even a compromised agent cannot send |
| 5 | Expo app (web, iOS, Android, desktop) | Flutter, web-only | One TypeScript codebase for all platforms |
| 6 | Python + FastAPI cloud core | Node | Agent and ML ecosystem |
| 7 | Postgres + pgvector, owner_id on every table | Separate vector DB | One store, multi-user ready |
| 8 | Claude Max for the owner; verifier as a second Claude model, swappable via config/API key | Single model | Independent check; provider-agnostic |
| 9 | Bring-your-own API key for other users | Shared plan | Consumer logins cannot be used inside third-party apps; costs stay with each user |
| 10 | Self-upgrade via PRs with approve-all policy | Fully automatic | Protects Guardian and approval code; policy loosens per update type later |
| 11 | Federation between independently hosted assistants (A2A, E2E encrypted, two-sided approval) | Closed network | Differentiator vs closed products |
| 12 | Assistant name is a user setting (default "Jarvis") | Fixed name | Users customize; rename later is cheap |
| 13 | MIT license | AGPL, Apache 2.0 | Simple, permissive, already in the repo |

## Consequences
More code to write than configuring a framework. Security properties are testable and enforced in code.
