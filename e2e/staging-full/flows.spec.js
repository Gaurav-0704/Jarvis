// Approval flows, safety switches and settings on real staging (README.md).
//
// This drives the owner's real account, so it acts only on what it created:
// - Every item it makes carries this run's marker (RUN): a draft's text, a
//   page link, a capture, a passkey's name. Approve, reject, edit, accept and
//   revoke act only on the card or row with that marker.
// - Where an item can't carry the marker (a calendar event from an email, an
//   engineering filing), the check needs an empty approval queue first, so
//   the single new approval is the run's own. Otherwise it skips.
// - Settings are recorded first and restored at the end, in `finally`, from
//   a fresh sign-in, and then checked.
//
// What can leave the system, and only when asked for:
// - a Gmail draft (never sent; FLOW_DRAFT=0 skips it): a reply to the email
//   whose subject is FLOW_EMAIL_SUBJECT (default "Gate check");
// - one GitHub issue, only with FILE_GITHUB_ISSUE=1;
// - recovery codes are replaced only with REPLACE_RECOVERY_CODES=1. That
//   cancels the owner's old codes; the new ones are never printed or saved,
//   so the owner must create a fresh set on their own device afterwards;
// - one test push notification to the owner's own devices.
// A calendar event and a web page are proposed and then rejected.
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { chromium, expect, test } from '@playwright/test';

import {
  BASE,
  PHONE,
  RUN,
  STATE,
  approvalCard,
  closeView,
  escapeRe,
  open,
  pendingApprovals,
  recorder,
  restoreSettings,
  saveCredential,
  settle,
  signedIn,
  skip,
  snapshotSettings,
  virtualAuthenticator,
  watch,
} from './lib.js';

const EMAIL_SUBJECT = process.env.FLOW_EMAIL_SUBJECT ?? 'Gate check';
const ENGINEERING_MATCH = new RegExp(process.env.FLOW_ENGINEERING_MATCH ?? 'Decision Log', 'i');
const DRAFT_TEXT = `Thanks, noted. (End-to-end test draft ${RUN}; not sent.)`;
const TOKEN = `tape-${RUN}`; // survives the capture being reworded into a reminder
const DONE = /Done\.|didn't go through|Not run:/;

/** A task the chat suite started on this machine (by its prompt id), if any. */
function chatTask(id) {
  const file = join(STATE, 'chat-answers.json');
  if (!existsSync(file)) return null;
  return JSON.parse(readFileSync(file, 'utf8')).find((a) => a.id === id && a.task_id)?.task_id ?? null;
}

