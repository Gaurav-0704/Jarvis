# Your AI key and spend caps

Every model call goes through one gateway in the server, using **your own Anthropic Console API key**:
- the data-loss filter redacts card numbers, account numbers, SSNs, passwords and one-time codes first;
- the spend guard checks the caps;
- each call's cost is recorded.

No call uses anyone else's key or account.

## Where the key lives
- It is a file in your secrets folder: `~/.jarvis/secrets/anthropic_api_key`, readable only by the server's user.
- It is never in the settings file, the database, a log or this repository.
- `install.sh` asks for it once, hidden. To add or replace it later:
  ```bash
  bash infra/laptop/set-secret.sh anthropic_api_key
  docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d --force-recreate core
  ```
  The input is hidden, and Enter alone empties it (model calls stop). A value that doesn't look like an Anthropic key is refused.
- Use a key from a Console **workspace with its own spend limit**. A key is a credential: if it leaks, revoke it in the Console and set a new one as above.

## Spend caps
The server stops model calls before a call could pass a cap. It fails closed: a call that might cross the line doesn't run.
- **Defaults: $5 a day, $20 a month.** Days and months follow your time zone (**Settings > Time zone**).
- **Where you see them:** spend so far is in **Settings > Model spend** and in the security report.
- **When a cap is reached:** calls stop until the next day or month. The Guardian records a finding, shown in **Settings > Security**.

To change them, set them in `~/.jarvis/laptop.env` and restart the core:
```
JARVIS_LLM_DAILY_BUDGET_USD=3
JARVIS_LLM_MONTHLY_BUDGET_USD=15
```
```bash
docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d core
```
Your Anthropic Console limit is the outer cap either way.

## Your data and the model provider
- **What goes to the provider:** only what a task needs, after the data-loss filter.
- **Training:** Anthropic's commercial terms for API use say API inputs and outputs aren't used to train its models by default. Read their current terms; this page isn't a promise on their behalf.
- **Untrusted content:** email and web text are read by agents that have no action tools, so text in an email can't make the assistant act.
