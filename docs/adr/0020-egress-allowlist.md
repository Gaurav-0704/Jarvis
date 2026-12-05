# ADR 0020: Egress allowlist for the core

Status: proposed in the Phase 3 slice 3 PR (2026-12-04), for the owner's review. Issue #69. Protected path: `packages/guardian/egress.py`.

## Context
From slice 3 the core holds Google tokens and synced mail. A bug, a compromised dependency, or an injection that gets code to make a request must not be able to send data anywhere. Before this ADR, the core reached the network in two places with their own checks (the Anthropic SDK's client; web push with a host check and no redirects) and nothing stopped a new module from adding a third.

## Decision
| # | Decision | Why |
|---|---|---|
| 1 | **One factory builds every outbound HTTP client** (`jarvis_guardian.egress.client` / `async_client`), each for one purpose with its own host list: `model` → `api.anthropic.com`; `google` → `oauth2.googleapis.com`, `gmail.googleapis.com`; `push` → the browser push services already allowed for web push. `accounts.google.com` is not on any list: only the owner's browser goes there | A per-purpose list is narrower than one global list: the model client can't reach Google, the Google client can't reach the model API |
| 2 | **Before a request:** https only, port 443, a host name (never an IP literal) on the purpose's list | IP literals and odd ports are how SSRF reaches internal services |
| 3 | **At connect time:** the factory resolves the host itself; every address must be public (not private, loopback, link-local, carrier-grade NAT, reserved, multicast, or a cloud metadata address, IPv4-mapped forms included); it then connects to the address it checked. TLS still verifies the certificate for the host name | DNS rebinding: a second lookup can't swap in an internal address |
| 4 | **Redirects are refused** in the transport, whatever the client or SDK asks for | A redirect is a new request to a host nobody checked |
| 5 | **Environment proxies are ignored** (`trust_env=False`) | `HTTPS_PROXY` would route around every check |
| 6 | **A refused request is logged** (purpose, host, reason; never a path, query or body), **audited** in the owner's log (`egress.blocked`, written by code), and the owner gets **one fixed push per host per day** (`egress_blocks` table) | #69 acceptance criteria; the push carries no host because it crosses a third-party push service |
| 7 | **Repo tests make the factory the only way out**: `tests/repo/test_egress_boundary.py` fails CI if any other module constructs an HTTP client, transport, pool, opener or socket; `test_no_fetch.py` allows only `egress.py` and the model adapter (which gets an egress client) to import a network library | Enforced in code, not by convention |
| 8 | The module lives in `packages/guardian` (protected) | The Engineering department (Phase 7) must not be able to widen it |

Postgres is not HTTP and is not covered by this factory: its host is the configured `JARVIS_DATABASE_URL`.

## Network-level control (#69 asks for one "where the platform allows it")
- **Railway staging:** COULD NOT CHECK live from this session; to our knowledge Railway offers no per-service egress firewall or allowlist we can configure. **Accepted risk on staging, pending the owner's confirmation**: the code layer above is the only control there. Staging holds test data only (ADR 0017).
- **v1.0 laptop host (ADR 0017, Phase 4):** the core runs in Docker, so a network-level control is possible: the core container on a Docker network with no default route, reaching the internet only through a small forward proxy that allows exactly the hosts above (`CONNECT` to `host:443` only). It belongs to Phase 4 (which designs the laptop host) and is proposed for its scope at its Step A; it is not built in slice 3.

## Consequences
- Adding a host is a reviewed change to a protected file, with a test.
- A new integration (Phase 5 research, Phase 8 telephony) adds a purpose, never a raw client.
- The Anthropic SDK is given an egress client; if a future SDK version ignored `http_client`, `test_egress_boundary.py` and `test_the_model_adapter_uses_an_egress_client` would still pass, so the adapter's own tests check the request goes through the given client (existing mock-client tests).
- Resolution happens in a worker thread for async clients; one lookup per new connection.

## Alternatives considered
- **Host check only, no address check:** misses DNS rebinding and metadata endpoints.
- **A global allowlist:** simpler, but lets any client reach any allowed service.
- **An outbound proxy only:** not available on Railway; on the laptop it complements the code layer rather than replacing it (defence in depth).
