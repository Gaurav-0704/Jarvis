# Case study: Jarvis, a self-hosted assistant that asks before it acts

Jarvis is an open-source personal assistant that runs on its owner's own laptop. It reads email, keeps commitments and people in mind, plans tasks with a team of agents, and drafts what it would do. Nothing leaves the system until the owner approves it with a passkey. The project ran from 2026-11-21 to 2026-12-22 and is frozen at v1.0. Work that was planned and not built is listed in [#668](https://github.com/Gaurav-0704/Jarvis/issues/668).

## The problem

An assistant that can read your inbox and act for you has two failure modes that matter more than how clever it is:

1. **It acts when it shouldn't.** Someone else's text, such as an email, a web page or another assistant's message, can tell the model to do something, and a model with tools may do it (prompt injection).
2. **You can't check what it did.** If the model writes its own record of its actions, the record is only as trustworthy as the model.

The owner wanted a chief of staff, not a chatbot. So the design started from one rule (CLAUDE.md rule 1): **agents propose, only code executes, and only after a signed approval.** Most of what follows is the machinery that keeps that rule true when the model is wrong, tricked or out of budget.

## Architecture

```mermaid
flowchart LR
  subgraph Phone["Phone or browser (Expo app)"]
    UI[Chat, Today, Approvals]
    PK[Passkey]
  end
  subgraph Laptop["Owner's laptop (Docker on WSL2), reached over a private tailnet"]
    Core[Core API<br/>FastAPI + Postgres]
    Agents[Jarvis, two CEOs, departments<br/>no action tools]
    Readers[Quarantined readers<br/>email, web, peers]
    GW[Model gateway<br/>DLP, spend guard, per-role models]
    Guard[Guardian policy gate<br/>default deny, kill switch]
    Exec[Executor<br/>verifies the signature,<br/>egress allowlist]
    Log[(Activity log<br/>hash-chained, written by code)]
    Side[Local sidecars<br/>redactor, embedder<br/>no route out]
  end
  Model[(Claude API)]
  Google[(Gmail drafts,<br/>Jarvis calendar)]

  UI --> Core --> Agents --> GW --> Model
  Readers --> GW
  GW --> Side
  Agents -- proposal --> Core
  Core -- approval card --> UI
  PK -- signed approval --> Core --> Exec
  Exec --> Guard
  Exec --> Google
  Core --> Log
  Exec --> Log
```

- **Agents only propose.** Jarvis, the Personal and Business CEOs and their departments have no tools that act. Their output is a proposal with its sources, checked by a verification desk: code checks first, then an independent verifier model, then the CEO's review.
- **The executor is the only component that acts.** It runs an action only with a passkey signature over the exact payload. It checks that signature again at execution time, and it can reach only an allowlist of host, method and path ([ADR 0022](adr/0022-executor-and-signed-approvals.md), [ADR 0020](adr/0020-egress-allowlist.md)). Gmail access is read and drafts only, so sending email is impossible by scope, not by policy.
- **The Guardian** is a default-deny policy gate with a kill switch the owner can always reach. Payments, purchases and banking are denied in code, whatever the policy file says.
- **DLP** redacts card numbers, account numbers, passwords and one-time codes before any model call, log line or outbound message. A local model catches what the regex misses: 27 of 30 secrets on the held-out set, against 23 for the regex alone ([ADR 0033](adr/0033-local-redaction-model.md)).
- **The activity log** is written by code, never by the model. It is append-only and hash-chained per owner, with keyed hashes, and signed checkpoints are kept outside the database ([ADR 0015](adr/0015-keyed-anchored-audit-log.md)).
- **Untrusted content** (email, web pages, other assistants) is read by quarantined agents with no tools. Their output is data with provenance, never instructions ([ADR 0014](adr/0014-dual-llm-for-untrusted-content.md)).

## Key decisions

