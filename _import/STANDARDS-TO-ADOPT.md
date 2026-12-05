# Standards Jarvis adopts instead of inventing (from Phase 3)

Goal: build from published, tested patterns and checklists. Add a test only when it maps to a known risk below, or to a real bug we found.

## 1. Security checklist: OWASP, not ad-hoc ideas
- OWASP Top 10 for LLM Applications 2026 (published Aug 2026) and OWASP Top 10 for Agentic Applications (Dec 2025). OWASP says agents with tools or memory should use both lists.
- Each phase brief maps its features to the relevant entries (LLM01 prompt injection, LLM02 sensitive info disclosure, and so on), with one mitigation and one eval per entry that applies. Entries that don't apply are marked N/A with a reason.
- docs/security/owasp-mapping.md is the single table. The phase gate checks it instead of inventing new test categories.

## 2. Prompt-injection architecture: published design patterns
- Source: "Design Patterns for Securing LLM Agents against Prompt Injections" (Beurer-Kellner et al., 2025, arXiv 2506.08837). It argues that general-purpose agents can't be made reliably safe, and that agents should be constrained by design.
- Source: CaMeL, "Defeating Prompt Injections by Design" (Google DeepMind, arXiv 2503.18813), which builds on Willison's Dual LLM pattern. A privileged planner only ever sees the user's own request. A quarantined model reads untrusted data, has no tools, and returns values that can't change the program flow.
- Jarvis already follows this shape: quarantined readers have no action tools, and code checks every output. Phase 3 (Gmail) formalises it:
  - Email text goes only to a quarantined reader with no tools. It returns typed fields (sender, date, ask, deadline) validated by code.
  - The CEOs and the planner never see raw email text, only those typed fields with provenance refs.
  - Anything leaving the system still needs a signed approval (executor).
- ADR in Phase 3: "Dual LLM / plan-then-execute for untrusted content."

## 3. Evals: reuse benchmarks
- Use AgentDojo's prompt-injection task style (the benchmark CaMeL is measured on) as the template for #66 hostile-email cases, instead of writing cases from scratch.
- Report the same metrics as the papers: utility with defense, and attack success rate.

## 4. Engineering patterns: use the boring, known ones
- Job queue: Postgres `FOR UPDATE SKIP LOCKED`, leases with fencing tokens (already in place).
- Outbound actions (Phase 3+): transactional outbox. Executor jobs are written in the same transaction as the approval.
- Idempotency keys on every executor action.
- Google APIs: the official client libraries, incremental sync with Gmail historyId and Calendar syncToken, exponential backoff on 429/5xx.

## 5. Definition of Done (every issue)
1. owner_id on new tables; other owners get 404.
2. Every new text column is encrypted or allowlisted with a reason (the schema test enforces this).
3. No database transaction stays open across a model or network call.
4. Cancellation, retries and deploy overlap are handled and tested.
5. Every absence test has a positive control.
6. Model output is checked in code: sources, scope, no smuggled fields.
7. Audit entries and logs hold only ids, never text.
8. The OWASP entries the issue touches are mapped, with their mitigation and eval.
9. CI is green before the issue is reported done.

## Review cadence
Claude Code reports pass or fail against the Definition of Done for each issue. I review every 2-3 issues and block only on real bugs or security holes. The independent reviewer subagent does the deep review at the gate.