test('flows: approvals, switches and settings on staging', async ({ browser }) => {
  test.setTimeout(60 * 60 * 1000);
  const rec = recorder('flows');
  const view = { ...(await signedIn(browser, PHONE)), size: 'phone' };
  const { page } = view;
  const check = (name, body, opts) => rec.check(view, name, body, opts);
  let snap = null;
  try {
    await check('settings-snapshot', async () => {
      snap = await snapshotSettings(page);
      return JSON.stringify(snap);
    });
    if (!snap) throw new Error("couldn't record the settings; not changing anything");

    // ---------- Reply draft: propose, approve with the passkey, result ----------
    await check('email-reply-draft', async () => {
      if (process.env.FLOW_DRAFT === '0') skip('FLOW_DRAFT=0');
      await open(page, '/inbox');
      await page.getByRole('button', { name: new RegExp(`^Email from .*: ${escapeRe(EMAIL_SUBJECT)}`) }).first().click();
      await settle(page);
      await page.getByLabel('Reply text').fill(DRAFT_TEXT);
      await page.getByRole('button', { name: 'Propose draft' }).click();
      await page.getByRole('button', { name: 'Open Approvals' }).click({ timeout: 30_000 });
      await settle(page);
      const card = approvalCard(page, RUN);
      await expect(card).toBeVisible({ timeout: 30_000 });
      await card.getByRole('button', { name: /^Approve: / }).click();
      await expect(card.getByText(DONE)).toBeVisible({ timeout: 120_000 });
      const text = (await card.innerText()).replace(/\s+/g, ' ');
      if (!/Done\./.test(text)) throw new Error(`draft not created: ${text.slice(0, 300)}`);
      return text.slice(0, 400);
    });

    // ---------- A web page: propose on the chat suite's task, then reject ----------
    await check('web-page-propose-reject', async () => {
      const task = chatTask('course-pricing');
      if (!task) skip('no business task from the chat suite on this machine (run chat.spec.js first)');
      await open(page, `/task/${task}`);
      await page.getByLabel('Page links').fill(`https://example.com/?e2e=${RUN}`);
      await page.getByRole('button', { name: 'Ask to read these pages' }).click();
      await page.waitForTimeout(2000);
      await open(page, '/approvals');
      const card = approvalCard(page, RUN);
      await expect(card).toBeVisible({ timeout: 30_000 });
      await card.getByRole('button', { name: /^Reject: / }).click();
      await expect(card.getByRole('button', { name: /^Reject: / })).toHaveCount(0, { timeout: 15_000 });
      return 'proposed with the run marker, then rejected';
    });

    // ---------- Calendar event from an email: propose, then reject ----------
    await check('calendar-event-propose-reject', async () => {
      if ((await pendingApprovals(page)) > 0) skip('approvals are waiting; not touching the queue');
      await open(page, '/inbox');
      const add = page.getByRole('button', { name: "Add to my assistant's calendar" });
      const emails = page.getByRole('button', { name: /^Email from / });
      const n = Math.min(await emails.count(), 25);
      let found = false;
      for (let i = 0; i < n && !found; i += 1) {
        await open(page, '/inbox');
        await emails.nth(i).click();
        await settle(page);
        if (await add.count()) found = true;
      }
      if (!found) skip('no email with a datable item in the first 25');
      await add.first().click();
      await page.getByRole('button', { name: 'Open Approvals' }).click({ timeout: 30_000 });
      await settle(page);
      const rejects = page.getByRole('button', { name: /^Reject: / });
      expect(await rejects.count(), 'exactly the one new approval').toBe(1);
      const name = await rejects.first().getAttribute('aria-label');
      expect(name).toMatch(/calendar|event/i);
      await rejects.first().click();
      await expect(rejects).toHaveCount(0, { timeout: 15_000 });
      return `proposed and rejected: ${name}`;
    });

    // ---------- Engineering: file one GitHub issue (opt-in) ----------
    await check('engineering-file-github-issue', async () => {
      if (process.env.FILE_GITHUB_ISSUE !== '1') skip('FILE_GITHUB_ISSUE is not 1');
      if (!chatTask('eng-fix-short') && !chatTask('eng-fix')) skip('no engineering task from the chat suite on this machine');
      if ((await pendingApprovals(page)) > 0) skip('approvals are waiting; not touching the queue');
      await open(page, '/engineering');
      const item = page.getByLabel(/^Engineering item: /).filter({ hasText: ENGINEERING_MATCH });
      expect(await item.count(), 'exactly one matching engineering item').toBe(1);
      await item.getByRole('button', { name: 'File on GitHub' }).click();
      await open(page, '/approvals');
      const approves = page.getByRole('button', { name: /^Approve: / });
      expect(await approves.count(), 'exactly the one new approval').toBe(1);
      expect(await approves.first().getAttribute('aria-label'), 'the new approval files a GitHub issue').toMatch(/GitHub|issue/i);
      await approves.first().click();
      await expect(page.getByText(DONE).first()).toBeVisible({ timeout: 120_000 });
      return (await page.getByText(DONE).first().innerText()).slice(0, 300);
    });

    // ---------- A test capture: becomes a suggestion; edit, accept, complete ----------
    await check('commitment-capture-edit-accept-complete', async () => {
      await open(page, '/tasks');
      await page.getByLabel('Quick capture').fill(`E2E test ${RUN}: buy one roll of ${TOKEN}`);
      await page.getByRole('button', { name: 'Capture' }).click();
      const mine = (button) =>
        page.locator('div').filter({ hasText: TOKEN }).filter({ has: page.getByRole('button', { name: button, exact: true }) }).last();
      const show = async (tab) => {
        await open(page, '/commitments');
        await page.getByRole('tab', { name: tab, exact: true }).click();
        await settle(page);
      };
      await expect(async () => {
        await show('Suggested');
        await expect(mine('Accept')).toBeVisible({ timeout: 2000 });
      }).toPass({ timeout: 120_000, intervals: [5000] });
      await mine('Edit').getByRole('button', { name: 'Edit', exact: true }).click();
      await page.getByLabel(/^(Reminder|What was promised)$/).first().fill(`Buy one roll of ${TOKEN} (edited)`);
      await page.getByRole('button', { name: 'Save', exact: true }).first().click();
      await show('Suggested');
      await expect(page.getByText(`${TOKEN} (edited)`).first()).toBeVisible();
      await mine('Accept').getByRole('button', { name: 'Accept', exact: true }).click();
      await show('Open');
      await mine('Complete').getByRole('button', { name: 'Complete', exact: true }).click();
      await show('Done');
      await expect(page.getByText(`${TOKEN} (edited)`).first()).toBeVisible();
      return 'captured, edited, accepted, completed';
    });

    // ---------- Kill switch: on, a chat message is held, off ----------
    await check('kill-switch-on-blocks-agents', async () => {
      await open(page, '/settings');
      const sw = page.getByRole('switch', { name: 'Kill switch' });
      await sw.scrollIntoViewIfNeeded();
      if (await sw.isChecked()) skip('the kill switch was already on');
      await sw.click();
      await expect(page.getByText(/Kill switch on/).first()).toBeVisible({ timeout: 15_000 });
      await open(page, '/');
      await page.getByLabel('Message', { exact: true }).fill(`E2E test ${RUN}: kill switch check, no action needed.`);
      await page.getByRole('button', { name: 'Send' }).click();
      const held = page.getByText(/The assistant is paused \(kill switch is on\)/).last();
      await expect(held).toBeVisible({ timeout: 30_000 });
      return held.innerText();
    });

    await check('kill-switch-off-step-up', async () => {
      await open(page, '/settings');
      const sw = page.getByRole('switch', { name: 'Kill switch' });
      await sw.scrollIntoViewIfNeeded();
      if (!(await sw.isChecked())) skip('the kill switch is not on');
      await sw.click();
      await expect(page.getByText(/Kill switch off/).first()).toBeVisible({ timeout: 30_000 });
      await expect(sw).not.toBeChecked();
    });

    // ---------- Stop all outbound: on, off ----------
    await check('stop-outbound-on-off', async () => {
      await open(page, '/settings');
      const sw = page.getByRole('switch', { name: 'Stop all outbound' });
      await sw.scrollIntoViewIfNeeded();
      if (await sw.isChecked()) skip('outbound was already stopped');
      await sw.click();
      await expect(sw).toBeChecked({ timeout: 15_000 });
      await expect(page.getByText(/On: nothing leaves the system/)).toBeVisible();
      await sw.click(); // step-up passkey
      await expect(sw).not.toBeChecked({ timeout: 30_000 });
    });

    // ---------- Settings values: change, check, restore ----------
    for (const [field, button, change] of [
      ['Assistant name', 'Save name', (v) => `${v} E2E`],
      ['Time zone', 'Save time zone', (v) => (v === 'America/Chicago' ? 'America/Denver' : 'America/Chicago')],
      ['Ask me first above (US dollars)', 'Save amount', (v) => (Number(v) + 0.5).toFixed(2)], // raising: step-up
      ['Emails Jarvis reads per day', 'Save limit', (v) => String(Number(v) + 1)], // raising: step-up
    ]) {
      await check(`settings-${field.split(' ')[0].toLowerCase()}-change-restore`, async () => {
        await open(page, '/settings');
        const input = page.getByLabel(field, { exact: true });
        await input.scrollIntoViewIfNeeded();
        const original = snap.fields[field];
        const next = change(original);
        await input.fill(next);
        await page.getByRole('button', { name: button }).click();
        await expect(page.getByRole('button', { name: button })).toBeDisabled({ timeout: 30_000 });
        await page.reload();
        await settle(page);
        await expect(page.getByLabel(field, { exact: true })).toHaveValue(next);
        await page.getByLabel(field, { exact: true }).fill(original);
        await page.getByRole('button', { name: button }).click();
        await expect(page.getByRole('button', { name: button })).toBeDisabled({ timeout: 30_000 });
        await page.reload();
        await settle(page);
        await expect(page.getByLabel(field, { exact: true })).toHaveValue(original);
        return `${original} -> ${next} -> ${original}`;
      });
    }

    // ---------- A second passkey on this device, then revoke exactly it ----------
    await check('devices-add-passkey-then-revoke', async () => {
      await open(page, '/settings');
      const name = `e2e-extra-${RUN}`;
      await page.getByLabel('Name for the new passkey on this device').fill(name);
      await page.getByRole('button', { name: 'Add a passkey on this device' }).click();
      const revoke = page.getByRole('button', { name: `Revoke ${name}`, exact: true });
      expect(await revoke.count(), 'no device with this name before').toBe(0);
      // One authenticator holds one passkey per account: the browser refuses
      // a second (excludeCredentials), and the app must say so.
      const refused = page.getByRole('alert').filter({ hasText: /already|registered/i });
      await expect(revoke.or(refused)).toBeVisible({ timeout: 30_000 });
      if (await refused.count()) skip(`the browser refused a second passkey; the app said: ${await refused.first().innerText()}`);
      // The screen shows no device ids: the name is unique to this run, and
      // it must match exactly one device (the one just added) before revoking.
      expect(await revoke.count(), 'exactly one device with this run\'s name').toBe(1);
      await revoke.click(); // revokes at once, no confirm step
      await expect(revoke).toHaveCount(0, { timeout: 30_000 });
      return `added ${name}, then revoked it`;
    });

    // ---------- Recovery codes (opt-in: cancels the owner's old codes) ----------
    await check('recovery-codes-replace', async () => {
      if (process.env.REPLACE_RECOVERY_CODES !== '1') skip('REPLACE_RECOVERY_CODES is not 1');
      await open(page, '/settings');
      const b = page.getByRole('button', { name: /^(Replace|Create) recovery codes$/ });
      await b.scrollIntoViewIfNeeded();
      await b.click();
      const confirm = page.getByRole('button', { name: /^(Yes, replace|Replace them|Confirm)/ });
      if (await confirm.count()) await confirm.first().click();
      const codes = page.getByLabel('New recovery codes');
      await expect(codes).toBeVisible({ timeout: 30_000 });
      // Count them; never read them into the log or the report.
      const count = await codes.evaluate((e) => e.innerText.split('\n').filter((l) => l.trim()).length);
      await page.getByRole('button', { name: "I've saved them" }).click();
      await expect(codes).toHaveCount(0); // hidden before the screenshot
      await settle(page);
      const left = await page.getByText(/unused recovery codes left/).first().innerText();
      return `${count} new codes shown (not recorded); ${left}`;
    });

    await check('emergency-alerts-calls-stay-off', async () => {
      await open(page, '/settings');
      await page.getByRole('heading', { name: 'Emergency alerts', exact: true }).scrollIntoViewIfNeeded();
      await expect(page.getByText(/Phone calls: off/)).toBeVisible();
      const turnOn = await page.getByRole('button', { name: 'Turn on emergency calls' }).count();
      return `phone calls off; "Turn on emergency calls" ${turnOn ? 'offered (not pressed)' : 'not offered'}`;
    });
  } finally {
    await closeView(view).catch(() => undefined);
    // ---------- Settings back to the snapshot, from a fresh sign-in ----------
    // A fresh context starts its passkey count from the clock, so its
    // step-ups (kill switch or outbound off) work whatever happened above.
    // Whatever fails here, the report is still written.
    try {
      if (snap) await finalRestore(browser, rec, snap);
      await notifications(rec);
    } finally {
      rec.save();
    }
  }
});

