# ADR 0007: Model gateway with the official Anthropic SDK as its provider adapter (not LiteLLM)

Status: accepted by the owner on 2026-11-23 (Phase 2, issue #48). It takes effect when the Phase 2 PR merges. The PR also changes the CLAUDE.md tech-stack line, which the owner reviews.

## Context
CLAUDE.md said: "LiteLLM layer so models (including the verifier) are swappable by config". Phase 2 is the first code that calls a model. Every call must pass the data-loss filter (rule 9), the spend guard and the cost log. The key must come only from `JARVIS_ANTHROPIC_API_KEY`.

Before adding LiteLLM, we checked its security record on 2026-11-23:
- **Advisories:** https://github.com/BerriAI/litellm/security/advisories lists **28** security advisories.
  - Their titles cover authentication bypass, SSRF, arbitrary file read, XSS, SQL injection and similar.
  - The most recent is **GHSA-2rwg-2wh4-7c4f** (2026-11-12, High): secret exfiltration through Azure Entra parameters.
  - Several more were published on 2026-11-23.
  - The listing doesn't show affected or patched versions, so we haven't tied each one to a version. Many look like they're in LiteLLM's proxy server rather than the client library, but **that's unverified**.
- **Dependencies:** it pulls in a large dependency tree. The PyPI metadata appears to list around a hundred requirement entries; the exact count wasn't verified.

We only use one provider today. Model choice per role is already a config value in our own code (`RoleModels`). So LiteLLM's main benefit, one API over many providers, doesn't outweigh its attack surface and dependency weight.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **The model gateway is our own code** (`packages/agents/src/jarvis_agents/gateway.py`). It's the only path to a model. It picks the model by role, runs DLP on the system prompt and every message, reserves the worst-case cost with the spend guard, calls a `Provider`, settles the actual cost, and logs metadata only | Calling an SDK directly from agent code | One choke point means rules 8 and 9, the budget and the cost log are enforced in code and tested once |
| 2 | **The provider adapter uses the official `anthropic` Python SDK** (`jarvis_agents/anthropic_provider.py`) | LiteLLM; raw HTTP | Small dependency footprint. New API features (effort, caching, usage breakdown) are available when Anthropic ships them. It's typed, so mypy strict checks the request shape |
| 3 | **Pinned to `anthropic==2.8.0` with sha256 hashes.** The rule is the newest release that is at least **7 days old** when pinned. 2.8.0 was released 2026-11-10; 2.9.0-2.12.0 were 3-7 days old | The newest release (2.12.0) | A short cooldown lowers the risk of pulling in a compromised or broken release in its first days |
| 4 | **Every Python lock is hash-pinned, and every install uses `--require-hashes`** (Docker, `install-dev.sh`, CI). `infra/scripts/lock.py` adds the sha256 of every file PyPI lists for each pin, and reuses the current lock as a constraint so re-locking doesn't drift. Locks are generated on Linux, the only platform that installs them | Hashes only for `anthropic` | pip's hash mode applies to a whole install, so hashing one package means hashing all of them. This covers the first two items of #19 |
| 5 | **Explicit credentials and endpoint.** The adapter passes `api_key` and `base_url="https://api.anthropic.com"` explicitly. It **refuses to start if any `ANTHROPIC_*` variable exists** in the process environment, and so do deployed settings | Trusting the SDK's precedence rules | SDK 2.8.0 reads `ANTHROPIC_BASE_URL`, `ANTHROPIC_CUSTOM_HEADERS`, `ANTHROPIC_AUTH_TOKEN`, profiles and more on its own. A stray base URL would send the key and data elsewhere. Error messages give variable names, never values |
| 6 | **A repo boundary test** (`tests/repo/test_model_boundary.py`) checks four things: only the adapter imports `anthropic`; nothing imports or declares `claude_agent_sdk`, `litellm` or `openai`; only the adapter reads `ANTHROPIC_*` names; and only one `AsyncAnthropic(` is constructed, with an explicit key and base URL | Code review alone | CI fails if a later change adds a path around the gateway |
| 7 | **Billing on failure:** the reservation is released only when the API answered with an error status, which isn't billed. Timeouts, dropped connections and unexpected exceptions are **charged at the reserved worst case** | Releasing on every failure | The ledger may over-count but never under-counts, so the cap holds |
| 8 | **Server-side refusal fallbacks are not enabled.** A refusal returns `stop_reason="refusal"` to the caller | The SDK's `fallbacks` option | A fallback would run and bill a model other than the one configured for the role, which bypasses the role config and the price check |
| 9 | **No tools are sent to the model**, and the request carries text only | | Agents propose; they never act (rule 1) |

## Amendment: models and output caps per role (owner decisions, 2026-11-23 and 2026-11-24)
| # | Decision | Why |
|---|---|---|
| 10 | **Every call names a role** (router, CEO, department, verifier, high-stakes verifier), and the gateway picks the model from the role (`RoleModels`). Defaults: Sonnet 5.5 for the router, departments and the routine verifier; Opus 5.5 for the CEO and the high-stakes verifier. Each has an override (`JARVIS_MODEL_*`) | Model choice is config, not code, and cost tracks how much judgment a role needs |
| 11 | **An override must name a model in the price table, or startup fails** | The spend guard (ADR 0010) can't hold a cost it can't price |
| 12 | **Each role has an output cap** (1024 / 4096 / 4096 / 1536 / 2048, overrides `JARVIS_MAX_TOKENS_*`, hard ceiling 32,000). A caller may ask for less, never more; a request above the cap is refused before any hold. Thinking tokens count toward it | Small worst-case holds (ADR 0010), and no role can ask for an unbounded answer |
| 13 | **The high-stakes verifier is chosen by code** from what the result becomes (an approval proposal), never by an agent (ADR 0011) | An agent can't pick the cheaper check for itself |

## Amendment: SDK upgraded to 2.17.0 (owner approval, 2026-12-08, #518)
Decision 3's rule is unchanged. The owner approved moving the pin from 2.8.0 to `anthropic==2.17.0`, replacing Dependabot #338.
- **Cooldown:** 2.17.0 was published 2026-12-03, so the PR was pushed only after it turned 7 days old (2026-12-10). No exception was made.
- **Changelog check (2.9-2.17), against this adapter:** nothing breaks for it.
  - It doesn't stream, uses no middleware or `transform_schema`, passes its own egress client, and sets `max_retries=0`.
  - The exception fields it reads (`status_code`, `type`, `error_code`, the `request-id` header) and `_request_id` are unchanged.
  - The SDK reads the same environment variables and files as 2.8.0.
  - Its dependency requirements are the same, so relocking changed no transitive pin.

## Consequences
- Adding another provider means writing a second `Provider` adapter behind the same gateway and adding its prices to the table. The boundary test then needs that SDK's module added explicitly.
- SDK 2.x sends the API key as `Authorization: Bearer`, not `x-api-key`. A test checks that exactly one auth header is sent.
- Dependabot updates for `anthropic` should respect the 7-day cooldown (follow-up: configure `cooldown` in `.github/dependabot.yml`, a protected path).
- #19 stays open for its last item (`npx @railway/cli` integrity in `release.yml`). Done in #430 (2026-12-07): `release.yml` installs the CLI's release binary checked against a pinned SHA-256, with no npm.
- The CLAUDE.md tech-stack line changes in the Phase 2 PR (owner review).
