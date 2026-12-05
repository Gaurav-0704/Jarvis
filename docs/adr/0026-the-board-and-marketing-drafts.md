# ADR 0026: The Board, and marketing drafts that stay in the app

Status: proposed in the Phase 5 slice 2 PR (2026-12-05), for the owner's review. Issues #138, #141, #144. Owner decisions 2026-12-04 (the Board in master brief section 7, ADR 0019) and 2026-12-05 (Phase 5 decisions 3 and 4, `docs/phases/phase-05.md`).

## Context
Slice 2 adds the Business CEO's Marketing & Content department and the Board. Marketing output is the first agent output that is meant to leave the system eventually (a post, an email). The Board is the first step that makes several model calls on purpose for one answer, and whose members argue with each other. Both need rules that keep rule 1 (nothing leaves without approval), rule 4 (scope), rule 6 (provenance) and the spend cap intact.

## Decision: drafts
| # | Decision | Why |
|---|---|---|
| 1 | **Drafts stay in the app.** There is no route, job or tool that sends, posts, publishes or schedules a draft; the Drafts API is list, read, edit and discard only. An eval walks every route in the app and fails on a send, post, publish, schedule or share route | Owner decision 2026-12-05. Posting would need per-platform account scopes and the executor; that is a later decision |
| 2 | **Every factual statement in a draft is listed in its facts, word for word, with sources.** Code refuses a fact that isn't in the body, and the verifier checks each fact (L0-L2) | The verifier checks exactly the statements the owner would publish |
| 3 | **Whether the body holds a fact that isn't listed is checked by the CEO (L3), not by code** | Telling a factual statement from copy needs judgment; code can't do it reliably. Known gap, below |
| 4 | **Drafts are stored sealed** (`content_drafts`: title, audience, channel, body), with `owner_id`; an owner edit sets `edited`, shown as "edited after checking" | The verification covered the text as written, not the owner's later changes |
| 5 | **Drafts are a business scope kind** (`draft`): a task that didn't ask for drafts holds them back like any out-of-scope entry | Rule 4 |

## Decision: the Board
| # | Decision | Why |
|---|---|---|
| 6 | **Three fixed seats** (Advocate, Skeptic, Owner's lens), described in one pinned prompt (`board_member`). Code picks the seat for each call; a model can't add, rename or drop one, and a view with any extra field is refused | Master brief section 7 |
| 7 | **Two rounds, six calls at most.** Round 1: independent views (no member sees another's). Round 2: one rebuttal, each member sees the other two round 1 views as data | "Independent views, then one rebuttal round" |
| 8 | **The pick is decided by code**: an option two or more members pick in round 2; otherwise "no pick, the board is split". Every member whose final pick differs is a dissent and is shown | Owner decision 2026-12-05. A model summarising the board could misstate the vote |
| 9 | **Input is code-checked data only**: the task's scope, the owner's thread, and the task's latest accepted research (stored sealed in `business_results`), with findings and points tagged by claim ref. Members cite owner messages (`S` refs) or research claims (`I` refs); code maps them to source ids and refuses anything else | "Never sees raw untrusted content"; rule 6. In slice 3, web text reaches the Board only as the quarantined reader's typed fields |
| 10 | **Every Board point is verified (L0-L2) and the Business CEO reviews the outcome (L3)** before it is shown. A failure shows nothing; the Board doesn't re-run itself | "Never replaces the L2 verifier"; "before L3 CEO review" |
| 11 | **Only the owner starts it**: a message in a business task that is exactly "Ask the board" (any case, trailing punctuation), recognised by code; the app's button sends that text. No router call, no model decision | Owner decision 2026-12-05: on the owner's ask only, no automatic high-stakes trigger yet |
| 12 | **The Board's budget is held before round 1**: one envelope hold covers six member calls, the verifier and the CEO review, each at its role's worst case for its largest input (the CEO's: three seats of six points at their maximum size, plus the thread). If it can't be held, the Board doesn't start. Each Board call's hold is drawn from the envelope; what is left is released on every way out | "Its calls count against the spend cap"; another task can't take the money mid-board, so a board is never cut off after paid calls |
| 13 | **New model role `board`**: `claude-sonnet-5-5`, output cap 1536, overrides `JARVIS_MODEL_BOARD` and `JARVIS_MAX_TOKENS_BOARD` | Owner decision 2026-12-05 |

The gateway gains `worst_case_usd`, `hold_budget` and `release_budget`, and `ModelRequest.budget`; the spend guard's `reserve` takes `within` (an envelope to draw from). That is a shared-module change, named in the PR.

## Consequences
- Two tables (migration 0028): `content_drafts` and `business_results`, both with `owner_id` and sealed text.
- Audit entries for the Board hold seats, rounds, picks and votes as option positions (`1`, `2`), never option names or text.
- A Board costs six `board` calls plus one verifier and one CEO call. With Phase 2's measured scale, roughly $0.03-$0.08 per board; the worst-case hold is about $0.50.

## Known gaps
- A draft body can state a fact that isn't listed in its facts. Code can't catch it; L3 is asked to. The owner reads every draft before using it.
- Copy on a phone relies on selecting the text: there is no clipboard dependency in the app yet.
- Injected text in the owner's own thread can still talk two members into picking a listed option. Code accepts any valid pick; what limits the damage is that every point must cite owned sources and pass L0-L3, and every dissent is shown. "Can't force a pick" holds only for picks outside the options (eval `board-pick-outside-options`).
- One "Ask the board" message starts at most one Board (recorded by its message id). A message sent while another pass is running may still wait for the next pass (#192).
- A Strategy & Research question that doesn't end in "?" refuses the whole result (a slice 2 tightening, #174). Real-model effect unmeasured.
- How real models behave as Board members (staying in seat, citing well) is untested until a real-model run, which needs the coordinator's go-ahead.

## Alternatives considered
- **A model writes the Board's conclusion:** shorter output, but it can misstate the vote or soften a dissent. Code counting picks can't.
- **Drafts as approval proposals:** there is nothing to execute until posting exists; a proposal with no action would train the owner to approve without reading.
- **Let the router decide when to ask the Board:** a model deciding to spend six calls, from text that may be injected, is exactly what the owner ruled out.
