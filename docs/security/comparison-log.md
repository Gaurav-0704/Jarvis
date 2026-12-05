# Jarvis vs existing assistants: failures we learn from

Process: at every phase gate, compare the phase against real products and research. For each known failure, record whether Jarvis is covered, a gap (an issue), or N/A. Add only what maps to a real incident or a published risk, with its source.

Imported 2026-12-04 from the owner's review-chat records. The 2026-11-25 entries were written by the review chat; their sources were not re-checked at import.

## Checked 2026-11-25 (end of Phase 2)

| Known failure (source) | What happened | Jarvis status |
|---|---|---|
| OpenClaw "went rogue" (The Star, Feb 2026) | Given iMessage access, it sent 500+ messages to the user, his wife and random contacts | Covered for Phase 2: approval-first; agents have no send tools. **Gap for Phase 3:** per-recipient and per-hour outbound rate limits in the executor, even for approved actions, plus a "stop all outbound" control: #70, slice 4 |
| Clawdbot exposed servers (Cointelegraph, Jan 2026) | Misconfigured servers leaked API keys, private chats and credentials | Covered: auth on every endpoint, no public ports for the laptop worker, keys only in Railway, encrypted at rest |
| ClawHub skills supply-chain incidents (cyberresilience.com) | One-click compromise through community skill packages | Covered: rule 12, no marketplaces; hash-pinned locks; 7-day-old pin rule |
| ShadowLeak (Radware, Sep 2025) | One crafted email with hidden HTML text (white-on-white, tiny fonts) made ChatGPT Deep Research send inbox data to an attacker's server, zero-click, from the provider's cloud | **Gap for Phase 3, before Gmail:** (1) email HTML to visible text only, hidden elements dropped and flagged: #67, done in slice 2; (2) never fetch a URL from untrusted content without approval: #68, never-fetch half done in slice 2; (3) egress allowlist for the core: #69, slice 3 |
| Gemini Gmail sidebar indirect injection (KnowBe4) | A hidden div with near-zero opacity carried instructions the model followed | Same fix as ShadowLeak; hidden-div cases are in the #66 evals |
| "From Assistant to Double Agent" attack benchmark for personal agents (arXiv 2602.08412) | A formal attack taxonomy and benchmark for personal local agents | To be used with AgentDojo for #66. The categories were never compared: #123 |
| Unbounded consumption (OWASP LLM Top 10 2026, Q3 2026 roundup) | Agents run up runaway usage and cost | Covered: spend guard with worst-case holds, plus the Console cap |
| Memory that "remembers everything" (Tech Brew, Jan 2026) | Silent, unbounded memory of personal data | Covered: extractions are suggestions; field encryption; forget-this-person. **Gap (later):** a retention policy for unaccepted suggestions: #124 |

## What Jarvis adds that these lack
- Approval-first execution with a separate executor.
- Provenance on every claim, plus a multi-level verifier.
- A hash-chained audit log written by code, not by the AI.
- Field-level encryption with a schema test that enforces it.
- Per-owner spend caps that fail closed.

## Next check
At the Phase 3 gate (before `v0.3.0`).
