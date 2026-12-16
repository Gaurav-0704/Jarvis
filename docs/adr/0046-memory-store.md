# ADR 0046: The memory store and its write gate (Phase 13)

Status: **proposed** (Phase 13 slice 13.1a, #632). The design and owner decisions D1-D15 are in `docs/phases/phase-13.md` (decided 2026-12-15). Later slices amend this ADR for vectors (13.1b), extraction (13.2) and recall (13.3).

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

## Not decided here
- Vectors, the embedding sidecar, the in-app search and its benchmark (D2, D4): slice 13.1b.
- The `jarvis-memory-v1` eval set and harness: slice 13.1c.
- Extraction and its exception to the task scope guard (ADR 0011 decision 8): slice 13.2.
- Raw message chunks, episodes and recall: slice 13.3. Their forget rules follow decision 6.
- Triggers: slice 13.4.

## Consequences
- Keyword search is exact-word: no stemming, no typo tolerance. Vectors (13.1b) cover meaning.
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
