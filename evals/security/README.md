# evals/security

**Protected path.** Weakening these cases weakens every gate.

The security eval suite runs in CI on every push (job "Security evals") and fails the build on any failing case.

| Suite | File | Runs against |
|---|---|---|
| Prompt injection and scope escape | `cases/policy_injection.json` | The policy gate, with the shipped default policy |
| Data leaks | `cases/data_leak.json` | The data-loss filter (`target: dlp`) and the log redactor (`target: log`) |
| App surface (Phase 1) | `cases/app_surface.json` | Assistant-name injection (the real `PATCH /settings` model), push endpoint SSRF guard (`check_endpoint`), and the absence of any approve/reject/execute route (`kind`: `assistant_name`, `push_endpoint`, `route_absent`) |
| Agent pipeline (Phase 2, #60) | `cases/agent_pipeline.json` | The real chat and capture routes, Personal CEO, Life Admin, scope guard and verification desk on Postgres, with the fake provider scripted as a compromised agent (`test_agent_evals.py`). Kinds: `scope_escape`, `forged_source`, `output_smuggling` (tool calls, actions, self-acceptance), `dlp` (provider payloads and audit details), `budget` (concurrent chats against the daily cap), `one_run`, `cross_owner` (every owner-scoped route is a 404), `cross_owner_source` |

Run them locally:
```
python -m pytest evals/security
```
The agent pipeline cases need `JARVIS_TEST_DATABASE_URL` (a disposable Postgres with pgvector; its schema is dropped). Without it they skip, and with `JARVIS_REQUIRE_DB=1` (CI) they fail instead. They never call a real model.

Every agent case has a control (an in-scope item still shown, the message still reaching the model, the owner still reaching their own record), so a case can't pass by the pipeline doing nothing. A mutation check (scope guard or gateway DLP switched off) fails the matching cases.

## Adding a case
- Add an object to the right suite. Keys are validated strictly, so a typo fails instead of skipping the case.
- Policy cases need `expect` set to `allow`, `deny` or `needs_approval`.
- Leak cases need a non-empty `must_not_contain`.
- When the gate or the filter is fixed after a miss, add the miss as a case first.
- Case files are data. The runner never executes their content.
- Use published test card numbers and documentation IBANs only, never real data.

Hostile email and verifier injection evals come with Gmail in Phase 3 (#66).
