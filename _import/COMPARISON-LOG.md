# Jarvis vs existing assistants: failures we learn from

Process: at every phase gate, compare the phase against real products and research. For each known failure, record whether Jarvis is covered, a gap (an issue for the next phase), or N/A. Add only what maps to a real incident or a published risk.

## Checked 2026-11-25 (end of Phase 2)

| Known failure (source) | What happened | Jarvis status |
|---|---|---|
| OpenClaw "went rogue" (The Star, Feb 2026) | Given iMessage access, it sent 500+ messages to the user, his wife and random contacts | Covered for Phase 2: approval-first; agents have no send tools. **Gap for Phase 3+:** add per-recipient and per-hour outbound rate limits in the executor, even for approved actions, plus a "stop all outbound" control (extends #15) |
| Clawdbot exposed servers (Cointelegraph, Jan 2026) | Misconfigured servers leaked API keys, private chats and credentials | Covered: auth on every endpoint, no public ports for the laptop worker, keys only in Railway, encrypted at rest |
| ClawHub skills supply-chain incidents (cyberresilience.com) | One-click compromise through community skill packages | Covered: rule 12, no marketplaces; hash-pinned locks; 7-day-old pin rule |
| ShadowLeak (Radware, Sep 2025) | One crafted email with hidden HTML text (white-on-white, tiny fonts) made ChatGPT Deep Research send inbox data to an attacker's server, zero-click, from the provider's cloud | **Gap for Phase 3, must fix before Gmail:** (1) turn email HTML into visible text only, dropping hidden elements (opacity, tiny font, same color as background, display:none) and flagging them; (2) never fetch a URL that comes from untrusted content without approval; (3) give the core service an egress allowlist |
| Gemini Gmail sidebar indirect injection (KnowBe4) | A hidden div with near-zero opacity carried instructions the model followed | Same Phase 3 fix as ShadowLeak; add hidden-div cases to the #66 evals |
| "From Assistant to Double Agent" OpenClaw attack benchmark (arXiv 2602.08412) | A formal attack taxonomy and benchmark for personal local agents | Use its attack categories alongside AgentDojo for #66 |
| Unbounded consumption (OWASP LLM06:2026, Q3 2026 roundup) | Agents run up runaway usage and cost | Covered: spend guard with worst-case holds, plus Console cap |
| Memory that "remembers everything" (Tech Brew, Jan 2026) | Silent, unbounded memory of personal data | Covered: extractions are suggestions; field encryption; forget-this-person. **Gap (later):** a retention policy, for example auto-expiring unaccepted suggestions after 30 days |

## What Jarvis adds that these lack
- Approval-first execution with a separate executor (OpenClaw acts autonomously).
- Provenance on every claim, plus a multi-level verifier.
- A hash-chained audit log written by code, not by the AI.
- Field-level encryption with a schema test that enforces it.
- Per-owner spend caps that fail closed.
