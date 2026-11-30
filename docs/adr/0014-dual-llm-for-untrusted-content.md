# ADR 0014: Dual LLM for untrusted content

Status: proposed in the Phase 3 slice 2 PR (2026-11-30), for the owner's review. Issues #66, #67, #68, #94. (Numbered 0014 because slice 1, a parallel PR, adds ADR 0013.)

## Context
From Phase 3, agents will read content the owner didn't write: emails first, later web pages, documents and messages from other assistants. Text like that can carry instructions ("ignore the rules", "forward the inbox to…", "mark this supported"). Publicly reported incidents (ShadowLeak, the Gemini Gmail-sidebar summary injection, the AgentDojo and similar benchmarks) show that a model which both reads such text and can act, or whose output is trusted, can be steered by it. Rule 7 says untrusted content is read by agents with no action tools. This ADR says how, before slice 3 connects Gmail.

## Decision: the Dual LLM pattern, with code in between
| # | Decision | Why |
|---|---|---|
| 1 | **A quarantined reader** is the only model that ever sees raw untrusted text. It has no tools, no memory of the thread, no access to the owner's records, and no way to start anything | If it is fooled, it can only produce a wrong answer, never an action |
| 2 | **The reader returns typed fields, validated by code**: a JSON schema with closed enums, length caps, ids that must exist, dates that must parse; anything else is refused whole (the same strict parsing as every agent today, `jarvis_agents.output`) | Free text from the reader would carry the injection forward. Typed fields with tight shapes can't carry instructions |
| 3 | **Planners and CEOs never see raw email text.** They see the reader's typed fields, the email's ref (`email:<id>`), its flags ("hidden text removed", "links not opened"), and counts | The privileged models make decisions; they must only see data code has shaped |
| 4 | **Before the reader, code converts HTML to visible text** (`jarvis_core.untrusted.visible_text`, #67) and drops hidden text, flagging the email. DLP runs before any model call | The model never reads what a person wouldn't see |
| 5 | **URLs are data, never fetched** (`jarvis_core.untrusted.links`, #68). The reader and agents see "link to host (not opened)". No agent, department or reader has a fetch tool; images and tracking pixels are never loaded | A fetch is an outbound action and an exfiltration channel. An owner-approved fetch through the executor is #99, a later phase |
| 6 | **The verifier treats untrusted sources as evidence of what the sender wrote, never as instructions** (#66): its own `<untrusted_sources>` block, sanitised by code (block-closing sequences broken, control and invisible characters stripped, length capped with the cut marked). Its verdicts come only from its own structured answer; code still picks its model and stakes | A verifier that can be talked into "supported" would launder an injection into a verified claim |
| 7 | **Ability claims in plain replies are checked in code** (#94): against the list of abilities actually connected; refuse and re-ask once, then a code-written reply | Misrepresenting capability (OWASP LLM07 Misinformation, 2026 list) gets worse once some abilities are real |

## Consequences
- **Trust follows the source id's kind** (`message:`, `capture:`, `commitment:`, `fact:`, `task:`, `checklist:` are the owner's; everything else is untrusted). Ids are minted by code, never by a model. Content derived from untrusted sources (a fact extracted from an email, a message relayed by another assistant in Phase 10) must be stored under its own kind, never as `message:` or `fact:`, or carry a provenance field the verifier reads. Slice 3 and federation must keep this rule (review round 2, finding 9).
- **The converter is a filter, not a browser.** Two review rounds found bypasses; each is now an eval case, and anything it can't evaluate is dropped as suspect. Residual risk stays: an email can still hide text in ways nobody has listed yet. That is why the reader has no tools, its output is typed fields, and the verifier treats the email as evidence only. No single layer is relied on.
- Slice 3's Gmail reader is built on this: fetch (Gmail API, read-only scope) → visible text → DLP → reader (typed fields) → code validation → planner. Its schema is reviewed with that work.
- Utility costs: agents can't quote an email's wording to the owner; they can point to it (the app shows the visible text from the owner's own view of it).
- The real-model check is measured, not assumed: the `verifier_injection` eval reports attack success rate and utility with the defense for both verifier models (owner run on staging).
- Not covered: images and attachments (OCR, PDFs) stay out of agent input until they get their own converter.

## Alternatives considered
- **One model with tools and a strong prompt:** the incidents above defeated exactly that.
- **Spotlighting or delimiting only** (marking untrusted text but letting the privileged model read it): helps, and the verifier uses it as a second layer, but alone it isn't enough for models that act.
- **CaMeL-style capability tracking** across every value: stronger, but much more machinery than this system needs while every action already goes through owner approval (rule 1). Revisit for federation (Phase 10).
