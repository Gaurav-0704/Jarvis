# ADR 0009: Field-level encryption for personal text

Status: accepted (owner, 2026-11-25). Issue #65.

## Context

Phase 2 stores personal text in plain database columns:
- chat and task messages;
- quick captures;
- commitments (who and what);
- people cards (names) and their facts (wants and dates).

Some of this is about third parties who never agreed to be recorded. A database dump, a stolen backup, or a compromised database host would expose all of it. The repo already has envelope encryption (`jarvis_guardian.crypto`, AES-256-GCM, keys from `JARVIS_ENCRYPTION_KEYS`), but only push subscriptions use it.

## Decision

1. **Encrypted columns:** `messages.body`, `captures.body`, `commitments.who`, `commitments.what`, `people.name` and `person_facts.text`. They are stored as `v1:` envelope tokens in `TEXT` columns.
2. **Binding.** The associated data is `jarvis/sealed/v1:<table>:<column>:<owner_id>:<row_id>`. A ciphertext copied to another row, column or owner fails to decrypt.
3. **Transparent in the ORM, explicit everywhere else.** SQLAlchemy mapper events encrypt on insert and update, and decrypt on load and refresh (`jarvis_core.db.sealed`). Core-level SQL that reads or writes these columns (`select(Model.column)`, `update().values()`, `insert().values()`) bypasses the events. It isn't allowed for encrypted columns, and a repo test fails on it.
4. **Keyed name hash.** One card per person per owner needs an equality lookup on the name. `people.name_hash` is HMAC-SHA256 with a separate key (`JARVIS_NAME_HASH_KEYS`) over a domain tag, the **owner id** and the normalised name (case-folded, single-spaced).
   - It is stored as `h1:<key id>:<hex>`.
   - Because the owner id is part of the input, the same name in two accounts produces different hashes, so a hash can't be matched across owners.
   - The hash key is separate from the encryption keys, so a leaked hash key exposes nothing on its own.
5. **What stays plain:** ids, owner ids, statuses, kinds, directions, due dates (`due`, `month`, `day`, `year`), source refs and timestamps. Filtering and sorting keep working. A date alone, without a name, says little.
6. **No search over encrypted text.** Comparisons that need the text (duplicate checks) load the few candidate rows, which are already narrowed by person and kind, and compare them in code after decrypting.
7. **Fail closed.** Writing or reading an encrypted column without configured keys raises an error. It never falls back to plain text. Staging and production refuse to start without both keyrings.
8. **Migration 0013** encrypts existing rows and computes name hashes. It needs both keyrings in the environment, and it refuses to run when there are rows but no keys.
9. **Rotation.** The two keyrings rotate independently (see `docs/security/encryption.md`):
   - **Encryption keys: rewrap.** Add a new primary key, run `python -m jarvis_core.db.sealed rewrap`, then remove the old key.
   - **Name-hash keys: rehash.** Add a new primary key and keep the old one. Lookups try every key, so cards stay found during the rotation. Run `python -m jarvis_core.db.sealed rehash-names`, which decrypts each name and recomputes its hash with the new key, then remove the old key.
   - Rehash needs the encryption keys, because it works from the decrypted name. Rewrap doesn't need the name-hash keys.
10. **Future tracing never stores text.** When tracing arrives (Langfuse, Phase 7), traces and evaluation records hold metadata only: ids, roles, models, token counts, costs, verdicts and prompt versions.
    - They must never contain message, capture, commitment, card or fact text, or any prompt or model output that includes it.
    - The same holds for Sentry events, logs and the audit log (rules 5 and 9 already require it for logs and audit).
    - Any tracing integration needs a test that sends known marker text through a traced call and checks that the marker doesn't appear in the exported trace.

## Amendment (2026-11-25, #58)

`tasks.title`, `tasks.scope` and `tasks.scope_people` hold what the owner asked for ("Remind me to buy Maya's gift..."), and were left out of the first list. Migration 0016 seals them the same way. `tasks.scope_kinds` stays plain: it holds item kinds only.

## What this protects against, and what it doesn't

- **Protects against:** database dumps, backups and a compromised database host or provider console. These hold only ciphertext and keyed hashes.
- **Doesn't protect against:** a compromise of the running app, which holds both keyrings.
- **Models still see the text:** after DLP redaction, models receive plain text. That is required for the work, and those calls are covered by Anthropic's API data terms.
- **During a deploy:** an old instance still serving requests may briefly show `v1:…` tokens after migration 0013 runs, until the new instance takes over.

## Consequences

- **Lost keys mean lost data.** Without `JARVIS_ENCRYPTION_KEYS`, the encrypted text can't be recovered. The owner keeps the keys outside Railway as well.
- **Code rule:** the encrypted columns can't be read or written with Core-level SQL (decision 3). A repo test enforces this.
- **Size:** a ciphertext is about 4/3 × (90 + plaintext length) characters. Columns become `TEXT`, and the API and the agent output checks keep enforcing the plaintext length limits.
