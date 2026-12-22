# Deploying the cloud core (Railway)

Issue #13. The owner's steps are in [OWNER_ACTIONS.md](OWNER_ACTIONS.md) item 2. This page explains the setup and lists every variable **by name only**. Never put values in this repo, in chat, or in logs.

## Topology
**Staging only for now**, to save cost (owner decision, 2026-11-22). Production is deferred to a later phase.

| Environment | Status | Deploys from | How |
|---|---|---|---|
| `staging` | **Set up now** | Every push to `main` | Railway GitHub integration on the `Jarvis` service in the `staging` environment |
| `production` | **Deferred** | Release tags `v*` only, once set up | `.github/workflows/release.yml`. It's in the repo and hardened (the tag must be on `main`, CI must have passed), but it fails at the token check until production exists. The existing `production` environment's branch trigger is **disconnected** (owner verified, 2026-11-22), so `main` never deploys there |

Staging has:
- one core service, `faithful-truth`, built from `services/core/Dockerfile`. Its settings are defined in `.railway/railway.ts` (Railway Infrastructure as Code, #23)
- one Postgres with pgvector: a service running the image `pgvector/pgvector:pg17` with a volume at `/var/lib/postgresql/data`

When production is set up later, it gets its own core service, pgvector service and keys (never shared with staging).

On every deploy, Railway:
1. builds the image,
2. runs `python -m jarvis_core.migrate` (the pre-deploy command), and
3. switches traffic once `GET /health` returns 200.

If the migration or the health check fails, the old version keeps serving. As a backstop, in staging and production the core also **refuses to start** unless the schema is at the migration head (#22). So if the pre-deploy step is skipped, the deploy fails visibly. It no longer looks healthy while every database call returns 500.

**Service settings live in `.railway/railway.ts`** (Railway Infrastructure as Code, #23). It replaces `railway.json`, which used Config as Code (deprecated after 2026-12-01). The staging service never actually read `railway.json`'s deploy section: `railway config migrate status` reports that no staging service reads Config as Code. That's why the migration was skipped on the first deploy (#22).

`railway.ts` sets these for the core service only:
- the Dockerfile build and watch patterns. The patterns cover everything the image copies: `services/core/`, `packages/`, `apps/mobile/` (the web app is built into the image) and `infra/requirements/`. Add a pattern whenever the Dockerfile gains a new `COPY` source, or changes there won't redeploy
- the pre-deploy migration
- the healthcheck (`/health`, 60 s)
- the restart policy (`ON_FAILURE`, 5 retries)
- a GitHub check gate (`checkSuites`): deploy only after CI passes

Variables are **unmanaged**: values live in the Railway dashboard, never in the repo. `pgvector` isn't managed here.

How to use it:
1. `cd .railway && npm ci --ignore-scripts` (the Railway SDK is pinned in `.railway/package.json`).
2. From the repo root, with the CLI linked to `staging`: `railway config plan` previews the changes.
3. `railway config apply` applies them, after the owner approves the plan.

Windows note: the SDK checks the CLI version by running `$_`. That fails under Git Bash or through the npm `railway.cmd` shim. Run it from PowerShell, or set `_` to the full path of `railway.exe`.

## Variables (core service)
| Name | Secret | Example / format | Notes |
|---|---|---|---|
| `JARVIS_ENVIRONMENT` | no | `staging` | Staging (and later production) refuses to start without the two required secrets below, or with a `localhost` RP id or non-https origins |
| `JARVIS_DEVELOPER_TOOLS` | no | `false` | `true` on staging only when you want Settings → Verifier eval (#378). It spends model budget, so it is hidden and refused unless the environment is `staging` and this is on |
| `JARVIS_DATABASE_URL` | **yes** | `postgresql://jarvis:${{pgvector.POSTGRES_PASSWORD}}@${{pgvector.RAILWAY_PRIVATE_DOMAIN}}:5432/jarvis` | Use Railway reference variables so the value is never copied by hand. Required |
| `JARVIS_ENCRYPTION_KEYS` | **yes** | `k1:<key>` | Generate with `python -m jarvis_guardian.crypto generate`. Use **different keys** for staging and production. Required. See [security/encryption.md](security/encryption.md) |
| `JARVIS_NAME_HASH_KEYS` | **yes** | `n1:<key>` | Keys for the keyed name hash on people cards (ADR 0009). Same format and generator as `JARVIS_ENCRYPTION_KEYS`, but **different keys**. Required from Phase 2 (#65): staging refuses to start without it, and migration 0013 needs it. |
| `JARVIS_RUN_JOBS` | no | `true` | The job scheduler and worker (#55): daily checklist, briefs, nudges. On by default when deployed; set `false` to stop jobs without the kill switch. Jobs are claimed with SKIP LOCKED, so it is safe on more than one instance. |
| `JARVIS_RP_ID` | no | `jarvis-staging.up.railway.app` | The app's domain. Passkeys are bound to it |
| `JARVIS_ALLOWED_ORIGINS` | no | `["https://jarvis-staging.up.railway.app"]` | A JSON list of exact origins the app is served from |
| `JARVIS_BOOTSTRAP_TOKEN` | **yes** | A long random string | Only needed to register the first owner. **Delete it after bootstrap** |
| `JARVIS_VAPID_PRIVATE_KEY` | **yes** | base64url, 32 bytes | Web Push signing key. Generate with `python -m jarvis_core.push generate-vapid` on your own machine. Push is off when unset (#32) |
| `JARVIS_VAPID_SUBJECT` | no | `https://<staging-domain>` | Contact URI sent to the browser push services. `mailto:` or `https://` |
| `JARVIS_ANTHROPIC_API_KEY` | **yes** | `sk-ant-…` (standard API key) | Phase 2. From the Console workspace for this environment (staging: `jarvis-staging`). Admin keys and malformed values stop startup. Model calls are refused while it's unset. An unprefixed `ANTHROPIC_API_KEY` is ignored |
| `JARVIS_LLM_MONTHLY_BUDGET_USD` | no | `20` | Phase 2 (#49). A monthly model-spend cap, enforced in code. Months are counted in the owner's time zone (Settings, default `America/New_York`). It fails closed: calls stop when the next one could pass the cap. Default 20 |
| `JARVIS_LLM_DAILY_BUDGET_USD` | no | `5` | Phase 2 (#49). A daily cap, in the owner's time zone. Optional; default 5. See ADR 0010 |
| `JARVIS_MEMORY_MONTHLY_BUDGET_USD` | no | unset | Phase 13.2 (#662, owner decision D9). Memory extraction's own monthly cap, per owner, in the owner's time zone (N owners can spend N times it). **Unset means no extraction**: it fails closed, so memory spends nothing until a number is set. Extraction also stops when the memory role's spend this month reaches it; the two caps above still apply. D9 sets a temporary $40 a month and $5 a day: set this and `JARVIS_LLM_MONTHLY_BUDGET_USD` to `40` |
| `JARVIS_MODEL_ROUTER`, `JARVIS_MODEL_CEO`, `JARVIS_MODEL_DEPARTMENT`, `JARVIS_MODEL_VERIFIER`, `JARVIS_MODEL_VERIFIER_HIGH_STAKES`, `JARVIS_MODEL_BOARD` (Phase 5), `JARVIS_MODEL_MEMORY` (Phase 13, default `claude-haiku-5-5`) | no | `claude-sonnet-5-5` | Optional per-role model overrides. Defaults are in `packages/agents/src/jarvis_agents/roles.py`. A model missing from the price table stops startup |
| `JARVIS_MAX_TOKENS_ROUTER`, `JARVIS_MAX_TOKENS_CEO`, `JARVIS_MAX_TOKENS_DEPARTMENT`, `JARVIS_MAX_TOKENS_VERIFIER`, `JARVIS_MAX_TOKENS_VERIFIER_HIGH_STAKES`, `JARVIS_MAX_TOKENS_BOARD` | no | `4096` | Optional per-role output caps, 1-32000. Defaults (1024 / 4096 / 4096 / 1536 / 2048 / 1536 for the Board) are in `jarvis_agents/roles.py`. Lower caps mean smaller budget holds |
| `JARVIS_LOG_LEVEL` | no | `INFO` | |
| `JARVIS_SESSION_TTL_HOURS` | no | `168` | Optional |
| `JARVIS_SESSION_IDLE_HOURS` | no | `48` | #17: a session unused this long ends (ADR 0016). Optional |
| `JARVIS_SESSION_KEPT_IDLE_HOURS` | no | `168` | #397: a session the owner chose to keep ("Keep me signed in on this device") may be unused this long; it still ends at its absolute 7-day expiry (ADR 0041). Optional |
| `JARVIS_AUDIT_KEYS` | no (yes once set) | `a1:<key>` | #18: audit-log HMAC keys (ADR 0015). Same format and generator as `JARVIS_ENCRYPTION_KEYS`, a **different** key. Unset: plain SHA-256 entries. Once a keyed entry exists, a process without it can't write audit entries. OWNER_ACTIONS #11 |
| `JARVIS_MIGRATION_DATABASE_URL` | no | the owner-role URL | #18: migrations run as this role; `JARVIS_DATABASE_URL` then names `jarvis_app`, and the app refuses to start if its role could rewrite the audit log. Unset: migrations use `JARVIS_DATABASE_URL`, no check |
| `JARVIS_AUDIT_CHECKPOINT_PATH` | no | `/data/audit/checkpoints.jsonl` | #18: append-only file for signed checkpoints, on a volume. Needs `JARVIS_AUDIT_KEYS` and, on Railway, `RAILWAY_RUN_UID=0` (the entrypoint drops back to the app user) |
| `JARVIS_AUDIT_CHECKPOINT_MINUTES` | no | `60` | #18: how often chains are verified and checkpointed (5-1440) |
| `FORWARDED_ALLOW_IPS` | no | `*` | Lets uvicorn trust Railway's proxy headers. The service is only reachable through Railway's proxy. The auth rate limits don't use this: deployed apps read the client IP from `X-Real-IP`, which Railway's edge overwrites (ADR 0013) |
| `PORT` | no | (set by Railway) | Don't set it yourself |

## Variables (pgvector service)
| Name | Secret | Notes |
|---|---|---|
| `POSTGRES_USER` | no | `jarvis` |
| `POSTGRES_DB` | no | `jarvis` |
| `POSTGRES_PASSWORD` | **yes** | A long random string, different per environment |
| `PGDATA` | no | `/var/lib/postgresql/data/pgdata` (a subfolder of the volume) |

Don't give the pgvector service a public domain. Core reaches it over Railway's private network.

## Repository secrets (GitHub)
None needed now. Staging deploys through Railway's own GitHub integration.

**Deferred with production:** `RAILWAY_PRODUCTION_TOKEN`. When production is set up, this is a Railway **project token** scoped to the `production` environment only (not an account token), stored as a secret of the `production` GitHub environment.

## After merging a phase PR (staging)
1. Staging deploys automatically from `main`. Check `https://<staging-domain>/health` returns `{"status":"ok","worker":"ok"}` and run the checks below. `worker` is `ok` once the job worker has ticked (within 30 s of start), `stale` if it hasn't ticked for 90 s, `off` where jobs are disabled (#95). A stale worker means no briefs, nudges or eval runs: check the logs for "job worker started" and "job tick failed".
2. Tag the merge commit as the phase release (`git tag v0.0.1 && git push origin v0.0.1`). Tags are owner-only. While production is deferred, the tag marks the release, and the `Release` workflow run fails at "Production is not set up yet". That's expected and deploys nothing.

## Setting up production (later phase)
Repeat OWNER_ACTIONS 2b–2d for a `production` environment, using its own pgvector service and new keys. Then add `RAILWAY_PRODUCTION_TOKEN` (production-scoped project token) to the `production` GitHub environment. From then on, a `v*` tag on a `main` commit with green CI deploys to production.

## Checks after a deploy
```
curl -s https://<domain>/health                 # {"status":"ok","worker":"ok"}
curl -s -o /dev/null -w '%{http_code}\n' https://<domain>/auth/me     # 401
curl -s -o /dev/null -w '%{http_code}\n' https://<domain>/docs        # 404
# Reaches the database with a deliberately fake token: must be 401, not 500
# (500 = schema missing, #22)
curl -s -o /dev/null -w '%{http_code}\n' -H 'Authorization: Bearer jvs_invalid' https://<domain>/auth/me  # gitleaks:allow
# Web app (#33): / redirects to /app/; the shell is served with a CSP;
# API paths that share a name with app screens are still 401
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' https://<domain>/    # 307 https://<domain>/app/
curl -s -D - -o /dev/null https://<domain>/app/tasks | grep -i '^content-security-policy'
curl -s -o /dev/null -w '%{http_code}\n' https://<domain>/tasks              # 401
# Recovery routes exist and refuse a made-up code (uniform 401). Don't loop
# this: 5 tries per 15 minutes per address, then 429 (ADR 0013).
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Type: application/json' \
  -d '{"code":"AAAA-AAAA-AAAA-AAAA-AAAA","device_name":"check"}' https://<domain>/auth/recover/options  # 401
```

## Recovery codes (#16, ADR 0013)
- After the first passkey, open Settings → Recovery codes → Create recovery codes (a passkey check), and store the ten codes offline. Each works once.
- Lost every passkey: on the sign-in screen choose "Use a recovery code", enter one code and a device name, and create a new passkey. Every other session is signed out; revoke the lost devices in Settings afterwards.
- Replacing the set cancels every earlier code.

## Weekly spend reconciliation (#63)
The spend cap is only as good as the ledger. Once a week, compare the ledger with what Anthropic counted. The core never holds an Admin API key (it refuses `sk-ant-admin…` keys), so this is done by hand, outside the service.

1. **Export the ledger.** Signed in to the app on staging, open `https://<staging-domain>/llm/usage/daily?from=YYYY-MM-DD&to=YYYY-MM-DD` with your session (for example from the browser's developer console with `fetch` and the Authorization header the app uses), for the last 7 UTC days. At most 92 days per request. It returns, per **UTC** day and model: settled calls, calls charged at their hold (`charged_at_hold`: timeouts and dropped connections, with no token counts), tokens by type and cost in USD. It holds no prompt text.
2. **Open the Console.** Console → Usage, and Console → Cost, for workspace **`jarvis-staging`**, grouped by day and model, for the same UTC days. Usage data can take up to 24 hours to land, so leave out today and yesterday.
3. **Compare per day and per model:** input, cache-write, cache-read and output tokens, and cost.
4. **Tolerance:** the ledger may read **higher** than the Console (calls charged at their hold cost the worst case). It must **never read lower by more than $0.01 per day**. If it does:
   - Open a GitHub issue labelled `blocked` with the day, the model and both figures (no prompt text).
   - Lower `JARVIS_LLM_DAILY_BUDGET_USD` and `JARVIS_LLM_MONTHLY_BUDGET_USD` on staging until it's explained.
5. **One call at a time:** every settled call keeps the provider's request id (`llm_usage.provider_request_id`, `req_…`), so a single call can be found in Console → Logs.

The first reconciliation, after the first live week on staging, is recorded in `docs/phases/phase-02.md` (Results).

A local script that reads the Usage and Cost API with an admin key from your own shell was optional in #63 and isn't built. The Console steps above cover the acceptance criteria. Ask for the script if the weekly check becomes a chore.

## The web app (same origin, ADR 0005)
The image builds the Expo web app in a pinned Node stage, checks the bundle for secrets and environment values (`apps/mobile/scripts/check-bundle.mjs`), and the core serves it at **`/app/`**. `GET /` redirects there. Nothing to configure: `JARVIS_RP_ID` and `JARVIS_ALLOWED_ORIGINS` already name the core's domain, which is now also the app's. Open `https://<domain>/` in a browser and sign in with a passkey (first time: **First-time setup** with the bootstrap token).

## Local equivalent
`compose.yaml` runs the same image, migration step and pgvector image on `127.0.0.1`. See the header of `compose.yaml`.
