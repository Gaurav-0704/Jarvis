# Data-loss filter (v0)

Implementation: `packages/guardian/src/jarvis_guardian/dlp.py` (issue #10). CLAUDE.md rule 9.

## Where it runs
| Path | Status |
|---|---|
| Every log line (message, args, `extra`, exception text) | Since Phase 0, through `jarvis_core.logging.redact` |
| Audit log `target` and `details` before hashing and insert | Since Phase 0, through `jarvis_core.audit.append` |
| Before every model call (system prompt and every message) | Since Phase 2, in the model gateway (`jarvis_agents.gateway`). There is no other path to a model (ADR 0007, `tests/repo/test_model_boundary.py`) |
| Second layer before every model call, on the laptop (#155, ADR 0033) | The local redaction model sidecar (GLiNER edge, threshold 0.7) runs on the regex-redacted messages (not the code-written system prompt) and replaces what it finds with `[REDACTED:MODEL_<LABEL>]`. If it can't answer, the call is refused (fail closed). Railway staging runs without it |
| Email before the inbox reader (Phase 3 slice 3) | Through the gateway, as above. Before that, code replaces every URL in the email with `link to <host> (not opened)` (`jarvis_core.untrusted.links.links_as_data`), so the reader never sees a path or query at all |
| Before anything leaves (Gmail drafts, calendar events) | Phase 3 slice 4 (ADR 0022 D5), twice. When the proposal is made, every string in it is redacted (in lists and nested dicts too, #471) except exempt id keys, so the owner sees and signs the redacted version. The executor then runs the filter again and **refuses** (never silently redacts) if anything is found. Federation (Phase 10) will use the same step |

Synced email is stored as the converter's visible text, sealed at rest (ADR 0009). It is not DLP-filtered at rest, because the owner opens it in the app as their own mail; every path from it to a model, a log or an audit entry goes through the filter.

## What it redacts
| Kind | Detection | Check |
|---|---|---|
| `URL_TOKEN` | One-time tokens in URLs: the value of a token-named query or fragment parameter (`token`, `*_token`, `code`, `oobCode`, `key`, `sig`, `auth`, `ticket`, `session`, `reset`, `verify`, `confirm`, `magic`, `login`, ... at least 4 characters), long path segments after a reset, magic, verify, confirm, sign-in, token, auth, invite or unlock segment, or joined to such a word in its own segment (`/magic-<token>`, `/magic<token>`, #178: the run of token-like parts at the end goes, from the separator on, so `reset-password-` never sits against the marker; slugs like `/login-tips-2024-edition` stay); a percent-encoded link in a parameter or path segment is decoded up to three times and, if it carries a token, goes whole (#178) | A path segment must be 12+ URL-safe characters with a digit, or 20+. The scheme, host and parameter names stay |
| `CARD` | 13-19 digits; spaces, dashes or a line break allowed between them, or dots or slashes between four groups of four (any Unicode space or dash, `_`, invisible characters and list bullets too, #504) | Luhn |
| `IBAN` | Country code, check digits, then 4-character groups | mod 97; for the 76 countries in the IBAN table (from Presidio, #451) also the length and the letters/digits layout, and the IBAN is cut at its length, so a group written after it ("BE68 5390 0754 7034 1500 EUR") no longer hides it |
| `SSN` | `123-45-6789`, or 9 digits after an SSN keyword, together or grouped 3-2-4 by spaces, dots or dashes (#504) | Invalid ranges excluded (000, 666, 9xx, group 00, serial 0000) |
| `ACCOUNT` | Digits after account, acct, a/c, routing, ABA or sort code; a US routing number later in a sentence with routing or ABA (#451, from Presidio) | At least 4 digits; the later routing number must pass the ABA checksum (3-7-1) |
| `OTP` | 4-8 digits near an OTP keyword (English and the languages below), in either order; or 6-8 digits alone on a line right under a line with a code word (code, sign in, enter, verify, ...) | none |
| `PASSWORD` | The value after password, passcode, PIN or passphrase | none |
| `RECOVERY_CODE` | A one-time recovery code (#16): five groups of four from the recovery alphabet | One digit, or the upper-case dashed form as shown |
| `GOV_ID` (#155) | Passport, driver's licence, SSN/ITIN, Aadhaar, NI, Medicare and national id numbers after their keyword; `DL` and `PAN` (in capitals) with a letters-and-digits value; EIN and TIN in their official shapes; UK NI and Indian PAN shapes on their own | The value is upper case and digits, with a digit, 6+ characters. Bare "id number" (so "my id number is AB123456" is not caught: order and employee ids were), `DL 1234567` (a flight) and `PAN 123456` stay |
| `CVV` (#155) | 3-4 digits after cvv, cvc, csc or card security code | none |
| More `PASSWORD`, `OTP`, `ACCOUNT`, `IBAN` forms (#155) | Filler between keyword and value ("PIN number 1234", "was changed to"); user/password pairs, "unlocks with", quoted passphrases, security answers; grouped codes near a code word; door, keypad, SIM and PUK codes; checking, savings, BSB; digit runs in a sentence about a bank, transfer or debit; lower-case IBANs | Ordinary words after a keyword ("password reset", "PIN pad") aren't values; postal, error and promo codes aren't one-time codes; values from the looser keywords ("pass", "key") need a digit or a symbol and aren't versions, quarters or years ("v2.1", "Q3-2026"); years aren't codes; "enter/type/use NNNN" needs what the code is for ("to approve", "in the app"); door and alarm codes need a code word, "is" or ":"; dates, phone numbers and reference or order numbers in a banking sentence aren't accounts; a value that only starts with a marker is still a value |

Only the value is replaced, with `[REDACTED:KIND]`. The keyword stays. Findings record the kind and position, never the value. A URL token is redacted first, so a token that also looks like a card or a code gets one marker.

Why URL tokens (owner decision 2026-12-04): a password-reset or magic sign-in link *is* a credential. Whoever holds it can sign in, so it must not reach a model, a log or the audit log.

## Closed in the Phase 3 fix slice (#120)
- **Card numbers split across lines**, or written as four groups of four with dots or slashes, are caught (still Luhn-checked). A card at the end of a sentence ("... 4111 1111 1111 1111.") is caught too; dotted dates and times are not cards.
- **A one-time code alone on its line** (six to eight digits, or `123 456`) is caught when the line above it (or the one above a blank line) has a code word: that is how sign-in emails lay codes out. A lone number under an address or a total (postal codes, amounts) is left alone.
- **Non-English keywords** for codes, passwords and accounts: Spanish, Portuguese, French, German, Italian, Dutch, Polish and Russian. Chinese, Japanese and Korean code and password words have their own patterns, because there is no word boundary between CJK characters. Only the qualified forms count ("código de verificación", "tu código", "numéro de compte", "Kontonummer"): bare words such as "código", "conto" or "rekening" also mean a postal code, a bill or a count.
- Tests in `packages/guardian/tests/test_dlp.py` (`test_email_gaps_are_redacted`): every positive case fails on the v0 rules. Controls (`test_ordinary_text_is_left_alone`) cover order numbers in a sentence, times, versions, IP addresses, a bare year and four-digit totals.

## Ported from Presidio (#451)
Owner-approved reuse (reuse survey, #446): data and checks only, no dependency and no Presidio code run. From [Presidio](https://github.com/data-privacy-stack/presidio)'s predefined recognizers (MIT, attributed in `THIRD_PARTY_LICENSES.md`):
- **IBAN country table**: length and layout per country. Four of Presidio's entries are short of the registry and are corrected (MU, PS, PT, QA); a test runs the registry's example IBAN for every country through the filter. Besides rejecting wrong shapes, it fixes a miss: when an IBAN ends on a full group of four (Belgium, Austria, ...), the next group ("1500", "SENT") was read as part of it, the mod-97 check failed and nothing was redacted.
- **ABA routing numbers**: shape, context words (aba, routing) and the 3-7-1 checksum, for a routing number written further on in the sentence.
- **Context word "debit"** for the banking-sentence rule.
- Not taken: Presidio's card rule (we already redact every Luhn-valid 13-19 digit number, with or without a card word), its weak SSN shapes (`123 45 6789` after an SSN word is already a `GOV_ID`; without one it is too often something else) and its US bank rule (8-17 bare digits near "check" or "save": our banking-sentence rule with its exclusions is narrower on purpose, #120).

## Stable on a second pass (#458)
The executor reruns the filter on approved text, which is already redacted, and refuses if anything is found (ADR 0022 D5). So redacting twice must equal redacting once. Before #458 it didn't for links next to password and sign-in words: "Sign in: https://.../magic/[REDACTED:URL_TOKEN]" became "Sign in: https:/[REDACTED:PASSWORD]" on the second pass, and the approved draft was refused.
- On the first pass, a password rule's value that overlaps a stronger span (a URL token, a card in a link) is skipped. On the second pass that span is a marker, and nothing blocked the rule.
- **The recheck (`redact(text, recheck=True)`)** skips a password rule's value when all of these hold:
  - it starts inside a link (or just before one: `<`, `(`, a markdown `[text](` with nothing secret-like in the text);
  - it is URL structure (`/ ? & = #`) up to one marker;
  - only punctuation or more URL follows the marker;
  - every part between the link's punctuation is plain (a word, a host, a number of at most 4 digits). A digit inside a word, a symbol or userinfo (`user:pw@`) is still flagged.
- **Only the recheck skips.** Callers of `recheck=True`:
  - the executor's check of an approved payload's strings, which are the proposal's DLP output (`approvals._redact_strings`);
  - the stability evals.

  Since #471 the proposal pass covers every string in a payload, in lists and nested dicts too, so the executor rechecks them all. The exempt id keys (`approvals.DLP_EXEMPT_KEYS`, shared by both passes) skip the filter only at the top level and only when their value is a string. Every first pass (proposals, model input, logs, outbound text) uses the default. A marker typed into raw text therefore never hides anything: "password: https://x.com/sunshine/[REDACTED]" is redacted at proposal time (#468 review).
- **Trade-off:** where the first pass misses a plain word inside a link (`https://x.com/?card=sunshine&pw=...`), the recheck doesn't flag it either. A plain pass would have, through the credential-pair rule reading the whole link. Fuzz with typed markers: 89 of 30,000 inputs; no digit- or symbol-bearing secret is waved through.
- Card, SSN and other rules never skip.
- The keyword in a marker's own kind ("[REDACTED:PASSWORD]") followed only by markers is not a password rule match.
- A password word joined into a link's path ("https://example.com/reset-password then") followed by a word that carries on the sentence (then, and, here, below, ...) is not a value. Any other word ("/reset-password correcthorsebattery", "/password fluffybunny") still is.
- **Left:** glued shapes such as `key:=https://...?pin=1234` or `login=www.x.com/reset-password/x=1.` are still unstable on a second pass (fuzz of 30,000 link, keyword and typed-marker mixes: 2,387 with a finding on the recheck vs 15,061 before; 0 first-pass leaks the #467 filter didn't have). The executor then refuses, so they fail closed.
- Over-redaction stays where it was: "reset-password?x=1." still redacts "?x=1.", and that is stable.
- `evals/security/test_security_evals.py` checks that every DLP case in `data_leak.json` is stable on a second pass. Before the fix, two existing cases failed it.
- A first, broader attempt (skipping any value inside or shaped like a URL) let real secrets through ("https://x.com/reset-password Hunter22!", "password: https://user:Hunter22!@host"). The review caught it, and those cases are now controls in `test_dlp.py`.

## Leaks closed after the #451 review (#464)
Over-redaction is preferred to a leak.
- **Cards with a bad check digit:** a 13-19 digit number that fails Luhn is still a card in two cases.
  - It is grouped like a card (4-4-4-4 or 4-6-5) with no more digit groups (or markers) around it. A 22-digit tracking number in groups of four is not a card.
  - A card word (card, cards, mastercard, amex, cvv, cvc) comes up to 25 characters before it, with no digits or markers in between. A marker's own text (`[REDACTED:CARD]`) is not a card word, so the next number is not a card on the second pass.

  Not the everyday words credit, debit, visa, cc or pan, and not digits glued to letters (`1Z999...`). Order, tracking and phone numbers stay as they are.
- **Accepted:** about 1 in 100 product or licence codes shaped like `Ab12 xxxx xxxx xxxx` passes the mod-97 check by chance and is redacted as an IBAN (fresh review, 20,000 random codes). Over-redaction is the safe side.
- **IBANs:** any case ("De89 ...", "Gb82WeSt..."), spaces or dashes between groups. A candidate that fails is retried from its next group, so "XX12 DE89 3704 ..." no longer hides the real IBAN behind a decoy.
- `evals/dlp` is unchanged: regex 43/48 and 23/30, nothing ordinary lost (69/69, 40/40). Evals: four new `data_leak.json` cases.

## A card next to other numbers; the first pass is stable (#473)
- **A card next to other numbers.** "qty 2 4111 1111 1111 1111", "Visa 4111111111111111 05 2027", "DE89 4111 1111 1111 1111" and "ref-4111111111111111" leaked. The CARD rule's digit run took in the neighbours, and the Luhn check failed on the whole run. After every rule, the digit groups no rule took are chained: up to three spaces or tabs or a dash between groups, or a line break after a group of four or eight (a card split across lines). A column of numbers is not one chain, so a card in a list takes only its own row. A span a rule took breaks the chain, as its marker does on the recheck. A chain is redacted **whole** when some stretch of it is card-shaped and Luhn-valid. Card-shaped means one group of 13-19 digits, or two to five adjacent groups of 13-19 digits in all (4-4-4-4, 4-6-5, Diners 4-6-4, 4-8-4, 8-8 and any other grouping). The stretch starts with a group of four or more digits that doesn't start with 0, and none of its groups is shorter than three: every card grouping does that, and all zeros passes Luhn. Luhn-valid digits glued to letters count, as in the CARD rule.
  - Whole, because a fresh review showed that redacting only the card left neighbours that formed a new number on the recheck, so the executor refused.
  - Fuzz, 20,000 each: these shapes went from 1,295 hidden to all hidden, and no input was unstable on the second pass. One group of 13-19 digits counts with leading zeros too ("0004111...-01", a zero-padded export field).
  - **Accepted over-redaction:** 768 of 20,000 random chains of five or six digit groups of mixed sizes (3.8%) newly match. Most of that is the any-grouping rule (the first version, 4-4-4-4, 4-4-4-4-3 and 4-6-5 only, changed 29). A tracking number in 5 or more groups of four is redacted when one of its stretches passes Luhn. #464 had kept these. Over-redaction is preferred to a leak, and "ref 1234 4111 1111 1111 1111" looks the same as such a tracking number.
- **The first pass reruns on its own output until nothing more is found** (#473 re-review). A marker can bring a value into a rule's reach. "OTP 482913 or 551207" left 551207 after one round, and the code word inside the marker took it on the recheck, so the executor refused. "verification code 123-45-6789 482913" hid the code behind the SSN until the SSN was a marker. Now the next round takes these: every code after a code word goes, and the recheck agrees by construction.
  - A further round runs only when the one before redacted something, and the loop stops only when a round finds nothing: model input and logs get only the first pass. Each round takes at least one more code from a chain ("otp 1111, 2222, 3333, ...", or one code per line under a code word).
  - A crafted chain would cost one full round per code, which is quadratic. So after 8 rounds every digit run left in the text is redacted as a code, and the chain ends in the next round. This over-redacts only in text that chains that many codes.
  - The rounds after the first skip what the recheck skips (#458: a password rule's value that is a link around a marker). The first round saw the raw text, so a typed marker still hides nothing.
  - A later round's span that takes in an earlier marker (a value around it) becomes one span of the earlier kind.
  - Findings point into the original text.
  - The recheck has no OTP skip. A first version of #473 skipped a code after an OTP marker on the recheck; a fresh review showed that turned the executor's refusal of "OTP 482913 or 551207" into a leak.
- **IBAN separators:** a spaced dash ("DE89 - 3704") and a no-break space between groups now count.

## The rules also read a normalised view (#504)
Cards, SSNs and codes written with separators other than ASCII spaces and dashes leaked. That included a no-break space, a zero-width space, a soft hyphen, an en dash, thin spaces, `_`, a run of four or more spaces, and one group per list item. Each round of the rules now runs twice: on the text, as before, and on a view of it:
- **Dropped:** invisible characters. That means format characters (category Cf: zero-width, bidi controls, the soft hyphen, invisible operators, tags), combining marks (Mn, Me, which include variation selectors), the Hangul fillers and the braille blank.
- **A space:** any Unicode space, line or paragraph separator, vertical tab, form feed, next-line or lone carriage return.
- **A dash:** any dash, minus sign, hyphenation point, modifier minus or middle dot.
- **0-9:** any decimal digit, in any script.
- **NFKC, one for one:** any other character is NFKC-normalised only when that gives one character and no digit, so full-width letters and punctuation become ASCII. A character that would become several characters or a digit stays as it is ("1/4" in one character, a circled or superscript digit, a ligature). That way it never glues digits onto a value.
- **Folded:** a run of spaces and tabs is one space, and `_` next to a digit is a space.
- **Bullets:** a list bullet (`-`, `*`, `+`, a bullet character) at the start of a line, before a digit, is dropped. One group per list item then reads as a card split across lines (#120).

Each view character keeps the span of the original characters it came from. A round's spans are the union of what the text and the view give, in the original text. The text pass keeps every catch the rules made before: a separator the view drops could otherwise glue a value to its neighbour ("1", a zero-width space, then a card). The rounds run on the redacted text itself, so the executor's recheck agrees by construction. Findings point into the original text, and markers replace the original characters, including any invisible ones inside a value. Text with none of these characters skips the view.
- **Rules:**
  - After an SSN word, the groups may be separated by spaces, dots or dashes, the same one each time. Bare "123 45 6789" and "123.45.6789" stay: without the word they are too often something else (a ticket, "version 123.45.6789").
  - A code may be written one digit at a time with spaces or tabs ("4 8 2 9 1 3", up to 16 digits) after a code word or a code noun ("code", "PIN"), not after a verb.
- **Fresh review:** the first version mapped every character through NFKC and ran the rules on the view alone. It let "1/4" or a circled digit next to a card become digits and hide it, glued values together across a dropped character, and missed bidi controls and combining marks. Each case is now a test.
- **Second review:** with odd separators only the view sees a card, and there a dropped invisible character glued a neighbouring digit onto it ("2", a zero-width space, then a card with no-break spaces), which main missed too. With an invisible character in the text, the view is now also read with a space for it, so each round reads the text up to three times. Digits one at a time no longer count after a verb ("Type 1 2 3 4 5"), only after a code word.
- **Tests and evals:** every value is built at runtime (`chr()` for the odd characters). There are 16 new `data_leak.json` cases, each checked for recheck stability; 14 of them leaked on `main`, and the other two were already caught by other rules. `evals/dlp` is unchanged: 43/48 and 23/30, nothing ordinary lost (69/69, 40/40).
- **Fuzz:**
  - 20,000 random mixes of words, digit groups and separators, compared with `main`: no output is unstable, and no input redacts less.
  - **Accepted over-redaction:** about 2% of inputs redact more. These are digit soups that become card-shaped once the separators are folded, which is what the change is for. A run of spaces no longer breaks a card, so a table row of four 4-digit numbers is redacted when it passes Luhn (1 in 10).
  - 30,000 mixes with the review's characters (expanding, invisible, separators): none unstable.
- **Cost:** text with odd characters is read twice per round. 200 KB takes 0.28-0.55 s, CJK being the slowest; plain ASCII with single spaces is unchanged at 0.16 s.
- **Left:** a code split by a visible separator into groups that aren't a code shape ("48.2913", "48" then a middle dot then "2913") isn't caught. A value glued to a character that expands to a digit ("account 12345678" then a superscript 2) is as on `main`.

### Lows from the #501 re-review (#504, slice 2)
- **A code word's reach past markers.** The OTP rule reads up to 20 characters from the code word to the code, and a marker counts as one of them. A line break may come right before the code, or right before a marker (which stands for a code on its own line), but nowhere else in the gap and never as a blank line. "OTP 482913, card, card or 551207" left 551207 once the cards were markers. "OTP 482913 or\n551207 or\n773311" left everything after the first line. A code that ends a chain with text after it on its line ("...\n1029265 (ref 12)") is now taken as well. "Your verification code is below.\nOrder 12345678" and "otp is ready\nRoom 12345" are left alone.
- **Codes one per line that pass Luhn together.** Three six-digit codes, one per line, can pass Luhn as one card, and that card marker hid the codes after it. The code-alone-on-a-line rule now also reads a card marker as its code word, so the rest of the list is taken. The card stays a card, so a card split one group per line is caught as on `main` (Amex 4-6-5, Diners 4-6-4, 5-5-5, 6-6-4), even after a code word.
- **Cards with a group of two.** The chain rule (#473) now takes stretches with 2-digit groups (4-4-4-2-2, 4-2-6-4, 4-4-2-4-2). The exception is a chain glued to letters at its start: "De89 3704 0044 0532 0130 01", an IBAN that fails its check, keeps the old three-digit minimum. Otherwise its stretch ending in "01" passes Luhn by chance.
- "codes" counts as a code word for the code-alone-on-a-line rule ("Your codes:").
- **The sweep stays near the chain.** After 8 rounds (#473), the sweep used to take every digit run left in the text. An email listing a dozen backup codes then lost its dates, order numbers and totals too. Now the sweep takes a digit run only if all of these hold:
  - it starts within 25 visible characters (spaces and line breaks don't count) of a code marker or of a run it just swept;
  - no blank line comes between;
  - the gap is at most 400 characters in all.

  It repeats each round. From round 12 on, every digit run left is swept, as before, so a crafted chain still ends after a bounded number of rounds. Text on the line right after the last code can still be swept: that is over-redaction next to a long code chain, accepted.
- **Tabs, cards one group per line, control characters (review of #521).**
  - **A tab is a space.** The view folds a single tab to a space, and the grouped-code rule's "not the start of a longer number" check reads a tab as well as a space. After a code word, "code 4111<TAB>11<TAB>111111<TAB>1111" left up to 12 digits: the rule took the first group as a code, and nothing took the rest.
  - **A line break joins a card after any group.** The chain rule (#473) joined lines only after a group of four or eight, so a 4-2-6-4, 4-4-2-4-2, 4-4-4-2-2 or Amex 4-6-5 card one group per line, after a number ("qty 2", "Room 12"), left all its digits. The chains are now also read with a line break joining after any group. Where some lines pass Luhn together as a card, those lines' chains are taken whole, under three conditions:
    - the stretch is one group per line;
    - it starts with a group of 4, 6 or 8 digits;
    - every group has a card group length (2, 3, 4, 5, 6 or 8 digits);
    - its groups aren't all one length other than 4 or 8 (6-6-6 is a column of ids).

    So a table with two numbers a row, or a column of postal codes or 6-digit ids, is not read as a card any more often than before.
  - **Control characters are dropped.** The view now drops these, as it already dropped format characters:
    - ASCII and C1 control characters other than tab and line breaks (NUL, SOH, BS, DEL, 0x80-0x9F);
    - private-use, unassigned and surrogate code points;
    - U+FFFC, U+FFFD and the Arabic tatweel;
    - a spacing mark (category Mc) next to a digit; a spacing mark inside a word stays.

    The katakana middle dot now reads as a dash and the Tibetan tsheg as a space. A card, code or SSN with any of these between its digits or groups leaked.
  - **A code rule never keeps one group of a card.** A code rule could take one group or line of a card as a code ("code 6011<TAB>1111
11111117", "OTP 4111 1111 11 1111 11"). The chain rule then treated that code as a break and left the rest of the card. After the chain rule, the chains are now read again, through spans taken as codes. A card found there replaces those code spans with one span. That span keeps the OTP kind, so the next round still reads "OTP" in its marker and goes on to the codes after it ("code 25833092
80645
542622 sent").
  - **Tests and evals:** there are 19 new `data_leak.json` cases, 16 of which leaked on the earlier head of this PR. The tests cover every shape, separator and code word above.
- **Fresh reviews:**
  - **First review** found three over-reaches, each now a test:
    - a line break anywhere in the gap;
    - the sweep over the whole text;
    - a codes-per-line check that turned down 5-5-5 and 6-6-4 cards.
  - **Second review** found a regression: narrowing that check to text after a code word left a card in plain text whenever no code rule took its lines ("PIN changed. Card:\n37828\n22463\n10005"). The check is gone; the card-marker code word above replaces it. It also found:
    - codes indented past the sweep's reach were taken one per round with no cap;
    - a card marker in a later paragraph started the sweep.

  Each of these is now a test.
  - **Third review** (the coordinator's, on #521) found the tab, line-break and control-character leaks above. It also found that this section's stated limit was wrong.
  - **Fourth review** (of that fix) found these, each now a test:
    - a code rule keeping one group of a card, partly a regression from reading a tab as a space;
    - more hidden separators;
    - two-column tables read across rows as cards (47% of random 5-row tables).
  - **Fifth review** (of the fourth review's fix) found these, each now a test:
    - a card found through code spans became a CARD marker, and the code after it lost the "OTP" its chain needed;
    - columns of 6-digit ids were read as cards about twice as often as before.

    Three lows from it are left; see Known gaps.
- **Fuzz:** no output is unstable in any of these runs.
  - **Against slice 1** (20,000 random mixes heavy in "OTP", line breaks and 2-8 digit groups):
    - 532 inputs redact more. Most are a number on the line right after a code word, or a code after a code marker: over-redaction near codes, accepted. That includes "Your code is\n2025 was a great year".
    - One input redacts differently: codes that slice 1 took together as a card are now taken one by one as codes.
  - **The second review's mix** (30,000 inputs with code words, markers, tabs and split cards): none unstable. 20 inputs leave digits in plain text that slice 1 redacted. Each leaves the same digits that the earlier head of this PR leaves when the tab is written as a space. A tab now reads as a space, so a group after a tab that slice 1 took as a code is now read as part of a longer number ("your code 14731287<TAB>7"), as with a space.
  - **Columns of numbers** (5,000 random columns of 3-10 numbers, one per line): 129 (2.6%) redact more than the earlier head of this PR. In those, consecutive lines pass Luhn together as a card by chance. Over-redaction, accepted. Random tables with two numbers a row, columns of four postal codes, and columns of 4 or 8 six-digit ids are redacted at the same rate as before #521 (about 20%, 9%, 10% and 20%). That comes from the CARD rule reading across lines, as on `main`. A tab-separated table now matches a space-separated one.
  - **Separators** (20,000 mixes with tabs, NUL, DEL, NEL, U+FFFC and U+0903): none unstable. 1,617 redact more. 113 redact less than the earlier head of this PR; each is a tab now read as a space.
- **Cost:** every case below is linear.
  - A 100 KB chain of codes one per line, or a 100 KB column of 6-digit numbers, takes 1.7 s (1.2 s on slice 1); the extra time is the two extra chain readings.
  - 200 KB of CJK takes 1.0 s (0.9 s before). 200 KB of tab-separated words and numbers takes 0.5 s (0.2 s before).
  - 100 KB of digits separated by NUL or by a spacing mark takes 1.4-1.5 s (0.2-0.4 s before).
  - 3,000 indented codes (110 KB) take 1.1 s.
  - Crafted 160 KB inputs aimed at the OTP gap take 0.15 s.
- 25 new `data_leak.json` cases in this slice.

### A card after a PIN or password word (#522)
- **Fixed in #527:** a card split by a dash and a line break (see below).
- **What leaked:** a card right after "pin", "PIN:", "passcode", "password" or "pwd", with its groups split by a dash and spaces (" - ", " -", "- "). 4-12 of its digits stayed in plain text. The PASSWORD rule took the first group alone as the PIN, and its span split the card's chain. The second card retry (#504) read only through code spans.
- **Fix:** the card retry can also read through password spans as well as code spans. A card found there replaces them, and the span keeps the kind it replaced, a code's first.
  - **Never less than `main`.** That read changes what later rounds see. Run alone, it lost values that the rounds without it took: a card read through a password glued to letters ("pwd Xy7 - ..."), codes that the "OTP" markers' chain reached, and a card that a later round would find. So the rounds first run without it, exactly as on `main`. Only when they found a password do the rounds also run with it, from the original text. The union of the two then reruns to a fixed point, and the recheck reads with it. Every value that `main` takes stays taken.
- **Same-span fix:** a card whose span was exactly the span it replaced was dropped along with it. That left nothing redacted ("pin -48412393-51144"). New spans are now added after the replaced ones are removed.
- **Tests:** 112 combinations of 7 words, 4 card shapes and 4 dash separators. 100 of them leaked on `main`; none leak now. There are 5 new `data_leak.json` cases, all of which leak on `main`.
- **Fresh reviews:** two rounds found 9 inputs where the read left digits that `main` redacted. That is why it now runs as a second fixed point. The reviewer's inputs are now tests.
- **Fuzz:** no output is unstable, and no digit that `main` redacted is left. Digit groups next to a password value that pass Luhn with it are redacted as one span; that is over-redaction near a password, accepted.
  - My fuzz (30,000 mixes of password words, digit groups and dash separators, compared with `main`): 83 inputs redact more.
  - The reviewers' fuzz: 752 inputs redact more. A further 84,000 inputs mixed glued and spaced passwords, code words and separators: none redacts less.
- **Cost:** text with no password costs the same as on `main`. Text with a password runs the rounds twice; the cost stays linear.
  - 100 KB of "pin 4111 - ..." takes 1.2 s (0.45 s on `main`).
  - 100 KB of "pin" followed by dashed groups takes 0.37 s (0.18 s on `main`).
  - **#569:** the second run is skipped when the text has no decimal digit. It only lets the card retry read through password spans, and a card needs digits. Without a digit, the second run finds exactly what the first did. Text of passwords and no digits ("PIN " × 40,000) is back to its old cost: 0.66 s, down from 1.6 s. 200,000 fuzz inputs compared with `main` gave identical output. The speed test now checks how the cost grows, not a time in seconds: four times the text must cost under 8× (linear text costs about 4×, quadratic about 16×), measured in the same run, so a slow CI runner can't fail it. A fixed 3-second bound had failed once at 3.1 s with nothing quadratic. A 10-second ceiling, about 6 times the slowest case locally, still catches a large slowdown that stays linear. A fresh review fuzzed 122,000 more digit-free inputs (Unicode numerals that aren't decimal digits included) and found no difference. Partly quadratic code is caught once its share is about a third of the time (the #155 regression measured 11-12×).

### A card one group per line with a dash at each break (#527)
- **What leaked:** a card written one group per line with a dash at the end or start of each line ("4111-" then "1111-" on the next line, and so on), whole, with or without a word before it. The CARD rule and the card retry's chains read a dash or a line break between groups, but not both together.
- **Fix:** a dashed reading where a dash next to a line break joins groups just as a line break does, with the same limits. A line break joins only after a group of four or eight, and one-group-per-line cards keep their group-length checks (#504).
  - **Never less than `main`.** The dashed reading also changes what later rounds see: longer runs and other card stretches. Run alone, it left digits that `main` redacted in about 0.4% of mixed fuzz inputs. So it is a stage of its own, on top of `main`'s full fixed point (#522 included), and it runs only for text with a dash next to a line break, in the text or in a view the rules read (an en dash or a minus sign reads as a dash there, an NBSP as a space, and a ZWSP is gone). Without one, both readings are the same. The union then reruns to a fixed point, and the recheck reads with it.
- **Tests:** 160 combinations: 8 dash-and-line-break separators, 5 card shapes (4-4-4-4, 4-2-6-4, 8-8, Amex 4-6-5, 4-4-4-3), and 4 lead-ins ("", "pin", "card:", "see"). All leaked on `main`; none leak now. Short numbers, dates, ranges and phone numbers with a dash at the line end are left alone. There are 4 new `data_leak.json` cases, all of which leak on `main`.
- **Fresh review:** it found that the stage ran only for a dash-break in the raw text. A dash-break seen only in the normalised view ("4111" then an en dash and a line break, and so on) was left as on `main`, and the recheck then found the card. The stage now also checks the views, and the review's 9 separators are tests.
- **Fuzz against `main`:** about 300,000 inputs, covering cards in every shape split by dashes, line breaks and both, Unicode dashes and invisible characters next to the breaks, short groups, code and password words, bullets, and the #522 reviewers' fuzzers. No input leaves a digit that `main` redacted. There are no recheck findings, no overlapping spans and no exceptions.
- **Over-redaction:** ordinary lists with a dash at each line end (dates, ranges, phone numbers) are read like the same text with plain line breaks on `main`. Where some lines pass Luhn together as a card, they are redacted. On 20,000 such lists, 1,544 are redacted somewhere; with plain line breaks, `main` redacts 1,520.
- **Cost:** text with no dash next to a line break costs the same as on `main`. Text with one runs `main`'s rounds and then the dashed rounds, still linear. 140 KB of dash-broken groups takes 0.70 s (0.28 s on `main`).
- **Known gap:** a 4-4-4-2-2 card right after another number, whose first 14 digits pass Luhn by chance, leaves its last group of two. `main` does the same for this shape with plain line breaks.

### A dash on both sides of a break, or a katakana dash (#536)
- **What leaked:** a card whose groups had a dash on both sides of a break other than a line feed, whole: "4111-", a lone carriage return, "-1111-", and so on. The same happened with a line or paragraph separator, a next-line, a vertical tab or a form feed, and with " - - " written with spaces. The view reads the break as a space, which leaves "- -", and no gap took dash, space, dash. A card written with the katakana long vowel mark (U+30FC) as its dash leaked too, even with line breaks.
- **Fix:** a third reading (`_DASHES_ALL`), where dash, space, dash joins groups. In that reading's views, the long vowel mark and its halfwidth form read as "-", but only between digits or between a digit and a line break of any kind, looking past up to 3 spaces or invisible characters. Japanese text is left as it is.
  - **Never less than `main`.** It is one more stage on top of the #527 stage, in the same way: it runs only for text that has dash, space, dash or the mark between digits (in the text or a view), and the union reruns to a fixed point. The stages for passwords (#522) and for a dash next to a line break (#527) run exactly as on `main`.
- **Tests:** 400 combinations of 20 separators, 5 card shapes and 4 lead-ins; 387 of them leaked on `main` and none leak now. Japanese text with the mark, and short numbers with " - - " between them, are left alone. There are 4 new `data_leak.json` cases, all of which leak on `main`.
- **Fresh review:** about 112,000 fuzz inputs showed no regressions. It found near misses that also leak on `main`: the mark next to a space, an invisible character or a line separator, and the halfwidth form (U+FF70). These are fixed here and are now tests.
- **Fuzz against `main`:** about 250,000 inputs. They covered every separator above, Unicode dashes and invisible characters, codes, passwords, bullets, and the earlier reviewers' fuzzers. No input leaves a digit that `main` redacted. There are no recheck findings, no overlapping spans and no exceptions. 20,000 ordinary lists with dashes at line ends are redacted exactly as on `main`.
- **Cost:** text without these gaps costs the same as on `main`. Text with them runs one more stage, still linear. 140 KB of "4111-", carriage return, "-1111..." takes 1.0 s (0.52 s on `main`).
- **Known gap, as on `main`:** a few other separators still leak a card: two dashes ("--"), "- - -", a dash on both sides of a blank line, "- -" followed by a line break, and a dash next to the mark ("-ー", "ーー").

## Known gaps (v0)
- The local redaction model (ADR 0033) adds a second layer on the laptop. On `evals/dlp` the regex alone catches 43/48 (tuning) and 23/30 (held-out); with the model 46/48 and 27/30. It is a second layer, not a guarantee.
- Street addresses are left to the model (a shipping address is pinned as ordinary text for the regex).
- **Account numbers with no keyword at all are not caught** (decision, #120): in email, long bare digit runs are mostly order, invoice and tracking numbers, so a rule would redact far more than it protects. This waits for the local redaction model. Pinned by `test_account_numbers_without_a_keyword_are_a_known_gap`.
- **A code inside a sentence with no code word** is not caught by the regex ("use 482913 to continue" now is, #155).
- Keywords cover the languages above only.
- URL tokens: a token in a parameter with an unusual name (`?x=...`), or in a path with no reset, sign-in or verify word, isn't caught. A link encoded four or more times isn't decoded. The inbox reader never sees URL paths or queries anyway (links become hosts only). Tracking parameters (`utm_*`) are left alone.
- Government ids are caught after their keyword (and for UK NI and Indian PAN, on their shape); a bare id with no keyword is left to the model.
- **DLP, #504:**
  - An SSN with a space or tab before its first dash ("SSN 123 -45-6789") isn't an SSN shape the rules read.
  - Groups after a code word that read as one longer number ("your code 14731287 7", with a space or a tab) are left alone. The same check keeps "code 555 123 4567" (a phone number).
  - A code split by a visible separator into shapes that aren't a code shape ("48.2913") isn't caught.
  - A card one group per paragraph, with blank lines between ("4111

1111

1111

1111"), isn't caught: a blank line ends a chain.
  - A card one group per line that starts with a group of 5 after another number ("qty 2 37828
22463
10005") isn't caught. On its own, 5-5-5 is still caught.
  - A card one group per line after a number, written with single digits between its groups ("Room 12
4 1 11 1111 1 1 1111 11"), isn't caught, as before #504.
  - Dropping more characters can turn a code-shaped value into a shape that isn't one, and so lose a partial catch. "OTP 1<ZWSP>234<ZWSP>567<DEL>89" is left whole; it read as "1234567" before DEL was dropped.
  - A short number on the line after a card that a code rule had reached (3 digits or fewer, "PIN
896
601108
7349
966664
516") can be left; the card itself is redacted.
- Over-redaction is accepted. For example, "PIN 1234" in a non-secret context gets redacted.

## Typed ids are not filtered

The filter runs on free text only. Id fields are typed `Ref` values (`jarvis_guardian.dlp.Ref`), and `redact_obj` and the log filter pass them through unchanged.

- **Why:** about 0.15% of random UUIDs trip the free-text rules. An `aba…` hex prefix reads as a routing-number keyword, and some UUIDs hold a Luhn-valid digit run. A redacted id in an audit entry or a log loses its provenance.
- **Why it's safe:** `Ref` is opt-in by type, never by matching what a string looks like. Its constructor accepts only `kind:` prefixes followed by a lowercase UUID, a lowercase name or an ISO date. That grammar has no room for free text or for the digit runs these rules look for, so marking a field as a `Ref` can't let a card, SSN, account number or OTP through.
- **Provider request ids:** `provider_request:req_…` is its own `Ref` kind. A provider's id mixes cases and digits, so it must also have no run of 7 or more digits. A card number has 13 or more and an SSN 9, so neither fits. An id that doesn't fit stays plain text and is filtered (`Ref.or_text`).
- **Where they're used:** audit targets must be `Ref`s. Id fields in audit details and log extras are wrapped explicitly at each call site.
