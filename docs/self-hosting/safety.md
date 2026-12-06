# Safety switches and the self-audit

## Two switches (Settings)
| Switch | What it stops | Turning it off |
|---|---|---|
| **Kill switch** | Every agent action. Agents can't work or propose, and the executor runs no approved action. The one exception is your own emergency call: the alarm still rings | Needs a passkey check |
| **Stop all outbound** | Everything leaving the system, even actions you already approved (drafts, calendar events, calls, the emergency call included). Agents keep working and proposing | Needs a passkey check |

Turning either **on** needs no passkey: stopping must be easy. Pull the kill switch when something looks wrong, then read **Settings > Security** and **Activity**.

## The Guardian and the security report
The Guardian is code, not a model. It reads the activity log and raises **findings**, each with a fixed notification. Findings include:
- bursts of failed sign-ins or passkey checks;
- a recovery code used;
- a new passkey or a removed device;
- the kill switch turned off;
- a spend cap reached;
- the activity-log check failing;
- failed or stale backups;
- an emergency call that couldn't be placed.

**Settings > Security** shows the open findings and the activity-log check, with counts of devices, sessions and recovery codes, model spend, and (to the account that set the server up) the latest self-audit and backup. You get the report weekly, on Monday morning. It only reports: what you do about a finding is your call.

## The self-audit
A read-only check of your instance's configuration, database roles, keys, backups and providers. It never prints a secret's value, only whether one is set, missing or malformed. It runs daily on its own, and a failure becomes a finding. To run it yourself:
```bash
docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env exec -T core python -m jarvis_core.selfaudit --no-probe
```
It ends with `Summary: N pass, N warn, N fail, N skip`. Fix each `FAIL` as its line says; a `WARN` is worth reading.

## If a device is lost
1. On another device: **Settings > Devices**, revoke the lost one (a passkey check). Its sessions end at once.
2. If you lost every passkey: sign in with a **recovery code** (Settings > Recovery codes, made in advance), then add a new passkey. Every other session is signed out.
