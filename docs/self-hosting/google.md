# Gmail and calendar: your own Google client

Each instance uses **its own Google Cloud project and OAuth client** (ADR 0039, decision D5). Your mail goes only between Google and your computer, and no app run by anyone else is in the path. This is also why there is no shared, Google-verified app: each instance has its own redirect address on its own tailnet name.

## What the assistant asks Google for
| Scope | Why | When |
|---|---|---|
| `gmail.readonly` | Read your inbox for bills, invites, orders and deadlines | When you connect |
| `gmail.compose` | Create **drafts** you approve. It can't send: there is no send scope | Only if you turn on drafts |
| `calendar.app.created` | Create events on a calendar **the app creates**, never your other calendars | Only if you turn on calendar |

Never requested: `gmail.send`, Gmail settings, or full calendar access. A grant wider than what was asked for is refused and revoked.

## Set-up, step by step
Google renames console pages from time to time. The names below were right when written; look for the same thing if they differ.

1. **Create the project.** Go to console.cloud.google.com, create a project (for example "My assistant").
2. **Enable the APIs.** In **APIs & Services > Library**, enable **Gmail API**. If you'll use calendar events, enable **Google Calendar API** too.
3. **Set up the consent screen** (**Google Auth Platform** or **OAuth consent screen**):
   - User type **External**, publishing status **Testing**;
   - add **your own Google account as a test user**;
   - under data access (scopes), add the scopes from the table above that you'll use.
4. **Create the client.** **Clients** (or **Credentials > Create credentials > OAuth client ID**):
   - type **Web application**;
   - authorised redirect URI exactly `https://jarvis.<your tailnet name>/app/google-callback`.
5. **Copy the client ID** into `~/.jarvis/laptop.env`:
   ```
   JARVIS_GOOGLE_CLIENT_ID=<the client id>
   JARVIS_GOOGLE_REDIRECT_URI=https://jarvis.<your tailnet name>/app/google-callback
   ```
6. **Store the client secret** in the secrets folder (input hidden), then restart:
   ```bash
   bash infra/laptop/set-secret.sh google_client_secret
   docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d --force-recreate core
   ```
7. **Connect.** In the app: **Settings > Gmail > Connect Gmail** (a passkey check), then sign in to Google and allow.

Keep the client ID and secret in your password manager. Never paste them into chat, an issue or this repository.

## The 7-day limit in Testing
While your consent screen is in **Testing**, Google expires the refresh token after **7 days**. Gmail then shows "needs reconnect" in Settings; connect again (step 7), about weekly. This is the documented default (decision D6).

Google also lets an app be **In production** without verification for personal use, with an "unverified app" warning and a user cap. That may avoid the weekly reconnect. Its current rules are on Google's own pages; read them before you switch, because the restricted Gmail scopes come with conditions. Verification proper (a paid third-party security assessment for restricted scopes) makes no sense for one person's instance.

If your app leaves Testing, Google asks for a privacy policy URL. That policy is yours, as the operator of your instance. [The project's policy](../privacy-policy.md) can be your starting point.

## Disconnecting
**Settings > Gmail > Disconnect** revokes the grant at Google and deletes everything synced from it (the emails and the items found in them). You get a deletion receipt in the app. Copies in your encrypted backups expire by date: see [backups.md](backups.md).
