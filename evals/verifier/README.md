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
