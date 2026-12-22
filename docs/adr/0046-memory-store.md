# ADR 0046: The memory store and its write gate (Phase 13)

Status: **proposed** (Phase 13 slice 13.1a, #632; amended for vectors by 13.1b, #644, for the embedding sidecar and model by 13.1b part 2, #656, and for extraction by 13.2a, #662). The design and owner decisions D1-D15 are in `docs/phases/phase-13.md` (decided 2026-12-15). Later slices amend this ADR for vectors (13.1b), extraction (13.2) and recall (13.3).

## Context
- Jarvis forgets everything outside a task thread. The owner asked it to remember what he says: facts, preferences, decisions and their reasons, people, projects and ideas.
- The survey (`docs/research/memory-survey.md`) found no memory framework that fits the rules: each brings its own model client, stores plain text or plain vectors, and several send telemetry.
- ADR 0009 seals personal text and says there is no search over sealed text. Memory needs search.
- Rule 7: untrusted content must never become what Jarvis "knows" about the owner.

## Decision
1. **First-party, in Postgres.** Six tables (migration 0053): `memory_items`, `memory_entities`, `memory_links`, `memory_terms`, `memory_settings`, `memory_events`. Every row has `owner_id` (rule 10).
2. **Same-owner keys.** Every reference between memory rows, and from memory to `people`, `decisions` and `commitments`, is a composite key on `(owner_id, x_id)` against a `UNIQUE (owner_id, id)` on the target (#401). The database refuses a link, keyword hash or event that points at another owner's row. A link has exactly one end on each side (a CHECK), and every end cascades on delete.
3. **Sealed, bi-temporal, never edited in place.**
   - `text`, `why`, entity names and aliases are sealed (ADR 0009 envelope bound to table, column, owner and row).
   - `valid_from` / `valid_to` are when it was true; `recorded_at` / `retired_at` are when Jarvis learned it and when it stopped counting.
   - A change of mind or an owner edit is a new row with `supersedes_id`. The old row becomes `superseded`, keeps its text and gets its end dates, so history answers "what did I think before".
   - An owner edit is trusted `owner_edited` and only the owner can replace it.
4. **The write gate** (`jarvis_core.memory.gate`) checks every write in code:
   - The owner typing in the Memory screen writes `active` memory, sourced `user:<owner id>`.
   - The extractor and consolidator write only when memory is on, outside the topics the owner switched off, and only from cited sources: the owner's own chat messages (role `user`, not in an off-the-record task) and captures.
   - A `pasted` message, an untrusted source (`email:`, `email_item:`, `web:`, `peer_message:`) and anything `derived` is at most `suggested` (trust `derived`). The owner's accept makes it `active`, trust `owner_confirmed`, with the original ref kept.
   - "Pasted" is decided by code, not only by the `pasted` flag (which the app does not set yet): a message or capture that carries a pasted email (headers such as `From:`/`Subject:`, `>` quote lines, a forward marker, an "On ... wrote:" header; the same detector the reply check uses) counts as quoted. That includes `-----Original Message-----` and "Begin forwarded message:" markers. A link alone does not. The detector only sees markers; what it misses is listed under Consequences.
   - The database backs the gate: a CHECK lets `owner_said`/`owner_edited` rows cite only `user:`, `message:` and `capture:` refs (at least one), and refuses an `active` row with trust `derived`.
   - Assistant and system messages are never a source.
   - DLP runs on the text and reason before anything is stored. A memory that is only redacted secrets is refused.
   - A refusal is a code; nothing is written.
5. **A blind keyword index.** `memory_terms` holds keyed hashes of the distinct words of each memory's text and reason, never the words.
   - Words are runs of letters, combining marks and digits in any script (D4: English, Hindi, Telugu, in their own scripts or Latin letters), NFKC-normalised and case-folded, minus a short English stop list.
   - Hash: HMAC-SHA256 over a fixed domain, the owner id and the word, with a key derived from the name-hash key (HMAC of the key and a separate domain). No new secret to manage; rotating the name-hash key rotates these too, and `python -m jarvis_core.db.sealed rehash-names` now also re-indexes memories and re-hashes memory entity names.
   - Search tries the hashes under every key, so it works during a rotation.
   - What it leaks: how often a hashed word appears across one owner's memories, not the word.
6. **Forgetting is complete.** Forget deletes the memory and every earlier and later version in its chain, with their keyword hashes, links and events, and issues a `deletion_receipts` row (service `memory`, revocation `not_applicable`) tied to the audit entry. Optionally it also deletes the chat messages the memory came from. "Forget everything" deletes every memory and entity; chat stays. Dismissing a suggestion deletes it the same way. Forget, forget-all and export need a recent passkey.
7. **Audit by code, ids and codes only** (rule 5): `memory.created`, `memory.superseded`, `memory.accepted`, `memory.forgotten`, `memory.exported`, `memory.settings`. Memory text never enters the audit log, logs or traces. `memory_events` is the memory's own history for the Memory screen and goes with it on forget.
8. **Memory is off by default in code.** `memory_settings.enabled` defaults to false. Owner decision D14: slice 13.2 switches it on for the install owner's account.
9. **Export** is a zip of Markdown files, one per kind, plus a links file.
10. **Vectors, sealed and searched in process memory (D2 option (a), 13.1b, migration 0055).**
    - `memory_vectors` holds one vector per memory and embedding model: float32, little-endian, base64, **sealed** like the text (ADR 0009 envelope bound to table, column, owner and row). Same-owner key to the memory; it goes with the memory on forget, and the deletion receipt counts it (`vectors`). `model` names the model and its weights; a new model means re-embedding, not converting.
    - Search decrypts one owner's vectors into a `numpy` matrix per process (`jarvis_core.memory.vectors.VectorCache`, a few owners at most) and ranks by cosine, brute force. Before every query it reads the owner's `memory_settings` generation and `vector_token`. Every memory write (add, supersede, accept, forget) and every new vector bumps the generation and replaces the token with a random one, so a process with an older matrix reloads first. After a forget or supersede no process answers from the old matrix.
    - The token stops ABA: a rolled-back bump and a later committed one can reach the same generation number, never the same token. A session holding its own uncommitted memory writes for the owner loads for itself and never fills the shared cache, so the cache only ever holds committed state. The mark is cleared only when the session's outermost transaction ends, not when a savepoint does. The state is read before the rows, so a race only causes one extra reload.
    - **One lock order for every writer.** Add, supersede, accept, forget, forget-all and embedding all take the owner's lock first (`vectors.lock_owner`: their `memory_settings` row, FOR UPDATE), before any memory row. Writers on one owner queue instead of deadlocking over a version chain, and a forget reads the chain only once nothing else can extend it.
    - One load per owner and model at a time (single flight); queries arriving meanwhile wait and reuse it. The process budget is reserved before a load allocates (private loads included), so concurrent loads can't overshoot it. The stale matrix is dropped before a reload, so a reload never holds two copies. The matrix is preallocated from a count and filled in place.
    - Byte caps, set per install (`memory_vector_owner_mb`, default 160; `memory_vector_process_mb`, default 320): an owner past the first gets keyword search only, and past the second the least recently used owners are dropped. Size them to the box: owners × workers × matrix.
    - A vector that doesn't open (wrong binding, tampered) or decode is skipped and logged by its row id only; the memory is still found by keyword.
    - Forget-all drops the owner's matrix in that process when its transaction ends, never before the commit; other processes reload on their next query because the state moved. There is no account-deletion path in core yet; when one is added, it should call `VectorCache.drop` too (the cascade already removes the settings row, so other processes reload anyway).
    - Plain vectors exist only in process memory, never in the database, logs or traces.
    - **Pending queue:** a live memory with no vector under the current model is pending (`vectors.pending`). `embed_pending` calls the embedder first, holding no lock, so a slow or hung sidecar never holds up the owner's other memory writes. Only then does it take the owner's lock and store vectors for the memories that are still live and still unembedded. One forgotten, superseded or embedded by another worker meanwhile is skipped, so a forget always wins.
    - A memory the embedder fails on is skipped on its own, logged by id: the batch is retried one memory at a time. It raises `EmbedderUnavailableError` when the sidecar can't be reached, and `EmbedderError` when no memory got a usable vector.
    - **Keyword fallback:** search takes the nearest by meaning first, then keyword matches not already found (which covers memories not embedded yet). With no embedder, or one that fails, it is keyword only. Recall never stops because the model is down.
    - The embedder sits behind a small interface. CI uses `HashEmbedder` (deterministic, no model); the real model runs in its own sidecar (decision 11).
    - Benchmark: `python -m jarvis_core.memory.benchmark --local-test-db` (results under Consequences). It writes a throwaway owner, so it refuses a deployed environment, a database not named for tests, or a host other than `localhost`, `127.0.0.1`, `::1`, `*.test`, `*.localhost` or one named exactly with `--allow-host`.
    - Only memories are embedded so far. Vectors for message chunks, episodes, facts, commitments and decisions (phase plan) come with the slices that search them (13.3).
11. **The embedding sidecar and the model (13.1b part 2, #656, D4).**
    - `services/embedder` mirrors the redactor (ADR 0033):
      - only onnxruntime, tokenizers and numpy, hash-locked (the same pins as the redactor);
      - the model is mounted read-only from outside git and checked against pinned SHA-256 values at every start (`infra/embedder/models.sha256`, fetched by `infra/embedder/fetch-models.sh`);
      - a bearer token on every route, compared in constant time;
      - its own internal Docker network (`embed`), shared only with the core, with no route out, no published port and a read-only file system;
      - text is never logged.
    - `POST /embed` returns one unit-length float32 vector per text (base64). `GET /health` names the model. Mean pooling and the model's own query and passage prefixes are applied in the sidecar.
    - The core's `EmbedderClient` (`JARVIS_EMBEDDER_URL` and `JARVIS_EMBEDDER_TOKEN`, both or neither) takes the model id and size from the sidecar's answers. With both unset (Railway staging, CI), memory is keyword-only. Any failure is an `EmbedderError`: search falls back to keywords and memories stay pending. Unlike the redactor there is no privacy reason to fail closed, since nothing leaves the machine either way. A question waits at most 5 s. `vectors.search` has no caller yet: the Memory API's search is keyword-only until recall (13.3) uses it.
    - The pending job runs on the core's job tick (`vectors.embed_due`): up to four batches of 32 per tick, oldest first, owners with memory on only.
      - It runs within 20 seconds overall, and a batch call times out after 15 s, so a hung sidecar can't stall the tick.
      - It first asks the sidecar which model it runs (`/health`), so a model switch starts a re-embed.
      - An unreachable sidecar pauses the run quietly. Any other failure skips that owner only. It never stops the heartbeat.
    - **Model: `intfloat/multilingual-e5-small`** (MIT, 384 dims, the int8 ONNX file), chosen by the D4 eval below over `paraphrase-multilingual-MiniLM-L12-v2` (Apache-2.0). The other candidate stays pinned so the eval can be run again. The sidecar's `EMBEDDER_MODEL` setting switches models; vectors are keyed by model id, so a switch re-embeds and never mixes vectors.

12. **Extraction (13.2a, #662).** A memory is written only by code: a model reads the owner's messages and *proposes* typed ops, and every op goes through the write gate (decision 3) and the store.
    - **The extractor** (`jarvis_agents.memory_extractor`, prompt `memory_extractor@1`) uses the new `memory` gateway role, Haiku 5.5 by default (D5).
      - It has no tools. Its answer is strict JSON: `ops[]` of `add`, `supersede` or `conflict`, with closed kinds, sensitivity and topics, capped text, dates, and refs.
      - A field outside the schema, a wrong type or a control character refuses the whole answer. A well-formed but unusable op is dropped alone, with a reason code.
      - `link` and `trigger` ops wait for 13.4, with entities and triggers.
    - **What it sees**, all as quoted data:
      - the owner's new messages, under `S` refs with their dates;
      - the assistant's turns between them, under `C` refs, as context only (to resolve "go with option 2");
      - up to 30 existing memories found by keyword search, under `M` refs;
      - today's date, the owner's time zone and the topics they switched off.
    - **Code checks (L0/L1, free)**:
      - only shown `S` refs may be sources; a `C` ref as a source drops the op; `replaces` must be a shown `M` ref;
      - a `valid_from` after the day of the newest message cited, in the owner's time zone, is dropped;
      - every capitalised word (a capital in any script: É, Ł, Ж) must be found, as a whole word with its apostrophes ("D'Souza" is not "I'd"), in a message, reply or memory shown, or the op is dropped (an invented person is a hard fail). The only exceptions: month and day names, and a word opening a sentence that is on a list of common words (not modal verbs) or whose stem the owner used in the cited messages ("Runs" for "run"). A memory opening with a verb the list lacks is lost; that is the safe direction;
      - text whose content words do not come mostly from the owner's cited messages (stems count) is written as `derived`: at most a suggestion the owner accepts, never auto-saved. One shared word is not enough, since the assistant's replies can summarise an email;
      - Devanagari and Telugu have no capitals, so a name can't be told apart from other words: any word in those scripts that the owner's cited messages lack makes the memory `derived`. Dropping instead would lose most Hindi and Telugu memories, because the third-person rewrite changes verb endings;
      - Then the gate: memory on, topic not switched off, sources the owner's own words (pasted or quoted text is a suggestion), DLP.
    - **Guardian.** The run asks the policy gate (`agent:memory`, `message.read` on the thread, so the kill switch too) before the model call and again before writing, after taking the owner's lock. A kill switch turned on during the call writes nothing. A rule for a `memory.write` action would be a change to the protected policy file, so it is left to the owner.
    - **Forget wins.** Writing takes the owner's lock, then the thread's cursor. If, after the batch was read, the owner forgot any one memory or all of them (a newer `memory.forgotten` audit entry), or switched memory off (or off and on again), the run skips the whole batch: it writes none of its ops and passes the batch over, so what was forgotten does not come back. A single forget skips the batch even when its ops have nothing to do with the forgotten memory; telling them apart would mean trusting the model's text.
    - **`conflict` is held**, not written: the owner's question about it comes with 13.4's conflict handling.
    - **The scope guard exception (ADR 0011 decision 8).** Extraction is not a task; it runs on its own when the owner has memory on. It writes only its closed list of memory kinds, not a task's scope kinds, so the task scope guard does not cover it. Its own guard is the closed kind list, the owner-only source rule and the topics-off list, all in code.
    - **When.** A job per chat thread (`memory_extract`), queued by the job tick:
      - 10 minutes after the thread's last owner message, or at once when 15 are waiting.
      - "Remember that ..." (English, Hindi and Telugu, both scripts; recognised by code) queues it at once and makes what it cites importance 5. In English it counts only as an instruction (opening a sentence, or after "please"), not in "I don't remember" or "do you remember". A pasted message never gets importance 5.
      - A job's key is the thread, its newest waiting message and the UTC day. A batch skipped for budget, held by the kill switch, or whose job failed for good is queued again the next day. A thread whose key already has a job is left out of the tick, and the longest waiting go first, so held-back threads can't starve new ones (50 a tick).
      - A per-thread cursor (`memory_cursors`, migration 0056, ids and times only) records what was read. Its `busy_until` keeps two runs off the same messages.
      - Only messages and replies sent since memory was switched on are read (`memory_settings.enabled_at`), so switching on never sends the chat history to the model.
      - Messages that are only an acknowledgement or emoji are passed over without a model call.
      - A refused answer passes the batch over (the messages stay in the chat), so a bad answer costs once. A provider error retries the job.
    - **Never runs**:
      - for an owner with memory off;
      - in an off-the-record task;
      - without a memory budget. `JARVIS_MEMORY_MONTHLY_BUDGET_USD` is unset by default, which means no extraction at all: it fails closed, so memory spends nothing until the owner sets a number (D9 sets $40).
      - when the memory role's spend this month, plus the call's worst case, would pass that cap. The cap is per owner, so N owners can spend N times it; the spend guard's global caps bound the total.

      The spend guard's day and month caps (ADR 0010) still apply to every call.
    - **Haiku 5.5's price** has a prompt-size tier: over 100K input tokens, the whole request costs 5×. `jarvis_agents.pricing` prices both the actual cost and the worst-case hold at the tier the prompt reaches.
    - **D14.** Memory is on for the install's owner (the bootstrap account): set at bootstrap for a new install, and by migration 0056 for an existing one, unless the owner already has memory settings. Every other account keeps the code default, off.
      - A new install's bootstrap entry in the activity log records it (`"memory": true`). Migration 0056's switch-on has no entry of its own, because the log is hash-chained by code (CLAUDE.md rule 5) and SQL in a migration can't extend the chain. The owner sees the switch in memory settings.
    - Not in 13.2a: the evening digest with Undo, and the recorded-answer extraction gate (13.2b). Captures as a source come in a later slice; the gate already accepts them.

## Not decided here
- The `jarvis-memory-v1` eval set and harness: slice 13.1c.
- The evening digest with Undo, and the recorded-answer extraction gate: slice 13.2b.
- Raw message chunks, episodes and recall, including how vectors, keywords, entities and recency are blended: slice 13.3. Their forget rules follow decision 6.
- Triggers: slice 13.4.

## Consequences
- Keyword search is exact-word: no stemming, no typo tolerance. Vectors cover meaning where the sidecar runs (the laptop).
- **The D4 eval** (2026-12-16, `evals/quality/memory/model_eval.py`, the laptop's CPU, an i9-13980HX with AVX2, 2 threads, no network). Each model ran in its own process. Recall@10 is from vectors alone; keyword search is the baseline.

  | | Keyword baseline | multilingual-e5-small | MiniLM-L12 multilingual |
  |---|---|---|---|
  | jarvis-memory-v1 facts, recall@10 | 0.19 (48/250) | 0.30 (75/250) | 0.39 (97/250) |
  | single fact / temporal / knowledge update | 0.17 / 0.04 / 0.27 | 0.41 / 0.50 / 0.50 | 0.41 / 0.54 / 0.77 |
  | cross-chat / project recall / preference applied | 0.42 / 0.40 / 0.00 | 0.39 / 0.20 / 0.00 | 0.42 / 0.47 / 0.08 |
  | Hindi, Hinglish, Telugu, romanised-Telugu questions (2 each) | 2, 0, 2, 0 | 2, 0, 2, 0 | 2, 0, 1, 0 |
  | Cross-lingual probe: the same fact found across the five forms (top-1 of 10) | | **0.95** | 0.75 (Telugu row 0.4-0.7) |
  | Texts embedded per second | | 570 | 300 |
  | Process memory growth (load / peak) | | 421 / 459 MB | 423 / 469 MB |
  | Trap turns returned | 6 | 6 | 6 |

  - Neither model abstains; abstention is 13.3's job.
  - jarvis-memory-v1 has only eight non-English questions, too few to rank models. The cross-lingual probe fills that gap. It takes the set's ten remembered facts in all five forms the owner writes (`generate.py`'s `SAY`) and checks that each fact, said in one form, is found among the ten in every other form. The ten include near-duplicates: two meeting preferences, two contact channels, a sibling's home and their move.
  - Why e5 despite the English gap: D4 makes Hindi and Telugu, including romanised text, first-class. MiniLM misses the matching fact across forms a quarter of the time, and on Telugu up to 60% of the time, so a memory told in one language would often not be found from another. e5 is also twice as fast. The English gap is smaller than the gap both have to the 13.3 gate (0.85 on facts), which recall closes with keywords, entities, the graph and recency, not with the model alone.
  - **The VNNI question, answered (2026-12-21, #663).** The e5 file is the build quantized for AVX-512 VNNI, and this CPU has no VNNI, so int8 might lose accuracy to saturation. With the owner's OK, the fp32 file from the same pinned commit (`onnx/model.onnx`, 470,268,510 bytes, SHA-256 `ca456c06…6bc8665`, matching Hugging Face's) was compared on the same harness, 2 threads:

    | | int8 VNNI (shipped) | fp32 |
    |---|---|---|
    | Facts recall@10 | 0.300 | 0.292 |
    | Overall recall@10 | 0.303 | 0.296 |
    | Cross-lingual probe | 0.945 | 0.955 |
    | Texts embedded per second | 564 | 236 |
    | Process memory (load / peak) | 537 / 573 MB | 1,205 / 1,240 MB |

    The two files' vectors agree closely (mean cosine 0.997, lowest 0.989, query and passage, 50 sentences in all five forms). The differences are a few questions either way, inside noise for a set this size. Saturation does not explain the English gap. The int8 file stays the default: fp32 is 2.4 times slower and needs twice the memory. The fp32 file is not used; the owner decides whether to delete it.
  - A plain reciprocal rank fusion of vectors and keywords did worse than vectors alone for both models (facts 0.27 and 0.35). Blending is 13.3's work.
- Vectors cost RAM: owners × workers × matrix (about 73 MB per 50,000 memories at 384 dims, double at 768). The D2 benchmark passes (2026-12-16, dev container on the laptop, 50,000 sealed vectors for one owner, 200 queries, a reload after a change, and 50 forgets or supersedes seen by two caches):

  | Dims | Cold load (≤ 2 s) | Reload (≤ 2 s) | Warm p95 (≤ 50 ms) | Peak RAM growth over a load and a reload (≤ 100 / 200 MB) | Stale results after a change (0) |
  |---|---|---|---|---|---|
  | 384 | 1.24 s | 1.35 s | 4.9 ms | 85 MB | 0 of 100 |
  | 768 | 1.90 s | 1.76 s | 7.9 ms | 154 MB | 0 of 100 |

  The first run failed (cold load 2.2 s, RAM growth ~400 MB) because it loaded 50,000 ORM objects at once. The cache now streams the sealed column in batches of 1,000 through `sealed.open_column` (in the sealing module, the one place allowed to read sealed columns outside the ORM) into a matrix preallocated from a count. Measuring the peak found the reload briefly holding the stale matrix as well (157 MB at 384 dims); it now lets go of it first. Block sealing (the plan's fallback) was not needed. 768 dims is close to the cold-load limit, so the D4 eval must show a clear gain to choose it.
- Every memory write makes each process reload its owner's whole matrix on the next query (about 1.2 s at 50,000 vectors and 384 dims). That is fine at chat speed; bulk imports should embed in batches, not one memory at a time.
- A database dump shows how many memories an owner has, their kinds, dates and word-hash counts, but no text.
- **Residual paste risk.** The detector needs a marker. These still reach the gate looking like the owner's own words and come out `owner_said`:
  - a pasted body with no headers, quote lines or forward marker;
  - a bare "remember that I agreed to X" typed or pasted with no marker;
  - the second half of a paste split across two messages, where only the first carries the headers.

  The gate can't tell these from the owner typing, so it does not try. The 13.2 extractor must treat them as suggestion-only: text that reads as someone else's (third-person claims about the owner, an "agreed"/"approved" commitment with no owner context, a message that continues a pasted one). Each is a planned 13.2 security case. Until 13.2 ships, nothing writes memory from chat automatically, so the risk is not live.
- The write gate is the security boundary for rule 7 in memory. Owner decision D15: it joins the protected paths in a separate CLAUDE.md PR for the owner's review.

## Alternatives considered
- **A memory framework** (Mem0, Letta, Graphiti, Hindsight): each needs its own model client and stores plain text. See the survey, section 8.
- **Postgres full-text search on plain text:** breaks ADR 0009.
- **A separate keyword-index secret:** one more secret to set on every install, for no gain over a derived key with its own domain.