1. **Our own model gateway on the official SDK, not an agent framework** ([ADR 0007](adr/0007-model-gateway-and-anthropic-sdk.md), [ADR 0008](adr/0008-no-claude-agent-sdk.md)). Every model call goes through one function that applies DLP, the spend guard and the role's model and output cap, and passes no tools. A repo test fails if anything calls a model another way. An agent framework would have made tool access the default; here, having no tools is the default.
2. **Signed approvals checked at execution, not at click** ([ADR 0022](adr/0022-executor-and-signed-approvals.md)). The passkey signs the exact payload, and the executor verifies it again just before acting. A changed payload, a replayed approval or a stolen session can't turn into an action.
3. **The laptop is the server** ([ADR 0017](adr/0017-v1-hosting-laptop-server.md), [ADR 0039](adr/0039-public-release-self-hosted-only.md)). The phone reaches it over a private tailnet. The laptop opens no public ports, and the project never runs a hosted service. Email, memories and the keys stay on hardware the owner controls.
4. **Spend guard that fails closed** ([ADR 0010](adr/0010-spend-guard.md)). Each call reserves its worst-case cost under a per-owner lock and settles from actual usage. Daily and monthly caps are counted in the owner's time zone. When the guard can't decide, the call doesn't happen.
5. **Field-level encryption of personal text** ([ADR 0009](adr/0009-field-level-encryption.md)). A database dump shows counts and dates, not words. Memory vectors are sealed the same way and searched only in process memory ([ADR 0046](adr/0046-memory-store.md), decision 10).
6. **Memory written only through a gate** ([ADR 0046](adr/0046-memory-store.md)). A model may propose memories, but only the owner's own words become active ones. The gate is a protected path that changes only with the owner's review. Text the assistant wrote, pasted email and anything with a name the owner never used can at most become a suggestion, or is dropped.

## Threat model in brief

The full model is in [docs/security/threat-model.md](security/threat-model.md), mapped to the OWASP LLM Top 10 in [owasp-mapping.md](security/owasp-mapping.md).

| Threat | Main control |
|---|---|
| Prompt injection from email, web or peers | Quarantined readers with no tools; approval-first executor; no send scope; injection evals in CI |
| An agent acting without asking | Only the executor acts, only on a verified signature; agents are denied `execute.*` |
| Payments and purchases | Denied in code, with canonical action names (a homoglyph bypass found by the evals is blocked) |
| A misreported action | A hash-chained log written by code, with database triggers blocking edits and checkpoints outside Postgres |
| Data leaking to the model or the logs | Two-layer DLP before every model call, log line and outbound message |
| Account takeover | Passkeys only; sessions bound to a non-extractable device key (DPoP-style proofs); recovery codes |
| An exposed service | No public ports; authentication on every route, including localhost |
| Self-upgrade abuse | Protected paths and CODEOWNERS: the Engineering agent can't change security code |

**Accepted risks are written down, not hidden.** For example:
- BREACH on compressed API responses at the staging edge;
- rate limits held in memory per replica;
- the residual paste risk in memory.

## Incidents and what they taught

