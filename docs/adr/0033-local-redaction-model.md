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

## Decision
1. **GLiNER edge, threshold 0.7** (coordinator and owner, 2026-12-05). Chosen on the tuning set only; on the held-out set it adds 4 secrets over the regex (mostly addresses) and over-redacts one string (a city inside an address span). `openai/privacy-filter` is the recorded alternative: similar gain, about twice the memory, 20 times the disk, and it over-redacts more on the tuning set.
2. **No torch in the shipped sidecar.** The `gliner` package needs torch, whose CPU build isn't on PyPI, so it can't be hash-locked like the rest of the repo. `jarvis_redactor.gliner_onnx` reimplements GLiNER's token-level preprocessing and decoding on onnxruntime, tokenizers and numpy (hash-locked in `services/redactor/requirements.txt`). `evals/dlp/check_gliner_parity.py` shows it gives the same spans as the official package on all 92 eval texts.
3. **A sidecar container** (`services/redactor`, Compose service `redactor`): standard-library HTTP server, `POST /redact` and `GET /health`, every route needs a shared bearer token (rule 13, constant-time compare), bodies capped at 512 KiB and 64 texts, no text ever logged. It sits only on the internal `redact` network (no route out, no published port), runs as uid 10001 on a read-only file system, and mounts the model read-only.
4. **The model stays out of git and out of the image.** `infra/redactor/fetch-model.sh` downloads the three files at a pinned commit into `~/.jarvis/models` (inside WSL) and refuses any file whose SHA-256 differs; the sidecar checks the same hashes again at every start and refuses to run on a mismatch.
5. **Fail closed in the gateway.** With `JARVIS_REDACTOR_URL` and `JARVIS_REDACTOR_TOKEN` set (both or neither, checked at start), `jarvis_agents.gateway` sends every text, already regex-redacted, to the sidecar before anything is reserved or sent. Any failure (refused, timed out, a 401 or 500, a malformed or short answer) raises `RedactionUnavailableError`, a `ProviderError` that wasn't billed: callers already fall back to code-rendered output, and nothing unredacted ever reaches the provider. Model markers are `[REDACTED:MODEL_<LABEL>]`; the regex layer's markers are never touched.
6. **The core's client is a reviewed exception to the egress factory** (`tests/repo/test_egress_boundary.py`), like the self-audit probe: the egress rules refuse private addresses by design, and the sidecar is one, on a network with no route out. The client accepts only `http://<name>:<port>`, sends the token, follows no redirect and ignores proxy settings.
7. **Only the laptop uses it.** Railway staging runs without the sidecar (both settings unset), exactly as before.

## What this does not protect against
- A model misses things and over-redacts some: 3 of 30 held-out secrets still pass both layers, and one city went. It is a second layer, not a guarantee.
- Text sent to the model provider is protected; logs and the audit log still use the regex filter only (they hold ids, not text, by design).
- Until the sidecar is up (first start, a crash), model calls are refused; briefs fall back to the code-rendered list.

## Consequences
- New: `services/redactor` (package, Dockerfile, lock), `infra/redactor/` (fetch script, hashes, eval image), `evals/dlp` (eval, held-out set, model scoring, parity check), settings `JARVIS_REDACTOR_URL` / `JARVIS_REDACTOR_TOKEN[_FILE]`, secret `redactor_token`.
- `docs/security/dlp.md` lists the new kinds and the second layer; the threat model has Phase 4 slice 3 rows.
