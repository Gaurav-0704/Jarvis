# Emergency calls: operator guide

> **Phone calls are off by default** (owner decision 2026-12-06). The emergency alarm is **repeated push notifications** (5, 15, 30 minutes, then hourly, until you mark the alert as seen; see Settings › Emergency alerts). Turn calls on only if you want them: set `JARVIS_EMERGENCY_CALLS_ENABLED=true` in `~/.jarvis/laptop.env`, set up Twilio as below, and restart the core.

Phase 8 (ADR 0038). The server can phone **your own verified number** when a serious security alert stays unanswered. This page covers what a call says, when it comes, how to turn it on, and how to set up the phone provider. Variables are given **by name only**: never put a value in this repo, in chat or in a log.

> **Existing laptop installs, once, whether or not you use calls:** run `bash infra/laptop/init-secrets.sh` before the next `up`. It adds the new, empty `twilio_api_key_secret` file and keeps every other secret. Without it the stack doesn't start ("secret file not found").

## What a call is
- **Who is called:** only your own number, after you verify it. Nobody else, and never emergency services.
- **When:** a Guardian finding of a calling kind (`audit_check_failed`, `self_audit_failed`, `recovery_used`) that you haven't marked as seen in the app. The rules:
  - The push goes first. The call comes only after the wait (10 minutes by default).
  - At most 3 calls a day, at least 15 minutes apart.
  - Only for an alert less than a day old.
  - The wait and limits are in the approval you signed; changing them means signing again.
- **What it says:** "This is your personal assistant. There is an urgent security alert. Please open the app." That's all: no details, no numbers, no name. There is no keypad menu. You acknowledge the alert in the app.
- **What stops it:**
  - **Stop all outbound** stops every call.
  - The **kill switch** does not stop the emergency call: it stops agents, not your own alarm.
  - Turning emergency calls off in Settings stops them at once, without a passkey.
- **When it can't call:** while the server is off or asleep. The laptop must be on and awake.
- **If the alarm breaks:** if a call can't be placed for a reason only you can fix (a revoked passkey, an expired approval, a number that is no longer verified), you get a security finding and a push saying so.

## Turning it on (Settings → Emergency calls)
1. **Save your number** in international format (`+` and the country code, e.g. `+15551234567`). This needs a passkey check.
2. **Approve the verification call** with your passkey. Your phone rings and a voice reads a six-digit code twice.
3. **Type the code.** It works for 10 minutes, with five tries.
4. **Turn on emergency calls** and approve with your passkey. You are signing the rule: the number, the alert kinds, the wait and the limits. It lasts a year.
5. **Test call:** one an hour, after a passkey check and your passkey approval. It says only that this is a test.

Replacing the number turns emergency calls off. You then verify the new number and turn them on again.

## Provider set-up (Twilio)
Calls go out through Twilio's REST API. The server uses an **API key**, not the account's main auth token. Nothing calls back into your server: there is no webhook and no public port.

| Variable | What it is | Where it goes |
|---|---|---|
| `JARVIS_TELEPHONY_PROVIDER` | `twilio` (or `fake` for tests; unset: no calls) | Laptop: `~/.jarvis/laptop.env`. Railway: service variables |
| `JARVIS_TWILIO_ACCOUNT_SID` | The account id (starts `AC`) | Same |
| `JARVIS_TWILIO_API_KEY_SID` | The API key's id (starts `SK`) | Same |
| `JARVIS_TWILIO_FROM_NUMBER` | Your Twilio voice number, international format | Same |
| `JARVIS_TWILIO_API_KEY_SECRET` | The API key's secret | Laptop: **the secrets folder**, with `bash infra/laptop/set-secret.sh twilio_api_key_secret` (input hidden), never in `laptop.env`. Railway: a sealed variable |
| `JARVIS_EMERGENCY_WAIT_MINUTES`, `JARVIS_EMERGENCY_MAX_PER_DAY`, `JARVIS_EMERGENCY_MIN_GAP_MINUTES` | Optional. The defaults written into a new approval (10, 3, 15) | `laptop.env` or service variables |

Steps:
1. **Check the cost first.**
   - A Twilio voice number has a monthly fee, and each call is charged per minute. Check the current prices on Twilio's pricing page before you buy.
   - A trial account may be enough for a test: it calls verified numbers only, with trial credit.
2. **In the Twilio console:**
   - get a voice-capable number;
   - create an API key (Standard);
   - keep its secret in your password manager.
3. **Laptop:**
   - Add the four plain variables to `~/.jarvis/laptop.env`.
   - Run `bash infra/laptop/set-secret.sh twilio_api_key_secret` and paste the secret (hidden).
   - Restart the core: `docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d --force-recreate core` (it reads secrets only at start).
4. **In Settings → Emergency calls:** the "no phone provider" notice disappears. Make a test call.

The self-audit checks that the variables are well formed. The server reaches Twilio only through its egress allowlist: creating or reading a call at `api.twilio.com`, nothing else (no SMS).
