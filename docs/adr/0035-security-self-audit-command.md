# ADR 0035: Security self-audit command

Status: proposed in the Phase 6 slice 1 PR `phase-06/slice-1-self-audit` (2026-12-04), for the owner's review. Issue #140. Master brief section 10 item 6 ("security self-audit command") and section 3 (OpenClaw row: "security self-audit command").

## Context
The security controls built in Phases 0-3 depend on configuration the owner sets by hand: keyrings, the split database URLs, the checkpoint volume, origins, push. Each is checked at startup only where a wrong value would break the app; many weaker states (unkeyed audit hashes, the app connecting as the database owner, no checkpoints, a leftover bootstrap token) start fine and stay silent. There was no single way to ask "is this instance configured safely?" ADR 0017 also moves v1.0 onto the user's laptop, where nobody but the user will look.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **A command, `python -m jarvis_core.selfaudit [--json] [--url URL] [--no-probe]`**, run inside the deployed container (`railway ssh` on staging; `docker compose exec` on a laptop host) | An HTTP endpoint; a CI job | A command needs no new route (rule 13) and can be run on a broken instance. The security report (slice 2, #146) will show the same checks in the app |
| 2 | **Four groups:** configuration (settings and environment), database (schema, app role, append-only triggers, audit chains, bootstrap token, lockout risk), the policy gate (canaries), exposure (an HTTP probe of the running server) | Configuration only | Configuration alone can't see a dropped trigger, a broken chain or a route mounted without auth |
| 3 | **Four statuses: pass, warn, fail, skip.** Fail = a control is off or broken; warn = recommended hardening missing (or required only after an owner step, as in ADR 0015's table); skip = could not check, with the reason. **Exit 1 on any fail.** An unreachable server or database is `skip`, never `pass` | Pass/fail only | A skipped check must not read as a pass. Warn keeps the owner's open steps visible without failing every run before they're done |
| 4 | **Read-only.** The database checks run in one `SET TRANSACTION READ ONLY` transaction that is rolled back; the audit-chain check is the hourly job's `check_owner` without its marker, checkpoint and alert writes. The probe sends no token | Reusing `audit_checkpoint.run` | The self-audit must be safe to run on an instance under investigation, and must not write an activity record (rule 5: the record of what happened stays the job's) |
| 5 | **No secrets, text or owner ids in the output.** Reasons and fixes are fixed strings in code, built only from counts, fixed problem codes and route templates. Secrets are reported as set, unset or malformed. The rendered output is also masked with every secret value of the settings | Printing values "for debugging" | The output gets pasted into chats and issues |
| 6 | **Policy gate canaries include allowed actions** (an agent proposal, also with untrusted input) as well as denials (unknown action, payment, purchase, bank transfer, agent execute, agent settings change, kill switch) and an outbound action that must need approval | Denials only | A deny-everything policy is safe but broken; it is reported rather than passed |
| 7 | **The probe's route list comes from the same routers as the app** (`jarvis_core.app.include_api_routers` / `api_routes`), so a new route is probed without editing the self-audit; a test checks the list equals the real app's | A hand-kept list | A hand-kept list goes stale |
| 8 | **The probe accepts http(s) URLs only**, uses only scheme and host of what it's given, ignores `HTTP(S)_PROXY` (it never goes through a proxy, so it can't send the proxy's credentials anywhere), never follows redirects, times out after 5 s per request | Any URL | It's an operator command, but it shouldn't become a way to make the container fetch other things |

