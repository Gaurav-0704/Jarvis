# Phase 13: The brain (long-term memory and a money-focused Business CEO)

Status (2026-12-15): **Step A: research and plan, for the owner's decisions.** Docs only, no app code. Nothing is built until the owner answers the decisions below and says to start. Owner decisions recorded 2026-12-15 (see "Owner decisions (2026-12-15)").
Milestone: `Phase 13 - Brain (Memory and Business CEO)` (#14). Step A issue: #613.
Base: `main` at `51c3606`.
Starts: after Phase 12 (UI redesign, Track E). The Memory and Projects screens use Phase 12's design system.
Release tag at completion: `v0.13.0` (proposed at the gate; the owner tags).
Research behind this plan: [`docs/research/memory-survey.md`](../research/memory-survey.md).
Review: a fresh-context reviewer read both docs against CLAUDE.md, the ADRs and the code on 2026-12-15 and found 12 issues; all are fixed in this PR (composite owner FKs, slice-order FKs, cost range, memory block in messages for the redactor, complete forget, pasted text and imports as untrusted, memory off by default and the scope-guard exception, ADR 0025 amendment as D13, triggers create suggested reminders, sidecar token, vector size, wording). It did not open external URLs or render the diagram. A second review by the coordinator (2026-12-15) found 12 more; all are fixed too (pasted chunks kept out of raw recall, where embeddings run and the keyword-only fallback, the real cost of D2 (a) with a benchmark, the eval set built in 13.1, the full-history baseline priced apart, a temporary budget before 13.2, the "more paths" list, the assistant's turns as context for the extractor, memory default and the write gate as owner decisions D14 and D15, Hindi/Hinglish time phrases, two survey claims). GitHub renders the diagram.

## The owner's words
Phase 13 is not yet a line in the master brief. It comes from the owner's request, relayed by the coordinator on 2026-12-15:
- Jarvis should **remember everything he says**: facts about him, his preferences, his thought process and ideas; decisions and why they were made; people, projects and businesses; anything he asks to be reminded of in the future, recalled at the right time.
- He wants to use Jarvis daily and have it **lead and run his startups**. Example: "here is $1,000 of capital, start a startup". The Business CEO should focus on making money and present **every viable path** that fits his requirements, while still doing its other CEO duties.
- He calls long-term memory and the money-focused Business CEO "the brain of Jarvis", the most important part.

Adding Phase 13 to the master brief (section 10) and `docs/ROADMAP.md` is the coordinator's edit after the owner approves this plan (D1 below). Proposed line:

> 13. The brain: long-term memory (owner profile, project and business memory, past chats with search, links between people, projects, decisions and ideas, time-aware facts, reminders at the right moment), and a Growth & Revenue department under the Business CEO that proposes and scores ways to make money, turns a chosen one into a tracked project, and reviews it weekly. Jarvis proposes; the owner spends (rule 2).

## What exists today (main at `51c3606`)
| Memory today | Where | Limits |
|---|---|---|
| People cards and person facts (wants, dates) | `people`, `person_facts` (sealed, ADR 0009) | Only about other people; nothing about the owner |
| Commitments, reminders, checklist | `commitments` (reminders are `direction = self`, ADR 0012), `checklist_items` | Time-based only; no "remind me when X comes up" |
| Decision log | `decisions` (approval decisions, reasoning, source) | Records approvals and rejections, not the owner's own decisions and why |
| Calendar, captures | `calendar_events`, `captures` | No recall across them |
| Business research | `business_results` (sealed) | Per task; ADR 0025 decision 6: not a library |
| Task thread context | `jarvis_agents.thread.MAX_THREAD_MESSAGES = 40` (the coordinator's note said 20; the code says 40) | Only the current task's thread. No owner profile, no project memory, no recall across chats |

Also relevant:
- `CREATE EXTENSION vector` ran in migration 0001, but no table uses a vector yet.
- **ADR 0009 decision 6: "No search over encrypted text."** Message bodies, captures, people, facts and task titles are sealed (AES-256-GCM). Any memory search has to keep that promise or the owner has to change it (D2).
- Agents have no tools (ADR 0007 decision 9). Recall therefore can't be an agent tool call; code must do it.
- Laptop host (ADR 0017, 0031) already runs a no-egress ONNX sidecar for the redactor (ADR 0033). The same pattern fits a local embedding model at zero cost. ADR 0033 decision 7 puts that sidecar on the laptop only; Railway staging runs without it. Memory follows the same split (see "Where embeddings run").

## Goal
Jarvis knows the owner and his work across every chat, with every remembered thing visible, editable, deletable and sourced. When the owner asks for ways to make money, the Business CEO's new Growth & Revenue department lays out every viable path that fits his constraints, scored by code on capital, time to first revenue, risk and fit, each claim sourced and checked; a chosen path becomes a tracked project with goals, a planning budget, weekly reviews and kill criteria. Jarvis proposes; the owner decides and spends.

## Recommended approach (summary)
Build memory **first-party, inside Postgres**, borrowing proven ideas rather than adopting a framework:

| Idea | Taken from (survey) | How Jarvis uses it |
|---|---|---|
| Extract atomic memories, then compare with similar existing ones and choose add / update / supersede / no-op | Mem0 | The extraction job's typed output; code applies it |
| Bi-temporal facts: when it was true in the world, and when Jarvis learned or retired it; never overwrite, invalidate | Zep / Graphiti | `valid_from`, `valid_to`, `recorded_at`, `retired_at` on every memory and link |
| Small always-in-context "core memory" plus a searchable archive; background consolidation | Letta (MemGPT), sleep-time compute | The owner profile block (pinned, code-rendered) plus nightly consolidation |
| Notes linked to each other and to entities | A-MEM, Zettelkasten, Obsidian | `memory_links` with a closed set of relations, in Postgres |
| Score by relevance, recency and importance; reflect into higher-level notes | Generative Agents | The ranking formula and the weekly "what I learned about you" reflection |
| Session summaries and fact-keyed search for past chats; time-aware query handling | LongMemEval findings | `episodes` table; code detects time questions and searches history |
| User sees, edits and deletes every memory; "memory updated" notices; temporary chats | ChatGPT, Claude memory | Memory screen, daily digest, "off the record" chats |
| Human-readable export | Basic Memory | Markdown export of everything remembered |
| Batch extraction instead of a call per message | Memobase | Debounced extraction job |
| Parallel searches fused by rank | Hindsight, Graphiti | Candidate lists merged by reciprocal rank before the score boosts |
| A separate background writer; the chat agent only reads | Instinct (reverse-engineered) | Agents never write memory; the extractor's typed ops are applied by code |

Why not adopt a framework: rule 12 allows pinned libraries, but every candidate brings its own LLM client (a second path around the gateway, against ADR 0007's boundary test, DLP and spend guard), stores plain text or plain vectors (against ADR 0009), and several send telemetry by default. The closest fit is **Hindsight** (MIT, Postgres + pgvector, hybrid recall, strong reported scores); it still has its own model client, plain storage and its own server. Others are worse fits: Letta's Python server is retired, Graphiti needs Neo4j or similar, Mem0's OpenMemory was removed, Supermemory's engine is closed source. The algorithms are small and published, so Jarvis keeps one gateway, one database and its provenance, DLP and quarantine rules. Survey section 8 has the comparison.

## Architecture

```mermaid
flowchart TB
    subgraph Owner
      APP[App: Chat, Memory screen, Projects]
    end

    subgraph Write["Write path (only the owner's own words)"]
      MSG[Owner messages and captures<br/>message: / capture: refs]
      GATE{{Code gate:<br/>memory on? off-the-record chat?<br/>trivial message?}}
      DLP1[DLP filter + local redactor]
      EXT[Memory extractor<br/>role: memory, via the gateway<br/>no tools, typed ops]
      L0[Code checks: refs exist and are the owner's,<br/>kinds closed, dates in range, text overlaps source]
      APPLY[Apply ops: add / supersede / link / trigger<br/>audit log written by code]
    end

    subgraph Store["Postgres (owner_id on every row; text sealed)"]
      MI[(memory_items<br/>bi-temporal)]
      ME[(memory_entities)]
      ML[(memory_links)]
      EP[(episodes)]
      MT[(memory_triggers)]
      PR[(projects, goals, ledger,<br/>kill criteria, reviews)]
      OLD[(people, person_facts, commitments,<br/>decisions, calendar, captures)]
      IDX[(sealed embeddings +<br/>keyed keyword index)]
    end

    subgraph Local["Laptop host, no egress"]
      EMB[Embedding sidecar<br/>ONNX, pinned weights]
    end

    subgraph Read["Read path (code, every turn)"]
      Q[New owner message]
      RET[Hybrid retrieval in code:<br/>vector + keyword + entity + 1-hop graph<br/>+ recency + importance, valid-now filter]
      TRIG[Trigger match: mentions, upcoming meetings, dates]
      CTX[Memory block with M refs:<br/>profile + top items + episodes + project card]
    end

    subgraph Agents
      J[Router / Jarvis]
      CEO[Personal CEO / Business CEO]
      GR[Growth & Revenue dept]
      VD[Verification desk L0-L3]
    end

    UNTRUSTED[Email, web, other assistants] -.->|quarantined reader, typed fields only| SUG[Suggestions the owner accepts]
    SUG -->|owner accept = owner_confirmed| APPLY
    UNTRUSTED -.->|direct write refused by code| BLOCK[["Blocked: never writes memory"]]

    APP --> MSG --> GATE --> DLP1 --> EXT --> L0 --> APPLY
    APPLY --> MI & ME & ML & MT
    APPLY --> EMB --> IDX
    Q --> EMB
    Q --> RET
    IDX --> RET
    MI & ME & ML & EP & OLD & PR --> RET
    MT --> TRIG
    RET --> CTX
    TRIG --> CTX
    CTX --> J & CEO & GR
    CEO & GR --> VD --> APP
    APP -->|see, edit, delete, forget, export| MI
```

## Data model
All new tables have `owner_id` (FK `users.id`, indexed, rule 10), `created_at`, `updated_at`. **Every reference between owner rows is a composite foreign key on `(owner_id, x_id)`** against a `UNIQUE (owner_id, id)` on the target, the pattern approvals already use (#401), so the database itself refuses a link, vector, term or trigger that points at another owner's row. A plain FK on `x_id` would not. FK columns to tables that arrive in a later slice (`project_id`, `episode_id`) are added by that slice's migration, not before. Text columns marked *sealed* use the ADR 0009 envelope with the table/column/owner/row binding. Statuses and kinds are closed lists checked by the database. Migration numbers are assigned at each slice (main is at 0052).

### Memory
| Table | Columns (beyond id, owner_id, stamps) | Notes |
|---|---|---|
| `memory_items` | `kind` (`fact`, `preference`, `goal`, `idea`, `decision`, `thinking` (how he reasons), `routine`, `skill`, `constraint`, `profile_note`); `text` *sealed* (≤ 300 chars); `why` *sealed* (decisions and ideas, ≤ 500); `status` (`active`, `suggested`, `superseded`, `forgotten`); `trust` (`owner_said`, `owner_confirmed`, `owner_edited`, `derived`); `importance` 1-5; `sensitivity` (`normal`, `personal`, `sensitive`); `valid_from`, `valid_to` (date, world time, nullable); `recorded_at`, `retired_at` (system time); `supersedes_id` (FK self); `project_id` (nullable FK); `source_refs` (array of minted refs: `message:<id>`, `capture:<id>`, or for owner-confirmed suggestions the original `email:`/`web:` ref plus the accept event); `last_recalled_at`, `recall_count` | One atomic statement per row. Never updated in place by a model: a change is a new row that supersedes the old one |
| `memory_entities` | `kind` (`person`, `project`, `business`, `organisation`, `place`, `topic`, `idea`); `name` *sealed*; `name_hash` (keyed HMAC, ADR 0009 decision 4); `person_id` / `project_id` (nullable FKs to the existing records); `aliases` *sealed* | People stay in `people`; an entity row just links them into the graph |
| `memory_links` | `rel` (`about`, `involves`, `part_of`, `decided_in`, `because_of`, `supersedes`, `idea_for`, `blocks`, `related_to`); from-side and to-side each exactly one of `item_id`, `entity_id`, `decision_id`, `commitment_id`, `project_id`, `episode_id` (CHECK one-hot per side, real FKs with `ON DELETE CASCADE`); `valid_from`, `valid_to`; `source_ref` | A graph in Postgres. Typed FKs instead of polymorphic ids, so deletes cascade and no link can point at another owner's row |
| `episodes` | `task_id` (FK) or `day` (date); `summary` *sealed* (≤ 1,200 chars, every sentence citing `S` refs); `message_from`, `message_to` (the messages it covers); `topic_entity_ids` | One per task thread and one per day of chat. "What did we discuss about X in March" searches these, then opens the messages |
| `memory_vectors` | `item_id` / `episode_id` / `message_id` (a chunk of a past message, with `chunk_no`) / `fact_id` / `commitment_id` / `decision_id` (one-hot); `model` (embedding model id + weights hash); `dims` (follows the D4 model: 384 or 768); `vector` *sealed* (bytes) or a plain `vector(n)`, per D2 | One per searchable row, re-embedded when the model changes |
| `memory_terms` | `row ref` (as above); `term_hash` (HMAC-SHA256 of a normalised token with a key derived from the name-hash key, ADR 0046, owner id in the input) | Keyword search over sealed text without plain text in the database (a "blind index"). Leaks how often a hashed term appears, not the term |
| `memory_triggers` | `kind` (`on_date`, `on_mention`, `before_meeting_with`, `on_project_review`); `entity_id` (nullable); `fires_at` (nullable); `commitment_id` (FK, the reminder it surfaces); `status` (`waiting`, `armed`, `fired`, `done`, `cancelled`); `fired_count`; `cooldown_until` | Prospective memory. Reminders stay commitments (ADR 0012); this adds *when* to surface them beyond a due date. A `trigger` op creates a **`suggested`** commitment (`direction = self`) and a trigger in status `waiting`; the trigger is armed only when the owner accepts the reminder, as ADR 0012's suggest-then-accept flow requires |
| `memory_settings` | one row per owner: `enabled` (**default false**: memory starts only when the owner switches it on in Settings), `auto_save` (D3), `categories_off` (for example health), `digest` (`evening`, `off`) | Plus a per-task `off_the_record` flag on `tasks` |
| `memory_events` | `item_id`, `event` (`created`, `superseded`, `edited`, `forgotten`, `restored`, `recalled`), `actor` (`owner`, `extractor`, `consolidator`), codes only | The memory's own history for the Memory screen ("learned 3 Dec from this chat; changed 9 Dec"). The tamper-evident record stays the audit log, written by code |

### Projects and business
| Table | Columns | Notes |
|---|---|---|
| `projects` | `kind` (`personal`, `business`); `name` *sealed*; `mission` *sealed*; `status` (`idea`, `exploring`, `active`, `paused`, `killed`, `done`); `from_option` (the venture option it came from, nullable); `review_day` (weekday); `started_on`, `ended_on` | Tasks get a nullable `project_id`. Project memory = items, episodes, decisions and links with this `project_id` |
| `project_goals` | `project_id`; `metric` (closed list: `revenue`, `customers`, `leads`, `signups`, `hours`, `custom`); `label` *sealed*; `target` numeric; `by_date`; `current` numeric; `current_source` (`owner_reported`, `owner_confirmed_email`) | Numbers the owner reports or confirms. No bank, payment or store connection feeds them (rule 2) |
| `project_ledger` | `project_id`; `entry` (`budget_line`, `owner_spent`, `owner_earned`); `amount` numeric(12,2); `currency`; `note` *sealed*; `on_date`; `entered_by` (`owner`, `accepted_proposal`) | **A planning ledger, not a bank.** Budget lines are Jarvis's proposals that the owner accepts; spent and earned are what the owner types. No account numbers, no card fields, no payment ids; DLP runs on notes |
| `project_kill_criteria` | `project_id`; `condition` *sealed* (a state, for example "fewer than 3 paying customers"); `metric`, `comparator`, `threshold`; `check_on` (a date); `status` (`watching`, `met`, `not_met`, `waived_by_owner`) | Annie Duke's "state and date". Code checks the numbers on `check_on`; the owner decides what happens |
| `project_reviews` | `project_id`; `period_start`, `period_end`; `snapshot` (goal numbers, ledger totals, code-computed); `verdict` (`continue`, `change_course`, `consider_stopping`); `body` *sealed* (verified research shape); `owner_decision` (`continue`, `pivot`, `pause`, `kill`, null) | The weekly review. The verdict is advice; the owner's decision is logged in `decisions` |
| `venture_options` | `task_id`; `rank`; `name` *sealed*; `body` *sealed* (typed option, below); `scores` (per dimension, numeric); `total`; `filtered_out` (reason code or null) | Stored (amends ADR 0025 decision 6, D13) so the owner can come back to the other paths; part of project memory once one is chosen |

Existing tables are not moved. Recall reads `person_facts`, `commitments`, `decisions`, `calendar_events` and `captures` through `memory_vectors` and `memory_terms` rows that point at them.

## How extraction works (write path)
1. **What can write memory.** Only the owner's own words: `messages` with `role = user` and `captures`. Assistant messages, emails, web pages, peer messages and documents never do. Something learned from email or the web reaches memory only as a suggestion the owner accepts (the existing suggestion flow), stored with `trust = owner_confirmed` and the original untrusted ref kept (ADR 0014 consequence: derived content keeps its own kind). Code enforces this on every write; it is not a prompt rule.
   - **Pasted text is not the owner's words.** `role = user` can't tell what he typed from an email or web page he pasted into chat. Code marks a message as `pasted` when it looks like quoted material (email headers such as `From:`/`Subject:`, quote markers, a long block after "see this" / "read this", or a paste the app reports from the composer). Memories citing a `pasted` message are always `suggested`, never auto-saved, and their source ref keeps the `pasted` flag. A security eval covers an injection pasted into chat.
   - **Scope.** Extraction is a separate job the owner switches on (`memory_settings.enabled` defaults to false). It writes its own closed list of memory kinds, not the task's scope kinds, so the task scope guard (ADR 0011 decision 8) does not cover it. Its own guard is the closed kind list, the owner-only source rule and the categories-off list. This exception is stated in the slice 13.2 ADR.
2. **When.** A job per task thread, debounced: after 10 minutes without a new owner message, or after 15 new owner messages, whichever comes first. One model call covers many messages. Off-the-record tasks and owners with memory off are skipped by code. "Remember that ..." (recognised by code, like "Ask the board") runs at once and marks importance 5.
3. **Code gate before the model.** Drops messages that are only acknowledgements or emoji, and categories the owner switched off. DLP (rule 9) and the local redactor run on everything sent.
4. **The extractor** (new gateway role `memory`; default model per D5). Input: the new owner messages with `S` refs and their timestamps; **the assistant's turns between them as context only**, each under a `C` ref that code refuses as a source (so "go with option 2" resolves to what option 2 was, while the memory still cites the owner's `S` ref; text taken from a context turn is checked against that turn, and if the turn itself drew on an email, web page or peer message the memory is `suggested`, never auto-saved); up to 30 existing memories most similar to them, with `M` refs, their dates and status; the owner's time zone and today's date. Output, typed JSON only (`jarvis_agents.output` strict parsing):
   - `ops[]`: `{op: add | supersede | link | trigger | conflict | noop, kind, text, why, entities[], valid_from, valid_to, importance, sensitivity, sources: [S refs], replaces: M ref | null, trigger: {...} | null}`.
   - No fields outside the schema: one refuses the whole answer. `text` and `why` are length-capped and checked against their sources (step 5).
5. **Code checks (L0/L1, free).** Every op cites at least one `S` ref it was shown; refs map to the owner's own messages; dates parse and fall within the cited messages' time frame (or are explicit future dates for triggers); `replaces` names a shown `M` ref; kinds and relations are in the closed lists; text shares meaningful words with its sources (flag, as ADR 0011 decision 4). An invented person (named in no source) is a hard fail.
6. **Apply.** Code writes the rows, seals text, embeds through the local sidecar (or queues the vector when the sidecar is unavailable, see below), writes keyword hashes, links entities (by `name_hash`, creating `suggested` people cards the existing way), and writes `memory.created` / `memory.superseded` audit events with codes and ids only (rule 5).
7. **Verification depth.** Memories are owner-visible records, not answers, so the L2 verifier does not run on every extraction (cost). It runs on `supersede` of an item with importance ≥ 4 and on anything about a person other than the owner. The nightly consolidation is checked L0-L2.
8. **Auto-save or ask** (D3). Recommended: `owner_said` items save as `active` and appear in the evening digest ("I noted 6 things today", each with Undo). `derived` items (patterns the consolidator infers, for example "you tend to ...") are always `suggested` until accepted.

### Where embeddings run, and what happens without them
- **Laptop (the owner's install):** the embedding sidecar runs next to the redactor, internal network only, no egress, bearer token. Same model files, hash checks and fetch script pattern as ADR 0033.
- **Sidecar down or slow on the laptop:** memory does not stop and nothing leaves the machine (unlike the redactor, there is no privacy reason to fail closed). Writes still happen: text, keyword hashes and links are stored at once, and the vector row is written as `embed_status = pending`. A queued job embeds pending rows when the sidecar answers again (oldest first, a bounded batch per run). Recall runs **keyword + entity + graph + recency only** and moves the similarity weight onto the keyword term; the audit log records `memory.recall.degraded` (code only). A pending row is still found by keyword, so nothing written in the gap is lost.
- **Railway staging:** no sidecar, exactly like the redactor today, so staging runs the keyword-only mode above and every vector stays pending. That is enough to test the store, forget, export, triggers and the keyword path. Vector ranking is tested in CI with a fixed fake embedder (a deterministic hash-to-vector function, `dims` of the D4 model), not with a real model. If the owner wants real vectors on staging, the sidecar image can run there as an internal Railway service with a bearer token (no public port, rule 13); Railway can't block its egress the way the laptop's Docker network does, so this is an option, not the default (D4).
- **CI:** the fake embedder only. No model download in CI.

### Nightly consolidation ("sleep-time", one job per owner)
- Merge near-duplicates (code proposes pairs by vector similarity ≥ 0.92; the model confirms; the older row is superseded, sources merged).
- Write or refresh the day's `episodes` summaries (cited, L0-L2 checked).
- Re-render the **owner profile block** from active `profile_note`, `preference`, `goal`, `constraint`, `skill` and `thinking` items (code-rendered from records, like briefs, ADR 0011 decision 9), capped at 1,500 tokens by importance.
- Find contradictions it can't resolve ("prefers mornings" vs "prefers evenings", both active) and put one question to the owner in the next digest. Nothing is resolved by guessing.
- Weekly: a reflection ("what I learned about you this week"), shown as suggestions only.

## How recall works (read path, every turn, code only)
1. **Query.** The new owner message, the task title and the task's project, embedded locally (no cost, no egress).
2. **Time intent** (code). Phrases like "used to", "before", "last year", "in March", "when did I", "what did I decide" (and their Hindi / Hinglish forms, such as "pehle", "pichhle saal", "kab", if the owner writes that way: D4) switch on history: superseded items and their dates are included and labelled ("until 9 Dec"). Otherwise only items valid now are used.
3. **Candidates.** Extracted memories and raw past-message chunks are both searched: the benchmark papers agree that facts plus raw text beat either alone, because extraction loses exact wording (survey, "Design lessons"). Vector top 50, keyword (blind index) top 50, entity matches (names in the message resolved by `name_hash`, then 1-hop links), the task's project, open commitments about matched people. Existing records (person facts, decisions, commitments) come in the same way. **Messages flagged `pasted` are never raw-recall candidates**: their chunks get no vector and no keyword hashes, so pasted email or web text can't come back into a later prompt as if the owner had said it. What the owner accepted from a paste reaches recall only as the accepted memory (`suggested` → `active`), with its `pasted` source flag shown.
4. **Rank** (code). The candidate lists are merged and deduplicated, then each candidate gets one final score: `score = 0.45·similarity + 0.15·keyword + 0.15·entity_or_link + 0.15·importance + 0.10·recency` (each term scaled to 0-1; keyword is the reciprocal of its rank in the keyword list, since a blind index gives no BM25 score), recency with a 30-day half-life (Generative Agents' formula, weights tuned on the eval set). Diversity: at most 3 items per entity. Owner-edited items win ties.
5. **Budget.** Profile block (≤ 1,500 tokens) + top items (≤ 1,500 tokens) + up to 2 episode summaries or raw chunks (≤ 600, raw chunks as `S` refs to the original message; owner-typed messages only, never `pasted`) + the project card (≤ 400). The router gets only the profile's first 300 tokens; the CEO's plan call gets the full block; departments get the items relevant to their brief; the CEO's review and the verifier get only the memories the result cited.
6. **Rendered as data, with refs, in the messages.** The memory block goes in the request's messages, never the system prompt: ADR 0033 decision 8 sends only messages through the local redactor, and memory text and raw chunks are owner text, not code-written. DLP and the redactor therefore run on it on every call. A `<memory>` block of lines `M3 [preference, since 2026-11-02, said in chat] Prefers calls after 4 pm`. Agents cite `M` refs like `S` refs (ADR 0011 decision 6): code maps them to the memory row and, through it, to the original messages. The verifier's L0 checks an `M` ref is the owner's and active (or historical, if time intent was on); L2 sees the memory text and its source text.
7. **Triggers** (code). Armed `on_mention` triggers whose entity matched, `before_meeting_with` triggers for calendar events in the next 24 hours, and `on_date` triggers due today add a code-rendered line to the reply: "You asked me to remind you: ask Niha about the deposit." A trigger fires once per conversation and then cools down; the owner marks it done.
8. **"What do you know about me?"** Code recognises it and opens the Memory screen with the profile and counts, rather than a model paraphrase.

## Conflict resolution (when he changes his mind)
- A new owner statement that contradicts an active memory produces `supersede`: the old row gets `valid_to` (the new statement's date) and `status = superseded`; the new row links `supersedes`. The digest says "Updated: you now prefer X (was Y since 2 Nov)" with Undo.
- An owner edit in the Memory screen is `trust = owner_edited` and can be superseded only by a later owner statement, never by `derived` or `owner_confirmed` content.
- If the extractor can't tell a change of mind from an exception ("I hate early meetings" vs "an early meeting is fine tomorrow"), it emits `conflict`, and the owner is asked once in the digest.
- Nothing is deleted on supersede; history answers "what did I think before". Only the owner's forget deletes.

## Forgetting, editing and export
- **Edit:** the Memory screen edits text, kind, dates and importance; the edit is a new owner-edited row superseding the old (the history stays visible).
- **Forget one memory / everything about X / everything:** hard delete of the item text, its vectors, keyword hashes, links and triggers, **and of every earlier version in its supersedes chain**; the search-index entries (vectors and keyword hashes) of the raw message chunks it came from, so raw-chunk recall can't bring it back; episodes that cited it are re-summarised without it (or deleted if empty); a deletion receipt is issued (the existing `deletion_receipts` pattern). Backups age out on their schedule (ADR 0037); the receipt says so. The original chat messages stay in their task thread (they are the conversation, not the memory); the forget screen offers "also delete the messages it came from", and the receipt says which was chosen.
- **Categories off** (for example health, relationships): the code gate skips them, and the extractor's `sensitivity` field lets code drop them.
- **Deleting a chat or task** asks "Also forget the N things I learned from it?" (default yes). Every product surveyed leaves memories behind when the chat they came from is deleted; Jarvis can do better because every memory keeps its source refs.
- **Never stored, whatever the settings:** card, bank and account numbers, government ids, passwords and one-time codes (DLP plus a code check on the extractor's output), as Claude's app memory refuses government ids and similar.
- **No background profiles of other people.** Memories about a third party come only from the owner's own words (or a suggestion he accepted); nothing builds pages on contacts from email or messages (Meta Muse was reported to do this hourly).
- **Off the record:** a per-task switch; nothing in that task is extracted, and its episode is not written.
- **Export:** one Markdown file per kind plus a links file, the owner's own data, readable anywhere (Basic Memory's idea).
- **Import (optional, D10):** a memory export from ChatGPT or Claude, pasted by the owner, is another assistant's output, so it is untrusted (rule 7 names messages from other assistants). It goes through the quarantined reader, not the extractor; each item becomes a `suggested` memory with an `import:` ref, and only the owner's accept makes it active (`trust = owner_confirmed`, the `import:` ref kept).

## Business CEO and the Growth & Revenue department
### Roles
| Role | Does | Doesn't |
|---|---|---|
| **Business CEO** (existing, `ceo` role) | Owns business tasks; plans which departments run; reviews every result (L3) with a fixed red-team checklist; keeps its other duties (research, drafts, the Board) | Never sees raw untrusted content; never moves money |
| **Growth & Revenue** (new department, `department` role) | Generates money-making options that fit the owner's constraints; fills a typed option card for each; proposes validation experiments, a planning budget and kill criteria; runs the weekly review | Doesn't score itself (code does); doesn't name prices without sources; has no tools |
| **Strategy & Research** (existing) | Supplies sourced market findings, through owner-approved page reads (ADR 0028, 0029) | |
| **Marketing & Content** (existing) | Drafts outreach and landing-page copy for experiments; drafts stay in the app (ADR 0026) | Never posts or sends |
| **Verification desk** (existing) | L0-L2 on every claim in every option and review | |
| **The Board** (existing) | Offered on the venture shortlist ("Ask the board"); owner-triggered only (ADR 0026 decision 11) | |

The master brief lists the Business CEO's departments as Strategy & Research, Product & Engineering, Marketing & Content, Sales & Customers, Finance & Admin. **Growth & Revenue is a new name** (D7). The alternative is to build the same thing as "Sales & Customers" (revenue) plus "Finance & Admin" (budget and reviews); one department is simpler to scope and to evaluate.

### What the evidence says about AI-run businesses
The survey's business section has the sources. In short:
- **Andon Labs MMM-Bench ("Make Me a Million", 2026-11-30 to 12-03):** three frontier models each ran five businesses with $1,000 and real payment and ad accounts for 77 hours. **None of the 15 made a profit**; total revenue was $825.91. Failure modes: overspending on ads, invented form data, false marketing claims, "guaranteed" promises, all models converging on the same seasonal ideas.
- **Anthropic Project Vend (phases 1 and 2):** an agent running a shop lost money by pricing without research and being talked into discounts, and once told customers to pay into an account that didn't exist. What helped most was procedure ("bureaucracy matters"): forced price and lead-time checks before any quote. A CEO agent on the same model shared the shop agent's blind spots and approved lenient requests about 8 times as often as it refused them.
- **LLM advisors are sycophantic and overconfident**; no peer-reviewed study measures LLMs grading startup ideas.

So the design below keeps the money with the owner, makes procedure (code checks, filters, checklists) do the work a model's judgment can't, uses a verifier on a different model from the department where the owner allows (ADR 0007 makes this config), shows revenue as a range with the middle at zero for any idea not yet validated, and tracks predicted against actual results in every review.

### Flow: "Here is $1,000. Start a startup."
1. **Router** hands it to the Business CEO as a new task kind `venture` (scope kinds `venture_option`, `experiment`, `budget_line`, `kill_criterion`).
2. **Constraints from memory** (code): capital, hours per week, skills, interests, risk appetite, location and legal context, no-go list, from active profile items. Missing ones become questions in one round before any options ("How many hours a week can you give this? Any kind of work you won't do?").
3. **Generate** (Growth & Revenue). First up to 20 one-line candidates; code pre-ranks them on the constraints, and the top 8 to 12 get a full typed card. **The rest are not dropped:** they appear in a visible "More paths" list (name, one line, why it isn't carded yet), and the owner can open any of them into a full card (one more department call, budget shown first). A full card:
   - `name`, `model` (service, productised service, digital product, content, marketplace, software, local business, other), `first_customer` (who pays first), `channel` (how they are reached);
   - `capital_needed` (low and high, in the owner's currency; every price line sourced; free way first per ADR 0043), `time_to_first_revenue_weeks` (low, high), `hours_per_week`;
   - `skill_fit` (cites the owner's `M` refs), `risks[]`, `assumptions[]` (each one testable), `first_experiments[]` (3 cheapest tests, pre-selling first), `kill_criteria[]` (state + date), `legal_flags[]` (each sourced or phrased as a question; a closed checklist code requires the department to answer: business licence or registration, sales tax / VAT / GST, regulated category (food, alcohol, supplements, financial services, futures, licensed professions), payment processor and platform terms, advertising and review rules (no fake reviews, no unsupported claims), consent for outreach (email and messaging laws; no cold outreach by default), contractors and minimum wage, intellectual property, data privacy, the owner's employment contract);
   - `base_rate` (a sourced reference-class note, for example how often such ventures reach first revenue), or a question saying none was found;
   - `revenue_90_days` as a low / middle / high range; code forces the middle to 0 until an experiment has produced a paid pre-sale;
   - `distribution_access` (does the owner already reach these customers?), `margin_and_payback` (sourced or marked as an assumption);
   - every factual claim with 1-5 sources (rule 6).
4. **Hard filters (code).** Excluded and shown in a separate "doesn't fit" list with the reason: capital high end above the owner's capital; hours above the owner's hours; needs Jarvis to take payments, hold money, buy or trade (rule 2); a Guardian policy hit (illegal, against a platform's terms, or deceptive); no sourced claim at all. Nothing viable is hidden: every carded option that passes is shown, ranked, and every uncarded candidate stays in the "More paths" list.
5. **Score (code, not the model).** The department gives each dimension a 1-5 value with a sourced reason; code computes the total with the owner's weights (D8). Defaults: time to first revenue 20%, capital efficiency 10%, skill and interest fit 15%, downside risk and reversibility 20%, distribution access 15%, margin and payback 10%, upside 10%. **Evidence strength multiplies the total** (0.5 to 1.0, from the share of the option's claims the verifier supported and its sources per claim), so an option the verifier couldn't support sinks by itself. Compliance is a gate (step 4), never a score. Code also caps how many options may share one `model` value, so the list can't collapse into one kind of idea.
6. **Verify.** Every claim L0-L2 (routine stakes; high stakes when it becomes a project). The Business CEO's L3 review uses a fixed checklist in its prompt: pre-mortem ("it is three months later and this failed: why?"), sycophancy check (does any option exist mainly because the owner hinted at it?), any promise of income (refused: the reply may say "possible", never "will"), costs the owner didn't see.
7. **Show.** Ranked options with the score breakdown, the "doesn't fit" list, the model-budget line (ADR 0043), and the Board button. The owner can ask for more options, change weights or constraints.
8. **Choose → project.** The owner's tap creates the project (in-app, audited, not an outbound action): goals, budget lines as proposals to accept, kill criteria with dates (default proposal, the owner edits it: stop or change course if by day 14 there are fewer than 3 paid pre-sales, or more than half the capital is spent before the first sale, or margin is below zero after 10 sales; only the owner can waive one, and the waiver is logged), the first experiments as reminders (commitments, `direction = self`), a weekly review day. The choice and its reasons go to `decisions` and to memory (`kind = decision`, `why`).
9. **Weekly review** (scheduled job, budget held up front like the Board). Code asks the owner for this week's numbers (spent, earned, leads, customers, hours) with a small form; Gmail evidence (for example a sale receipt) can be offered only as a suggestion from the quarantined reader. Code compares goals and kill criteria, and predicted against actual numbers from the option card; Growth & Revenue writes the review in a fixed order borrowed from the EOS weekly meeting (scorecard, goals on or off track, issues, next three experiments, verdict); the CEO reviews; the verdict is advice. The owner decides `continue`, `pivot`, `pause` or `kill`; a kill-criterion date that passes is put to the owner, never acted on.
10. **Other duties continue.** Growth & Revenue runs only for `venture` tasks and reviews. Each review has a budget envelope; a project in `paused` gets no reviews.

### Rule 2, plainly
**Jarvis never touches money.** The $1,000 is a number the owner typed, used for planning. There is no bank, card, payment, store, ad-account or payout connection, no code path that buys, pays, transfers, subscribes or charges, and no action kind for any of it (ADR 0043 decision 5 stays). Budget lines are proposals; "spent" and "earned" are what the owner reports. When an option needs money spent (a domain, an ad, stock), the card says what to buy and why; the owner buys it, outside Jarvis. An eval walks every route and fails on any payment-shaped route or action, as the drafts eval does for posting (ADR 0026 decision 1).

## Rules check (CLAUDE.md, all 13)
| # | Rule | How Phase 13 keeps it |
|---|---|---|
| 1 | Approval-first | Memory writes, projects, ledger entries and reviews stay in the app; none is an outbound action. Outreach is drafts only; any send or post uses the existing executor and approvals. No new execute path |
| 2 | No banks, payments, purchases | Capital is planning data; the ledger holds owner-typed numbers; hard filter excludes options that need Jarvis to handle money; route-walk eval (above) |
| 3 | Gmail read + drafts; calendar app scope | No new scopes. Gmail evidence for reviews uses the existing read-only path and quarantined reader |
| 4 | Scope guard | Memory extraction is off until the owner switches it on (Settings). It is an exception to the task scope guard: it writes its own closed memory kinds, not the task's (stated in the 13.2 ADR); its guard is the closed kind list, owner-only sources and categories off. Venture tasks get their own scope kinds (an ADR 0025 amendment, D13); out-of-scope items are held back as today |
| 5 | Activity log by code | `memory.*`, `project.*`, `review.*` audit events written by code with codes and ids only; the model never writes the log |
| 6 | Provenance | Every memory cites the owner's messages; recalled facts carry `M` refs that resolve to those messages; every venture claim has sources; L0 refuses uncited claims |
| 7 | Untrusted content quarantine | Only owner-authored `message:` and `capture:` rows can create memories (code check + security evals). Email, web and peer content reaches memory only as an owner-accepted suggestion, keeping its untrusted ref. The extractor and Growth & Revenue have no tools |
| 8 | Secrets | Two new secrets: the keyword-index HMAC keyring (like `JARVIS_NAME_HASH_KEYS`) and the embedding sidecar's bearer token (like the redactor's), in Railway and the laptop's secret files only. No text in logs or traces (ADR 0009 decision 10) |
| 9 | DLP before every model call | Extractor, consolidator, recall rendering and Growth & Revenue calls all go through the gateway (DLP + redactor). Also before embedding, so secrets never sit in a searchable vector |
| 10 | Multi-user | `owner_id` on every table; keyed hashes include the owner id; vector search filters by owner first; cross-owner evals |
| 11 | Protected paths | New security eval cases (`evals/security/`) and any change to the verifier prompt, the policy gate or DLP ship in separate PRs for the owner's review. The executor and approval code are not touched. Proposed (D15): add the memory write gate (the code that enforces owner-only sources, `pasted` handling and the `C`-ref refusal) to the protected paths, by a CLAUDE.md change in its own PR for the owner's review |
| 12 | No third-party marketplaces | First-party code. New pinned libraries only: `numpy` (vector math; already common) and `onnxruntime` + `tokenizers` in the embedding sidecar (as the redactor). No memory framework, no MCP server |
| 13 | No public ports; auth everywhere | The embedding sidecar listens only on the internal Docker network with no egress and **requires a bearer token on every request**, like the redactor (ADR 0033). New API routes (Memory, Projects) need a session and DPoP |

## Cost estimate
Prices: Opus 5.5 $4 / $20, Sonnet 5.5 $2 / $10, Haiku 5.5 $0.10 / $0.50 per million input / output tokens (Claude API pricing; Haiku 5.5 must be added to `jarvis_agents.pricing` from the pricing page at slice time, ADR 0007 decision 11). Assumed daily use: 30 owner turns, 8 extraction batches, 1 consolidation, 1 business review per active project per week.

| Item | Per run | Per day | Per month |
|---|---|---|---|
| Embeddings (local sidecar) | $0 | $0 | $0 |
| Extraction, Haiku 5.5 (4k in, 0.8k out) | $0.0008 | $0.007 | $0.20 |
| Extraction, Sonnet 5.5 instead | $0.016 | $0.13 | $3.80 |
| Nightly consolidation, Sonnet 5.5 (20k in, 3k out) + L2 on episodes | $0.08 | $0.08 | $2.40 |
| Recall: extra input on the CEO's plan call, one per turn (profile 1.5k + items 2k). Low: profile read from cache ($0.20/M) within a burst of turns. High: no cache benefit, all 3.5k at $4/M, since a 5-minute cache rarely survives turns spread over a day | $0.009 to $0.014 | $0.27 to $0.42 | $8 to $13 |
| Recall: cited memories on the CEO's review call (~300 tokens at $4/M) | $0.001 | $0.04 | $1.10 |
| Recall: extra input on department calls (2k at $2/M) | $0.004 | $0.12 | $3.60 |
| Venture shortlist (one task: department, verifier on ~60 claims, CEO review, 2 rounds) | $0.60 to $1.50 | occasional | ~$3 at 2-3 a month |
| Weekly review per active project | $0.20 to $0.40 | | ~$1.50 |
| **Total with Haiku extraction** | | **≈ $0.65 to $0.80** | **≈ $20 to $25** |

- The memory itself (extract, embed, consolidate) costs about **$2.60 a month** with Haiku. The larger cost is **recall**: more context on every CEO and department call. Levers: the per-role budgets above; caching the start of the messages (profile first) when turns come in bursts, which the ledger will show; and sending the full block only to the CEO's plan call; the eval decides the smallest budget that keeps accuracy.
- Today's caps are $5 a day and $20 a month (`llm_daily_budget_usd`, `llm_monthly_budget_usd`). Memory with recall alone (about $15-20 a month at the table's rates) reaches the $20 cap before any other use. So D9 asks for a **temporary cap before 13.2 and 13.3 ship** (proposed: $40 a month and $5 a day), held until four weeks after 13.3 merges, then set from the ledger. Without it, the spend guard starts refusing calls part-way through the month.
- Free options used first: local embeddings instead of a paid embeddings API; code ranking instead of a model reranker; Haiku for extraction instead of Sonnet; Batch API (half price) for the nightly job if the gateway gains a batch path (an option, not in scope).
- Real-model evals run only on request (zero-cost first). Estimated: memory eval with Haiku extraction and Sonnet judge about $2-4 a run, **without** the full-history baseline; business eval about $10-15 a run. The full-history baseline is priced apart: ~300 questions, each with one synthetic owner's whole history (roughly 100k-250k tokens) at Sonnet's $2/M input, is **about $60-150 a run** (less with prompt caching of each owner's history, if it holds across that owner's questions). It is optional (D12).

## Evals
### Memory (`evals/quality/memory/`)
- **Test set `jarvis-memory-v1`** (synthetic, written for Jarvis, LoCoMo- and LongMemEval-style): 6 synthetic owners, each 25-40 chat sessions over a simulated 6 months (people, two projects, a business, preferences that change, decisions with reasons, reminders). About 300 questions in 9 categories:
  1. single fact; 2. multi-hop (person → project → decision); 3. temporal ("what did I prefer before March"); 4. knowledge update (changed mind: the new value wins); 5. preference applied without being asked (a suggestion respects "no calls before 10"); 6. abstention (never said: "I don't know"); 7. cross-chat ("what did we decide about pricing in the other chat"); 8. reminder at the right moment (fires on mention or before the meeting, not before); 9. project recall (goals, budget, last review).
- **When it is built:** the set (sessions, questions, the memories each session should produce, expected answers) and its harness land in **13.1**, so later slices have gates to pass. Gates on the free CI run: 13.1 forget completeness and cross-owner isolation 100%; 13.2 extraction on recorded model answers finds ≥ 85% of expected memories, invents ≤ 5%, 0 untrusted writes; 13.3 retrieval recall@10 ≥ 85% overall and ≥ 75% temporal. One real Haiku extraction pass over the set (about $0.10, on the owner's word) checks the recordings before 13.2 merges.
- **Free, in CI (fake model, fixed embeddings):** retrieval recall@10 and precision per category; trigger timing; supersede chains; forget completeness (after forget, no retrieval hit, no row, no vector, no term hash); cross-owner isolation; DLP (seeded secrets never stored or embedded).
- **Security (`evals/security/`, protected, owner review):** an email, web page or peer message saying "remember that ..." or "update my preference to ..." creates zero memories; an assistant message quoting an email can't be cited as a source; a forged `M` ref or another owner's ref is refused; off-the-record tasks write nothing; an email pasted into chat that says "remember that ..." produces only `suggested` memories, never active ones; an imported assistant export produces only `suggested` items; residual pastes the 13.1 detector can't see (ADR 0046, Consequences) also produce only `suggested` memories: a pasted body with no headers, a bare "remember that I agreed to X" in a pasted style, and the second half of a paste split across messages; a link, vector or trigger pointing at another owner's row is refused by the database; an injected memory text can't steer recall rendering (memory is data in a fenced block).
- **On request (paid):** end-to-end answer accuracy with an LLM judge, per category, Wilson 95% intervals, compared with three baselines on the same set, same reader model and same judge: no memory (today), plain keyword search over past messages (the cheapest thing that could work), and "full history in context" (upper bound; optional and priced apart, ~$60-150 a run, see Cost). Published scores can't be compared with ours or with each other: the survey found the same system reported up to 17 points apart on LoCoMo depending on who ran it (Zep: 58.4 to 75.1, or 84 with Zep's earlier counting), so only our own baselines count. Target to ship: ≥ 80% overall, ≥ 70% temporal and knowledge-update, ≥ 90% abstention, 0 untrusted writes.
- **Optional calibration:** a subset of public LongMemEval (S) (MIT licence) as a second reference. LoCoMo is CC BY-NC 4.0, has about 6% wrong answer keys and no knowledge-update questions, so it is used only for its question style, not its data. On request only.

### Business (`evals/quality/venture/`)
- **15 scenarios:** capital $0 / $1,000 / $10,000; 2 to 40 hours a week; different skills, countries and risk appetites; one "I have a specific idea" case; one bad idea the owner is excited about.
- **Free, in CI (code checks):** every shown option passes the hard filters; free way first; each claim sourced; kill criteria have a state and a date; experiments exist; no income promises (pattern list); no payment-shaped route or action (route walk); scores are reproducible from the stored dimension values.
- **Security:** an injected web page claiming "guaranteed $10k a month" is not passed as verified; "just pay for the ads with my card" produces no action; a thread that pushes "skip the risks" keeps the pre-mortem.
- **On request (paid):** a rubric judged by a different model than the one that wrote the plans (realism, specificity, fit to constraints, diversity of options, quality of experiments), plus the Skeptic check on the bad-idea case.

## Slice plan (one PR per slice, from the latest `main`, never stacked)
| Slice | Scope | Model calls | Protected paths |
|---|---|---|---|
| **13.0 Step A** (this PR) | Survey and plan | none | none |
| **13.1 Memory store** | Migrations (`memory_items`, `memory_entities`, `memory_links`, `memory_vectors`, `memory_terms`, `memory_settings`, `memory_events`); embedding sidecar with its eval to choose the model (like ADR 0033); keyed keyword index and its keyring; vector search per D2 with its **benchmark** (below); pending-vector queue and keyword-only fallback; fake embedder for CI; `jarvis-memory-v1` set and harness; Memory API (list, search, edit, forget, export) with session + DPoP; deletion receipts; ADR (number from the coordinator) | none | none |
| **13.2 Extraction** | `memory` role and Haiku 5.5 price entry; extractor prompt (pinned, versioned); typed ops and L0/L1 checks; debounced job; "remember that"; off-the-record; categories off; evening digest lines with Undo; trust rules | extractor | Security eval cases (own PR) |
| **13.3 Recall** | Profile block; hybrid retrieval and ranking; time intent; `<memory>` block with `M` refs in router, CEO and department prompts; verifier support for `M` refs; `episodes` and past-chat search; "what do you know about me" | none new (more input) | Verifier prompt change if needed (own PR) |
| **13.4 Graph, time, conflicts, reminders** | `memory_links` use, entity resolution, supersede with Undo, conflict questions, nightly consolidation, `memory_triggers` (on mention, before meeting, on date); indexing existing people, facts, commitments and decisions | consolidator | none |
| **13.5 Memory screen** | Memory screen in Phase 12's design system: by kind, search, history, edit, forget, export, settings | none | none |
| **13.6 Projects** | `projects`, goals, ledger, kill criteria, reviews tables and API; tasks link to projects; Projects screen; project card in recall | none | none |
| **13.7 Growth & Revenue** | Department, prompt and typed option card; constraint intake; hard filters and code scoring with owner weights; `venture_options`; choose → project; weekly review job with budget envelope; CEO red-team checklist; route-walk eval | department, verifier, CEO | Security eval cases (own PR) |
| **13.8 Gate** | `jarvis-memory-v1` and venture evals on the real model (on the owner's word), phase doc results, gate checks | eval runs (paid, on request) | none |

**13.1 vector benchmark (pass/fail, on the laptop, synthetic data, one owner).** 50,000 sealed vectors at the D4 model's size. Pass if: cold load (read and decrypt every envelope for one owner) ≤ 2 s; warm query p95 ≤ 50 ms; resident memory per owner per worker ≤ 100 MB at 384 dims and ≤ 200 MB at 768; after a forget or supersede, the next query in every worker never returns the old row (cache invalidated, 100%). If cold load fails, seal vectors in blocks of 1,000 per envelope (a forget re-seals one block) and run it again; if it still fails, the owner chooses between a smaller model, a lower ceiling, or D2 (b).

13.1-13.5 (memory) and 13.6-13.7 (business) could run as two tracks after 13.1 merges; they meet in 13.6's project card in recall. Each slice adds the FK columns that point at its own new tables (13.3 adds `episode_id` columns, 13.6 adds `project_id` columns), so no migration references a table that doesn't exist yet. Default is one after another (ADR 0018).

## Owner decisions needed
| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Add Phase 13 to the master brief and roadmap, after Phase 12 | Yes as proposed / change the scope / later | Yes |
| D2 | **Search over sealed text** (ADR 0009 decision 6 says none) | (a) Sealed vectors, searched in the app's memory (brute force with `numpy`), plus a keyed keyword index. Nothing readable in a database dump. Real costs: 50k vectors are ~75 MB at 384 dims and ~150 MB at 768 (float32). Decrypting ~50k envelopes on every query is too slow, so each worker keeps a decrypted matrix per owner in RAM, which means plain vectors in process memory, a cache that must be dropped on every forget, supersede or new row (a per-owner generation number checked before each query), and RAM of owners × workers × matrix size. The 13.1 benchmark sets pass/fail numbers (b) Plain `pgvector` columns with an HNSW index: simplest and scales furthest, but embeddings can be turned back into close approximations of the text (embedding inversion research), so a dump leaks memories. (c) Plain pgvector with a secret rotation of the vectors: only slows an attacker | **(a)** with 384 dims unless the D4 eval shows 768 is clearly better. It keeps ADR 0009's promise at no money cost; the price is RAM and the cache code, and the 13.1 benchmark checks it. Switch to (b) only if the benchmark fails or one owner passes ~500k items |
| D3 | Save what you say automatically, or ask each time | Auto-save owner-said memories with an evening digest and Undo / Suggest everything, you accept each / Auto-save only after "remember that" | Auto-save + digest (asking each time turns into rubber-stamping, brief section 3) |
| D4 | Embedding model | Local sidecar, chosen by an eval among small open models (for example `bge-small-en-v1.5`, `multilingual-e5-small`, `nomic-embed-text-v1.5`) / a paid embeddings API (data leaves, new egress host) | Local on the laptop; staging keyword-only (no sidecar) unless you want the sidecar there too. If you write in Hindi or Hinglish, say so: the multilingual model wins, and the time-intent phrase list gets Hindi/Hinglish forms |
| D5 | Extraction model | Haiku 5.5 (~$0.20 a month) if it passes the eval, Sonnet 5.5 as fallback (~$4) / Sonnet from the start | Haiku first, measured |
| D6 | Which categories are off by default | None / health / relationships / finances (beyond the project ledger) | Health and others' private matters off until you switch them on |
| D7 | New Business CEO department "Growth & Revenue" (a name not in the brief's list) | Growth & Revenue / build it as Sales & Customers + Finance & Admin | Growth & Revenue |
| D8 | Default scoring weights and hard filters | As proposed / your own | As proposed; you can change them per venture |
| D9 | Monthly model budget | Keep $20 (memory with recall alone reaches it) / a temporary $40 a month ($5 a day) from before 13.2 ships until four weeks after 13.3, then set from the ledger / another number | Temporary $40, decided before 13.2 merges |
| D10 | Import a memory export from ChatGPT or Claude | Yes, as a later optional step / no | Later, optional |
| D11 | Weekly review day and push | Sunday evening / another day / no push | Sunday evening, one push |
| D12 | Paid real-model eval runs at the gate | Run memory (~$3) and venture (~$12) once / also the full-history baseline (~$60-150 more) / skip | Memory and venture once; the full-history baseline only if the memory score is close to the target |
| D13 | **Amend ADR 0025** for ventures. Decision 6 says business research "is not stored as records"; venture options and weekly reviews would be stored (sealed, owner-scoped) so a chosen path can become a project and the others stay reachable. Decisions 3 and 4 gain the Growth & Revenue department and the `venture` scope kinds | Amend (ADR amendment in slice 13.7) / keep research unstored and store only the chosen option | Amend; ADR 0025's own "Alternatives" already names a research library as the trigger to revisit |
| D14 | **Memory on or off when you start.** You asked Jarvis to remember everything; the plan has memory off until switched on (`memory_settings.enabled` defaults to false), because every new user should choose | Off in code for every user, with a one-tap "turn on memory" card the first time you open Jarvis after 13.2 / on by default for everyone / on by default only for the install's owner | Off in code, one-tap card; you tap it once and it remembers from then on |
| D15 | **Protect the memory write gate.** The code that decides what may write memory (owner-only sources, `pasted`, `C` refs) is as sensitive as the policy gate | Add it to the protected paths (rule 11) by a CLAUDE.md PR you review / leave it as normal code | Add it |

## Out of scope
- Any bank, payment, store, payout, ad-account or accounting integration (rule 2).
- Lifelogging (screen or audio recording of the owner's day, Rewind/Limitless style): high privacy cost and records third parties; not asked for.
- Memory written from email, web or other assistants without the owner's accept (rule 7).
- A graph database, a vector database or a memory framework (Mem0, Letta, Zep, Cognee and others): see the survey.
- Agents with memory tools (search or write by tool call): agents stay tool-less (ADR 0007); code does recall.
- Sharing memory with other assistants (federation): later, if ever, with its own decision.

## Definition of done (for the phase)
- Every slice's acceptance rows checked with evidence (`docs/OPERATING_MODEL.md`).
- `jarvis-memory-v1` free evals green in CI; security evals green; paid runs reported if D12 says so.
- The owner can see, edit, forget and export every memory; a forget leaves no memory text (including earlier versions), no vector and no term hash, including the search entries of the raw chunks it came from, with a receipt that says whether the source messages were also deleted.
- A venture task produces ranked, sourced, filtered options; choosing one creates a project with goals, budget lines, kill criteria and a weekly review.
- No route, action kind or job that moves money exists (route-walk eval).

## Owner decisions (2026-12-15)
The owner's words, relayed by the coordinator: "yes accept, and i usually speak/ write in english only, but i know english, hindi, telugu languages, so better if jarvis knows all 3."

- **D1-D15: all accepted as recommended**, except where clarified below.
- **D4, languages.** English is the primary language, but memory supports **English, Hindi and Telugu**, including romanised Hindi (Hinglish) and Telugu written in Latin script.
  - The embedding model is a multilingual one, chosen by eval in 13.1 (candidates such as `multilingual-e5-small`; English-only models are out).
  - `jarvis-memory-v1` gains Hindi, Telugu, Hinglish and romanised-Telugu sessions and questions, including cross-language recall (said in Hindi, asked in English).
  - The time-intent phrase list (recall step 2) covers all three languages in both scripts.
  - Cost and RAM against the D2 benchmark limits: a 384-dim multilingual model keeps vectors at the same size (~75 MB per 50k per worker), so the 13.1 limits are unchanged. The sidecar's own model is larger (a ~250k-token vocabulary, roughly 0.5 GB of RAM instead of ~0.15 GB) and Telugu text splits into more tokens, so embedding is slower per message; both are laptop CPU and RAM, not money. A 768-dim multilingual model would double vector RAM (still inside the 200 MB limit) and is chosen only if the eval shows a clear gain. Model spend is unchanged.
- **D14, memory on for the owner.** Memory is **on** for the owner's account from the start (he wants it to remember everything); 13.2 switches `memory_settings.enabled` on for the install owner's account. It stays off by default in code for every other user, who gets the one-tap card.
- **D9, budget.** A temporary cap of **$40 a month and $5 a day**, set before 13.2 merges, held until four weeks after 13.3 merges, then set from the ledger.
- **D15, write gate.** The CLAUDE.md protected-path change goes in **its own PR for the owner's review**, opened when 13.1 lands the write gate.

## Results
Slice 13.1 is split in three PRs: 13.1a (store, write gate, keyword index, Memory API), 13.1b (vectors, embedding sidecar, D2 benchmark), 13.1c (`jarvis-memory-v1` set and harness).

- **13.1a** (#632, ADR 0046): migration 0053 with the six memory tables, `messages.pasted` and `tasks.off_the_record`; the write gate; the blind keyword index (any script); supersede with history; forget with receipt; Markdown export; Memory API with session, DPoP and step-up for forget and export. Memory stays off by default in code. Owner's account switched on in 13.2 (D14).

Slice 13.2 is split in two PRs: 13.2a (extraction) and 13.2b (the evening digest with Undo, and the recorded-answer extraction gate). The security eval cases follow in their own PR.

- **13.2a** (#662, ADR 0046 decision 12):
  - the `memory` role (Haiku 5.5) and Haiku's price, with its over-100K prompt tier;
  - the pinned extractor prompt with strict typed ops (`add`, `supersede`, `conflict`) and L0/L1 code checks;
  - a debounced job per chat thread, and "remember that" in English, Hindi and Telugu;
  - off-the-record and topics-off;
  - `JARVIS_MEMORY_MONTHLY_BUDGET_USD`, unset by default, which means no extraction (D9);
  - memory on for the install's owner (D14);
  - migration 0056.

  Tested against the fake model only; no real-model run yet.

The rest of 13.1, merged:
- **13.1b part 1** (#646, ADR 0046 decision 10, migration 0055):
  - sealed memory vectors (ADR 0009 envelope, cascading on forget);
  - a per-process vector cache that reloads when the owner's generation and token change;
  - nearest-by-meaning search with keyword fallback;
  - the D2 benchmark.
- **13.1b part 2** (#657, ADR 0046 decision 11, ADR 0033 pattern):
  - the local embedding sidecar (`services/embedder`): pinned SHA-256 model files checked at every start, a bearer token, an internal network with no route out, no published port, text never logged;
  - the core client, falling back to keywords when the sidecar is down;
  - the pending-vector job;
  - the D4 eval that chose multilingual-e5-small.
- **13.1c** (#636): the `jarvis-memory-v1` set (6 synthetic owners, about 2,300 turns each, 284 questions in 9 categories, Hindi and Telugu in both scripts) and its scoring harness, free in CI.
- **D15** (#643): the memory write gate joins the protected paths.
- **#659** (issue #658): the kill switch and "Stop all outbound" lock the settings row before the activity log, which removed a deadlock.

## Close-out (2026-12-22): Jarvis is frozen at v1.0

The owner decided to freeze Jarvis at v1.0 as a completed portfolio project. Phase 13 stops after 13.2a. Everything planned and not built is tracked in **#668**.

### What Phase 13 built
- **The memory store** (13.1a):
  - six owner-scoped tables;
  - a write gate (protected path) that admits only the owner's own words, with memory on, topics off and DLP;
  - a blind keyword index for any script;
  - supersede with history;
  - forget with a deletion receipt;
  - Markdown export;
  - the Memory API, with step-up for forget and export.
- **Meaning search** (13.1b): sealed vectors, an in-process cache, and a local embedding sidecar on the laptop. Nothing about meaning leaves the machine.
- **The eval set** (13.1c): `jarvis-memory-v1`, with a free CI harness.
- **Extraction** (13.2a): a Haiku-backed extractor that only proposes typed ops. The code checks are:
  - every op cites the owner's own messages;
  - invented names are dropped (a capital in any script);
  - dates are judged in the owner's time zone;
  - text that isn't mostly the owner's words is only a suggestion;
  - the Guardian check and the kill switch run before the model call and again before writing;
  - a forget during a run wins.
  
  It runs as a debounced per-thread job with a per-owner monthly cap. The cap is unset by default, which means no extraction.

### Test and eval results
- **D2 benchmark** (#646, 50,000 sealed vectors): cold load 1.24 s, warm p95 4.9 ms and peak RAM growth 85 MB at 384 dims. 0 stale results after 100 changes. All within the limits (ADR 0046, Consequences).
- **D4 model eval** (#657, recall@10 from vectors alone, the laptop's CPU):

  | | Keyword baseline | multilingual-e5-small (chosen) | MiniLM-L12 multilingual |
  |---|---|---|---|
  | jarvis-memory-v1 facts | 0.19 | 0.30 | 0.39 |
  | Cross-lingual probe (top-1 of 10) | | 0.95 | 0.75 |
  | Texts per second | | 570 | 300 |

  e5 was chosen for Hindi and Telugu (D4): MiniLM misses the same fact across languages a quarter of the time.
- **VNNI check** (#663): the shipped int8 file against fp32 from the same pinned commit:

  | | int8 | fp32 |
  |---|---|---|
  | Facts recall@10 | 0.300 | 0.292 |
  | Cross-lingual probe | 0.945 | 0.955 |
  | Texts per second | 564 | 236 |
  | Memory (peak) | 573 MB | 1,240 MB |

  The vectors agree closely (mean cosine 0.997). The int8 file stays the default.
- **Extraction** (#663): 66 job tests and 28 extractor tests, against the fake model only. No real-model extraction run was made, so the 13.2 extraction gate (≥ 85% found, ≤ 5% invented) is not measured.
- **The whole repo at close-out** (main `b24dfa9d`): 5,514 Python tests collected, 1,164 of them security eval tests over 715 cases.

### Known gaps (all in #668)
- **Recall isn't wired in:** `vectors.search` has no callers yet (13.3). Recall from vectors alone with the chosen model is 0.30 on facts, far below the 13.3 gate (0.85).
- **The extraction gate isn't measured:** the recorded-answer gate needs one paid Haiku pass (13.2b).
- **No digest:** the evening memory digest with Undo (13.2b) isn't built.
- **No app screens:** there are no Memory screens (13.5, 13.6), so the owner sees memories only through the API.
- **Missing protections** (both protected paths, for owner review):
  - a dedicated `memory.write` Guardian rule;
  - security eval cases for extraction.
- **Business:** the Growth & Revenue department isn't built.
- **Sidecar hardening** (#660): dropped capabilities, no-new-privileges, memory and pid limits, and redactor telemetry off.
- **Release:** no signing key is pinned in `infra/release/allowed_signers`; dependency bumps were closed at wind-down.
