# Staging end-to-end test

A full pass over the web app on **real staging**, with the real model and the owner's real (synced) data, at iPhone width (390x844, touch) and desktop width (1440x900). It is separate from the CI ui-smoke (`e2e/ui-smoke/`), which uses a fake model and seeded data. Run it before and after a UI change to see how the real app behaves (#612).

It is not run in CI: it signs in to the owner's staging account and spends real model money.

## It only touches what it created
It drives the owner's real account, so:
- Every run has a marker (`RUN`, from `E2E_RUN` or the clock). Everything it creates carries it: task titles, captures, the test contact's name, a page link (`?e2e=<run>`), the draft's text, an extra passkey's name.
- It approves, rejects, edits, accepts, dismisses, forgets and revokes only items with the marker, or the tasks it started (by id). It never acts on the first item in a list.
- Where an item can't carry the marker (a calendar event from an email, a GitHub filing), the check runs only when no approvals are waiting, so the one new approval is its own. Otherwise it is skipped.
- Settings are recorded before the flows suite changes anything. They are restored at the end in `finally`, from a fresh sign-in, and then checked.
- It never presses Discard, Delete, Forget or Revoke on the owner's items. `SKIPPED` lists those controls.

What it does leave:
- the chat prompts and their tasks (marked done at the end);
- the audit log (append-only, by design);
- with the flows suite, one Gmail draft in Drafts (never sent);
- a test push notification on the owner's devices.

A check with nothing of its own to act on is recorded as **skipped**, not passed.

## What it covers
- **`screens.spec.js`:** every tab and screen at both widths, and the controls on each.
  - It checks for page errors, console errors, failed requests and 5xx, and for controls cut off at the right edge.
  - It also covers loading, empty and error (offline) states, reload, back navigation, pull to refresh (phone), dark mode, and sign out then back in.
  - Test items it creates carry the run marker and are closed or removed again. Drafts and engineering items are opened, but never discarded.
  - `SKIPPED` lists the controls it does not press, and why.
- **`chat.spec.js`:** 30 real prompts to the assistant. The categories are facts with sources, planning, writing, business and the board, reading a web page (approved with the passkey), an engineering fix request, ambiguous prompts, follow-ups, a long prompt and the limits.
  - It records each reply, the task it started, the task's messages, verification and sources, and the latencies. They go to `.state/chat-answers.json`, for a person to grade.
  - A plan's "Go ahead" is confirmed. A task with no result in 5 minutes fails.
  - Prompts that store something (a promise, a fact to remember) name a test contact, `Testcontact <run>`, never a real person. At the end, the run cleans up its own items:
    - dismisses what its tasks held back;
    - marks its tasks done;
    - dismisses or completes its commitments;
    - forgets the test contact.
- **`flows.spec.js`:** the approval flows and the safety switches.
  - A Gmail reply draft: propose, approve with the passkey, then the result. It goes to Gmail **Drafts** and is never sent.
  - A calendar event is proposed and then rejected.
  - A web page proposed (with the run marker in its link) and rejected, and a test capture's commitment edited, accepted and completed.
  - The kill switch on (a chat message must be held back) and off.
  - Stop all outbound on and off, and four settings changed and restored.
  - A second passkey on this device, named with the run marker, added and then revoked. That device only: its name must match exactly one device. Most authenticators refuse a second passkey, and then this is skipped.
  - Notifications on, test and off, and the Emergency alerts screen (calls stay off).
  - Opt-in: `FILE_GITHUB_ISSUE=1` files one GitHub issue from an engineering item. `REPLACE_RECOVERY_CODES=1` replaces the recovery codes; this cancels the owner's old codes, and the new ones are never printed or saved, so create a fresh set on your own device afterwards.

## Cost guard
`spend.sh` reads staging's model spend for the day from `llm_usage` over `railway ssh` (read-only; it prints only a total). The chat suite checks it before every prompt. It stops when the spend passes `SPEND_LIMIT_USD` (default `3`), or when the spend can't be read (it fails closed). The app's own daily cap still applies.

## The test device
The browser is a linked device named `e2e-test`. Its passkey lives in Chrome's virtual WebAuthn authenticator. The credential, including its private key, is saved to `.state/credential.json`, which is git-ignored, so later runs reuse it. Step-ups (approvals, the kill switch off) then run with no owner action.

Link it once:
1. On your phone, open Settings → Devices → **Link a new device**.
2. Run this, with the code:
   ```bash
   cd e2e/staging-full
   PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --ignore-scripts
   LINK_CODE=XXXX-XXXX-XXXX node link.mjs
   ```
3. Confirm the match number it prints on your phone.

A passkey's sign count moves with every use, so run one suite at a time. Each suite saves the credential again when it ends. To retire the device, open Settings → Devices → **Revoke e2e-test** and delete `.state/`.

## Run it
You need Node.js 22 or newer, Google Chrome, and for the cost guard the Railway CLI, logged in.
```bash
cd e2e/staging-full
npx playwright test screens.spec.js
npx playwright test chat.spec.js
npx playwright test flows.spec.js
```
- `E2E_HEADED=1` shows the browser.
- `STAGING_URL` points at another deployment.
- `PROMPTS=bills,flight` runs only those prompts, plus the prompts they follow up on.
- `E2E_PERSON` names someone in your People for the read-only "who is" prompt (default `Sam`).
- `E2E_RUN` sets the run marker (`e2e-` and at least 6 letters or digits, as a run prints it), for example to clean up after an interrupted run.
- `CHAT_SUITE=chat-rerun` writes a partial rerun to its own result files.
- `FLOW_DRAFT=0` skips the Gmail draft in a rerun of the flows suite.

## Results
- `.state/screens.json`, `.state/chat.json` and `.state/flows.json`: one entry per check, with pass, fail or skip, its errors and a screenshot path.
- `.state/chat-answers.json`: every prompt with its full answer.
- `.state/screenshots/`: the screenshots.
- `inventory.mjs` dumps each screen's accessibility tree to `.state/inventory/`, to see which controls a screen has.

Everything under `.state/` is git-ignored. It holds the owner's data; don't share it.
