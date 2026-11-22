# Deploying the cloud core (Railway)

Issue #13. The owner's steps are in [OWNER_ACTIONS.md](OWNER_ACTIONS.md) item 2. This page explains the setup and lists every variable **by name only**. Never put values in this repo, in chat, or in logs.

## Topology
| Environment | Deploys from | How |
|---|---|---|
| `staging` | Every push to `main` | Railway GitHub integration on the `Jarvis` service in the `staging` environment |
| `production` | Release tags `v*` only | `.github/workflows/release.yml` runs `railway up` with a production-scoped project token. Production has **no** branch auto-deploy |

Each environment has its own:
- `Jarvis` service (core), built from `services/core/Dockerfile` through `railway.json`
- Postgres with pgvector, as a service running the image `pgvector/pgvector:pg17` with a volume at `/var/lib/postgresql/data`

On every deploy, Railway:
1. builds the image,
2. runs `python -m jarvis_core.migrate` (the pre-deploy command), and
3. switches traffic once `GET /health` returns 200.

If the migration or the health check fails, the old version keeps serving.

## Variables (core service)
| Name | Secret | Example / format | Notes |
|---|---|---|---|
| `JARVIS_ENVIRONMENT` | no | `staging` / `production` | Staging and production refuse to start without the two required secrets below |
| `JARVIS_DATABASE_URL` | **yes** | `postgresql://jarvis:${{pgvector.POSTGRES_PASSWORD}}@${{pgvector.RAILWAY_PRIVATE_DOMAIN}}:5432/jarvis` | Use Railway reference variables so the value is never copied by hand. Required |
| `JARVIS_ENCRYPTION_KEYS` | **yes** | `k1:<key>` | Generate with `python -m jarvis_guardian.crypto generate`. Use **different keys** for staging and production. Required. See [security/encryption.md](security/encryption.md) |
| `JARVIS_RP_ID` | no | `jarvis-staging.up.railway.app` | The app's domain. Passkeys are bound to it |
| `JARVIS_ALLOWED_ORIGINS` | no | `["https://jarvis-staging.up.railway.app"]` | A JSON list of exact origins the app is served from |
| `JARVIS_BOOTSTRAP_TOKEN` | **yes** | A long random string | Only needed to register the first owner. **Delete it after bootstrap** |
| `JARVIS_LOG_LEVEL` | no | `INFO` | |
| `JARVIS_SESSION_TTL_HOURS` | no | `168` | Optional |
| `FORWARDED_ALLOW_IPS` | no | `*` | Lets uvicorn trust Railway's proxy headers. The service is only reachable through Railway's proxy |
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
| Name | Used by | Notes |
|---|---|---|
| `RAILWAY_PRODUCTION_TOKEN` | `release.yml` | A Railway **project token** scoped to the `production` environment only. Not an account token |

## Release (production)
1. Merge the phase PR. Staging deploys automatically. Check that `https://<staging-domain>/health` returns `{"status":"ok"}`.
2. Tag the merge commit: `git tag v0.0.1 && git push origin v0.0.1`. Tags are owner-only.
3. `release.yml` deploys that tag to production. Check `/health` on production.

## Checks after a deploy
```
curl -s https://<domain>/health                 # {"status":"ok"}
curl -s -o /dev/null -w '%{http_code}\n' https://<domain>/auth/me     # 401
curl -s -o /dev/null -w '%{http_code}\n' https://<domain>/docs        # 404
```

## Local equivalent
`compose.yaml` runs the same image, migration step and pgvector image on `127.0.0.1`. See the header of `compose.yaml`.
