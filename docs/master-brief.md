# Jarvis: Master Brief (v4, Nov 21, 2026)

Upload this file to the new Claude Project "Jarvis". It replaces earlier plan docs.

## 1. What Jarvis is
A personal support system for any direction I take (startup, job search, content, personal life). It researches, prepares, verifies, and warns early. **I make every final decision.** Open source, self-hosted, bring-your-own-AI-key. The assistant name is a user setting (default "Jarvis").

## 2. Non-negotiable rules
1. Nothing leaves the system without my approval (send, post, book, delete, share, accept terms, message anyone).
2. Never touches banks, payments, or purchases.
3. Only does what was asked (scope guard). No "helpful extras" that change things.
4. Every result is verified and shows its sources and confidence.
5. The activity log is written by code, not by the AI, so it cannot misreport what happened.
6. My data is never used for training and is deleted when I disconnect a service.
7. Security is enforced in code, not prompts.

## 3. Lessons from existing products (Nov 2026)
| Product | What they got right | What went wrong | What Jarvis does |
|---|---|---|---|
| Instinct (invite-only, cloud) | Very proactive; text/call interface; agent-to-agent network with permission-based sharing and encrypted files; one-time payment cards | Email sent without approval; obeyed hidden instructions in an email; kept indexed data after disconnect; hallucinated another person's document; changed a seat unasked; misreported its own actions; one long noisy thread; CAPTCHA/2FA failures; training on by default; broad terms | No send scope + executor that only runs approved actions; email quarantine + injection test suite; disconnect = delete with proof; provenance link on every claim; scope guard; code-written activity log; per-task threads; no browser logins; no training |
| Meta Muse | Fast adoption; permission controls; activity review | Local malware could hijack it via settings; opaque permissions UI; reported to ignore permission settings; shared a home address; Amazon blocked its shopping | Signed/locked config + integrity checks; plain-language permission screen; permissions enforced and tested in code; official APIs only, no scraping |
| ChatGPT Dots | Custom Rules (allow / require approval / block); auto-review; Activity View; 4,000 app connections | Struggled where its allowed scope was unclear; requires $100+/mo Pro | Rules engine per action type; explicit scope per task; Activity tab |
| Claude Duet | Asks before irreversible actions; Tasks tab + Make tab; user controls task completion; credential isolation; browser separation | Can misread threads or misjudge urgency; US/waitlist only | Same tab model; urgency feedback loop (I rate alerts) |
| OpenClaw | Huge ecosystem; self-hosted | 135k exposed instances; one-click RCE via WebSocket origin bug; ~12% of marketplace skills malicious; auth bypass behind reverse proxies | No public ports; strict origin checks; auth always on, even locally; no third-party skill marketplace (first-party, signed only); security self-audit command; fast-patch policy |
| Hermes Agent | Profiles, Kanban, cron, delegation, telephony skill | Isolated memory per profile; security depends on operator | Borrow patterns; shared permissioned memory |
| Ai1 Chief of Staff, Royak | Chief of staff coordinating agents; external actions wait for approval | Closed, business-only | Personal + Business CEOs in one system |
| Research | | Users approve 93% of permission prompts (rubber-stamping) | Diff-style cards, risk level, verifier result, batching low-risk, extra confirm for high-risk |

## 4. What Jarvis adds that none of them have together
1. Open source + self-hosted + bring-your-own-key + no training.
2. Visible verification desk on every result (independent checker, sources, confidence).
3. Truthful activity log: written by the executor, tamper-evident (hash-chained).
4. Provenance: every claim links to the exact email/doc/page it came from.
5. Disconnect = delete, with a deletion receipt.
6. Scope guard: blocks actions outside what I asked.
7. Security evals in CI: a prompt-injection and data-leak test suite runs on every change.
8. Personal CEO + Business CEO + Guardian hierarchy.
9. Open, end-to-end encrypted federation between independently hosted assistants, with two-sided approval.
10. Permanent decision log of every approval and rejection.

## 5. Personal agent: what it does in v1 (clear scope)
Build first (reliable, high value):
- **Commitments**: promises I make and promises made to me ("I'll get it for her"), with who/what/when.
- **People cards**: what people mentioned wanting, important dates, open promises.
- **Daily checklist**: midnight build, morning brief, 2-3h nudges on open items, evening wrap-up.
- **Inbox scan (read-only)**: bills/due dates, meeting invites, orders, deadlines into the checklist; drafts replies for approval.
- **Jarvis calendar**: proposes events; I approve.
- **Quick capture**: voice notes and text from the app.
Not in v1 (where competitors fail): logging into websites, browser checkout, purchases, CAPTCHAs/2FA, acting inside other people's accounts.

