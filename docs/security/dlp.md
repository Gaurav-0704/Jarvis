# Data-loss filter (v0)

Implementation: `packages/guardian/src/jarvis_guardian/dlp.py` (issue #10). CLAUDE.md rule 9.

## Where it runs
| Path | Status |
|---|---|
| Every log line (message, args, `extra`, exception text) | Phase 0, through `jarvis_core.logging.redact` |
| Audit log `target` and `details` before hashing and insert | Phase 0, through `jarvis_core.audit.append` |
| Before any LLM call | Phase 2, when agents arrive. It must wrap the LiteLLM client. |
| Before any outbound message (drafts, federation) | Phase 3 and Phase 10, in the executor |

## What it redacts
| Kind | Detection | Check |
|---|---|---|
| `CARD` | 13-19 digits, spaces or dashes allowed | Luhn |
| `IBAN` | Country code, check digits, then 4-character groups | mod 97 |
| `SSN` | `123-45-6789`, or 9 digits after an SSN keyword | Invalid ranges excluded (000, 666, 9xx, group 00, serial 0000) |
| `ACCOUNT` | Digits after account, acct, a/c, routing, ABA or sort code | At least 4 digits |
| `OTP` | 4-8 digits near an OTP keyword, in either order | none |
| `PASSWORD` | The value after password, passcode, PIN or passphrase | none |

Only the value is replaced, with `[REDACTED:KIND]`. The keyword stays. Findings record the kind and position, never the value.

## Known gaps (v0)
- Regex only, English keywords only. The local redaction model comes in Phase 4.
- Account numbers and OTPs without a nearby keyword aren't caught.
- No coverage for non-US national IDs, passport numbers, driver's licences or tax IDs.
- Over-redaction is accepted. For example, "PIN 1234" in a non-secret context gets redacted.
- Card numbers split across lines, or written with other separators (dots, slashes), aren't caught.

## Typed ids are not filtered

The filter runs on free text only. Id fields are typed `Ref` values (`jarvis_guardian.dlp.Ref`), and `redact_obj` and the log filter pass them through unchanged.

- **Why:** about 0.15% of random UUIDs trip the free-text rules. An `aba…` hex prefix reads as a routing-number keyword, and some UUIDs hold a Luhn-valid digit run. A redacted id in an audit entry or a log loses its provenance.
- **Why it's safe:** `Ref` is opt-in by type, never by matching what a string looks like. Its constructor accepts only `kind:` prefixes followed by a lowercase UUID, a lowercase name or an ISO date. That grammar has no room for free text or for the digit runs these rules look for, so marking a field as a `Ref` can't let a card, SSN, account number or OTP through.
- **Provider request ids:** `provider_request:req_…` is its own `Ref` kind. A provider's id mixes cases and digits, so it must also have no run of 7 or more digits. A card number has 13 or more and an SSN 9, so neither fits. An id that doesn't fit stays plain text and is filtered (`Ref.or_text`).
- **Where they're used:** audit targets must be `Ref`s. Id fields in audit details and log extras are wrapped explicitly at each call site.
