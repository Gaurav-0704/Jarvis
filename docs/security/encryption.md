# Encryption at rest

Implementation: `packages/guardian/src/jarvis_guardian/crypto.py` (issue #7).

## Model
- **Envelope encryption, AES-256-GCM.** Each value gets a fresh random data key (DEK). The DEK is wrapped with a key-encryption key (KEK) from the keyring.
- **The keyring comes from the environment** (`JARVIS_ENCRYPTION_KEYS`) and never touches the database or the repo.
- **Associated data binds each ciphertext to its context.** It's a string like `table:owner_id:field`, so a ciphertext copied to another row or owner fails to decrypt.
- **Failures don't say why.** Any error raises `CryptoError("decryption failed")`, so it doesn't leak whether the key, the context or the ciphertext was wrong.

## Keyring format
```
JARVIS_ENCRYPTION_KEYS=<kid>:<base64url 32-byte key>[,<kid>:<key>...]
```
The first entry is primary and encrypts. Every entry can decrypt. A key id is 1-32 characters from `A-Z a-z 0-9 _ -`.

Generate a key (prints to your terminal only; paste it straight into Railway):
```
python -m jarvis_guardian.crypto generate
```

Staging and production refuse to start without a valid keyring.

## What is encrypted (ADR 0009)

| Table | Encrypted columns |
|---|---|
| `messages` | `body` |
| `captures` | `body` |
| `commitments` | `who`, `what` |
| `people` | `name` (plus a keyed `name_hash`, below) |
| `person_facts` | `text` |
| `tasks` | `title`, `scope`, `scope_people` (migration 0016, #58) |
| `push_subscriptions` | `data_enc` (Phase 1) |
| `federation_identities` | `signing_private`, `encryption_private` (Phase 10, migration 0035, ADR 0034): a user's federation private keys. The public keys and the fingerprint stay plain |
| `federation_peers` | `origin`, `display_name` (Phase 10, migration 0037): a paired peer's address and chosen name. Handles, public keys, fingerprint and level stay plain |
| `peer_messages` | `body` (Phase 10, migration 0037): a message from a paired assistant, untrusted (rule 7). Only the kind, times and word count stay plain |

- **Binding:** the associated data for these columns is `jarvis/sealed/v1:<table>:<column>:<owner_id>:<row_id>`.
- **How it's applied:** `jarvis_core.db.sealed` encrypts on ORM writes and decrypts on ORM loads. Core-level SQL on these columns isn't allowed (`tests/repo/test_sealed_columns.py`).
- **What stays plain:** ids, statuses, kinds, directions, dates and source refs.

### Keyed name hash
- **What it's for:** keeping one card per person per owner without storing the name in the clear.
- **How it's built:** `people.name_hash = h1:<kid>:HMAC-SHA256(key, "jarvis/name-hash/v1\0" || owner_id || "\0" || normalised name)`. The name is normalised by case-folding and collapsing whitespace.
- **The owner id is part of the input,** so the same name in two accounts gives different hashes.
- **Keys:** `JARVIS_NAME_HASH_KEYS`, in the same `kid:key` format as above, but with **separate keys**.

## Rotation

There are two keyrings, and they rotate independently.

### Encryption keys (`JARVIS_ENCRYPTION_KEYS`): rewrap
1. **Add the new key.** Generate a key and put it **first**, keeping the old one after it (for example `k2:<new>,k1:<old>`). Deploy. New values now use `k2`, and old values still decrypt with `k1`.
2. **Rewrap.** Run `python -m jarvis_core.db.sealed rewrap` as a one-off on the service. It re-encrypts every sealed value that isn't under the primary key, then prints `rewrapped N values, M failed to decrypt`.
   - **If M isn't 0, stop.** Those values are damaged or were moved to another row. Investigate before removing any key.
   - **If M is 0,** go on to step 3.
3. **Remove the old key.** Remove `k1` and deploy.

Rewrap doesn't touch name hashes, and doesn't need `JARVIS_NAME_HASH_KEYS` to be rotated.

### Name-hash keys (`JARVIS_NAME_HASH_KEYS`): rehash
1. **Add the new key.** Generate a key and put it **first**, keeping the old one after it (for example `n2:<new>,n1:<old>`). Deploy.
   - Lookups try every key in the ring, so existing cards are still found and no duplicates are created.
   - New cards get `n2` hashes.
2. **Rehash.** Run `python -m jarvis_core.db.sealed rehash-names`. It decrypts each name, which needs the encryption keys, and recomputes its hash with the primary key. It prints `rehashed N names, C conflicts`.
   - **If C isn't 0, stop.** Two cards hash to the same name under the new key. Merge or rename them in the app, then run it again.
   - It also rewrites the memory keyword index and memory entity name hashes, whose key is derived from the name-hash key (ADR 0046). It prints `reindexed N memories, rehashed E memory entities`. Until it has run, memory search still finds old entries, because it tries every key.
3. **Remove the old key.** Once `C` is 0, remove `n1` and deploy.
   - **Don't skip step 2.** Cards still hashed with a removed key are never found again: the owner would get a second card for the same person. The test `test_name_hash_key_rotation` shows this.

Push subscription data (`data_enc`) isn't included in `rewrap` yet. It can be re-created by subscribing again.

