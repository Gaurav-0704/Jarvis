// Every screen and control of the web app on real staging, at iPhone width
// (390x844, touch) and desktop width (1440x900). See README.md.
//
// Read-only on the owner's data, except for clearly named test items this
// suite creates and removes again ("E2E test ..."). Controls that would send,
// delete the owner's data, reconnect Google or contact another assistant are
// listed in SKIPPED with the reason, not pressed.
import { expect, test } from '@playwright/test';

import { DESKTOP, PHONE, RUN, closeView, open, recorder, settle, signedIn, skip, watch } from './lib.js';

/** Controls deliberately not pressed here, and why (the report lists them). */
export const SKIPPED = {
  'Settings: Revoke <owner device>': "revokes one of the owner's devices",
  'Settings: Disconnect Gmail': 'deletes everything synced from Gmail',
  'Settings: Gmail drafts / Assistant calendar switches': 'each change sends the owner to Google consent again',
  'Settings: Mark as seen (Guardian)': "acknowledges the owner's own security findings",
  'Inbox email: Mark done / Dismiss': "closes items on the owner's real email checklist",
  'Commitments: Accept / Dismiss on owner items': "changes the owner's commitments (the flows suite uses its own test commitment)",
  'Other assistants: Create an invite / pairing': 'federation is out of scope for this test',
  'Person: Delete card / Forget on owner people': "deletes the owner's data (tested on a test person only)",
};

const TABS_PHONE = ['Chat', 'Tasks', 'Approvals', 'Commitments', 'More'];
const MORE = ['People', 'Inbox', 'Decision Log', 'Drafts', 'Engineering', 'Other assistants', 'Activity', 'Calendar', 'Settings'];
const LISTS = [
  ['tasks', '/tasks', 'Tasks', /\/tasks$/],
  ['approvals', '/approvals', 'Approvals', /\/approvals$/],
  ['commitments', '/commitments', 'Commitments', /\/commitments$/],
  ['people', '/people', 'People', /\/people$/],
  ['inbox', '/inbox', 'Inbox', /\/email$/],
  ['decisions', '/decisions', 'Decision Log', /\/decisions$/],
  ['drafts', '/drafts', 'Drafts', /\/drafts$/],
  ['engineering', '/engineering', 'Engineering', /\/engineering$/],
  ['activity', '/activity', 'Activity', /\/activity$/],
  ['calendar', '/calendar', 'Calendar', /\/(calendar\/events|google)$/],
];
/** The header's back control (a link on stack screens, a button after a reload). */
const back = (page) => page.getByRole('link', { name: /back/i }).or(page.getByRole('button', { name: /^(‹ )?Back$/ })).first();
/** A visible level-1 heading (tab screens stay mounted, hidden). */
const h1 = (page, name) => page.getByRole('heading', { name, level: 1 }).filter({ visible: true }).first();
const STAMP = new Date().toISOString().slice(0, 16).replace(/[-:T]/g, '');

test('screens: every screen and control at phone and desktop width', async ({ browser }) => {
  test.setTimeout(2 * 60 * 60 * 1000);
  const rec = recorder('screens');
  try {
    await signedOut(browser, rec);
    for (const [size, viewport] of [
      ['phone', PHONE],
      ['desktop', DESKTOP],
    ]) {
      const view = { ...(await signedIn(browser, viewport, { touch: size === 'phone' })), size };
      try {
        await walk(view, rec);
      } finally {
        await closeView(view);
      }
    }
  } finally {
    rec.save();
  }
});

