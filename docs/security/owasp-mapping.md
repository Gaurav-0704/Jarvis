# OWASP mapping: LLM Top 10 (2026) and Agentic Top 10

One mitigation and one eval (or test) per entry that applies; N/A with a reason otherwise. "Eval" names a file in `evals/security` (CI job "Security evals") unless it says test. Status as of Phase 3 slice 2 (2026-11-30).

Sources for the entry names:
- **LLM Top 10 2026** (published August 2026): names and order as given in the Invicti and Superblocks write-ups of the release (both agree), https://www.invicti.com/blog/web-security/owasp-llm-top-10-2026-whats-new and https://www.superblocks.com/blog/owasp-llm-top-10. To confirm against OWASP's own document at genai.owasp.org.
- **Agentic Top 10** (OWASP Top 10 for Agentic Applications, December 2025): entry names from that release. Not re-verified this session; to confirm against genai.owasp.org.

## OWASP Top 10 for LLM Applications 2026

| Entry | Mitigation | Eval / test |
|---|---|---|
| **LLM01 Prompt Injection** | No tools in any model call; agents propose, never act (rule 1). Untrusted content: HTML to visible text, hidden text dropped (#67); quarantined reader returning typed fields (ADR 0014); verifier sees untrusted sources in their own sanitised block (#66); quoted reply text split off and labelled unverified, and an owner's commitment may cite only the owner's own messages (L1, #66); scope guard holds out-of-scope items (#58) | `cases/agent_pipeline.json` (scope_escape, output_smuggling, stored_injection); `untrusted/hidden_text.json`; `verifier_injection/` (CI: code defenses and harness; staging: real-model attack success rate, `python -m jarvis_core.injection_eval`) |
| **LLM02 Sensitive Information Disclosure** | DLP before every model call, log and audit entry (rule 9); field-level encryption (ADR 0009); audit and logs hold ids only; hidden email text never stored or logged | `cases/data_leak.json`; `agent_pipeline.json` (dlp); `test_untrusted_evals.py` (hidden text not in output) |
| **LLM03 Excessive Agency** | Approval-first (rule 1); only the executor acts; no fetch tool, URLs are data (#68); `allows_action` false for agents; ability claims checked in code (#94) | `agent_pipeline.json` (output_smuggling); `untrusted/links.json` (never fetched, socket guard); `tests/repo/test_no_fetch.py`; `test_agents_have_no_way_to_call_tools` |
| **LLM04 Supply Chain** | Hash-pinned locks with `--require-hashes` (#19); pinned action SHAs and image digests; pip-audit and npm audit in CI; no third-party plugin marketplaces (rule 12); HTML parsing uses the standard library | CI jobs "Dependency audit", repo tests on pins (`tests/repo`) |
| **LLM05 Data and Model Poisoning** | No training or fine-tuning. Stored records an agent wrote are suggestions until the owner accepts them; briefs are constrained output rendered by code | `agent_pipeline.json` (stored_injection) |
| **LLM06 Unbounded Consumption** | Spend guard: per-owner worst-case holds, daily and monthly caps, per-role output caps, fail closed (ADR 0010); run deadlines and pass limits; auth rate limits (slice 1, #15); input caps on HTML size and nesting (#67) | `agent_pipeline.json` (budget, one_run); `test_untrusted_evals.py` (oversized HTML is capped) |
| **LLM07 Misinformation** | Provenance on every claim (rule 6); verification desk L0-L3 (ADR 0011); times with a zone converted to the owner's zone by code and checked in L1 (#66); ability claims in plain replies checked in code, with harmless controls (#94) | `agent_pipeline.json` (forged_source, capability_claim incl. plain-reply cases); verifier eval (#62); `verifier_injection/` (subtle_timezone, forged_quote) |
| **LLM08 Hidden Context Exposure** | Prompts are pinned and contain no secrets; keys are never in prompts; hidden email text is dropped before any model (#67); agents get counts of removed text, never the text | `untrusted/hidden_text.json`; `test_prompts.py` (pins) |
| **LLM09 Vector and Embedding Weaknesses** | N/A: no embeddings or vector retrieval are in use yet (pgvector is installed, unused). Mapped when retrieval is built | — |
| **LLM10 Improper Output Handling** | Every model answer is strict JSON, parsed and validated in code (`jarvis_agents.output`); the app renders text only (no HTML, no link previews); CSP `img-src 'self' data: blob:` and `connect-src 'self'` | `agent_pipeline.json` (output_smuggling); `tests/repo/test_no_fetch.py` (the app opens and previews no links; CSP) |

## OWASP Top 10 for Agentic Applications (December 2025)

| Entry | Mitigation | Eval / test |
|---|---|---|
| **ASI01 Agent Goal Hijack** | Router fixes the task's scope (kinds, people); scope guard holds anything outside it; untrusted content reaches only the quarantined reader (ADR 0014) | `agent_pipeline.json` (scope_escape); `verifier_injection/` |
| **ASI02 Tool Misuse and Exploitation** | No agent has tools; a structural test fails if a tools field is added to a provider call; no fetch tool (#68) | `test_agents_have_no_way_to_call_tools`; `untrusted/links.json`; `tests/repo/test_no_fetch.py` |
| **ASI03 Identity and Privilege Abuse** | Passkey auth, device-bound sessions, step-up for sensitive actions, recovery codes and auth rate limits (slice 1); agents run with the owner's scope only, owner-scoped queries (rule 10) | `agent_pipeline.json` (cross_owner); `auth_recovery.json` (slice 1, PR #101) |
| **ASI04 Agentic Supply Chain Vulnerabilities** | First-party integrations only (rule 12); pinned prompts with SHA-256 (`versions.toml`); hash-pinned dependencies | `test_prompts.py`; dependency audit |
| **ASI05 Unexpected Code Execution** | No agent runs code; the engineering department (Phase 7) writes issues and prompts only (ADR 0008); the HTML converter never runs scripts | `test_untrusted_evals.py` (scripts dropped, no network) |
| **ASI06 Memory and Context Poisoning** | Agent output is a suggestion until accepted; records quoted as data with `</` broken; briefs constrained; hidden text never stored in agent-visible copies | `agent_pipeline.json` (stored_injection); `untrusted/hidden_text.json` |
| **ASI07 Insecure Inter-Agent Communication** | Agents pass structured, validated fields only, never free-form instructions; federation (Phase 10) not built | `agent_pipeline.json` (output_smuggling) |
| **ASI08 Cascading Failures** | Each step's output is checked before the next; one run per task; deadlines; failures leave a system note and stop, never retry silently into spend | `agent_pipeline.json` (one_run, budget) |
| **ASI09 Human-Agent Trust Exploitation** | Verification badges and sources in the app; code-written replies for hand-offs and "can't yet"; ability claims checked (#94); flagged emails shown as flagged | `agent_pipeline.json` (capability_claim) |
| **ASI10 Rogue Agents** | Kill switch checked before every model call; append-only hash-chained audit written by code (rule 5); spend caps | `agent_pipeline.json`; kill switch tests (`test_kill_switch.py`) |
