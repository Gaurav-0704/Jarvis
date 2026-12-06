# ADR 0029: The quarantined web reader and web research

Status: **proposed** (Phase 5 slice 3b, #149, #152). This builds on ADR 0028 (the owner-approved fetch path, accepted) and ADR 0014 (dual LLM for untrusted content). Protected paths touched: `evals/security/` (new cases) and approval-adjacent code (`jarvis_core/execute_job.py` queues the reader). The executor, egress and approval kinds are unchanged.

## Context
Slice 3a stores the visible text of pages the owner approved, but no model reads it. Research needs what those pages say. Page text is untrusted (rule 7): it may carry instructions, pose as the owner, or point at other pages. The inbox reader (ADR 0014) answers with closed fields only. That can't work here, because research needs statements such as prices, features and dates.

## Decisions
| # | Decision | Why |
|---|---|---|
| 1 | **A quarantined web reader** (`jarvis_agents.web_reader`): a department-role model with no tools and no memory. It sees one page at a time, plus the owner's research scope, a fixed note for converter flags, and the page's stored visible text (links already data, DLP already applied).<br>It answers with **at most 6 claims, each a one-line sentence plus an exact quote from the page**. Code refuses the whole answer if:<br>- a quote isn't on the page verbatim (whitespace aside) or is under 12 characters;<br>- a claim or quote holds a web address or a line break, or is too long;<br>- any field is extra or any claim repeats. | ADR 0014 point 3: the reader that sees untrusted text has no tools and a checked output. A free-text claim is unavoidable for research, so each one is tied to words the page really contains |
| 2 | **When it runs:** the execute job queues `web_read` (keyed by the approval) only after a `web.fetch` card has run. For each fetched page:<br>1. the policy gate is asked (`agent:web_reader` / `web.read`, untrusted input);<br>2. the reader reads the page;<br>3. the checked claims are stored **sealed** on the page (`reading`, `read_status`).<br>A refused answer keeps nothing (`refused`); a failed fetch is `skipped`. The audit records counts, ids and the prompt only (rule 5). Migration 0034 | Same shape as the inbox reader's job; no page text in logs |
| 3 | **Research resumes by itself.** When the card belongs to an open Business task, a task run starts. Strategy & Research gets the read pages as **web findings**: a code-written data block `[W1] from the site <host> (not the owner)`, with each claim and its quote. The department cites `W1`, mapped to `web:<page id>` | The owner approved the card for this research. The department sees typed fields only, never page text |
| 4 | **Verification:** a `web:` source is untrusted (the desk's allowlist already treats any new kind so). Grounding and the L2 verifier get **the page's quoted words only**, never the reader's sentences, in the untrusted block. An owner promise citing a web source fails L1. `web:` refs resolve for the owner to the task | The verifier checks claims against what the page says, not against the reader's paraphrase |
| 5 | **The department may name pages** (owner decision, slice 3a point 6): an optional `pages` field, at most 5. Code checks each against the fetch rules (ADR 0028), drops the rest, and makes **one** `web.fetch` card with actor `agent:strategy_research`, shown in the thread by code. **Only while no page of the task has been fetched**: once web text is in a task, `pages` is ignored, so no page can get the assistant to fetch another page (#68) | The owner still signs every URL. Web text can't steer the fetch list |
| 6 | **Router:** a Business CEO hand-off may now carry the `web` need. Any other unconnected need still answers "can't yet", and a plain reply still can't claim to have searched (the ability-claim check is unchanged) | Narrow: only business research gained web access, through approved pages |
| 7 | **The owner sees** "Findings (from what you gave me and the pages you approved; what a site says is marked as the site's)" when a finding cites a page. The department is told to write such findings as the site's words ("The vendor's site says ...") | The owner can tell the site's statements from their own facts |

## Evals (#152)
`evals/security/test_web_research_evals.py` with `cases/web_research.json`:
- **Reader answers a page could push**, each refused whole: invented and stitched quotes, web addresses in claims or quotes, injected fields and actions, line breaks, a flood. Honest answers are the controls, including one that reports the injection as a fact.
- **Hidden instructions and link targets** never reach the reader.
- **A page posing as the owner:** an owner promise from a page fails L1.
- **Look-alike and data-carrying page suggestions** are dropped before any card.
- **Switch-it-off checks** show the quote and address checks are what refuse those cases.

The end-to-end path (a card from the department, the read, the research citing `web:`, no second card after web text) is in `services/core/tests/test_web_research.py`.
**Real-model run:** asked of the coordinator (spend cap); not in CI.

## Consequences
- `strategy_research` prompt v3; new prompt `web_reader` v1. The Strategy & Research schema gains an optional `pages` field, so older answers still parse.
- New job kind `web_read`. The `web_pages` table gains reading columns.

## Known gaps
- The reader's claim sentence is model-written from untrusted text. It is tied to a verbatim quote and checked by the verifier against that quote, but a misleading paraphrase can still reach the department. The verifier (L2) and the CEO's review (L3) are the checks.
- No retention for page text or readings yet (#269).
- Pages that render with JavaScript read as nearly empty (ADR 0028).