/** The sign-in screen and its options, before signing in. */
async function signedOut(browser, rec) {
  for (const [size, viewport] of [
    ['phone', PHONE],
    ['desktop', DESKTOP],
  ]) {
    const context = await browser.newContext({ viewport, baseURL: process.env.STAGING_URL ?? 'https://faithful-truth-staging.up.railway.app' });
    const page = await context.newPage();
    const view = { page, watcher: watch(page), size };
    const allow = [/401 GET \/auth\/me/, /401/];
    await rec.check(view, 'sign-in', async () => {
      await page.goto('/app/');
      await expect(page.getByRole('button', { name: 'Sign in with a passkey' })).toBeVisible();
      await expect(page.getByText('I have a link code')).toBeVisible();
    }, { allow });
    await rec.check(view, 'sign-in-link-code-screen', async () => {
      await page.getByText('I have a link code').click();
      await expect(page.getByLabel('Link code or link')).toBeVisible();
      await expect(page.getByRole('button', { name: 'Link this device' })).toBeVisible();
      await page.goBack();
    }, { allow });
    await rec.check(view, 'sign-in-other-options', async () => {
      await page.goto('/app/');
      // Recovery code and first-time setup entries, if shown, open and close.
      const out = [];
      for (const label of [/recovery code/i, /First-time setup/]) {
        const link = page.getByText(label).first();
        if (await link.count()) {
          await link.click();
          out.push(`${label}: opened`);
          await page.goto('/app/');
        } else out.push(`${label}: not offered`);
      }
      return out.join('; ');
    }, { allow });
    await rec.check(view, 'deep-link-signed-out', async () => {
      await page.goto('/app/tasks');
      await expect(page.getByRole('button', { name: 'Sign in with a passkey' })).toBeVisible();
    }, { allow });
    await context.close();
  }
}

