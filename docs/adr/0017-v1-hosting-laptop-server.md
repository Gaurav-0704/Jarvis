# ADR 0017: v1.0 hosting: the user's laptop is the server

Status: **accepted by the owner, 2026-11-30.** The detailed design is Phase 4's (which needs redesign: see below). No code in this ADR.

## Context
The master brief (section 6) put the core on Railway and a laptop worker beside it. Before real Google tokens and mail are stored, the owner decided where v1.0 runs, since that decides where the most sensitive data lives.

## Decision
1. **For v1.0 the user's own laptop hosts the core** (API, agents, scheduler, Postgres, the Google tokens and synced mail). The phone (and other devices) **pair with the laptop** and use it as their server.
2. **CLAUDE.md rule 13 still holds: no public ports on the laptop.** It connects outbound only, so phones reach it through an **outbound relay**: the laptop keeps an outbound connection to a relay, and the relay forwards the phone's requests over it. The relay carries end-to-end protected traffic and holds no keys or data (design in Phase 4).
3. **Railway staging stays the development environment**: builds, CI deploys, the owner's iPhone checks and the real-model evals keep running there with test data. It is not where v1.0 users' data lives.
4. The current core already runs in Docker on the laptop (WSL2 + Docker, as in the smoke tests), so the same image is the starting point.

## Constraints from now on
- **Slice 3 (Google) must not assume Railway.** OAuth redirect URIs, the token store and anything host-specific are configuration (environment variables and settings), not code. Tokens stay encrypted at rest with the keyrings already in use (ADR 0009).
- Anything that relies on Railway-only features (its edge headers for client IPs, ADR 0013; its volumes for audit checkpoints, ADR 0015) keeps a documented equivalent for a laptop host, or is marked as staging-only.
- Pairing (the link-device flow moved from #45) becomes part of the relay design.

## Consequences
- **Phase 4 ("Laptop worker") needs redesign** before it starts: it becomes "laptop host + relay + pairing", not a worker beside a cloud core. The master brief notes this; the Phase 4 brief is rewritten at its Step A.
- Availability follows the laptop (asleep, offline). Phase 4 must say what the phone shows then.
- Backups (Phase 6) target the laptop's database.
- Open for Phase 4: who runs the relay (self-hosted vs a small hosted service), its threat model, and how pairing keys are made and revoked.
