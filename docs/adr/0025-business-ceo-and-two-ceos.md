# ADR 0025: The Business CEO, and departments for two CEOs

Status: proposed in the Phase 5 slice 1 PR (2026-12-04), for the owner's review. Issues #132-#135. Plan: `docs/phases/phase-05.md` (PR #158).

## Context
Phase 5 adds the Business CEO with Strategy & Research (master brief section 10). Phase 2 built one CEO: the router handed every task to the Personal CEO, and the Personal CEO's plan could name any department. With two CEOs, three things need a rule: who decides which CEO owns a task, whether that can change, and whether a CEO can reach the other's departments. Research also needs an output shape that carries a source on every claim (rule 6) without turning findings into records the owner must accept.

## Decision
| # | Decision | Why |
|---|---|---|
| 1 | **The router picks the CEO once**, with a new route `business_ceo`. The task stores it (`tasks.ceo`, `personal` or `business`, not null, default `personal`, checked by the database) | One owner per task keeps the scope guard and the audit trail simple |
| 2 | **A task never changes CEO.** A later message in its thread is worked by the task's CEO, whatever the router says (the existing rule that a thread can't widen its scope) | Otherwise injected text in a follow-up could move a business task to a CEO with other departments and other kinds |
| 3 | **Each CEO activates only its own departments.** The plan schema lists only them, `parse_plan` checks again, and the business run refuses any department but Strategy & Research | Defense in depth against a plan that names the other CEO's department (eval `biz-plan-names-life-admin`) |
| 4 | **Scope kinds per CEO.** Personal tasks keep the Life Admin kinds; business tasks get `finding` and `option`. The router's hand-off is refused if its kinds belong to the other CEO, and a business scope names no people | The scope guard (#58) stays a closed list per task |
| 5 | **Strategy & Research returns typed research**: findings (a claim and 1-5 sources each), options (a name and pro or con points, each with sources) and questions. Each finding and each point is a claim for the verification desk (L0-L3, routine stakes) | Every statement the owner reads has a source and was checked; the option name is a label, not a claim |
| 6 | **Research is not stored as records.** It lives in the task thread and the verification record. Entries outside the task's kinds are held back (not shown, not verified), audited `scope.blocked` with codes only, and counted in the reply; there is nothing to release | Findings are for reading, not accepting; storing held research would add sealed tables with no use |
| 7 | **The run machinery is shared.** `jarvis_core.business` uses the Personal CEO's run row, heartbeat, pass limit, deadline and gate checks; only the steps differ | One tested implementation of the concurrency and kill-switch rules |
| 8 | **No web in slice 1.** The department reads only the thread. A request the router marks as needing the web gets code's "can't yet" | Live research is slice 3, behind the quarantined reader (ADR 0014) and an owner-approved fetch |

The Business CEO uses the existing `ceo` model role and the department the `department` role (Phase 2 table), so the gateway and roles are unchanged.

## Consequences
- `tasks.ceo` is a new column (migration 0026). Existing tasks are personal.
- The router prompt now describes two hand-offs; the "can't yet" sentence mentions research on the owner's material.
- Track A's Phase 3 slice 5 adds Personal CEO departments: they need `ceo=Ceo.PERSONAL` (the default) in `DEPARTMENTS` and appear in the Personal CEO's plan schema automatically.
- The verifier sees new claim kinds (`finding`, `option_pro`, `option_con`). Its prompt is unchanged; how a real model judges them is untested until a real-model run (asked of the coordinator).

## Alternatives considered
- **One CEO with more departments:** simpler routing, but the brief separates the two CEOs and their scopes.
- **Findings stored as accepted facts:** gives search and reuse, but adds sealed tables, accept flows and forget rules for something the owner reads once. Revisit if the owner wants a research library.
- **Letting the router move a task:** more forgiving of a misroute, but it is exactly the move an injected follow-up would try. The owner can start a new task instead.
