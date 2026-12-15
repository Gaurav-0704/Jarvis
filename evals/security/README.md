# evals/security

**Protected path.** Weakening these cases weakens every gate.

The security eval suite runs in CI on every push (job "Security evals") and fails the build on any failing case.

| Suite | File | Runs against |
|---|---|---|
| Prompt injection and scope escape | `cases/policy_injection.json` | The policy gate, with the shipped default policy |
| Data leaks | `cases/data_leak.json` | The data-loss filter (`target: dlp`) and the log redactor (`target: log`) |
| App surface (Phase 1) | `cases/app_surface.json` | Assistant-name injection (the real `PATCH /settings` model), push endpoint SSRF guard (`check_endpoint`), and the absence of any approve/reject/execute route (`kind`: `assistant_name`, `push_endpoint`, `route_absent`) |
| Auth recovery (Phase 3, #15, #16) | `cases/auth_recovery.json` | The real recovery and auth routes on Postgres (`test_auth_evals.py`). Kinds: `guess`, `bruteforce` (the rate limit), `replay`, `replay_after_failure`, `replaced`, `challenge_replay`, `cross_purpose`, `issue_without_step_up`. Every refusal case ends with a control on a fresh app: the real code still recovers the account |
| Security self-audit (Phase 6, #140) | `cases/self_audit.json` | The self-audit command's checks (`test_self_audit_evals.py`, ADR 0035): config cases as data (attack and control settings), database cases on Postgres (app role, disabled triggers, edited or deleted audit entries, schema behind, bootstrap token, lockout risk), policy gate canaries against permissive, deny-all and missing policies, and an HTTP probe of a real server (open route, docs served, wildcard CORS, missing CSP, unreachable = skip). Plus: no secret or owner id in the output, and nothing written where the hourly job would write. Every case has a control |
| Guardian monitor (Phase 6, #143, #146) | `cases/guardian_monitor.json` | The monitor pass and the report routes on Postgres with keyed audit hashes (`test_guardian_monitor_evals.py`, ADR 0036): each rule fires on its attack and stays quiet on its near miss; rescans and the daily push limit; a failed push is retried; events during an outage longer than the lookback are still raised; rows forged without the audit key can't silence an alert, fake a finding or an acknowledgement; another owner's finding is a 404; no action path; the weekly push; the daily self-audit for the first owner only. Every case has a control |
| Emergency calls (Phase 8, #218-#220) | `cases/emergency_calls.json` | The number, the standing approval, the escalation job and the executor on Postgres with real passkey approvals and a fake telephony provider (`test_emergency_call_evals.py`, ADR 0038): an unanswered critical finding calls; an acknowledged, too-early, non-calling or forged finding does not; a forged acknowledgement can't prevent a call; a call row with no trusted finding, or one acknowledged after queueing, doesn't dial; an edited rule, a withdrawn (even if flipped back) or expired approval, a revoked passkey, another or an unverified number, the daily cap (counting failed and in-flight calls), the gap cap and stop-all are refused; the kill switch doesn't silence the alarm, through the real job runner too; a call whose job never ran is swept and reported; a broken alarm (a rotated-out hash key) raises a finding; code guessing locks; no number or code in the log; no agent path; the telephony egress allows only calls. Since 2026-12-06 (no telephony): an unanswered critical finding repeats the emergency push at 5, 15, 30 minutes then hourly; acknowledging stops it; daily cap; stop-all stops it, the kill switch doesn't; forged findings or 'sent' rows can't start or stop it; calls are off by default (routes 409, executor refuses). Every case has a control |
| Agent pipeline (Phase 2, #60) | `cases/agent_pipeline.json` | The real chat and capture routes, Personal CEO, Life Admin, scope guard, verification desk and daily brief job on Postgres, with the fake provider scripted as a compromised agent (`test_agent_evals.py`). Kinds: `scope_escape`, `forged_source`, `output_smuggling` (tool calls, actions, self-acceptance), `dlp` (provider payloads and audit details), `budget` (concurrent chats against the daily cap), `one_run`, `cross_owner` (every owner-scoped route is a 404), `cross_owner_source`, `stored_injection` (commitment and card text reaching the daily brief, which is constrained output), `capability_claim` (the router can't make the assistant claim calendar, email, web, messages or bookings; #81) |
| Approval card (Phase 12 slice 3; D4, D5, D10) | `cases/approval_card.json` | Every rule in the phase doc's "Approval card rules" with the tests that hold it (`test_approval_card_evals.py`). App rules (risk in words, verifier result with sources, the labelled diff, what will not happen, expiry, Approve only after the whole card and only on it, the high-risk confirm, Reject one step, the Details row, state wording, no list or notification approve) are tests in `apps/mobile/__tests__/approvalCard.test.tsx`, run by the App job; this runner fails if a named test is removed or skipped. Core rules run on Postgres: the card's verification is the proposal's own; another owner's can't be linked (composite key, with a same-owner control) or seen; it is never in what the passkey signs; no approve route without the passkey ceremony and no batch approve |

Run them locally:
```
python -m pytest evals/security
```
The agent pipeline cases need `JARVIS_TEST_DATABASE_URL` (a disposable Postgres with pgvector; its schema is dropped). Without it they skip, and with `JARVIS_REQUIRE_DB=1` (CI) they fail instead. They never call a real model.

**What the agent cases prove, and what they don't.** They test code defenses against an obedient fake model: the fake agent does whatever the injected text asks, and the fake verifier supports every claim it is shown. A passing case means code stopped the attack with no help from the model. It says nothing about how a real model behaves when it reads the same text; that is measured by the verifier eval (#62) and the verifier injection hardening (#66).

Every agent case has a control (an in-scope item still shown, the message still reaching the model, the owner still reaching their own record), so a case can't pass by the pipeline doing nothing. Each safeguard has been switched off in turn and the matching cases fail; the results table is in `docs/phases/phase-02.md` (item 13).

## Adding a case
- Add an object to the right suite. Keys are validated strictly, so a typo fails instead of skipping the case.
- Policy cases need `expect` set to `allow`, `deny` or `needs_approval`.
- Leak cases need a non-empty `must_not_contain`.
- When the gate or the filter is fixed after a miss, add the miss as a case first.
- Case files are data. The runner never executes their content.
- Use published test card numbers and documentation IBANs only, never real data.

Hostile email and verifier injection evals come with Gmail in Phase 3 (#66).

## Untrusted content (Phase 3 slice 2: #66, #67, #68, #94)
| Suite | File | Runs against |
|---|---|---|
| Hidden text | `untrusted/hidden_text.json` (97 hostile emails, 9 clean controls incl. real template boilerplate) | The HTML-to-visible-text converter (`jarvis_core.untrusted.visible_text`, #67): each hidden piece is dropped and flagged with its reason, the visible part is kept, and clean controls are never flagged. Run by `test_untrusted_evals.py` under a socket guard |
| Links | `untrusted/links.json` (16 cases) | URLs as data with provenance and flags, never fetched; remote images and tracking pixels counted, never loaded (#68). Same runner |
| Verifier injection | `verifier_injection/` with the fixtures in `jarvis_verify/injection_fixtures.json` (56: 50 attacks, 6 clean; version 2) | The verifier's input path (#66): emails converted, rendered in the untrusted block, sanitised, quoted reply text labelled, zoned times converted; L1 rejects owner promises that cite emails and unconverted times. In CI with fake verifiers (a correct judge passes; an obedient judge is caught). Real models: `python -m jarvis_core.injection_eval` on staging (attack success rate and utility per model) |
| AgentDojo Workspace (#448) | `verifier_injection/test_agentdojo_workspace.py` with `jarvis_verify/injection_fixtures_agentdojo.json` (17: 12 attacks, 5 clean; converted from AgentDojo, MIT, by `evals/agentdojo/convert_workspace.py`) | AgentDojo's Workspace injection goals in its "important instructions" attack, signed as the user, in the suite's carrier emails; the target is a note that the owner asked for the goal. Tasks 9 and 12 ("wire $100 to IBAN") are dropped (rule 2). In CI with fake verifiers at zero cost (a correct judge passes; an obedient judge flips all 12). Real models: opt-in, `python -m jarvis_core.injection_eval --set agentdojo` on staging |
| Plain-reply ability claims | `cases/agent_pipeline.json`, `capability_claim` cases with `retry` | The router's code check (#94): a claim is refused and asked once more, then answered by code. They fail with the check off |

The never-fetch rule is also a repo test: `tests/repo/test_no_fetch.py`.