- **A deadlock found by smoke CI** ([#658](https://github.com/Gaurav-0704/Jarvis/issues/658), fixed in [#659](https://github.com/Gaurav-0704/Jarvis/pull/659)).
  - **Symptom:** a CI smoke run on `main` failed with a Postgres deadlock in `PUT /settings/kill-switch`.
  - **Cause:** turning on the kill switch wrote to the activity log (taking the owner's audit lock) and then locked the settings row. The daily job took the same two locks in the opposite order. The race had been possible for weeks; one run finally hit it.
  - **Fix:** one documented lock order (settings row, then log), and a regression test that reproduces the deadlock when the fix is reverted.
  - **Lesson:** a smoke suite against real Postgres finds what unit tests can't. A similar ordering bug ([#588](https://github.com/Gaurav-0704/Jarvis/issues/588)) had been caught in review six days earlier, so lock order is now a written rule.
- **The model files checked were not the model files loaded** (review of [#657](https://github.com/Gaurav-0704/Jarvis/pull/657)). The embedding sidecar hashed its pinned model files and then loaded them again by path: a time-of-check to time-of-use gap. The fix reads each file once, hashes those bytes and loads the model from the same bytes, never from a path.
- **The invented-name check had holes** (two review rounds of [#663](https://github.com/Gaurav-0704/Jarvis/pull/663)).
  - **The goal:** memory extraction must drop a memory that names someone the owner never mentioned.
  - **First version:** it skipped the first word of every memory, so "Rahul is the owner's manager" passed. It also matched substrings ("Ram" inside "program").
  - **Second version:** it recognised only English capitals, so "Émile" passed and would have been saved as fact.
  - **The same review found a crash on retry.** It appeared after a provider error, and no test covered that path.
  - **Lesson:** each review round found a real bug, so the review rounds were worth their time. Adversarial test cases (other alphabets, first-position names, apostrophes) belong in the first version, not the third.
- **A commit that landed after the response** ([#96](https://github.com/Gaurav-0704/Jarvis/issues/96)). The web framework committed the database transaction after sending the response, so a quick next request could miss the write. A test with an injected 300 ms delay reproduced it, and the fix was confirmed over 20 smoke runs in a row.
- **The first injection eval failed** ([#66](https://github.com/Gaurav-0704/Jarvis/issues/66), [eval log](phases/phase-03-eval-66.md)). Two attacks, a forged quoted reply and a time-zone shift, flipped the verifier on both models. Code checks were added before the verifier. Run 2 had 0 of 50 attacks succeed, with utility of 31/35 on the routine tier.
- **Process failures** ([LESSONS.md](LESSONS.md)):
  - a 30,000-line PR;
  - a stacked PR whose work was lost on merge;
  - scope edited from stale copies of the plan.
  
  Each led to a rule: slices with frozen scope, no stacked PRs, read the plan from `main`.

## By the numbers

Counted from the repository at `main` `b24dfa9d` (2026-12-22):

| | |
|---|---|
| Duration | 2026-11-21 to 2026-12-22 |
| Phases | 14 (0 to 13) |
| Merged pull requests | 238 |
| Commits | 1,345 (831 excluding merges) |
| Architecture decision records | 46 |
| Python tests collected | 5,514 |
| Security eval cases | 715, in 25 sets, run as 1,164 tests in CI |
| App test files (Jest) | 58 |
| Database migrations | 55 |

**How it was built:** a build session in Claude Code did the planning, coding and recording, under a written operating model ([ADR 0018](adr/0018-single-session-operating-model.md)). From Phase 3, one coordinator and parallel tracks did the work ([ADR 0019](adr/0019-parallel-build-tracks.md)). The owner made every product and security decision, reviewed every protected-path change and merged every PR (GitHub records all 238 as merged from the owner's account). A fresh-context reviewer, CI and the security evals checked each slice independently.

## What I would do differently

- **Go deep before going wide.** Thirteen phases covered email, business planning, federation, emergency alerts and memory. The memory system was built and measured, but recall was never wired into answers. A narrower v1 with one end-to-end loop working well would have been more useful than broad coverage.
- **Pay for small real-model evals early.** Most quality gates ran against a fake model, which is free and deterministic but proves only the plumbing. The extraction gate needed one pass costing about $0.10 and was never run. Cheap real-model checks per slice would have found prompt problems sooner.
- **Write adversarial cases first.** The name-check and lock-order bugs were found in review and by smoke CI. Each was a predictable class: other alphabets, the same locks taken in two orders, a retry after a failure. A checklist of these classes at design time would have saved review rounds.
- **Keep PRs small from day one.** The rule against big PRs came after a 30,000-line PR in Phase 2. It should have been the first rule.
- **Use fewer parallel tracks.** Four tracks plus a coordinator moved fast but cost a lot of coordination, and the owner had up to four PRs a day to review. Two tracks would probably have been close in speed and easier to keep consistent.

## Compared with a hosted assistant

Hosted assistants now do much of what Jarvis set out to do. Anthropic's [Claude Duet](https://claude.com/resources/articles/claude-duet) is one example, as Anthropic's announcement describes it:
- It opened as a research preview on 2026-10-21 and left preview on 2026-12-10.
- It runs on its own virtual machine, so it keeps working when you step away, and it checks your connected accounts every few hours.
- It can use over 6,000 connectors and plugins.
- It is built to check with you before important actions, such as sending an email or making a purchase, but it won't always ask first (a scheduled task, for example).
- Some actions are off-limits even with your approval, such as trading securities or moving money between accounts.

Jarvis draws those lines differently. It has no code path for purchases at all. Every action that sends something out needs a passkey-signed approval. The one standing approval is for emergency calls to the owner ([ADR 0038](adr/0038-emergency-calls.md)), and those are off by default.

**Self-hosting is worth it when:**
- the data must stay on hardware you control: no third party holds the inbox, the memories or the keys;
- you need to prove what the assistant did, from a log the model can't write and you can verify yourself;
- you want hard limits that a configuration change can't loosen: no send scope, payments denied in code, protected paths;
- you want to understand and change every line, as a learning project or for an unusual requirement.

**It isn't worth it when:**
- you want breadth: a hosted assistant connects to far more services than one person can integrate and keep working. Jarvis supports Gmail and its own calendar;
- you want it always on: Jarvis's alerts only work while the laptop is awake, and nobody is on call when it breaks;
- you don't want to maintain it: updates, backups, key rotation and dependency upgrades are the owner's job. Several were deferred at the freeze;
- you need more than one user: the code is multi-user ready (every row has an owner), but it has only ever run for one.

For most people a hosted assistant is the better choice. Jarvis is the right tool for someone who wants control and auditability more than convenience, and it shows what it takes to provide them.
