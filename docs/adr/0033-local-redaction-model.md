# ADR 0033: The local redaction model (a second DLP layer)

Status: proposed in the Phase 4 slice 3 PR (`phase-04/slice-3-redaction`), for the owner's review. Issue #155. Owner decision D3 (2026-12-05): a small PII model on the CPU, in its own container with no egress, fail closed, shipped only if the DLP eval shows a gain over the regex filter. The owner approved downloading both candidates (2026-12-05).

## Context
The data-loss filter (`jarvis_guardian.dlp`, rule 9) is regex: it is precise on fixed formats and blind to secrets written in prose and to street addresses. D3 asked for a local model as a second layer, judged on a real eval, after the regex rules are first made as good as patterns can be, so the model is judged only on what patterns can't catch.

## The eval (`evals/dlp`, runs in CI)
- `cases.json`: 58 synthetic cases (passwords, PINs and codes, account numbers, government ids, cards, addresses, plus text that must survive: names, dates, amounts). Used to write the rules and to choose the model and its threshold.
- `cases_heldout.json`: 34 more, **written before the rule changes and never used to tune them**. Scores there say whether something generalises.
- A secret is caught when its value no longer appears; a keep string is kept when it still does.

## Step 1: better regex and context rules (in this PR)
Added to `jarvis_guardian.dlp` (protected path): a keyword then optional filler then the value ("PIN number 1234", "password was changed to X"); credential pairs, "unlocks with", quoted passphrases, security answers; grouped and spaced codes near a code word, keypad, door, SIM and PUK codes; card security codes (`CVV`); checking, savings and BSB numbers, and digit runs in a sentence about a bank or a transfer; lower-case IBANs; government ids after their keyword, plus UK NI and Indian PAN shapes (`GOV_ID`). Ordinary words after a keyword ("password reset", "PIN pad") are not values; postal, error and promo codes are not one-time codes.

| | tuning: caught / kept | held-out: caught / kept |
|---|---|---|
| regex before (main `4923eee`) | 21/48, 68/69 | 7/30, 38/40 |
| **regex after** | **43/48, 69/69** | **23/30, 40/40** |

Addresses are left to the model (an existing test pins a shipping address as ordinary text).

## Step 2: the models, as a second layer after the regex
Scored in a container with no network (`infra/redactor/eval.Dockerfile`, `evals/dlp/model_eval.py`), weights pinned by SHA-256 (`infra/redactor/models.sha256`):

| | tuning: caught / kept | held-out: caught / kept | latency per case | memory | on disk |
|---|---|---|---|---|---|
| regex alone | 43/48, 69/69 | 23/30, 40/40 | - | - | - |
| `openai/privacy-filter` q4 ONNX (Apache-2.0) | 47/48, 67/69 | 25/30, 39/40 | 16-18 ms | ~1 GB | 0.9 GB |
| `knowledgator/gliner-pii-edge-v1.0` uint8 ONNX (Apache-2.0), threshold 0.5 | 48/48, 65/69 | 28/30, 38/40 | 10 ms | ~470 MB* | 46 MB |
| **same, threshold 0.7** | **46/48, 69/69** | **27/30, 39/40** | 10 ms | ~470 MB* | 46 MB |

\* measured with the `gliner` package and torch; the shipped sidecar uses neither (below), so it is smaller.

## Step 3: long text (`evals/dlp/long_text_eval.py`)
The eval cases are short, and the model scores lower the deeper a secret sits in a long window: an address that scores 0.86 alone fell below 0.7 after about 250 words of ordinary text in one 256-word window. The long-text eval plants each of the 30 held-out secrets at depths 0, 250, 1,000 and 3,000 words in ordinary filler (plus 60 words after) and scores the regex plus the shipped sidecar code. Long text is scored in short overlapping windows and the hits of all windows are merged (union).