async function walk(view, rec) {
  const { page, size } = view;
  const phone = size === 'phone';
  const check = (name, body, opts) => rec.check(view, name, body, opts);

  // ---------- Navigation shell ----------
  await check('chat', async () => {
    await open(page, '/');
    const send = page.getByRole('button', { name: 'Send' });
    await expect(send).toBeDisabled();
    await page.getByLabel('Message', { exact: true }).fill('typing only, not sent');
    await expect(send).toBeEnabled();
    await page.getByLabel('Message', { exact: true }).fill('');
    await expect(send).toBeDisabled();
    const earlier = page.getByRole('button', { name: 'Load earlier messages' });
    if (await earlier.count()) await earlier.click();
    return `earlier messages: ${(await earlier.count()) ? 'loaded' : 'none'}`;
  });

  await check('chat-open-started-task-and-back', async () => {
    await open(page, '/');
    const link = page.getByRole('link', { name: 'Open the task this started' }).last();
    await link.click();
    await expect(page).toHaveURL(/\/task\//);
    await settle(page);
    await back(page).click();
    await expect(page.getByLabel('Message', { exact: true })).toBeVisible();
  });

  if (phone) {
    await check('tab-bar', async () => {
      for (const tab of TABS_PHONE) {
        await page.getByRole('tab', { name: new RegExp(`^${tab}`) }).click();
        await settle(page);
        await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible();
      }
      // Every label inside the window, not cut off at the bottom.
      const cut = await page.evaluate((labels) => labels.flatMap((label) => {
        const el = [...document.querySelectorAll('div,span')].find((e) => e.children.length === 0 && e.textContent === label);
        if (!el) return [`${label}: missing`];
        const r = el.getBoundingClientRect();
        return r.bottom > window.innerHeight + 0.5 ? [`${label}: bottom ${Math.round(r.bottom)}`] : [];
      }), TABS_PHONE);
      expect(cut).toEqual([]);
    });
    for (const name of MORE) {
      await check(`more-${name}`, async () => {
        await open(page, '/more');
        await page.getByRole('link', { name: `Open ${name}` }).click();
        await settle(page);
        await expect(h1(page, name)).toBeVisible();
        await page.getByRole('tab', { name: /^More/ }).click();
        await expect(page).toHaveURL(/\/more$/);
      });
    }
    await check('more-subscreen-back', async () => {
      // A screen opened from More can go back to More (header Back or browser back).
      await open(page, '/more');
      await page.getByRole('link', { name: 'Open People' }).click();
      await expect(h1(page, 'People')).toBeVisible();
      const header = await back(page).count();
      await page.goBack();
      await settle(page);
      const where = new URL(page.url()).pathname;
      if (!header || !where.endsWith('/more')) throw new Error(`header back: ${header ? 'yes' : 'none'}; browser back went to ${where}`);
    });
  } else {
    await check('side-rail', async () => {
      for (const name of ['Chat', 'Tasks', 'Approvals', 'Commitments', ...MORE]) {
        await page.getByRole('tab', { name: new RegExp(`^${name}`) }).first().click();
        await settle(page);
        await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible();
      }
    });
  }

  // ---------- Every list: loaded state, reload, pull to refresh ----------
  for (const [name, path, heading, api] of LISTS) {
    await check(`${name}-reload`, async () => {
      await open(page, path);
      await expect(h1(page, heading)).toBeVisible();
      await page.reload();
      await settle(page);
      await expect(h1(page, heading)).toBeVisible();
      const empty = await page.getByRole('region').count();
      return empty ? 'empty state shown' : 'items shown';
    });
    if (phone) {
      await check(`${name}-pull-to-refresh`, async () => {
        await open(page, path);
        const refreshed = await pullToRefresh(page, api);
        if (!refreshed) throw new Error('pull to refresh did not reload the list');
      });
    }
  }

  // ---------- Tasks ----------
  await check('tasks-filters', async () => {
    await open(page, '/tasks');
    for (const f of ['Done', 'All', 'Open']) {
      await page.getByRole('tab', { name: f, exact: true }).click();
      await settle(page);
      await expect(page.getByRole('tab', { name: f, exact: true })).toHaveAttribute('aria-selected', 'true');
    }
  });

  await check('tasks-plain-task-add-done-reopen', async () => {
    await open(page, '/tasks');
    const title = `E2E test plain task ${size} ${STAMP}`;
    await page.getByLabel('New task').fill(title);
    await page.getByRole('button', { name: 'Add task' }).click();
    await page.getByRole('button', { name: new RegExp(`^Task: ${title}`) }).click();
    await expect(page.getByText('Status: open')).toBeVisible();
    await page.getByRole('button', { name: 'Mark done' }).click();
    await expect(page.getByText('Status: done')).toBeVisible();
    await page.getByRole('button', { name: 'Reopen' }).click();
    await expect(page.getByText('Status: open')).toBeVisible();
    await page.getByRole('button', { name: 'Mark done' }).click(); // leave the test task done
    await expect(page.getByText('Status: done')).toBeVisible();
  });

  await check('tasks-quick-capture', async () => {
    await open(page, '/tasks');
    const box = page.getByLabel('Quick capture');
    await expect(page.getByRole('button', { name: 'Capture' })).toBeDisabled();
    const token = `tape-${RUN}-${size}`;
    await box.fill(`E2E test ${RUN}: buy one roll of ${token}`);
    await page.getByRole('button', { name: 'Capture' }).click();
    await expect(page.getByText(/Filed|filed|Started|Captured|saved/i).first()).toBeVisible({ timeout: 30_000 });
    const said = (await page.locator('body').innerText()).match(/[^\n]*(Filed|filed|Captured|saved)[^\n]*/)?.[0] ?? null;
    // Clean up: dismiss the suggestion it makes (only the one with this run's token).
    const mine = page.locator('div').filter({ hasText: token }).filter({ has: page.getByRole('button', { name: 'Dismiss', exact: true }) }).last();
    await expect(async () => {
      await open(page, '/commitments');
      await page.getByRole('tab', { name: 'Suggested', exact: true }).click();
      await settle(page);
      await expect(mine).toBeVisible({ timeout: 2000 });
    }).toPass({ timeout: 120_000, intervals: [5000] });
    await mine.getByRole('button', { name: 'Dismiss', exact: true }).click();
    await settle(page);
    await expect(page.getByText(token)).toHaveCount(0, { timeout: 15_000 });
    return `${said}; its suggestion dismissed`;
  });

  await check('task-detail-deep-link-reload-back', async () => {
    await open(page, '/tasks');
    await page.getByRole('button', { name: /^Task: / }).first().click();
    await expect(page).toHaveURL(/\/task\//);
    await page.reload();
    await settle(page);
    await expect(page.getByText(/^Status: /)).toBeVisible();
    await back(page).click();
    await expect(h1(page, 'Tasks')).toBeVisible();
  });

  // ---------- Commitments ----------
  await check('commitments-filters-edit-cancel', async () => {
    await open(page, '/commitments');
    for (const f of ['Open', 'Done', 'Suggested']) {
      await page.getByRole('tab', { name: f, exact: true }).click();
      await settle(page);
    }
    const edit = page.getByRole('button', { name: 'Edit', exact: true }).first();
    if (await edit.count()) {
      await edit.click();
      await expect(page.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible();
      await page.getByRole('button', { name: 'Cancel', exact: true }).click();
    }
    const source = page.getByRole('link', { name: /^From: / }).first();
    if (await source.count()) {
      await source.click();
      await settle(page);
      await page.goBack();
    }
  });

  // ---------- People and a person (a test person, removed again) ----------
  await check('people-add-open-forget-test-person', async () => {
    await open(page, '/people');
    // Remove test people a failed earlier run left behind.
    const leftover = page.getByRole('button', { name: /^Person: E2E Test Person/ });
    for (let i = 0; i < 5 && (await leftover.count()); i += 1) {
      await leftover.first().click();
      await page.getByRole('button', { name: 'Forget this person' }).click();
      await expect(page).toHaveURL(/\/people$/, { timeout: 15_000 });
      await settle(page);
    }
    const name = `E2E Test Person ${size}`;
    await page.getByLabel('Add a person').fill(name);
    await page.getByRole('button', { name: 'Add', exact: true }).click();
    await page.getByRole('button', { name: `Person: ${name}` }).click();
    await expect(h1(page, name)).toBeVisible();
    await page.getByRole('button', { name: 'Forget this person' }).click();
    await expect(page).toHaveURL(/\/people$/, { timeout: 15_000 });
    await settle(page);
    await expect(page.getByRole('button', { name: `Person: ${name}` })).toHaveCount(0);
  });

  await check('person-detail-owner-read-only', async () => {
    await open(page, '/people');
    await page.getByRole('button', { name: /^Person: (?!E2E)/ }).first().click();
    await settle(page);
    await expect(page).toHaveURL(/\/person\//);
    const sections = (await page.getByRole('heading').allInnerTexts()).join(', ');
    await back(page).click();
    await expect(h1(page, 'People')).toBeVisible();
    return `sections: ${sections}`;
  });

  // ---------- Inbox and an email ----------
  await check('inbox-email-detail-back', async () => {
    await open(page, '/inbox');
    await page.getByRole('button', { name: /^Email from / }).first().click();
    await settle(page);
    await expect(page).toHaveURL(/\/email\//);
    const controls = await page.getByRole('button').allInnerTexts();
    await back(page).click();
    await expect(h1(page, 'Inbox')).toBeVisible();
    return `email controls: ${controls.filter(Boolean).join(', ').slice(0, 300)}`;
  });

  await check('inbox-scroll-more', async () => {
    await open(page, '/inbox');
    const before = await page.getByRole('button', { name: /^Email from / }).count();
    for (let i = 0; i < 4; i += 1) {
      await page.mouse.wheel(0, 4000);
      await page.waitForTimeout(800);
    }
    await settle(page);
    const later = await page.getByRole('button', { name: /^Email from / }).count();
    return `emails ${before} -> ${later} after scrolling`;
  });

  // ---------- Drafts, Engineering, Decisions, Activity, Calendar ----------
  await check('drafts-controls', async () => {
    await open(page, '/drafts');
    const card = page.getByLabel(/^Draft: /).first();
    if (!(await card.count())) skip('no drafts');
    // Never Discard: these are the owner's drafts. Edit is cancelled unsaved.
    await card.getByRole('button', { name: 'Edit', exact: true }).click();
    await page.getByRole('button', { name: 'Cancel', exact: true }).first().click();
    await card.getByRole('button', { name: 'Copy', exact: true }).click();
    await expect(card.getByRole('button', { name: 'Discard', exact: true })).toBeVisible();
    return 'edit/cancel, copy; Discard present, not pressed';
  });

  await check('engineering-controls', async () => {
    await open(page, '/engineering');
    await page.getByRole('button', { name: 'Show filed' }).click();
    await settle(page);
    const back = page.getByRole('button', { name: /Show (drafts|open|not filed)/i });
    if (await back.count()) await back.click();
    else await page.getByRole('button', { name: /^Show / }).first().click();
    await settle(page);
    const item = page.getByLabel(/^Engineering item: /).first();
    if (!(await item.count())) skip('no engineering items');
    // Never Discard: the items may be the owner's.
    const copy = item.getByRole('button', { name: 'Copy prompt' });
    if (await copy.count()) await copy.click();
    await expect(item.getByRole('button', { name: 'Discard', exact: true })).toBeVisible();
    return `filed toggle; copy prompt ${(await copy.count()) ? 'pressed' : 'not offered'}; Discard present, not pressed`;
  });

  await check('activity-entry-detail', async () => {
    await open(page, '/activity');
    const entry = page.getByRole('button', { name: / by / }).first();
    await entry.click();
    await settle(page);
    return (await page.locator('body').innerText()).slice(0, 200).replace(/\s+/g, ' ');
  });

  await check('assistants-invalid-invite', async () => {
    await open(page, '/assistants');
    await expect(page.getByRole('button', { name: 'Ask to pair' })).toBeDisabled();
    await page.getByLabel('Invite you were given').fill('not-an-invite');
    await page.getByRole('button', { name: 'Ask to pair' }).click();
    await expect(page.getByRole('alert').first()).toBeVisible({ timeout: 15_000 });
    const why = await page.getByRole('alert').first().innerText();
    await page.getByLabel('Invite you were given').fill('');
    return why;
  }, { allow: [/4\d\d POST \/federation/] });

  // ---------- Settings (read and type only; the flows suite changes values) ----------
  await check('settings-sections', async () => {
    await open(page, '/settings');
    const want = ['Security', 'Assistant name', 'Kill switch', 'Stop all outbound', 'Model spend', 'Ask before spending', 'Time zone', 'Devices', 'Gmail', 'Email', 'Recovery codes', 'Emergency alerts', 'Notifications', 'Session'];
    const missing = [];
    for (const h of want) if (!(await page.getByRole('heading', { name: h, exact: true }).count())) missing.push(h);
    expect(missing).toEqual([]);
    await expect(page.getByText('e2e-test (this device)')).toBeVisible();
  });

  await check('settings-save-buttons-enable', async () => {
    await open(page, '/settings');
    for (const [field, button, other] of [
      ['Assistant name', 'Save name', (v) => `${v}x`],
      ['Ask me first above (US dollars)', 'Save amount', (v) => (Number(v) + 0.5).toFixed(2)],
      ['Time zone', 'Save time zone', (v) => (v === 'America/Chicago' ? 'America/Denver' : 'America/Chicago')],
      ['Emails Jarvis reads per day', 'Save limit', (v) => String(Number(v) + 1)],
    ]) {
      const input = page.getByLabel(field, { exact: true });
      const original = await input.inputValue();
      await expect(page.getByRole('button', { name: button })).toBeDisabled();
      await input.fill(other(original));
      await expect(page.getByRole('button', { name: button })).toBeEnabled();
      await input.fill(original);
      await expect(page.getByRole('button', { name: button })).toBeDisabled();
    }
  });

  await check('settings-invalid-time-zone', async () => {
    await open(page, '/settings');
    const input = page.getByLabel('Time zone', { exact: true });
    const original = await input.inputValue();
    await input.fill('Mars/Olympus_Mons');
    await page.getByRole('button', { name: 'Save time zone' }).click();
    await expect(page.getByRole('alert').first()).toBeVisible({ timeout: 15_000 });
    const why = await page.getByRole('alert').first().innerText();
    await input.fill(original);
    // If the server ever took the bad value, put the original back and fail.
    await page.reload();
    await settle(page);
    const saved = await page.getByLabel('Time zone', { exact: true }).inputValue();
    if (saved !== original) {
      await page.getByLabel('Time zone', { exact: true }).fill(original);
      await page.getByRole('button', { name: 'Save time zone' }).click();
      await expect(page.getByRole('button', { name: 'Save time zone' })).toBeDisabled({ timeout: 30_000 });
      throw new Error(`the server saved the invalid time zone "${saved}"; restored "${original}"`);
    }
    return why;
  }, { allow: [/4\d\d (PUT|PATCH|POST) \/settings/] });

  await check('settings-link-device-start-cancel', async () => {
    await open(page, '/settings');
    const b = page.getByRole('button', { name: 'Link a new device' });
    await b.scrollIntoViewIfNeeded();
    await b.click();
    await expect(page.getByLabel('Link code')).toBeVisible({ timeout: 20_000 });
    const cancel = page.getByRole('button', { name: /Cancel|Done|Stop/ }).first();
    if (await cancel.count()) await cancel.click();
  });

  await check('settings-emergency-alerts', async () => {
    await open(page, '/settings');
    const h = page.getByRole('heading', { name: 'Emergency alerts', exact: true });
    await h.scrollIntoViewIfNeeded();
    await expect(page.getByText(/Phone calls: off/)).toBeVisible();
    const phoneField = page.getByLabel('Your phone number, international format');
    return `phone number field ${(await phoneField.count()) ? 'shown' : 'not shown'}; calls stay off`;
  });

  // ---------- Error state and dark mode ----------
  await check('offline-error-state', async () => {
    await open(page, '/tasks');
    await view.context.setOffline(true);
    await page.getByRole(phone ? 'tab' : 'tab', { name: /^Commitments/ }).first().click();
    await page.waitForTimeout(3000);
    const alert = page.getByRole('alert').first();
    const shown = (await alert.count()) ? await alert.innerText() : null;
    await view.context.setOffline(false);
    await open(page, '/commitments');
    if (!shown) throw new Error('no error message while offline');
    return shown;
  }, { allow: [/ERR_INTERNET_DISCONNECTED/, /Failed to fetch/, /TypeError/, /NetworkError/] });

  await check('dark-mode', async () => {
    await page.emulateMedia({ colorScheme: 'dark' });
    for (const path of ['/', '/tasks', '/settings']) await open(page, path);
    const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    await page.emulateMedia({ colorScheme: 'light' });
    return `body background in dark: ${bg}`;
  });

  // ---------- Sign out, then back in ----------
  await check('sign-out-and-in', async () => {
    await open(page, '/settings');
    const out = page.getByRole('button', { name: 'Sign out' });
    await out.scrollIntoViewIfNeeded();
    await out.click();
    await expect(page.getByRole('button', { name: 'Sign in with a passkey' })).toBeVisible({ timeout: 15_000 });
    await page.getByRole('button', { name: 'Sign in with a passkey' }).click();
    await expect(page.getByLabel('Message', { exact: true })).toBeVisible({ timeout: 30_000 });
  }, { allow: [/401/] });
}

/**
 * A touch pull at the top of the list (the web app's own gesture, #76).
 * True when the pull showed "Release to refresh" and the list's request went out again.
 */
async function pullToRefresh(page, api) {
  const cdp = await page.context().newCDPSession(page);
  const x = 195;
  const y = 260;
  let reloaded = false;
  const onRequest = (r) => {
    if (r.method() === 'GET' && api.test(new URL(r.url()).pathname)) reloaded = true;
  };
  await page.waitForTimeout(500);
  page.on('request', onRequest);
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  for (let d = 10; d <= 160; d += 10) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: y + d }] });
    await page.waitForTimeout(16);
  }
  const hint = await page.getByText('Release to refresh').count();
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await page.waitForTimeout(2500);
  page.off('request', onRequest);
  await cdp.detach();
  return reloaded && hint > 0;
}
