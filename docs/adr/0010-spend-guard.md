# ADR 0010: Model spend guard: per-owner holds, settled from usage, failing closed

Status: accepted by the owner on 2026-11-23 (budget), amended 2026-11-24 (per-role output caps) and 2026-11-25 (periods in the owner's time zone). It takes effect when the Phase 2 PR merges. Issue #49.

## Context
Phase 2 is the first code that spends money on its own: every chat turn, capture and daily brief calls a model. The owner set a budget of **$20 a month and $5 a day** (phase-02.md, "Budget"). The Anthropic Console limit on the `jarvis-staging` workspace is a backstop, not the control: it applies to the whole workspace, stops nothing gracefully, and can't tell the owner why. The cap has to hold under concurrent requests, provider failures and retries, and a prompt injection that tries to make the agents loop.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **The gateway reserves a hold before every call** (`DbSpendGuard.reserve`). The hold is the call's worst case: the input priced at the model's input rate, plus the role's full `max_tokens` priced as output | Checking spend after the call; estimating output | A call that might pass the cap never starts, so the cap holds even when the model uses every output token |
| 2 | **Two caps, both checked on every hold:** daily (`JARVIS_LLM_DAILY_BUDGET_USD`, default 5) and monthly (`JARVIS_LLM_MONTHLY_BUDGET_USD`, default 20). Spent means settled costs plus open holds | Monthly only | One runaway day can't spend the month |
| 3 | **Serialised per owner** with a transaction-scoped advisory lock (its own namespace, apart from the audit locks), with a 5 s lock timeout | Optimistic retries | Concurrent holds can't jointly pass a cap. A test runs concurrent reservations; the #60 eval sends 5 and 10 concurrent chats against tight caps |
| 4 | **Settled from the response's `usage`.** The hold becomes the actual cost. It is released only when the API answered with an error status, which isn't billed. A timeout, dropped connection or unexpected exception is charged at the full hold (ADR 0007, decision 7) | Releasing on every failure | The ledger may over-count, never under-count |
| 5 | **The hold is shielded from cancellation.** A cancelled request still settles or charges its hold | Letting cancellation drop it | A cancelled chat can't leave money spent but unrecorded |
| 6 | **Per-role output caps** (owner decision, 2026-11-24): router 1024, CEO 4096, department 4096, verifier 1536, high-stakes verifier 2048, each with an override. A request above its role's cap is refused before any hold | One cap for all roles | Small holds don't tie up the daily budget, and a role can't ask for a huge output |
| 7 | **Days and months are counted in the owner's time zone** (`owner_time.owner_zone`, default `America/New_York`), the same as the daily checklist (owner decision, 2026-11-25) | UTC | "Today's spend" means the owner's today. A change of zone only moves period boundaries forward or back; it never forgets spend already recorded |
| 8 | **Fail closed.** A database error while reserving propagates, so the call never happens. Agents see `BudgetExceededError`, and the owner sees a fixed note ("budget reached"); the task is kept | Allowing the call when the ledger is unavailable | An outage of the ledger must not become unlimited spend |
| 9 | **Warnings:** the first time spend reaches 80% of a cap, and the first refusal in a period, each send one fixed push and write one audit entry (`LlmBudgetAlert` keeps them once per period) | An alert on every refusal | One notice per period, never a flood |
| 10 | **The ledger is per owner** (`llm_usage`: role, model, hold, cost, status, request id) and holds no prompt or response text | Logging prompts for cost analysis | Rule 8 and the DLP rule: the ledger is metadata only |

## Consequences
- The cap can be reached early, because holds count in full until they settle and failures are charged at the hold. The owner sees spend today and this month against both caps in Settings.
- Reconciling the ledger against Anthropic's own usage (#63): every settled call keeps the provider's request id (shape-checked), the owner can export daily totals per UTC day and model, and a weekly procedure in `deploy.md` compares them with the Console. The ledger may read high, never low by more than $0.01/day.
- Raising or lowering a cap is a variable change. Changing a default is the owner's decision.
- CI and the smoke test use the fake provider and never spend.
