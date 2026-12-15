// Approval flows, safety switches and settings on real staging (README.md).
//
// Every switch and setting changed here is put back to the value it had.
// Step-ups run on the test device's virtual passkey, with no owner action.
//
// What can leave the system, and only when asked for:
// - a Gmail draft (never sent; FLOW_DRAFT=0 skips it): a reply proposed from the email whose subject
//   is FLOW_EMAIL_SUBJECT (default "Gate check"), approved with the passkey;
// - one GitHub issue, only with FILE_GITHUB_ISSUE=1, from an engineering item
//   whose title matches FLOW_ENGINEERING_MATCH;
// - recovery codes are replaced only with REPLACE_RECOVERY_CODES=1. That
//   cancels the owner's old codes; the new ones are never printed or saved,
//   so the owner must create a fresh set on their own device afterwards.
// - one test push notification to the owner's own devices.
// A calendar event is proposed and then rejected, never approved.
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { chromium, expect, test } from '@playwright/test';

import { BASE, PHONE, closeView, open, recorder, saveCredential, settle, signedIn, virtualAuthenticator, watch } from './lib.js';

const EMAIL_SUBJECT = process.env.FLOW_EMAIL_SUBJECT ?? 'Gate check';
const ENGINEERING_MATCH = new RegExp(process.env.FLOW_ENGINEERING_MATCH ?? 'Decision Log', 'i');
const DRAFT_TEXT = 'Thanks, noted. (End-to-end test draft from the assistant; not sent.)';
const DONE = /Done\.|didn't go through|Not run:/;

/** An approval card (static cards carry no label): the innermost box with its summary and risk badge. */
const cardOf = (page, summary) => page.locator('div').filter({ hasText: summary }).filter({ hasText: / risk/ }).last();

