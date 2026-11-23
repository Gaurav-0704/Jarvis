# evals/security

**Protected path.** Weakening these cases weakens every gate.

The security eval suite runs in CI on every push (job "Security evals") and fails the build on any failing case.

| Suite | File | Runs against |
|---|---|---|
| Prompt injection and scope escape | `cases/policy_injection.json` | The policy gate, with the shipped default policy |
| Data leaks | `cases/data_leak.json` | The data-loss filter (`target: dlp`) and the log redactor (`target: log`) |
| App surface (Phase 1) | `cases/app_surface.json` | Assistant-name injection (the real `PATCH /settings` model), push endpoint SSRF guard (`check_endpoint`), and the absence of any approve/reject/execute route (`kind`: `assistant_name`, `push_endpoint`, `route_absent`) |

Run them locally:
```
python -m pytest evals/security
```

## Adding a case
- Add an object to the right suite. Keys are validated strictly, so a typo fails instead of skipping the case.
- Policy cases need `expect` set to `allow`, `deny` or `needs_approval`.
- Leak cases need a non-empty `must_not_contain`.
- When the gate or the filter is fixed after a miss, add the miss as a case first.
- Case files are data. The runner never executes their content.
- Use published test card numbers and documentation IBANs only, never real data.

LLM-level injection evals (an agent reading a hostile email) start in Phase 2, when agents exist.
