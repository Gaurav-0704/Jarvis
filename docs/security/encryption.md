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

## Rotation
1. Generate a new key. Put it **first** in `JARVIS_ENCRYPTION_KEYS` and keep the old one after it, e.g. `k2:<new>,k1:<old>`. Deploy.
2. Run a rewrap job over every encrypted column. It calls `rewrap()` on any value where `key_id(value) != primary`. The job arrives in Phase 3, when the first encrypted columns (OAuth tokens) exist.
3. Once no value uses the old key id, remove the old key and deploy.

## Not covered yet
- No KMS or HSM. The KEK lives in Railway's environment variables. Use separate keyrings for staging and production.
- Nothing is encrypted in the database in Phase 0. The first users are the OAuth tokens in Phase 3.