/** Restore the settings from a fresh sign-in; a failed sign-in is recorded, not thrown. */
async function finalRestore(browser, rec, snap) {
  let fixer;
  try {
    fixer = { ...(await signedIn(browser, PHONE)), size: 'phone' };
  } catch (e) {
    const error = `couldn't sign in to restore the settings: ${String(e.message ?? e).split('\n')[0]}`;
    rec.results.push({ suite: 'flows', size: 'phone', check: 'final-state-restored', status: 'fail', pass: false, error, bad: [], note: JSON.stringify(snap) });
    console.log(`FAIL phone final-state-restored :: ${error}`);
    return;
  }
  try {
    await rec.check(fixer, 'final-state-restored', async () => {
      const fixed = await restoreSettings(fixer.page, snap);
      await expect(fixer.page.getByText(/Phone calls: off/)).toBeVisible();
      return fixed.length ? `restored: ${fixed.join(', ')}` : 'nothing to restore';
    });
  } finally {
    await closeView(fixer).catch(() => undefined);
  }
}

/**
 * Notifications on, a test, then off. Web push doesn't work in an incognito
 * context (crbug.com/41124656), so this signs in from a persistent profile.
 * It runs last: nothing after it may use the other contexts' passkey counts.
 */
async function notifications(rec) {
  const dir = mkdtempSync(join(tmpdir(), 'jarvis-e2e-push-'));
  const ctx = await chromium.launchPersistentContext(dir, {
    channel: process.env.E2E_CHANNEL ?? 'chrome',
    headless: false, // push needs a headed browser
    viewport: PHONE,
    permissions: ['notifications'],
    baseURL: BASE,
  });
  const pp = ctx.pages()[0] ?? (await ctx.newPage());
  const push = { page: pp, watcher: watch(pp), size: 'phone', auth: await virtualAuthenticator(ctx, pp) };
  try {
    await rec.check(push, 'notifications-on-test-off', async () => {
      await pp.goto('/app/');
      await pp.getByRole('button', { name: 'Sign in with a passkey' }).click();
      await expect(pp.getByLabel('Message', { exact: true })).toBeVisible({ timeout: 30_000 });
      await open(pp, '/settings');
      const on = pp.getByRole('button', { name: 'Turn on notifications' });
      const test_ = pp.getByRole('button', { name: 'Send test notification' });
      await on.or(test_).first().scrollIntoViewIfNeeded();
      if (await on.count()) await on.click();
      await expect(test_).toBeVisible({ timeout: 30_000 });
      await test_.click();
      await expect(pp.getByLabel('Notification status')).toContainText(/Last delivered to this device: today/, { timeout: 30_000 });
      const status = await pp.getByLabel('Notification status').innerText();
      await pp.getByRole('button', { name: 'Turn off on this device' }).click();
      await expect(on).toBeVisible({ timeout: 30_000 });
      return `after the test: ${status}; then turned off`;
    });
  } finally {
    await saveCredential(push.auth).catch(() => undefined);
    await ctx.close();
    rmSync(dir, { recursive: true, force: true });
  }
}