| window / overlap (words) | depth 0 | 250 | 1,000 | 3,000 | per 1,000 words |
|---|---|---|---|---|---|
| 256 / 32 | 27/30 | 24/30 | 26/30 | 26/30 | 0.78 s |
| 120 / 30 | 27/30 | 26/30 | 24/30 | 25/30 | 0.93 s |
| **100 / 30 (shipped)** | **27/30** | **26/30** | **26/30** | **27/30** | **1.0-1.1 s** |
| 80 / 25 | 27/30 | 27/30 | 25/30 | 27/30 | 1.08 s |

Latency is regex plus model on the laptop's CPU, two threads. 100/30 is within one case of depth 0 at every depth (coordinator, 2026-12-06). The two cases it drops are score dips, not window edges: each secret was whole inside two windows, 7 or more words from either edge. The address unit at 250 words scored 0.70 (the threshold is "above 0.7"), and the road address at 1,000 words scored 0.64. The three held-out misses at depth 0 (two passwords in prose, one code in a text message) are missed at every depth.

At about 1,000 words a second, the core sends batches of at most 30,000 words and 256 KiB, which fit the 60-second timeout with the queue wait. A longer single text, or a sidecar that can't finish in time, means the model call is refused (fail closed), never sent unredacted.

## Decision
1. **GLiNER edge, threshold 0.7** (coordinator and owner, 2026-12-05). Chosen on the tuning set only; on the held-out set it adds 4 secrets over the regex (mostly addresses) and over-redacts one string (a city inside an address span). `openai/privacy-filter` is the recorded alternative: similar gain, about twice the memory, 20 times the disk, and it over-redacts more on the tuning set.
2. **No torch in the shipped sidecar.** The `gliner` package needs torch, whose CPU build isn't on PyPI, so it can't be hash-locked like the rest of the repo. `jarvis_redactor.gliner_onnx` reimplements GLiNER's token-level preprocessing and decoding on onnxruntime, tokenizers and numpy (hash-locked in `services/redactor/requirements.txt`). `evals/dlp/check_gliner_parity.py` shows it gives the same spans as the official package on all 92 eval texts.
3. **A sidecar container** (`services/redactor`, Compose service `redactor`): standard-library HTTP server, `POST /redact` and `GET /health`, every route needs a shared bearer token (rule 13, constant-time compare), bodies capped at 4 MiB and 64 texts, a 15-second socket timeout, two requests scored at once (others wait 15 s, then 503; a request still scoring 58 s after it arrived, when the core has given up, stops between texts and frees its slot), no text ever logged. The core's client sends at most 32 texts, about 256 KiB of UTF-8 and 30,000 words per request (a long conversation goes in several), and refuses a single text over either limit (Step 3). Only whole markers (`[REDACTED:KIND]`) are protected from the model, so an unclosed `[REDACTED:` in an email shields nothing. It sits only on the internal `redact` network (no route out, no published port), runs as uid 10001 on a read-only file system, and mounts the model read-only.
4. **The model stays out of git and out of the image.** `infra/redactor/fetch-model.sh` downloads the three files at a pinned commit into `~/.jarvis/models` (inside WSL) and refuses any file whose SHA-256 differs; the sidecar checks the same hashes again at every start and refuses to run on a mismatch. The sidecar needs only these three files: loaded from a folder holding nothing else, it runs (no ONNX external-data file to hash).
5. **Fail closed in the gateway.** With `JARVIS_REDACTOR_URL` and `JARVIS_REDACTOR_TOKEN` set (both or neither, checked at start), `jarvis_agents.gateway` sends every text, already regex-redacted, to the sidecar before anything is reserved or sent. Any failure (refused, timed out, a 401 or 500, a malformed or short answer) raises `RedactionUnavailableError`, a `ProviderError` that wasn't billed: callers already fall back to code-rendered output, and nothing unredacted ever reaches the provider. Model markers are `[REDACTED:MODEL_<LABEL>]`; the regex layer's markers are never touched.
6. **The core's client is a reviewed exception to the egress factory** (`tests/repo/test_egress_boundary.py`), like the self-audit probe: the egress rules refuse private addresses by design, and the sidecar is one, on a network with no route out. The client accepts only `http://<name>:<port>`, sends the token, follows no redirect and ignores proxy settings.
7. **Only the laptop uses it, and there it is required.** The laptop profile sets `JARVIS_REQUIRE_REDACTOR=true`, so the core refuses to start without the sidecar's settings, and `build_gateway` itself refuses too (so every entry point, such as the injection eval, gets the check): the layer can't be silently off. Railway staging runs without the sidecar (both settings unset), exactly as before.
8. **Only the messages go through the model, not the system prompt** (coordinator review, 2026-12-06). The system prompt is code-written and trusted, and the model could only mangle it; the messages carry everything from the owner and from outside. The gateway also refuses the call if a regex marker present before the second layer is missing after it (defence in depth: the sidecar can add markers, never remove one).

