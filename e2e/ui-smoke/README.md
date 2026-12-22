# UI smoke test

Walks every screen of the web app in a real browser, at iPhone width (390x844) and desktop width (1440x900), against the real core. It runs locally, and in CI as the "UI smoke (headless browser)" job (#571), which uses the runner's Chrome and binds the core to 127.0.0.1 (`UI_SMOKE_HOST`).

What it uses:
- **The core:** the real core from source with the scripted fake model (`infra/scripts/smoke_core.py`'s answers), a fresh local Postgres database, and the web build served at `/app/`. No model API is called and nothing costs money.
- **The browser:** Playwright drives the Edge (or Chrome) already installed on the machine. Playwright downloads no browser.
- **Passkeys:** the browser's virtual WebAuthn authenticator (Chrome DevTools Protocol `WebAuthn.addVirtualAuthenticator`). Every ceremony is the real one. The app has no test bypass.

## What it checks
- **Phone:**
  - first-owner setup with the bootstrap token;
  - an empty chat, then a full chat turn with the fake model;
  - Tasks, a task's suggestions, and a business task;
  - proposing web pages, which creates two approvals. One is approved with the passkey and the executor runs it; the other is rejected;
  - More and the phone tab bar;
  - Commitments, People, Inbox, Decision Log, Drafts, Engineering, Other assistants, Activity and Calendar;
  - Settings: every section, Gmail, Devices and Emergency alerts;
  - the kill switch on, then off (passkey step-up);
  - linking a new device.
- **Desktop:**
  - linking this device with the phone's code, the real device-linking flow;
  - Chat, Tasks, Approvals and the side rail;
  - the same list screens and Settings;
  - a chat turn.
- **On every screen:** a screenshot, and no page errors, console errors, failed requests, 5xx responses or controls cut off at the right edge. 4xx responses are listed in the report.

## Run it
You need Docker Desktop, Node.js 22 or newer, and Microsoft Edge or Google Chrome.

1. Start a Postgres with pgvector and a dev container on their own network. The container publishes the core on the host's `127.0.0.1` only. The database password is a throwaway local one; pick your own:
   ```bash
   docker network create jarvis-e2e-net
   docker run -d --name jarvis-e2e-db --network jarvis-e2e-net -e POSTGRES_USER=jarvis -e POSTGRES_PASSWORD=<local-password> pgvector/pgvector:pg17
   docker build -f infra/docker/dev.Dockerfile -t jarvis-dev:local .
   MSYS_NO_PATHCONV=1 docker run -d --name jarvis-e2e-dev --network jarvis-e2e-net -p 127.0.0.1:8770:8770 -v "$(pwd):/src" jarvis-dev:local
   MSYS_NO_PATHCONV=1 docker exec -w /src jarvis-e2e-dev bash infra/scripts/install-dev.sh /venv2/bin/python
   ```
2. Build the web app for same-origin serving:
   ```bash
   cd apps/mobile && npm ci --ignore-scripts && EXPO_PUBLIC_API_URL=same-origin npx expo export --platform web --output-dir dist && cd ../..
   ```
3. Start the core. It needs a fresh database every run, because first-owner setup works only once:
   ```bash
   MSYS_NO_PATHCONV=1 docker exec -w /src -e SMOKE_ADMIN_DATABASE_URL=postgresql://jarvis:<local-password>@jarvis-e2e-db:5432/postgres \
     jarvis-e2e-dev bash -lc 'export PATH=/venv2/bin:$PATH; bash e2e/ui-smoke/run-core.sh 8770'
   ```
   Leave it running. It writes the bootstrap token to `e2e/ui-smoke/.state/bootstrap` (git-ignored, mode 0600) and prints no secret.
4. In another terminal, run the test:
   ```bash
   cd e2e/ui-smoke
   PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --ignore-scripts
   npx playwright test
   ```
   - `UI_SMOKE_CHANNEL=chrome` uses Chrome instead of Edge.
   - `UI_SMOKE_HEADED=1` shows the browser window.

## Results
- **Screenshots:** `e2e/screenshots/phone/` and `e2e/screenshots/desktop/`, numbered in run order (git-ignored).
- **Report:** `e2e/ui-smoke/.state/report.json`, one entry per screen with its errors, 4xx responses and cut-off controls.
- **Summary:** the run ends with "UI smoke: N/M screens passed" and one line per failing screen. A failing screen fails the test, but every screen still runs.

## Notes
- Approving a web-page fetch ends in "It didn't go through" locally: the executor's fetch can't reach the internet from the dev container. That's expected; the test checks that the executor ran and the card shows its result.
- `serve.py` is `smoke_core.py` with a host argument: inside the container it listens on `0.0.0.0`, and the container publishes the port on `127.0.0.1` only. It refuses to run unless `JARVIS_ENVIRONMENT=local`.
- Playwright is pinned in this folder's own `package.json` and lockfile. It is not an app dependency.
- `portfolio.pw.js` (with `portfolio.config.js`) takes the portfolio screenshots in `docs/portfolio/screenshots/`, at 1280x800 with made-up names. It needs a fresh core because it does first-owner setup. Run it with `npx playwright test -c portfolio.config.js`. CI doesn't run it: the default config only matches `*.spec.js`.
