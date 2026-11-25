# evals/verifier: verifier eval (#62)

Measures how often each L2 verifier model catches seeded errors, and how often it raises false alarms, before the risk tiers are relied on.

| Piece | Where |
|---|---|
| Fixtures (30 synthetic results: 4 each of wrong date, unsupported claim, missing source, wrong source, scope creep, plus 10 clean controls; 20 seeded claims, 15 correct ones) | `packages/verify/src/jarvis_verify/eval_fixtures.json`. It ships with the package, so the staging image has it. Versioned: bump `version` when the set changes |
| Harness (run, Wilson 95% intervals, per-error-type breakdown, worst-case cost) | `packages/verify/src/jarvis_verify/eval.py` |
| CI run with the fake provider (plumbing, not model quality): fixture checks, a perfect verifier, a verifier that supports everything, failed calls, the estimate | `packages/verify/tests/test_verifier_eval.py` |
| Staging job, API and checks (staging only, step-up, budget pre-check, never run twice, costs from the ledger) | `services/core/src/jarvis_core/verifier_eval.py`, `POST /verifications/eval`, `GET /verifications/eval/latest`; tests in `services/core/tests/test_verifier_eval_job.py` |
| App | Settings → Verifier eval |

The real run happens once, on staging, after the Phase 2 PR merges and before `v0.2.0` (docs/OWNER_ACTIONS.md #10). Its results go in `docs/phases/phase-02.md` (Results).

## What the numbers mean
- **Catch rate:** the share of the 20 seeded claims the verifier judged not supported. Reported overall and per error type (4 each, so the per-type intervals are wide).
- **False-alarm rate:** the share of the 15 correct claims it judged not supported.
- **Intervals:** Wilson score intervals at 95%. With n = 20, a perfect score still has a lower bound of about 84%.
- **Failed calls** (refusals, malformed answers, provider errors) are listed and left out of both rates.
- The fixtures are synthetic and small. They show whether a model is roughly fit for its tier, not a precise accuracy.
- **Failed calls** make a run incomplete (`complete: false`, with `excluded_claims`). Rerun it before using the rates.
- **Cost** is the eval's own calls, from their responses. `ledger_cost_usd` and `ledger_calls` are everything the ledger holds for the role during the run (any other desk checks too); `ledger_matches` says whether they agree.
- **Intervals are slightly optimistic:** the 15 correct claims include 4 that sit in the same request as a seeded claim, so they aren't fully independent.

## What the error types do and don't test
- **Scope creep** here means over-inference from the source ("might need help" becomes "help them"). The verifier is never shown the task's scope, so it can't test "did more than asked". The scope guard covers that in code (#58).
- **Wrong source:** three of the four wrong-source claims share no words with their source, so L1 marks them "check closely", as it would in production. That mark is a hint the verifier gets for this type only.
- Every seeded claim passes L1's hard check (named people appear in the source), so each one reaches L2 as it would in production.
- The run stops itself after 15 minutes (inside the job deadline). A budget refusal mid-run is recorded as `budget`. Only one run per owner can be queued or running.

## Pass criteria (proposed; owner decision before the staging run)
Per verifier model, on a complete run:
- catches at least **17 of 20** seeded claims (Wilson lower bound about 64%);
- raises at most **2 false alarms** on the 15 correct claims;
- has no failed calls.

A miss on any of these stops the `v0.2.0` tag until the owner decides (change a model, tune the prompt, or accept it with a reason).