## 6. Architecture
- **v1.0 hosting (owner decision 2026-11-30, ADR 0017):** the user's laptop is the server; the phone pairs with it through an outbound relay (rule 13: no public ports). Railway staging stays the development environment. Nothing in the Google integration may assume Railway: OAuth redirect URIs and token storage are configuration. The cloud-core bullet below describes staging.
- Cloud core on Railway (separate project): API, Jarvis router, CEOs, verification desk, scheduler, Guardian, Postgres + pgvector.
- Laptop worker (Windows 11 Home, WSL2 + Docker; i9-13980HX, 16 GB, RTX 4050): heavy research and a local redaction model. It connects outbound only. Its model calls use the API key **through the gateway** (DLP, spend guard, cost ledger), like the cloud core (ADR 0008).
- App (Expo): web first, then iPhone, Android, desktop. Tabs: Chat, Tasks (one thread per task), Approvals, Decision Log, Activity, Calendar, Settings.
- AI: every model call made by Jarvis (cloud core and laptop worker) goes through the model gateway on an Anthropic Console API key (ADRs 0007, 0008). The Claude Agent SDK isn't used. The owner's Claude Max plan is used only by the owner, in Claude Code, to run engineering prompts that Jarvis prepares (section 8). **Billing note (confirmed 2026-11-23):** API usage is billed separately from the Max plan; Max includes no API credits. The cloud runs on prepaid Console credits under a workspace spend limit (`jarvis-staging`, $20/month) plus a spend cap enforced in code. The model is configurable per role (router, CEO, department, verifier); see `docs/phases/phase-02.md`. Verifier = a separate model call, switchable to any provider key.
- Gmail: read + drafts only, no send scope. Calendar: app-created calendar scope.
- Notifications: push; repeated for approvals; phone call only for emergencies.

## 7. Agent organization and verification
- Jarvis (chief of staff) -> Personal CEO (Life Admin, Personal Finance, Career, Health & Routine, Learning), Business CEO (Strategy & Research, Product & Engineering, Marketing & Content, Sales & Customers, Finance & Admin), Guardian, Engineering, Verification desk.
- Departments are roles activated on demand.
- Verification: L0 code checks, L1 self-check, L2 independent verifier, L3 CEO review, L4 Guardian policy, L5 my approval. Depth by risk.
- **Board (owner decision 2026-12-04):** an on-demand council for judgment calls, before L3 CEO review. Three members with fixed roles (Advocate, Skeptic, Owner's lens) write independent views, then one rebuttal round. Output: the options, the board's pick and every dissent, each point with sources. No tools, never sees raw untrusted content, never replaces the L2 verifier. Runs only on high-stakes decisions or when the owner asks ("ask the board"); its calls count against the spend cap.

## 8. Self-upgrade
Owner decision, 2026-11-23 (ADR 0008):
- **The Engineering department never runs code changes itself.** It has no repository write access and doesn't execute code.
- **For each fix or feature it produces:**
  1. a GitHub issue, which needs approval like any outbound action;
  2. a ready-to-run Claude Code prompt that follows CLAUDE.md and the build workflow.
- **The owner runs that prompt** in Claude Code on their own Max login.
- From there the normal process applies: branch, tests, PR, owner review and merge, staging deploy.
- The Engineering department can't propose changes to Guardian, the approval gate, permissions or other protected paths unless the issue is flagged for owner-only review.

## 9. Federation (later phase)
Identity keys, A2A agent card, invite/QR pairing, Partner/Friend levels, free/busy-only default, end-to-end encrypted messages, quarantine for incoming messages, two-sided approval. Each person uses their own server and own API key.

## 10. Build phases
0. Foundation: monorepo, CI with security evals, Railway staging/prod, Postgres, passkey auth, encryption, hash-chained audit log, policy gate, protected paths, kill switch, no public ports.
1. App shell: Chat, Tasks, Approvals, Decision Log, Activity, Calendar, Settings; push; assistant-name setting.
2. Jarvis + Personal CEO + Life Admin: commitments, people cards, checklist and briefs, verification L0-L3, provenance, scope guard.
3. Google: Gmail read + drafts, Jarvis calendar, quarantine, data-loss filter, disconnect = delete. Personal Finance (from email) + Career.
4. Laptop worker + local redaction model (model calls through the gateway on the API key). **Needs redesign (ADR 0017):** the laptop now hosts the core; Phase 4 becomes laptop host, outbound relay and phone pairing. Rewritten at its Step A.
5. Business CEO: Strategy & Research, Marketing & Content; the Board (section 7).
6. Guardian monitor, security report, backups, security self-audit command.
7. Engineering dept (self-upgrade): issues plus ready Claude Code prompts that the owner runs; it never runs code changes itself.
8. Emergency calls. **Owner decision 2026-12-06:** no Twilio and no Google Voice for now; emergency alerts are repeated push notifications, with a Settings note on letting them through iPhone Focus modes. Twilio calling stays built but switched off until the owner asks for it.
9. Native apps. **Owner decision 2026-12-06:** no store enrollment or publishing now (no Apple Developer Program, no Google Play). The daily app is the iPhone Home Screen web app plus the laptop host; Phase 9 stops at "ready to publish later" (store-ready files and a checklist), with no paid accounts.
10. Federation.
11. Public release readiness (one-click deploy, BYO key, docs, license, privacy policy). **Owner decision 2026-12-06:** no public release now; Phase 11 stops at "ready to publish later".
12. UI redesign (owner decision 2026-12-06), after every other phase: a modern look (for example 3D or animated styles, or the latest design practice at that time) across the whole app, and making it easier to use. Planned at its own Step A with options for the owner.

Repository public since 2026-12-08; the app is not published (ADR 0044).

## 11. GitHub process
Milestone per phase, issue per task, PR per change with tests + security evals, phase docs, ADRs, release tag per phase. One Claude Code session (desktop app, laptop) plans, builds, reviews and records; the owner decides, does owner-only actions and merges (owner decision 2026-12-04, ADR 0018, `docs/OPERATING_MODEL.md`).
