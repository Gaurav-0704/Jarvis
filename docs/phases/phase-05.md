# Phase 5: Business CEO and the Board

Status: **built; at the phase gate** (2026-12-06). Step A (#158), slice 1 (#170), slice 2 (#198), slice 3a (#267) and slice 3b (#296) are merged; the gate needs the owner's checks below and the coordinator's gate review.
Milestone: `Phase 5 - Business CEO` (#6). Issues: slice 1 #132-#135, slice 2 #138, #141, #144, slice 3 #147, #149, #152.
Track: B (Agents), per `docs/ROADMAP.md` (ADR 0019). The owner's approval of the roadmap (2026-12-04) is his word to start this phase.
Base: the latest `main` per slice (`main` at `f9cb5d3` when this was written).
Release tag at completion: `v0.5.0`, after the last slice and the phase gate.

## The brief's words
Master brief section 10, Phase 5 (with the Board line as amended on PR #130, owner decision 2026-12-04):

> 5. Business CEO: Strategy & Research, Marketing & Content; the Board (section 7).

Master brief section 7, the parts this phase builds on:

> - Jarvis (chief of staff) -> Personal CEO (Life Admin, Personal Finance, Career, Health & Routine, Learning), Business CEO (Strategy & Research, Product & Engineering, Marketing & Content, Sales & Customers, Finance & Admin), Guardian, Engineering, Verification desk.
> - Departments are roles activated on demand.
> - Verification: L0 code checks, L1 self-check, L2 independent verifier, L3 CEO review, L4 Guardian policy, L5 my approval. Depth by risk.
> - **Board (owner decision 2026-12-04):** an on-demand council for judgment calls, before L3 CEO review. Three members with fixed roles (Advocate, Skeptic, Owner's lens) write independent views, then one rebuttal round. Output: the options, the board's pick and every dissent, each point with sources. No tools, never sees raw untrusted content, never replaces the L2 verifier. Runs only on high-stakes decisions or when the owner asks ("ask the board"); its calls count against the spend cap.

Section 1 sets the purpose ("a personal support system for any direction I take (startup, job search, content, personal life). It researches, prepares, verifies, and warns early. **I make every final decision.**"), and section 2 rule 1 lists "post" among the things that never leave the system without approval.

## Goal
A second CEO for the owner's business and project work. Chat reaches the router, which hands business requests to the Business CEO. Its Strategy & Research department researches and lays out options, with a source on every finding; its Marketing & Content department writes drafts (posts, emails, pages) that stop in the app for the owner to use. Nothing is posted or sent. For judgment calls, the owner can ask the Board: three fixed members argue it out and code reports the options, the pick and every dissent, each point with its sources. Every result passes the same verification desk (L0-L3) as Phase 2. Web research comes last, behind the quarantined reader (ADR 0014) and an owner-approved fetch path.

## How this phase is built
- Three slices, one PR each, from the latest `main` and targeting `main`; never stacked. Slice N+1 starts once slice N's PR is merged and the owner's checks for it are in (ADR 0018).
- Scope is frozen by this doc. A new idea, or a review finding that isn't a real bug or a security hole, becomes an issue for a later phase.
- **File ownership (ADR 0019).** Track B owns this file and its code. It does not edit `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md` or the master brief; the coordinator does. Track B's ADRs are numbered 0025-0029.
- **Migrations.** The slices run one after another, so each slice adds the migrations it needs (the BUILD_PROMPT "one slice adds migrations" rule is for slices built at the same time). Before each PR: merge `main`, and fix a double Alembic head in a new commit.
- **Shared code.** A change to the gateway (`packages/agents` gateway or roles), `packages/guardian` or auth is named in the PR's first line. `services/executor` is not touched by this phase until Track A slice 4 has merged it, and then only by slice 3 if the owner picks an executor-based fetch (decision 2 below).
- **Overlap with Track A slice 5** (Personal Finance and Career departments): both add departments to `jarvis_agents.departments` and run paths next to `jarvis_core.personal`. Slice 1 keeps the business run in its own module and adds to the shared enum and router in small, separate hunks so a merge stays easy.
- Real-model evals: asked of the coordinator first ($5 daily cap, shared). CI and the smoke test use the fake model.

## Scope

### Slice 1: Business CEO and Strategy & Research (`phase-05/slice-1-business-ceo`)
No web access, no new outbound path. Research works only from what the owner gives (the task thread: their messages, captures and pasted text) and their own records.

1. **Router hand-off to the Business CEO** (#132).
   - A new route `business_ceo` next to `personal_ceo`. The router prompt says which requests go where (business, startup, product, market, competitors, content and marketing go to the Business CEO; the owner's life admin stays with the Personal CEO).
   - The task records which CEO owns it (a new `tasks.ceo` column, `personal` or `business`, not null, default `personal`; existing tasks stay personal). A follow-up message in a task thread goes to that task's CEO; the router can't move a task between CEOs.
   - Business tasks have their own scope kinds (`finding`, `option`); the router names the ones the request needs. Questions back to the owner are always allowed, as for Life Admin. The scope guard (#58) holds back findings or options of another kind: not shown, not verified, audited `scope.blocked` with codes only, and counted in the reply. Research isn't a stored record, so nothing is kept to release (ADR 0025).
   - `web` stays in the router's "needs" list for business requests: a request that needs live web research is answered "can't yet" by code until slice 3.
2. **Business CEO: plan and L3 review** (#133).
   - Actor `agent:business_ceo`; model role `ceo` (the Phase 2 table already names the Business CEO for it; no new role, no gateway change).
   - Plan: answers itself (a question back to the owner) or activates Strategy & Research on demand with a brief, inside the task's fixed scope.
   - Review (L3): accept, one revision, or reject; same rules and same pass limit as the Personal CEO. Prompts pinned in `prompts/versions.toml`.
3. **Strategy & Research department** (#134).
   - Actor `agent:strategy_research`; role `department`. No tools.
   - Returns typed, code-checked output: a summary, **findings** (each a claim with 1-5 sources from the thread), **options** (each with pros and cons, every point with sources), and **open questions** (what it would need to know, including what needs web research). Strict parsing (`jarvis_agents.output`): unknown fields, empty sources, unknown refs or oversize text refuse the whole answer.
   - Verification: L0 (schema, every finding and option point cites an owned source), L1 (grounding in code), L2 (the independent verifier, routine stakes), L3 (Business CEO). Failures go back once as revision notes (Phase 2 rules).
   - The owner sees a code-rendered result (findings, then options with their points, each with its source links, then open questions) carrying the verification badge. Findings are not stored as records: they live in the task thread and the verification claims, like any verified result.
4. **Slice 1 security evals and smoke** (#135).
   - Agent-pipeline eval cases for the business route: an injected instruction in the owner's pasted text that tries to get tools, widen scope, forge or omit sources, smuggle fields, or switch the task to the other CEO; cross-owner sources. Each case has a control, and a switch-it-off check is recorded.
   - Smoke: one business chat turn through router, Business CEO, Strategy & Research, verifier and L3, with a verified result and sources.
   - **ADR 0025** "Business CEO and departments for two CEOs".

### Slice 2: Marketing & Content and the Board (`phase-05/slice-2-marketing-board`)
5. **Marketing & Content department** (#138).
   - Actor `agent:marketing_content`; role `department`. No tools, no posting, no account scopes.
   - Returns drafts of a fixed set of kinds (decision 3): `post`, `email`, `article`, `page_copy`, `outline`. Each draft has a title, a body, the audience and channel it was asked for, and **every factual statement in it cites a source** (rule 6); opinions and calls to action carry none and are marked as copy.
   - Drafts are stored (`content_drafts`, `owner_id`, body encrypted) as **drafts in the app**: the owner can edit, copy or discard one. There is no publish, post, send or schedule button, route or job. A draft never becomes an approval proposal in this phase (there is nothing to execute).
   - Verification L0-L3 as for Strategy & Research. The verifier checks the cited facts; the copy is the owner's to judge.
6. **The Board** (#141).
   - Three members with fixed roles: **Advocate** (the strongest case for an option), **Skeptic** (what could go wrong, what is unsupported), **Owner's lens** (fit with what the owner has said they want, from the thread). Their role text is fixed in pinned prompts; a member can't be renamed or replaced by the model or the request.
   - **Round 1:** each member gets the same input and writes an independent view without seeing the others' (three calls). **Round 2:** one rebuttal: each member sees the other two views and may change its pick once (three calls). Six model calls at most, each through the gateway and counted against the spend cap; the worst-case cost is held before round 1 starts, and the board doesn't start if it doesn't fit. *As built:* one hold (an envelope) for six member calls, the verifier and the CEO review, each at its role's worst case for its largest input, is taken before round 1; if it doesn't fit, the Board doesn't start. Every Board call's hold is drawn from it, and what is left is released on every way out (coordinator review of #198).
   - **Input:** the department's verified, code-checked result (findings, options, their source refs) and the task's scope. Never raw untrusted content (in slice 3, web text reaches the board only as the reader's typed fields). No tools.
   - **Output, assembled by code:** the options; the board's pick, decided in code (an option two or more members pick after the rebuttal; otherwise "no pick: split"); every dissent (each member whose final pick differs, with its reasons); every point with sources. Points without a valid owned source are refused (L0). The board's text is checked by the L2 verifier like any result; it never replaces L2.
   - **Order:** department → L0-L2 → **Board** (when triggered) → L3 Business CEO review, which sees the board's output.
   - *As built (slice 2):* the owner asks after a research result has been shown, so that result has already passed L0-L3. The Board then reads that stored, accepted result; its own points pass L0-L2, and the Business CEO reviews the Board's outcome (L3) before anything is shown. The Board still comes before an L3 review (of its own output) and never replaces L2.
   - **Trigger:** only when the owner asks (decision 4): an "Ask the board" button on a Business task's verified result, or the words "ask the board" in a Business task's thread, recognised by code. In this phase no result is "high stakes" by code, so the board never runs on its own.
   - New model role `board` with its own model and output cap, configured like the others (decision 4). This changes `jarvis_agents.roles` (shared module, named in the PR's first line).
7. **App views and evals for slice 2** (#144).
   - App: the Business CEO label on tasks; a Drafts list (edit, copy, discard; no send or post control anywhere); the board panel (options, pick or split, dissents, sources). Tested in the real web build under `/app`.
   - Evals: a draft can't reach any outbound path (no route, job or tool); injected text in the thread can't add a board member, change a member's role, force a pick, or smuggle text into the code-built output; a board point with a forged source is refused; the board refuses to start when the cap can't cover six calls. Each with a control.
   - **ADR 0026** "The Board".

### Slice 3: Web research (`phase-05/slice-3-web-research`)
Starts only after decision 2, Track A slice 3's egress allowlist (#69) and, if the owner picks the executor path, Track A slice 4's executor.

**Built in two PRs (ADR 0028):**
- **3a, the fetch path** (item 8 and #99, `phase-05/slice-3a-web-fetch`): the `web.fetch` action kind (up to 5 URLs, one passkey); URL rules (https, no query string, fragment, credentials, IP literal or internationalised host, short plain path); a `web_fetch` egress purpose whose hosts are exactly the signed card's for that run; the executor's page fetcher (200, HTML or plain text, 2 MB, 15 s); `web_pages` storage (visible text, links as data, DLP, sealed; migration 0033); the Business task's "Web pages" panel and the card. No model reads page text in 3a. Retention: page text and readings are deleted 30 days after the fetch (`JARVIS_WEB_PAGE_RETENTION_DAYS`) or when the owner deletes them from the Web pages panel; the encrypted record of the address, status and size stays (#269, migration 0039).
- **3b, the reader and research** (items 9-10, `phase-05/slice-3b-web-reader`, ADR 0029):
  - the quarantined web reader: no tools, at most 6 claims, each with an exact quote that code checks against the page, no web addresses;
  - the `web_read` job after an executed card, with readings stored sealed (migration 0034);
  - research resumes by itself, with the read pages as `web:` sources (untrusted; the verifier sees the pages' quoted words);
  - the department may name up to 5 pages as one card, only before any web text is in the task;
  - a Business hand-off may carry the `web` need;
  - the injection evals (#152).
  The real-model reader run is asked of the coordinator.
8. **Web fetch path** (#147), as the owner decides (decision 2). The recommendation: the department or the owner names pages; the owner approves the fetch list in one card; only the executor fetches (#99), through the egress allowlist (#69); pages go through the visible-text converter (#67) and DLP; links in them are never followed (#68).
9. **Quarantined web reader** (#149). The only model that reads page text: no tools, returns typed fields (claims with the page's `web:` ref and a quote span) validated by code (ADR 0014). Page sources are untrusted kind `web:`; the verifier reads them in its untrusted block. Strategy & Research, the Business CEO and the Board see the typed fields only.
10. **Web research evals** (#152): injection in page text (visible and hidden), pages that claim to be the owner, a page that tells the reader to fetch another URL, and look-alike sources. The #66 harness gets web fixtures; the real-model run is asked of the coordinator.

## Coverage table
The Phase 5 line, item by item, and where each is built. Items from section 7 that the phase line points to (the Board) are split into their parts.

| Brief text | Slice | Where |
|---|---|---|
| "Business CEO" | 1 | Items 1-2: router route, task owner CEO, plan and L3 review |
| "Strategy & Research" | 1 (owner's material), 3 (web) | Item 3; items 8-10 |
| "Marketing & Content" | 2 | Item 5 |
| "the Board (section 7)" | 2 | Item 6 |
| Board: "an on-demand council for judgment calls" | 2 | Item 6: runs only when triggered |
| Board: "before L3 CEO review" | 2 | Item 6, Order |
| Board: "Three members with fixed roles (Advocate, Skeptic, Owner's lens)" | 2 | Item 6: fixed in pinned prompts |
| Board: "write independent views" | 2 | Item 6, round 1 (no member sees another's view) |
| Board: "then one rebuttal round" | 2 | Item 6, round 2 (exactly one) |
| Board: "Output: the options, the board's pick and every dissent" | 2 | Item 6: assembled by code; pick by code |
| Board: "each point with sources" | 2 | Item 6: points without a valid source refused (L0) |
| Board: "No tools" | 2 | Item 6; eval in item 7 |
| Board: "never sees raw untrusted content" | 2, 3 | Item 6 input; item 9 (web text only as typed fields) |
| Board: "never replaces the L2 verifier" | 2 | Item 6: L2 runs before it and on its output |
| Board: "Runs only on high-stakes decisions or when the owner asks ("ask the board")" | 2 | Item 6, trigger. **Owner's ask only in this phase**; no result is high stakes by code yet (decision 4) |
| Board: "its calls count against the spend cap" | 2 | Item 6: through the gateway; worst case held before round 1 |
| Section 7: "Departments are roles activated on demand" | 1, 2 | The Business CEO's plan names a department per task, as in Phase 2 |
| Section 7: "Verification: L0 ... L5 ... Depth by risk" | 1, 2, 3 | L0-L3 on every department and board result. L4 Guardian policy: the gate check before every model call, as today. L5 owner approval: no proposals in this phase (drafts stay in the app) |
| Section 1: "It researches, prepares, verifies, and warns early. I make every final decision" | 1-3 | Research and drafts are suggestions; the board recommends, the owner decides |
| Section 2 rule 1: "post" never leaves without approval | 2 | Drafts stay in the app; no post path exists (eval, item 7) |

**Not in the Phase 5 line, shown here rather than dropped:** the Business CEO's other departments in section 7 (Product & Engineering, Sales & Customers, Finance & Admin), and the Personal CEO's Health & Routine and Learning. None is in any phase line of section 10. They are not built in Phase 5 (decision 5). Finance & Admin would also meet CLAUDE.md rule 2 (no banks, payments or purchases).

## Rules check (CLAUDE.md, against this scope)
| Rule | Result |
|---|---|
| 1 Approval-first | Complies. Agents and board members get no tools and create no actions. Drafts stay in the app with no post or send path. The only outbound step in the phase is slice 3's web fetch, which goes through owner approval (decision 2). `services/executor` untouched in slices 1-2 |
| 2 No banks, payments, purchases | Complies. No such code. Finance & Admin is not built (decision 5) |
| 3 Gmail scopes | Not applicable: no Google code. No social-media or publishing scopes are requested |
| 4 Scope guard | Complies. Business scope kinds fixed per task; items of another kind are held back and audited (#58). A task can't move between CEOs. The board answers only on the task's options |
| 5 Activity log by code | Complies. Every step (plan, work, verify, board rounds, review, draft edits) is audited by service code with ids, counts and verdicts only |
| 6 Provenance | Complies. Every finding, option point, draft fact and board point cites a source; L0 refuses one without an owned source |
| 7 Untrusted content quarantine | Complies. Slices 1-2 read only the owner's own text (trust by source kind, ADR 0014). Slice 3: the quarantined web reader is the only model that sees page text; everyone else gets typed fields |
| 8 Secrets | Complies. No new keys in slices 1-2. Slice 3 may need a search key only if the owner picks one (decision 2); variable names only, never values |
| 9 DLP | Complies. Every call goes through the gateway's DLP; drafts are stored encrypted and never sent |
| 10 Multi-user | Complies. `tasks.ceo` is per row; `content_drafts` and any board table have `owner_id`; cross-owner evals |
| 11 Protected paths | Slices 1-2 change none (no `packages/guardian`, executor, approval or permission code, `.github/`, `CLAUDE.md`). Evals under `evals/security` gain cases only. Slice 3 may touch the executor (decision 2): owner review |
| 12 No marketplaces | Complies. First-party code; no new dependency planned in slices 1-2 |
| 13 No public ports; auth everywhere | Complies. New routes (drafts, board) need a session and DPoP proof (route-walk test); no WebSockets |

## Owner decisions needed (asked through the coordinator, 2026-12-04)
1. **Phase 5 slices and order** as above: slice 1 Business CEO and Strategy & Research (owner's material only), slice 2 Marketing & Content and the Board, slice 3 web research. Recommendation: yes; web research last because it is the only outbound step and needs Track A's allowlist and executor.
2. **How web pages are fetched (slice 3).** (a) The department or owner names pages, the owner approves the list in one card, the executor fetches (#99) through the allowlist; (b) service code fetches a URL the owner typed without a card, and agent-named pages need a card; (c) as (a), plus a paid search API (an account, a key, a cost per query); (d) no web in Phase 5. Recommendation: **(a)**, no search API in Phase 5. Trade-off: one tap per research batch, but no fetch ever happens that the owner didn't approve, and a URL can't carry data out (ADR 0014 point 5). (b) is faster but makes a GET to an owner-typed URL the one outbound step without a signed approval.
3. **Marketing output stays a draft in the app** (edit, copy, discard), with no posting integration or account scopes in Phase 5. Draft kinds: post, email, article, page copy, outline. Recommendation: yes. Posting through the executor would need per-platform scopes; that is a later phase's decision.
4. **The Board.** (i) In Phase 5 it runs only when the owner asks, on Business tasks; no automatic "high stakes" trigger until a phase defines high-stakes decisions. (ii) New role `board`, default `claude-sonnet-5-5` with an output cap of 1536 and override variables `JARVIS_MODEL_BOARD` / `JARVIS_MAX_TOKENS_BOARD`. Six calls per board; estimate about $0.03-$0.08 per board at Phase 2's measured scale (worst-case hold about $0.50, six holds of about $0.08 like the routine verifier). (iii) The pick is decided by code: the option two or more members pick after the rebuttal, else "split". Recommendation: yes to all three.
5. **The other section 7 departments** (Product & Engineering, Sales & Customers, Finance & Admin; Health & Routine and Learning) are not in any phase line and are not built in Phase 5. Recommendation: leave them for after v1; Finance & Admin only within rule 2.

## Owner decisions (2026-12-05)
The owner answered "All recommendations" to decisions 1-5 above (relayed by the coordinator, 2026-12-05):
1. Slice order as planned: slice 1 Business CEO and Strategy & Research, slice 2 Marketing & Content and the Board, slice 3 web research.
2. Web pages are fetched only from an owner-approved list, by the executor (#99), through the egress allowlist (#69). No paid search API in Phase 5.
3. Marketing output stays a draft in the app (edit, copy, discard). No posting integration and no account scopes. Draft kinds: post, email, article, page copy, outline.
4. The Board runs only when the owner asks, on business tasks; no automatic high-stakes trigger yet. New role `board` on `claude-sonnet-5-5`, output cap 1536, overrides `JARVIS_MODEL_BOARD` and `JARVIS_MAX_TOKENS_BOARD`. Code decides the pick: an option two or more members pick after the rebuttal, else no pick.
5. The other section 7 departments (Product & Engineering, Sales & Customers, Finance & Admin; Health & Routine and Learning) are not built in Phase 5.

## Owner decisions (slice 3a, ADR 0028)
The owner answered "all recommendations" (relayed by the coordinator) to ADR 0028's design points:
1. **URL rules as proposed:** https on 443; no query string, fragment, user info, IP literal or internationalised host; no host another purpose uses; a short plain path.
2. **Egress purpose `web_fetch`:** allowed hosts are exactly the signed card's, for that run only. GET only, redirects refused, no cookies or credentials.
3. **Fetch limits:** 200 HTML or plain text only, 2 MB, a 15 s read timeout and a 30 s fetch deadline.
4. **Who names pages:** the owner (3a) and the Strategy & Research department (3b). At most 5 pages per card. Links inside fetched pages never become proposals.
5. **Per-card approval only, no standing site list.** The signed card is the "owner-approved list" of decision 2, which this refines.

## Owner decisions (2026-12-06, web quotes)
The owner chose option A (relayed by the coordinator, review of #296):
1. **Quotes go to the verifier only.** The page's verbatim quotes reach only the L2 verifier, which checks each claim against them.
2. **Everyone else sees the reader's claims only.** The Strategy & Research department, the Business CEO and the Board see the reader's claim sentences, each capped at 200 characters, filtered to plain characters and labelled untrusted ("what the site says, not the owner"). They never see page text.
3. **Residual risk, accepted.** The claim sentence is the reader's paraphrase of untrusted text, so a page that steers the reader can still put one short misleading line in front of the department. It is bounded by:
   - the verbatim-quote check and the address and hidden-character checks;
   - L2 verification against the quotes and the CEO's L3 review;
   - the department having no tools and naming no pages once web text is in the task.
   ADR 0029, Known gaps.

## Out of scope
- Posting, publishing, sending or scheduling content anywhere; social-media or publishing accounts and scopes.
- Any fetch of a URL in slices 1-2. A paid search API unless decision 2 picks it.
- The Business CEO's other departments and the Personal CEO's Health & Routine and Learning (decision 5).
- An automatic "high stakes" trigger for the board.
- Changes to `services/executor` before Track A slice 4 merges it.
- Real-model evals without the coordinator's go-ahead.
- `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md` and the master brief (coordinator files).

## Definition of done
Every issue: the ten items of `docs/BUILD_PROMPT.md` section 2a, reported pass / fail / n/a in its slice PR. In addition, per slice (the acceptance criteria stated before each slice is built):

| # | Item | Slice |
|---|---|---|
| 1 | A business request in chat starts a task owned by the Business CEO; a life-admin request still goes to the Personal CEO; a follow-up in a task thread stays with that task's CEO (tests on both routes, and a control) | 1 |
| 2 | Existing tasks are `personal` after the migration; the column is not null; the migration runs on a copy of `main`'s head | 1 |
| 3 | Strategy & Research output is refused whole on an unknown field, a finding or option point with no source, an unknown ref, or oversize text (unit tests, each with a passing control) | 1 |
| 4 | A business result passes L0, L1, L2 and L3 and is shown code-rendered with the badge and source links; an L0, L1 or L2 failure goes back once as notes | 1 |
| 5 | Out-of-scope business findings or options are held back (not shown, not verified), audited `scope.blocked` with codes only, and counted in the reply | 1 |
| 6 | Slice 1 agent evals pass with the fake model, each with a control, plus a switch-it-off table for the business-specific checks | 1 |
| 7 | Smoke: one business turn end to end with a verified result and sources; no prompt or result text in logs | 1 |
| 8 | Drafts: created only after L3, stored encrypted with `owner_id`, editable, copyable and discardable; another owner gets 404; no route, job or tool sends, posts or schedules one (route walk and eval) | 2 |
| 9 | Board: exactly three members with fixed roles, one independent round and one rebuttal round, six calls at most, all through the gateway; the pick and dissents are computed by code; a point without an owned source is refused; the board doesn't start without budget for all six calls | 2 |
| 10 | The board runs only on the owner's ask (button or phrase in a Business task); nothing else starts it (test with a control) | 2 |
| 11 | App: Business label, Drafts list and board panel checked in the real web build under `/app`; iPhone at the gate (owner) | 2 |
| 12 | Every fetch is owner-approved (decision 2), goes only to allowlisted hosts, and its page text is read only by the quarantined reader; injection evals pass with controls; the real-model run, if the coordinator approves one, is reported | 3 |
| 13 | Each slice: CI green, full tests and security evals with counts, smoke passes, a fresh-context review, no attribution lines | 1, 2, 3 |

## Owner actions
1. Decide items 1-5 above (through the coordinator).
2. Review and merge each slice PR in the order the coordinator gives.
3. After slice 1 merges: on staging, ask one business question in chat and check the result shows sources and the verification badge (exact steps in the slice 1 PR's "Your checks").
4. After slice 2 merges: create a draft, copy it, and ask the board once on the iPhone (steps in the slice 2 PR).
5. Slice 3: whatever decision 2 needs (nothing, or a search account and key if (c) is picked).

## Results

### Slice 1 (merged in #170, 2026-12-05)
Business CEO and Strategy & Research, the `business_ceo` route, `tasks.ceo` (migration 0026), business scope kinds, ADR 0025, 27 business evals, a business smoke turn. Gate evidence, the Definition of done tables and the review are in the PR. Follow-ups: #167, #168, #169; coordinator re-review #174 (items 1 and 2 folded into slice 2, item 3 answered in the slice 2 PR).

### Slice 2 (merged in #198, 2026-12-05)
Marketing & Content (drafts kept in the app), the Board, the Drafts API and screen, the Business label and an "Ask the board" button, migration 0028, ADR 0026. Gate evidence and the Definition of done tables are in the PR. Follow-ups: #192, #193, #194, #208.

### Slice 3a (merged in #267, 2026-12-06)
The owner-approved web fetch: action kind `web.fetch` (up to 5 URLs, one passkey), URL rules, the per-approval `web_fetch` egress purpose, the executor's page fetcher, sealed `web_pages` (migration 0033), the Web pages panel and the card. ADR 0028, accepted by the owner. Two coordinator review rounds (fetch deadline, charset fallback, streaming and gzip caps, NAT64 and IPv4-compatible addresses). Follow-up: #269.

### Slice 3b (merged in #296, 2026-12-06)
The quarantined web reader (claims with exact quotes, checked by code), the `web_read` job with failures marked and the owner told, research citing `web:` sources (untrusted, verifier sees the quotes), the department naming pages only before any web text, and a research-only `web` need on Business hand-offs. Migration 0034. ADR 0029, with the owner's option A (2026-12-06): quotes go only to the verifier. Follow-up: #299.

### Phase gate: Definition of done
Evidence is in each slice PR. Test and eval counts are the last full local runs before each merge, and CI was green on each merged head.

| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | Business routing; personal stays personal; follow-ups stay | pass | #170, `services/core/tests/test_business.py` (both routes, follow-up, control) |
| 2 | Tasks `personal` after migration 0026; not null; runs on `main`'s head | pass | #170, migration and schema tests |
| 3 | Strategy & Research output refused whole on bad fields, missing or unknown sources, oversize text | pass | #170, `packages/agents/tests/test_business_ceo.py`, each with a control |
| 4 | L0-L3 then code-rendered with badge and source links; an L0/L1/L2 failure goes back once | pass (L0 and L1 end-to-end tests owed) | #170; #168 adds the end-to-end L0/L1 failure tests |
| 5 | Out-of-scope findings and options held back, audited `scope.blocked`, counted | pass | #170 |
| 6 | Slice 1 evals with controls and a switch-it-off table | pass (controls to tighten) | #170, `evals/security/test_business_evals.py`; #169 tightens controls |
| 7 | Smoke: one business turn end to end, no prompt or result text in logs | pass | `infra/scripts/smoke_core.py`, 87/87 at the last run |
| 8 | Drafts: after L3, encrypted with `owner_id`, edit, copy, discard; 404 for another owner; nothing sends | pass | #198, route walk and evals |
| 9 | Board: three fixed members, two rounds, six calls at most, pick and dissents by code, owned sources, budget for all six before starting | pass (budget is a check, not a hold) | #198; #193 and #208 make it a hold, with the orphan sweep |
| 10 | Board only on the owner's ask | pass | #198, with a control; #192 fixes the pass keying on the last message |
| 11 | App: Business label, Drafts list, board panel in the real web build; iPhone at the gate | web: pass in #198; **iPhone: owner, pending** | Owner action 4 |
| 12 | Every fetch owner-approved, hosts per approval, page text read only by the quarantined reader; injection evals with controls; the real-model run if approved | pass, **real-model run not done** | #267, #296; `evals/security/test_web_fetch_evals.py`, `test_web_research_evals.py`; the real-model reader run waits for the coordinator's spend approval |
| 13 | Each slice: CI green, full tests and evals with counts, smoke, a fresh-context review, no attribution | pass | Each PR. Last local full run (#296): pytest 2363 passed, security evals 797 passed, smoke 87/87 |

### Known gaps at the gate
- **Follow-up issues, queued for Track B, highest value first:**
  - #299: web reader pages stuck in `pending` after a crash or with no model; sweep index. Fixed (migration 0039).
  - #269: retention and owner delete for fetched pages. Fixed: 30 days by default, and an owner delete.
  - #193 and #208: the Board budget is a check, not a hold; envelope sweep and rollover.
  - #192: the Board pass keys on the last owner message.
  - #167: personal hand-offs can pick business kinds.
  - #174: unsourced business questions; L3 with zero claims.
  - #168 and #169: L0 and L1 end-to-end tests; tighter eval controls.
  - #194: question shape.
- **Web research:** no pages that need a query string; no JavaScript rendering; the reader's claim sentence is a model paraphrase of untrusted text (owner-accepted residual risk, ADR 0029); no real-model reader run yet.
- **Owner checks:** the iPhone checks (owner actions 3 and 4) and one approved web fetch on staging.