## Fresh-context review (before the PR)
An independent review of the diff found, and this PR fixes, each with a test:
- **Blockers:** an unclosed `[REDACTED:` switched the model layer off for the rest of the text; a regex value that merely *started* with a marker (`[REDACTED:X]hunter2`) was skipped. Both now need a whole marker.
- **Over-redaction from the new rules** (main left these alone): years after "enter/type/use" and near door/alarm words, dates and phone numbers in banking sentences, `DL`/`PAN`/`EIN`/`TIN`/`CID`/"id number" on order ids and flights, version and quarter strings as passwords ("v2.1", "Q3-2026"). The rules now need a code word or an official shape; these strings are keep tests.
- **Availability:** windows by sub-token budget with overlap and a word-length cap, batching, the socket timeout and the concurrency cap above; the gateway checks the kinds it gets back are strings.
- **Performance:** `redact()`'s overlap check was quadratic in the number of findings, and the #256 code-on-its-line rule scanned to the end of very long lines. Both are bounded now; 160 KB of "PIN PIN ..." takes about 0.2 s.

A second review of those fixes found, and this PR fixes, each with a test:
- **Blocker: quadratic backtracking** on a keyword followed by a long run of spaces and no value ("door code" + 40,000 spaces took 8 s; "passport", "ssn" and the password rule already did on main). The whitespace before a value is now possessive (`\s*+`); each of those inputs takes about 0.03 s.
- **Leaks from the first fixes:** year-shaped PINs ("alarm code 1984", "Use 1990 to unlock the door") are codes again when a code word or a code phrase is there; versions are only release words ("v2.0-beta"), so "1.0-Tr0ub4dor-3" is a password; the bank rule takes "(12345678901)" and "Bank call: 12345678901" and excludes a number only when "ref", "order", "phone"... is right before it, or a "+44" prefix; EIN without its dash and PAN in lower case are caught.
- **The model saw only the first 64 characters of a long "word"** (a run of Chinese or Japanese has no spaces): long words are now split into 64-character pieces. A model span that overlaps a regex marker is cut around it instead of dropped. Batches are bounded by words (30,000) as well as bytes, and the sidecar's queue wait is 15 s, so a full batch fits the core's 60 s.
- **Accepted, recorded:** bare "id number" is no longer a keyword ("my id number is AB123456" passes; order and employee ids were redacted); a password that is a quarter or a year plus a lower-case word ("Q3-2026", "2026-hunter") is not caught by the loose rule; "pass x[REDACTED:CARD]hunter2" (text already redacted once) keeps "hunter2".

## What this does not protect against
- A model misses things and over-redacts some: 3 of 30 held-out secrets still pass both layers, and one city went. It is a second layer, not a guarantee.
- Text sent to the model provider is protected; logs and the audit log still use the regex filter only (they hold ids, not text, by design).
- Until the sidecar is up (first start, a crash), model calls are refused; briefs fall back to the code-rendered list.

## Consequences
- New: `services/redactor` (package, Dockerfile, lock), `infra/redactor/` (fetch script, hashes, eval image), `evals/dlp` (eval, held-out set, model scoring, parity check), settings `JARVIS_REDACTOR_URL` / `JARVIS_REDACTOR_TOKEN[_FILE]`, secret `redactor_token`.
- `docs/security/dlp.md` lists the new kinds and the second layer; the threat model has Phase 4 slice 3 rows.
