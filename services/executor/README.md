# services/executor

**Protected path** (CLAUDE.md rule 11). This is the only component that runs actions that leave the system: Gmail drafts (never sent) and events on the assistant's own calendar. Design: `docs/adr/0022-executor-and-signed-approvals.md`.

Before every action it checks, in one locked transaction with no network call:
- The approval is `approved`, unexpired and not already run.
- **The owner's passkey signature over the exact payload verifies again** (`verify.py`). An edited payload, a revoked device or a forged assertion are refused.
- Stop-all outbound is off. The kill switch is off, except for kinds marked `owner_alarm` (Phase 8).
- The data-loss filter finds nothing, and the Google grant has the kind's scope.
- The rate limits allow it (`limits.py`, #70, serialised per owner).

It then calls Google with no transaction open, through the `google_write` egress purpose. That purpose allows only exact host, method and path combinations, so Gmail's send endpoints are refused. It writes its own audit entries (`execute.started`, `execute.done`, `execute.refused`, `execute.failed`; ids and codes only).

Only `jarvis_core.execute_job` imports it, and only its writer builds `google_write` clients. Repo tests enforce both (`tests/repo/test_executor_boundary.py`). Agents never call it; they create proposals.