## What it does not check
- **Deployed origins** must also be on `JARVIS_RP_ID`'s domain and not loopback (#172, 2026-12-05; evals `deployed-loopback-origin`, `deployed-loopback-rp-id`, `deployed-origin-off-domain`).
- The listening address and host firewall (a laptop host's public ports): seen from inside the container, the server's own socket says nothing about the host. Phase 4 (laptop host, relay) is where that check belongs.
- Railway project settings, 2FA, who has access to the environment.
- Dependency vulnerabilities (CI's `pip-audit` and `npm audit` do that) and signed config (not built).
- Google OAuth scopes (rule 3): the integration is Track A's and not merged.
- Anything about other owners' data beyond counts.
- Routes the running server has that the command's own code doesn't: the route list is built from the command's copy of the routers (a test keeps it equal to `create_app`'s), so run the command from the same image as the server.
- ~~What the trigger function does~~: **checked since #171** (2026-12-05). The append-only check also confirms each trigger calls `audit_log_append_only` and that its body is still migration 0001's (whitespace aside); a body replaced with `RETURN NEW` fails (eval `trigger-function-replaced`).

## Side effects of the probe
The probe sends each non-public route its own method with a placeholder id and no session. `GET` goes with no headers. `POST`, `PUT`, `PATCH` and `DELETE` go with **no body** and a content type no route accepts (`application/x-jarvis-probe`). A protected route answers 401 before running anything. If a route is open by mistake (the failure the probe exists to find), a route that takes a body fails validation (422) instead of running. Any answer other than 401 is still reported as `fail`. A test shows this, with a control where the same route runs when sent the JSON it expects. An open route that takes no body (a `DELETE` by id, say) would still run, against a placeholder id that matches nothing. So the command is fully read-only only on a correctly protected server; `--no-probe` turns the probe off.

## Consequences
- `jarvis_core.app` gains `include_api_routers` and `api_routes`; `create_app` mounts the same routers through it (no behaviour change).
- Evals: `evals/security/cases/self_audit.json` (44 cases plus the well-formedness check, every check attacked at least once, each case with a control), and switch-it-off runs per group (config, database, gate, probe, mask) in the slice 1 PR. The smoke test runs the command against the live core and fails on any `fail`, on a skipped database or probe check, or on a secret in its output.
- OWASP mapping (rows written in slice 2, which owns `docs/security/`): Agentic ASI03 Identity and Privilege Abuse (the app's database role, session lifetimes), ASI10 Rogue Agents (the activity log's integrity), LLM02 Sensitive Information Disclosure (no secrets in output); evals as above.

## Update (#185, 2026-12-06)
- **What changed:** the HTTP probe no longer builds its own `urllib` opener. It uses the egress allowlist's `self` purpose (`jarvis_guardian.egress.probing_self`), which allows exactly the probed origin (scheme, host and port).
- **Its rules:** http and a private or loopback address are allowed for that origin only. Cloud metadata, multicast and unspecified addresses are refused. Redirects are refused and environment proxies ignored, as for every purpose.
- **The exception it replaces:** the probe is no longer an exception in `tests/repo/test_egress_boundary.py` or `test_no_fetch.py`.

## Update (#449, 2026-12-07): compared with OpenClaw's audit-check catalogue
OpenClaw's `security audit` documents about 140 check ids (its docs `security/audit-checks.md`, `hardened-baseline.md` and `exposure-runbook.md`, read at commit `dcffb42`, MIT). We compared them family by family. Only the ideas were taken; no code or text was copied, so there's no `THIRD_PARTY_LICENSES.md` entry.

**Taken: three new configuration checks** (evals in `self_audit.json`, each with a control; it now holds 66 cases):

| New check | OpenClaw's check | What it reports |
|---|---|---|
| `config.client_ip` | `gateway.real_ip_fallback_enabled`, `gateway.trusted_proxies_missing`, `gateway.trusted_proxy_no_allowlist` | **fail** when the app takes the client address from the socket but uvicorn's `FORWARDED_ALLOW_IPS` includes `*` or a network holding every address such as `0.0.0.0/0` (anyone can then set the address the rate limits and the Guardian see by sending `X-Forwarded-For`); **warn** when it trusts any wider network (`10.0.0.0/8`, a tailnet `/10`: clients inside it can do the same; `JARVIS_TRUSTED_PROXIES` already refuses networks); **warn** when a client-IP header is trusted off Railway, where nothing is known to set it |
| `config.secrets` | `gateway.token_placeholder_value`, `gateway.password_placeholder_value`, `gateway.token_too_short`, `gateway.password_too_short` | **fail** on a deployed instance (and **warn** on a local one) when a secret is a placeholder (`change-me`, `changeme`, `example`, `null`, `secret`, a bracketed blank like `<your token>`, and similar), including the database URLs' passwords, and a default database password (`postgres`, `jarvis`, `password`, `admin`, `root`); **warn** when a token the owner chooses (bootstrap, redactor, app role password) is under 24 characters, or a database password under 16 |
| `config.key_reuse` | `hooks.token_reuse_gateway_token` | **fail** when one key is in two of the encryption, name-hash and audit keyrings, or when two secrets have the same value. Only variable names are printed |

**Already covered:** allowed origins and wildcards (`gateway.control_ui.allowed_origins_*`: `config.origins`); auth on every route, loopback included (`gateway.bind_no_auth`, `gateway.loopback_no_auth`, `gateway.http.no_auth`: the HTTP probe, rule 13); auth rate limits (`gateway.auth_no_rate_limit`: always on, not configurable); the probe itself (`gateway.probe_failed`: a skipped probe is `skip`, never `pass`); secrets in config files (`config.secrets.*_in_config`: Jarvis reads secrets from the environment only, and the output is masked); dependency patches and pinned installs (`runtime.node_security_patch`, `*.installs_unpinned_npm_specs`, `*.installs_missing_integrity`: CI's `pip-audit`, `npm audit` and hash-locked installs).

**Not applicable by design:**
- Plugins, skills, hooks and their installs (`plugins.*`, `skills.*`, `hooks.*`): rule 12, there are none.
- Exec, sandbox and tool policies (`tools.*`, `sandbox.*`, `agents.defaults.sandbox.*`, `gateway.tools.*`, `gateway.nodes.*`, `security.exposure.*`): agents have no execute tools, only proposals (rule 1); the policy-gate canaries check that.
- Chat channels and their allowlists (`channels.*`), mDNS discovery, Tailscale serve and funnel (`discovery.*`, `gateway.tailscale*`), the browser relay and CDP (`browser.*`): none of these exist.
- File permissions on a state directory, config, credentials and logs (`fs.*`): the server keeps no state on disk besides the audit checkpoints, which hold no secret, and runs in a container whose files only it reads. `fs.synced_dir` (state in a cloud-synced folder) was considered and dropped: from inside the container the host path can't be seen.
- Session key overrides and cross-agent session access (`gateway.http.session_key_override_enabled`, `hooks.request_session_key*`, `security.trust_model.*`): sessions are device-bound and owner-scoped (rule 10); nothing lets a request pick a session.
- Audit suppressions (`security.audit.suppressions*`): the self-audit has none to suppress.
- Small models with tools (`models.small_params`): models are chosen per role by config (ADR 0007), and agents have no action tools.
