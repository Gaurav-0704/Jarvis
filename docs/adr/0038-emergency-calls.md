# ADR 0038: Emergency calls to the owner, under a standing approval

Status: **accepted by the owner, 2026-12-05** ("accept Phase 8 recommendations"). No code yet: it waits for the executor (ADR 0022, accepted the same day). ADR 0022's executor lets the owner's emergency call through the kill switch (D8); stop-all outbound stops it. It depends on ADR 0022 (the executor and signed approvals, Track A) and extends it. Details, options and recommendations are in `docs/phases/phase-08.md` (decisions D1-D9).

## Context
The master brief says "phone call only for emergencies" (section 6) and lists "Emergency calls" as Phase 8. A call is an outbound message, so rule 1 applies. ADR 0022 makes every outbound action a passkey assertion over one exact payload. But an emergency call happens precisely because the owner isn't answering, so a per-call approval can't work. The v1.0 host is the owner's laptop with no public port (ADR 0017, rule 13), so the provider can't call back into it.

## Decisions
| # | Decision | Why |
|---|---|---|
| 1 | **Only the owner's own verified number is ever called**, verified by a spoken code typed into the app. No contacts, no emergency services | Calling anyone else is a message to them without their consent (rule 1) |
| 2 | **A standing approval**: the owner signs once, with a passkey (same WebAuthn format and canonical hashing as ADR 0022), a rule naming the action (`call.owner_emergency`), the number, the triggering kinds, the wait, the caps, the fixed text and an expiry. The executor re-verifies the stored assertion against the rule **on every call**. Any change re-signs; withdrawing needs no passkey and is immediate | The only approval model that works when the owner is unreachable, while keeping "nothing leaves without a signed approval" true in code |
| 3 | **Triggers are code rules over the Guardian's trusted findings** (ADR 0036): only decided kinds, only after they stay unacknowledged for the wait. Agents and models have no path to a call | Rule 4 and the brief's rule 7; an injected instruction can't phone anyone |
| 4 | **Fixed spoken text, no keypad, no inbound webhook**; call status polled through a `telephony` egress purpose limited to the provider's call endpoints | Rule 13 (no public endpoint); no data crosses the provider |
| 5 | **Caps in code**: 3 calls a day, 15 minutes apart, by default | Cost and annoyance bound; the provider bill can't run away |
| 6 | **Kill switch vs stop-all (D8):** the kill switch stops agents but not the owner's alarm; stop-all outbound stops calls too | The kill switch is pulled when something is wrong, when the alarm matters most |
| 7 | **A fake provider** for CI, evals and smoke; the live test is an owner step at the gate | No Twilio number yet (cost); tests must not depend on one |

## Implementation (Phase 8 slice 1, 2026-12-06)
- **Standing approval:** an `approvals` row with `mode = 'standing'` (already allowed by migration 0029), action `call.owner_emergency`, payload `StandingCallRule`: the number's id and keyed hash, the calling kinds, the wait, the caps and the fixed text's id. The owner signs it in Approvals with the same passkey ceremony as any action (ADR 0022). It lasts a year. Approving a standing approval queues nothing; a standing approval sent to the ordinary executor path is refused (`standing`). Withdrawing (`DELETE /emergency/standing`, or setting a new number) needs no passkey; it clears the stored signature and writes a keyed `approval.withdrawn` entry, which the executor treats as final even if the row is flipped back.
- **Verification call:** a one-off approval (`call.owner_verify`, payload the number's id only, an hour to approve). The executor makes the six-digit code **when it calls** and keeps only its keyed hash, so the code is never in the payload, the log or the database in the clear. Five tries, ten minutes.
- **Escalation** (`jarvis_core.emergency.escalation`, each job pass after the Guardian monitor): one queued call per trusted, unacknowledged finding of a calling kind, past the wait and under a day old (a unique index on owner and finding).
- **Executor** (`jarvis_executor.alarm.execute_alarm`): re-verifies the standing approval's passkey signature over the rule as stored now, then checks the number (id and keyed hash, verified, not revoked), stop-all, the finding the call was queued for (still trusted, unacknowledged, under a day old), the caps (dial attempts in 24 h, counting calls in flight and failed ones, and the gap), and the outbound rate limits (#70), then dials with no transaction open. Calls stuck in `calling` are swept to `failed` and never re-dialled; a provider answer that arrives after the sweep is logged (`execute.done_late`) without changing the outcome.
- **Telephony** (`jarvis_executor.telephony`): a `Telephony` interface, a fake provider (records calls; used by CI, evals and smoke) and a Twilio adapter over plain REST with an API key through the new `telephony` egress purpose. That purpose allows only `POST .../Accounts/AC…/Calls.json` and `GET .../Calls/CA….json` on `api.twilio.com`. The script is inline TwiML `<Say>` twice: no `<Gather>`, no URL, no status callback.
- **Not built here:** Settings, Emergency calls in the app, and the live call at the gate (slice 2).

## Consequences
- ADR 0022 gains a second approval type (standing, rule-scoped). Track A and the owner agree before slice 1; the executor interface (payload schema, DLP fields, rate-limit key, egress purpose) is otherwise used as designed.
- New egress purpose `telephony` in the protected egress module; new variables `JARVIS_TWILIO_*` (secret values never in logs or chat).
- The alarm can't ring while the laptop host is off or asleep; the app says so.
