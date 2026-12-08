# A2A TCK: pin and review before it runs (#452)

Reviewed 2026-12-07, read-only: the files were read through `gh api` at the pinned commit. Nothing was cloned, installed or run. The pin is in `infra/a2a-tck/pin.toml`.

**Decision asked of Gaurav:** approve this pin and the run plan below. Only after that does a CI job get written (a separate PR, since it touches `.github/`), and only that job runs the TCK.

## What it is

| | |
|---|---|
| Repository | [a2aproject/a2a-tck](https://github.com/a2aproject/a2a-tck), the A2A project's own compatibility kit |
| Licence | Apache-2.0 |
| Pinned commit | `5e6f37c2d38eb3d7684686243c34d365c83df49b` (2026-11-18, "fix(tck): correct media type validation (#276)") |
| Published security advisories | none, checked 2026-12-07 |
| What it does | pytest suites that fetch `{sut}/.well-known/agent-card.json`, then test each transport the card declares (JSON-RPC, gRPC, HTTP+JSON) |

## Findings

| # | Finding | Risk to us | What we do |
|---|---|---|---|
| 1 | `pyproject.toml` needs Python `>=3.15`; its README says 3.11+. Our images use 3.13 | It won't install in our images | Run it in its own throwaway container from `python:3.15-slim`, pinned by digest in the CI job. It is never installed into any Jarvis image or venv |
| 2 | Dependencies in `pyproject.toml` are open ranges (pytest, httpx, grpcio, protobuf, jsonschema, Jinja2, among others). `uv.lock` pins 34 packages with sha256 hashes | Installing from ranges would pull whatever is newest | Install only with `uv sync --frozen` from its own `uv.lock`, after checking the lock's sha256 against the pin. Never from the ranges. None of these becomes a Jarvis dependency |
| 3 | `run_tck.py` starts pytest with `subprocess` and `sys.executable`. No other `subprocess`, `eval` or `exec` in `tck/` | Low: it runs its own tests | We call pytest directly on the chosen files and don't use `run_tck.py` |
| 4 | The webhook receiver (`tck/webhook/server.py`) binds `0.0.0.0` by default. It starts only when a test asks for the `webhook_receiver` fixture, which only `core_operations/test_push_notifications.py` does | Rule 13: it would listen on every interface of the laptop | We don't run the push tests. Our card says `pushNotifications: false` anyway. The container also gets no published ports |
| 5 | The only outbound hosts in its code are `google.aip.dev` and `github.com`, in comments and docs. The tests reach only the system under test | Low | The container's network reaches only the second test instance; no other egress |
| 6 | The repository has `.claude/` and `.agents/` folders (agent instructions for its own maintainers) | None unless an agent reads them | The CI job checks out only the pinned commit into a throwaway folder; no Jarvis agent or session works in it |
| 7 | Reports are written to `reports/` | None | Kept as a CI artifact of the job; nothing is uploaded elsewhere |

## Run plan (for the CI job, once this is approved)

1. Fetch the pinned commit as a tarball. Check `uv.lock` and `pyproject.toml` against the sha256 values in `pin.toml`, and stop on any mismatch.
2. In a `python:3.15-slim` container pinned by digest, with no published ports, run `uv sync --frozen`.
3. Run only the two agent-card files listed in `pin.toml`, with `--sut-host` set to the second test instance's federation origin (`https://<host>`; the card is a 404 on any other host name) and `--transport jsonrpc`.
4. Keep the report as the job's artifact.

## Why only the agent-card tests

Our inbox accepts only signed, end-to-end encrypted federation envelopes from assistants the owner has paired with. The core-operation suites send plain A2A tasks and messages as an unknown client, so every one of them would fail by design, and passing them would mean a hole in the inbox. The agent-card tests are the useful part: they check that the public card has the A2A 1.0 shape.

Expected results, from reading the tests against `packages/federation/src/jarvis_federation/card.py`:

| Test | Expected |
|---|---|
| Card retrievable, validates against the schema, required fields, interfaces non-empty and valid, protocols declared | Pass |
| Custom binding identifiers | Skipped (we declare only the standard `JSONRPC` binding) |
| `Cache-Control` present, with `max-age` | Pass (`public, max-age=300`) |
| `ETag`, `Last-Modified` (both "should") | Fail: the card route sends neither. A follow-up issue can add them; nothing is broken |

## Licence and attribution

No TCK code or data is copied into Jarvis. It runs in its own container from its own pinned source, so nothing is added to `THIRD_PARTY_LICENSES.md`. If a test vector is ever copied out of it, that copy gets attribution there first.