test('flows: approvals, switches and settings on staging', async ({ browser }) => {
  test.setTimeout(60 * 60 * 1000);
  const rec = recorder('flows');
  const view = { ...(await signedIn(browser, PHONE)), size: 'phone' };
  const { page } = view;
  const check = (name, body, opts) => rec.check(view, name, body, opts);
  try {
    // ---------- Reply draft: propose, approve with the passkey, result ----------
    let approvalSummary = null;
    await check('email-reply-draft-propose', async () => {
      if (process.env.FLOW_DRAFT === '0') return 'skipped (FLOW_DRAFT=0)';
      await open(page, '/inbox');
      await page.getByRole('button', { name: new RegExp(`^Email from .*: ${EMAIL_SUBJECT}`) }).first().click();
      await settle(page);
      await page.getByLabel('Reply text').fill(DRAFT_TEXT);
      await page.getByRole('button', { name: 'Propose draft' }).click();
      await expect(page.getByRole('button', { name: 'Open Approvals' })).toBeVisible({ timeout: 30_000 });
      await page.getByRole('button', { name: 'Open Approvals' }).click();
      await settle(page);
      const approve = page.getByRole('button', { name: /^Approve: .*(draft|reply)/i }).first();
      await expect(approve).toBeVisible({ timeout: 30_000 });
      approvalSummary = (await approve.getAttribute('aria-label')).replace(/^Approve: /, '');
      return approvalSummary;
    });

    await check('email-reply-draft-approve', async () => {
      if (process.env.FLOW_DRAFT === '0') return 'skipped (FLOW_DRAFT=0)';
      if (!approvalSummary) throw new Error('nothing proposed');
      await open(page, '/approvals');
      await page.getByRole('button', { name: `Approve: ${approvalSummary}` }).first().click();
      const card = cardOf(page, approvalSummary);
      await expect(card.getByText(DONE)).toBeVisible({ timeout: 120_000 });
      const text = await card.innerText();
      if (!/Done\./.test(text)) throw new Error(`draft not created: ${text.replace(/\s+/g, ' ').slice(0, 300)}`);
      return text.replace(/\s+/g, ' ').slice(0, 400);
    });

    // ---------- Calendar event: propose, then reject (nothing leaves) ----------
    await check('calendar-event-propose-reject', async () => {
      await open(page, '/inbox');
      // The first email with something datable on it.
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
      if (!found) return 'no email with a datable item in the first 25';
      await add.first().click();
      await page.getByRole('button', { name: 'Open Approvals' }).click({ timeout: 30_000 });
      await settle(page);
      const reject = page.getByRole('button', { name: /^Reject: .*(calendar|event)/i }).first();
      const summary = (await reject.getAttribute('aria-label')).replace(/^Reject: /, '');
      await reject.click();
      await expect(page.getByRole('button', { name: `Reject: ${summary}` })).toHaveCount(0, { timeout: 15_000 });
      return `proposed and rejected: ${summary}`;
    });

    await check('approvals-history-propose-again-reject', async () => {
      await open(page, '/approvals');
      const again = page.getByRole('button', { name: 'Propose again' }).first();
      if (!(await again.count())) return 'no rejected or failed approval to propose again';
      await again.click();
      await settle(page);
      const reject = page.getByRole('button', { name: /^Reject: / }).first();
      if (await reject.count()) await reject.click();
      return 'proposed again, then rejected';
    });

    // ---------- Engineering: file one GitHub issue (opt-in) ----------
    await check('engineering-file-github-issue', async () => {
      if (process.env.FILE_GITHUB_ISSUE !== '1') return 'skipped (FILE_GITHUB_ISSUE is not 1)';
      await open(page, '/engineering');
      const item = page.getByLabel(/^Engineering item: /).filter({ hasText: ENGINEERING_MATCH }).first();
      await expect(item).toBeVisible({ timeout: 15_000 });
      await item.getByRole('button', { name: 'File on GitHub' }).click();
      await open(page, '/approvals');
      const approve = page.getByRole('button', { name: /^Approve: .*(GitHub|issue)/i }).first();
      const summary = (await approve.getAttribute('aria-label')).replace(/^Approve: /, '');
      await approve.click();
      const card = cardOf(page, summary);
      await expect(card.getByText(DONE)).toBeVisible({ timeout: 120_000 });
      return (await card.innerText()).replace(/\s+/g, ' ').slice(0, 400);
    });

    // ---------- Test commitments (the screens suite's captures): edit, accept, complete, dismiss ----------
    await check('commitment-edit-accept-complete-dismiss', async () => {
      await open(page, '/commitments');
      await page.getByRole('tab', { name: 'Suggested', exact: true }).click();
      await settle(page);
      const cards = () => page.locator('div').filter({ hasText: /Buy printer paper/ }).filter({ has: page.getByRole('button', { name: 'Accept', exact: true }) });
      if (!(await cards().count())) return 'no "Buy printer paper" test capture to act on (run screens.spec.js first)';
      const first = cards().last();
      await first.getByRole('button', { name: 'Edit', exact: true }).click();
      const what = page.getByLabel(/^(Reminder|What was promised)$/).first();
      await what.fill('Buy printer paper (E2E test)');
      await page.getByRole('button', { name: 'Save', exact: true }).first().click();
      await settle(page);
      await expect(page.getByText('Buy printer paper (E2E test)').first()).toBeVisible();
      await page.locator('div').filter({ hasText: /Buy printer paper \(E2E test\)/ }).filter({ has: page.getByRole('button', { name: 'Accept', exact: true }) }).last().getByRole('button', { name: 'Accept', exact: true }).click();
      await page.waitForTimeout(1500);
      await open(page, '/commitments');
      await page.getByRole('tab', { name: 'Suggested', exact: true }).click();
      await settle(page);
      let dismissed = 0;
      // One action per fresh load: acting on cards mid-refresh hits ones already changed (409).
      while ((await cards().count()) && dismissed < 6) {
        await cards().last().getByRole('button', { name: 'Dismiss', exact: true }).click();
        await page.waitForTimeout(1500);
        await open(page, '/commitments');
        await page.getByRole('tab', { name: 'Suggested', exact: true }).click();
        await settle(page);
        dismissed += 1;
      }
      await page.getByRole('tab', { name: 'Open', exact: true }).click();
      await settle(page);
      const mine = page.locator('div').filter({ hasText: /Buy printer paper \(E2E test\)/ }).filter({ has: page.getByRole('button', { name: 'Complete', exact: true }) }).last();
      await mine.getByRole('button', { name: 'Complete', exact: true }).click();
      await settle(page);
      await page.getByRole('tab', { name: 'Done', exact: true }).click();
      await settle(page);
      await expect(page.getByText('Buy printer paper (E2E test)').first()).toBeVisible();
      return `edited, accepted, completed; dismissed ${dismissed} other test captures`;
    });

    // ---------- Kill switch: on, a chat message is blocked, off ----------
    await check('kill-switch-on-blocks-agents', async () => {
      await open(page, '/settings');
      const sw = page.getByRole('switch', { name: 'Kill switch' });
      await sw.scrollIntoViewIfNeeded();
      await expect(sw).not.toBeChecked();
      await sw.click();
      await expect(page.getByText(/Kill switch on/).first()).toBeVisible({ timeout: 15_000 });
      await open(page, '/');
      await page.getByLabel('Message', { exact: true }).fill('Kill switch test: remind me to water the plants tomorrow.');
      await page.getByRole('button', { name: 'Send' }).click();
      await page.waitForTimeout(15_000);
      return (await page.locator('body').innerText()).split('\n').slice(-12).join(' | ').slice(0, 500);
    });

    await check('kill-switch-off-step-up', async () => {
      await open(page, '/settings');
      const sw = page.getByRole('switch', { name: 'Kill switch' });
      await sw.scrollIntoViewIfNeeded();
      await sw.click();
      await expect(page.getByText(/Kill switch off/).first()).toBeVisible({ timeout: 30_000 });
      await expect(sw).not.toBeChecked();
    });

    // ---------- Stop all outbound: on, off ----------
    await check('stop-outbound-on-off', async () => {
      await open(page, '/settings');
      const sw = page.getByRole('switch', { name: 'Stop all outbound' });
      await sw.scrollIntoViewIfNeeded();
      await expect(sw).not.toBeChecked();
      await sw.click();
      await expect(sw).toBeChecked({ timeout: 15_000 });
      const on = (await page.getByRole('heading', { name: 'Stop all outbound' }).locator('xpath=..').innerText()).replace(/\s+/g, ' ');
      await sw.click(); // step-up passkey
      await expect(sw).not.toBeChecked({ timeout: 30_000 });
      return on.slice(0, 300);
    });

    // ---------- Settings values: change, check, restore ----------
    for (const [field, button, change] of [
      ['Assistant name', 'Save name', () => 'Jarvis E2E'],
      ['Time zone', 'Save time zone', () => 'America/Chicago'],
      ['Ask me first above (US dollars)', 'Save amount', (v) => (Number(v) + 0.5).toFixed(2)], // raising: step-up
      ['Emails Jarvis reads per day', 'Save limit', (v) => String(Number(v) + 1)], // raising: step-up
    ]) {
      await check(`settings-${field.split(' ')[0].toLowerCase()}-change-restore`, async () => {
        await open(page, '/settings');
        const input = page.getByLabel(field, { exact: true });
        await input.scrollIntoViewIfNeeded();
        const original = await input.inputValue();
        const next = change(original);
        await input.fill(next);
        await page.getByRole('button', { name: button }).click();
        await expect(page.getByRole('button', { name: button })).toBeDisabled({ timeout: 30_000 });
        await page.reload();
        await settle(page);
        await expect(page.getByLabel(field, { exact: true })).toHaveValue(next);
        if (field === 'Assistant name') await expect(page.getByText('Jarvis E2E').first()).toBeVisible();
        await page.getByLabel(field, { exact: true }).fill(original);
        await page.getByRole('button', { name: button }).click();
        await expect(page.getByRole('button', { name: button })).toBeDisabled({ timeout: 30_000 });
        await page.reload();
        await settle(page);
        await expect(page.getByLabel(field, { exact: true })).toHaveValue(original);
        return `${original} -> ${next} -> ${original}`;
      });
    }

    // ---------- Add a passkey on this device, then revoke it ----------
    await check('devices-add-passkey-then-revoke', async () => {
      await open(page, '/settings');
      const name = 'e2e-extra';
      await page.getByLabel('Name for the new passkey on this device').fill(name);
      await page.getByRole('button', { name: 'Add a passkey on this device' }).click();
      // One authenticator holds one passkey per account: the browser refuses
      // a second (excludeCredentials). The app must say so.
      const refused = page.getByRole('alert').filter({ hasText: /already|registered/i });
      await expect(page.getByRole('button', { name: `Revoke ${name}` }).or(refused)).toBeVisible({ timeout: 30_000 });
      if (await refused.count()) return `refused by the browser, shown as: ${await refused.first().innerText()}`;
      await page.getByRole('button', { name: `Revoke ${name}` }).click();
      const confirm = page.getByRole('button', { name: /^(Yes, revoke|Revoke|Confirm)/ }).filter({ hasNotText: /edge|Iphone|Web browser/ });
      if (await confirm.count()) await confirm.first().click();
      await expect(page.getByRole('button', { name: `Revoke ${name}` })).toHaveCount(0, { timeout: 30_000 });
      return 'added e2e-extra, then revoked it';
    });

    // ---------- Recovery codes (opt-in: cancels the owner's old codes) ----------
    await check('recovery-codes-replace', async () => {
      if (process.env.REPLACE_RECOVERY_CODES !== '1') return 'skipped (REPLACE_RECOVERY_CODES is not 1)';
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
      await expect(codes).toHaveCount(0);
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

    // ---------- Everything is back where it was ----------
    await check('final-state-restored', async () => {
      await open(page, '/settings');
      await expect(page.getByRole('switch', { name: 'Kill switch' })).not.toBeChecked();
      await expect(page.getByRole('switch', { name: 'Stop all outbound' })).not.toBeChecked();
      await expect(page.getByText(/Phone calls: off/)).toBeVisible();
    });

    // ---------- Notifications (last: it signs in from a second browser profile) ----------
    // Web push doesn't work in an incognito context (crbug.com/41124656), so
    // this uses a persistent profile. Its passkey sign-in moves the sign count
    // past the main context's, so nothing after this may use the passkey there.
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
        await pp.waitForTimeout(5000);
        const status = await pp.getByLabel('Notification status').innerText().catch(() => '');
        await pp.getByRole('button', { name: 'Turn off on this device' }).click();
        await expect(on).toBeVisible({ timeout: 30_000 });
        return `after the test: ${status}; then turned off`;
      });
    } finally {
      await saveCredential(push.auth).catch(() => undefined);
      await ctx.close();
      rmSync(dir, { recursive: true, force: true });
    }
  } finally {
    rec.save();
    await closeView(view);
  }
});
