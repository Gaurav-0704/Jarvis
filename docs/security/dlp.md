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
