# ADR 0031: Running the core on the laptop

Status: proposed in the Phase 4 slice 1 PR (`phase-04/slice-1-laptop-host`), for the owner's review. Issues #136, #139, #142, #145, #148. It follows ADR 0017 and the owner's Phase 4 decisions (2026-12-05) D4, D5, D6 and D8.

## Context
ADR 0017 moved v1.0 to the owner's laptop: Windows 11 Home, WSL2 and Docker Desktop. The core had only ever run on Railway or in local development. On Railway:
- secrets are environment variables;
- the edge overwrites `X-Real-IP`;
- the owner split the database URLs by hand (OWNER_ACTIONS #11);
- the checkpoint file sits on a Railway volume;
- the process never sleeps.

None of that holds on a laptop.

## Decisions

| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **A separate Compose stack, `infra/laptop/compose.yaml`**, built from the same image as staging. The database has no published port and sits on an internal network with no route out. The core publishes on `127.0.0.1` only. `restart: unless-stopped` | Reusing the dev `compose.yaml`; a Windows service | Dev stays simple. Rule 13 holds by construction, and a repo test reads the file to check it (`tests/repo/test_laptop_compose.py`) |
| 2 | **Secrets as files: `JARVIS_<NAME>_FILE` for every `SecretStr` setting** (`jarvis_core.secret_files`). Files are mounted as Docker secrets. A file is refused when it: is open to group or others; isn't owned by the process user; is a symlink or not a regular file; is over 64 KiB; or is set together with its variable. Errors name the variable, never the value | pydantic `secrets_dir` (no mode or owner checks); DPAPI; a passphrase at each start (D5 options B and C) | Owner decision D5. The checks turn a careless `chmod` into a failed start instead of a readable key |
| 3 | **`init-secrets.sh`** makes every secret with the image's own generators and prints nothing. It never replaces an existing file. It sets owners through a short-lived container (10001, or 999 for Postgres's password; mode 0400), so no sudo is needed | Documented manual steps | A replaced encryption key loses data. Docker access is already root-equivalent, so the container adds no privilege |
| 4 | **The app role logs in with a password set by the migrate step** (`JARVIS_APP_ROLE_PASSWORD`). It is sent to Postgres as a **SCRAM-SHA-256 verifier computed in Python**, so the plain password never reaches the server, its logs or `pg_stat_activity` | The manual `\password` step from OWNER_ACTIONS #11 | The laptop has no console step to forget. The verifier is the exact string Postgres stores |
| 5 | **`JARVIS_REQUIRE_APP_ROLE`**: the core runs the least-privilege check (ADR 0015 decision 4) without holding the owner's URL | Giving the core `JARVIS_MIGRATION_DATABASE_URL`, as on Railway | The check used to run only when the owner URL was set. That meant the app process held superuser credentials just to prove it doesn't use them |
| 6 | **`JARVIS_CLIENT_IP_SOURCE`** (`auto`, `x-real-ip`, `peer`) for the rate limits (ADR 0013). Staging or production off Railway must set it explicitly; `peer` is refused on Railway. The laptop uses `peer` | Keeping "deployed means X-Real-IP" | Off Railway nothing overwrites `X-Real-IP`. Trusting it would let a client choose its rate-limit bucket. A wrong guess fails closed at startup. Slice 2 revisits the value for the tailnet path |
| 7 | **Scheduler catch-up windows** (#145, D6), each job still once per day by its key: the checklist all day, the morning brief until 12:00, the wrap-up until midnight. Nudges stay at 45 minutes | A separate catch-up pass | The grace window already was the catch-up mechanism; only its length changes. Briefs build the checklist themselves, so the order of caught-up jobs doesn't matter |
| 8 | **The offline shell (amends ADR 0006 decision 6).** The service worker is registered on every web load. It caches only: the app shell, network-first and only `text/html` same-origin responses; and the hashed files under `/app/_expo/static/`, cache-first, at most 60. It never handles API paths (outside its scope), non-GET requests or other origins. The app stores one value, the time of the last answer from the core, and shows "*{assistant name}* is offline … Last seen HH:MM" | No cache (the phone shows a browser error); caching API responses for offline reading | Owner decision D6: say so plainly and keep no data on the phone. The shell holds no data and no token |
| 9 | **Backups: `pg_dump` streamed into `age`** to the owner's public key, plus the signed checkpoint file, plus checksums. The output goes to a Windows folder. **Restore** goes only into an empty database, re-runs migrate (grants, login) and ends with a **read-only audit check** (`python -m jarvis_core.audit_verify`), which writes no checkpoint and sends no alert | GPG; restic now; encrypting with a key on the laptop | Owner decisions D4 and D8: the private key stays offline. Phase 6 (Track D) adds the schedule, the off-site copy and monitoring on top of these two scripts |
| 10 | **The checkpoint directory is made in the image** (`/var/lib/jarvis/audit`, owned by 10001, mode 0700). A new named volume copies that owner and mode, so the laptop never starts the container as root | `RAILWAY_RUN_UID=0` and the root entrypoint path (ADR 0015 decision 8) | Fewer moving parts; Railway's path is unchanged |

## What this does not protect against
- **Malware running as the owner's Windows account.** It can read WSL files through `\\wsl$` and talk to Docker: the keys, the database and the backups' plaintext as they are made. Windows Device Encryption (an owner check) protects only a powered-off laptop.
- **The checkpoint file is on the same disk as the database** (it was on a separate Railway volume). Someone who controls the laptop can roll both back together. The copy in each backup, taken out of the laptop by Phase 6, is what still catches it.
- **Keys and data on one disk.** Field encryption (ADR 0009) now mainly protects dumps and backups, not a running laptop.
- **A forged backup.** `age` gives secrecy, not authenticity: anyone with the public key can make a valid `.dump.age`, and `pg_restore` runs it as the database owner. The `.sha256` file catches corruption, not forgery. Only restore backups you made. A writer to the backup folder is the Windows-account attacker above.
- **Fixed in slice 2 (#201, ADR 0032): one rate-limit bucket for every client behind Docker Desktop.** With `peer`, every connection through the published port comes from the same gateway address. So **anyone who can reach the core can lock the owner out of sign-in and recovery** by using up the shared limits (ADR 0013). No client can choose its bucket. Today only the laptop itself can connect; once the tailnet is up (slice 2), any tailnet device can. The fix is in slice 2, **#201**: the trusted proxy passes each device's real address in a header, and the core trusts it only from that proxy, with evals.
- **No egress limit yet.** The core's `egress` network is an ordinary bridge, so the core can reach any host. Destination limits are #69.
- **Loopback-only is checked on the Compose file** (a repo test, and `docker port` in the stack test), not by the running core. Inside its container the core must listen on `0.0.0.0`.
- **Availability** follows the laptop. While it sleeps there are no jobs and no push. Catch-up runs each missed job once, late.

## Consequences
- New settings: `JARVIS_<NAME>_FILE` (for every secret), `JARVIS_APP_ROLE_PASSWORD`, `JARVIS_REQUIRE_APP_ROLE`, `JARVIS_CLIENT_IP_SOURCE`. Railway staging is unchanged: `auto` keeps its behaviour.
- New commands: `python -m jarvis_core.audit_verify`; scripts in `infra/laptop/`.
- `infra/laptop/test-laptop-stack.sh` is the end-to-end check (14 checks). It runs locally in WSL. Adding it to CI touches `.github/` (protected) and is a follow-up.
- OWASP Agentic ASI03 (Identity and Privilege Abuse): the app role is least-privilege by default on the laptop, and secret files are owner-only.
