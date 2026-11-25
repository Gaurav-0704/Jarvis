# ADR 0011: Verification desk (L0-L3, depth by risk) and the scope guard

Status: accepted by the owner on 2026-11-23 (risk tiers), amended 2026-11-25 (L1 rules, scope guard, no uncited brief text). It takes effect when the Phase 2 PR merges. Issues #56, #57, #58, #60.

## Context
Agents write suggestions the owner relies on: reminders, commitments, people facts and daily briefs. A model can invent a fact, cite a source that doesn't say it, or follow an instruction hidden in the text it reads. CLAUDE.md rules 4 (scope guard) and 6 (provenance) need a check that code runs on every result, whatever the model says about itself. The checks should cost the least where little is at stake.

## Decisions
| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **Four levels, cheapest first.** L0 and L1 are code. L2 is an independent verifier model. L3 is the Personal CEO's review | One model judging everything | Code checks are free and can't be talked out of a rule; the model levels catch what code can't see |
| 2 | **Depth by stakes, decided by code** (`stakes_for`): low (rendered by code from accepted records) gets L0 only; routine (suggestions, briefs) gets L0-L3; high (anything that becomes an approval proposal) gets L0-L3 with the high-stakes verifier model. Briefs have no CEO in the loop, so they get L0-L2; high stakes can never drop L3 | Letting an agent rate its own result | An agent can't downgrade its own checks |
| 3 | **L0 (code):** every claim cites at least one source; every source exists and belongs to the owner; dates are within range; kinds are allowed | | Rule 6 and rule 10, enforced before any model sees the result |
| 4 | **L1 (code), owner decision 2026-11-25:** a person a claim names who doesn't appear in any cited source is a **hard fail**. A claim that shares no meaningful word with its sources is a **flag**, passed to L2 as "check closely", not a rejection. Reject rates are recorded by reason (`verifications.l1_reasons`, `l1_flags`) | Rejecting low overlap | Invented people are a clear failure; paraphrase is common, so low overlap needs judgment |
| 5 | **L2 is independent:** a fresh call with only the claims and their cited source text, never the department's reasoning or the conversation. Its answer must judge every claim exactly once | Asking the department to check itself | A verifier that sees the reasoning tends to agree with it |
| 6 | **Agents cite short refs** (`S1`… for thread messages, `C1`… for checklist lines, `I1`… for claims); code maps them to real ids. A ref the agent wasn't shown is refused | Agents citing database ids | Agents never see or invent ids, and a forged id can't be laundered through a valid-looking ref |
| 7 | **Failures go back as revision notes**, at most once per pass; an answer that still fails is not shown. Every desk run is stored (`verifications`) with levels, problem codes and claim refs, no text | Retrying until it passes | A bounded loop, and the record shows how often each check fires |
| 8 | **The scope guard runs before verification** (`scope_guard.check_items`). The task's scope (kinds and people from the router; a capture's fixed kinds) is stored with the task. Out-of-scope items are held back: never verified, shown or stored as suggestions, audited as `scope.blocked`, and kept sealed for the owner, who alone can release or dismiss them | Verifying everything and filtering after | The verifier never spends on, or gets steered by, items the owner didn't ask for. Nothing is released automatically |
| 9 | **Briefs are constrained output** (#60, owner decision 2026-11-25). The model returns checklist refs, their order and a label from a fixed set (urgency only, never a fact); code renders each line as the label plus the record's own text. Any text, unknown ref or label, repeat or extra field refuses the answer, and the code-rendered list is posted | Model-written lines checked by L1 and L2; a free closing line | A model that writes no text can't reword, invent or carry injected text. What's left to check is which records it picked and how urgent it called them |
| 10 | **Provenance in the app:** each claim's sources resolve to links (`/sources`), owner-scoped; another owner's ref or a deleted one resolves to nothing | | Rule 6 for the owner, and no cross-owner oracle |

## Consequences
- The verifier eval (#62) measures each L2 model on 30 synthetic fixtures holding 35 claims (20 seeded, 15 correct): catch and false-alarm rates with Wilson 95% intervals, per error type. It runs on staging only, after merge and before `v0.2.0`.
- These are code defenses. The security evals (#60) show they hold against an obedient fake model and an obedient fake verifier. How the real verifier behaves is measured by #62 before `v0.2.0`; hardening it against injection in untrusted sources is #66.
- Brief claims are code-rendered, so L1 and L2 on a brief now check only that the right records were picked; they could be dropped to save a call (owner decision).
- A full turn costs one more model call (L2) than it would without the desk. phase-02.md has the estimate; the measured cost comes from the ledger.
