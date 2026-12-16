// UI smoke test: every screen of the web app, in a real browser, at iPhone
// width (390x844) and desktop width (1440x900). See README.md.
//
// Passkeys use the browser's virtual WebAuthn authenticator (Chrome DevTools
// Protocol), so the real ceremonies run; the app has no test bypass. The
// phone context does first-owner setup; the desktop context is linked to the
// account with "I have a link code", the real device-linking flow.
//
// Each screen is a soft check: a screenshot, no page errors, no console
// errors, no failed requests and no 5xx. 4xx responses are listed in the
// report (some are expected, e.g. /auth/me before sign-in).
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect, test } from '@playwright/test';

const HERE = dirname(fileURLToPath(import.meta.url));
const SHOTS = join(HERE, '..', 'screenshots');
const STATE = join(HERE, '.state');
const TURN_MS = 120_000; // agent work runs in the job worker

const results = [];

/** Collect what goes wrong in a page while a screen is checked. */
function watch(page) {
  const seen = { console: [], page: [], failed: [], status: [] };
  page.on('console', (m) => {
    if (m.type() !== 'error') return;
    const text = m.text();
    // Covered by the response listener below, with the URL.
    if (text.startsWith('Failed to load resource')) return;
    seen.console.push(text.slice(0, 300));
  });
  page.on('pageerror', (e) => seen.page.push(String(e.message).slice(0, 300)));
  page.on('requestfailed', (r) => {
    const why = r.failure()?.errorText ?? '';
    if (why.includes('ERR_ABORTED')) return; // a navigation or poll cancelled
    seen.failed.push(`${r.method()} ${new URL(r.url()).pathname} ${why}`);
  });
  page.on('response', (r) => {
    if (r.status() < 400) return;
    seen.status.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`);
  });
  return {
    take() {
      const out = JSON.parse(JSON.stringify(seen));
      for (const k of Object.keys(seen)) seen[k].length = 0;
      return out;
    },
  };
}

async function virtualAuthenticator(context, page) {
  const cdp = await context.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  const { authenticatorId } = await cdp.send('WebAuthn.addVirtualAuthenticator', {
    options: {
      protocol: 'ctap2',
      transport: 'internal',
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
  return { cdp, authenticatorId };
}

/** Run one screen check: `body` acts and asserts; then screenshot and errors. */
async function screen(view, name, body) {
  const { page, watcher, size, counter } = view;
  const n = String(++counter.n).padStart(2, '0');
  const shot = join(SHOTS, size, `${n}-${name}.png`);
  let error = null;
  await test.step(`${size}: ${name}`, async () => {
    try {
      await body();
      await settle(page);
      // Let cards finish rising in (slice 6: 8 x 30 ms stagger + 250 ms) so
      // screenshots show the settled screen.
      await page.waitForTimeout(MOTION_MS);
    } catch (e) {
      // The first line, and which locator failed (Playwright puts it below).
      const lines = String(e.message ?? e).split('\n');
      const where = lines.find((l) => /Locator:/.test(l)) ?? '';
      error = `${lines[0]} ${where.trim()}`.slice(0, 300);
    }
    await page.screenshot({ path: shot, fullPage: false }).catch(() => undefined);
    const seen = watcher.take();
    seen.offscreen = await offscreenControls(page);
    const bad = [
      ...seen.page,
      ...seen.console,
      ...seen.failed,
      ...seen.status.filter((s) => s.startsWith('5')),
      ...seen.offscreen,
    ];
    const pass = !error && bad.length === 0;
    results.push({ size, screen: name, pass, error, ...seen, screenshot: shot });
    expect.soft(error, `${size} ${name}: action failed`).toBeNull();
    expect.soft(bad, `${size} ${name}: errors`).toEqual([]);
  });
}

/** Controls cut off at the right edge of the window (sideways overflow). */
async function offscreenControls(page) {
  return page
    .evaluate(() => {
      const out = [];
      for (const el of document.querySelectorAll('[role="button"],button,input,textarea,[role="switch"],a')) {
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0 || r.bottom < 0 || r.top > window.innerHeight) continue;
        if (el.closest('[aria-hidden="true"]')) continue;
        if (r.right > window.innerWidth + 1) {
          const name = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.textContent || el.tagName;
          out.push(`offscreen: "${name.trim().slice(0, 40)}" right ${Math.round(r.right)} > ${window.innerWidth}`);
        }
      }
      return out;
    })
    .catch(() => []);
}

/** WCAG contrast ratio of two CSS rgb() colours (alpha ignored). */
function contrast(a, b) {
  const lum = (c) => {
    const [r, g, bl] = c.match(/[\d.]+/g).slice(0, 3).map(Number).map((v) => {
      const s = v / 255;
      return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m);
  return (x + 0.05) / (y + 0.05);
}

/** The longest entrance animation, with a margin (Phase 12 slice 6). */
const MOTION_MS = 600;

async function settle(page) {
  await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => undefined);
  await expect(page.getByLabel('Loading', { exact: true })).toHaveCount(0, { timeout: 15_000 });
}

async function open(page, path) {
  await page.goto(`/app${path}`);
  await settle(page);
}

/** Screens reached by their address, checked at both widths. */
const PLAIN = [
  ['commitments', '/tasks?show=commitments', /Commitments|promise/i],
  ['people', '/people', /People|people/],
  ['inbox', '/inbox', /Inbox|email/i],
  ['decisions', '/decisions', /Decision/],
  ['drafts', '/drafts', /Drafts|draft/i],
  ['engineering', '/engineering', /Engineering|engineering/],
  ['assistants', '/assistants', /assistant/i],
  ['activity', '/activity', /Activity|activity/],
  ['calendar', '/calendar', /Calendar|calendar|events/i],
];

test('UI smoke: every screen at phone and desktop width', async ({ browser }) => {
  try {
    await run(browser);
  } finally {
    report();
  }
});

function report() {
  writeFileSync(join(STATE, 'report.json'), JSON.stringify(results, null, 2));
  const passed = results.filter((r) => r.pass).length;
  console.log(`\nUI smoke: ${passed}/${results.length} screens passed. Report: e2e/ui-smoke/.state/report.json`);
  for (const r of results.filter((x) => !x.pass)) {
    const seen = [...r.page, ...r.console, ...r.failed, ...r.status, ...(r.offscreen ?? [])].join(' | ');
    console.log(`FAIL ${r.size} ${r.screen}: ${r.error ?? ''} ${seen}`);
  }
}

async function run(browser) {
  mkdirSync(join(SHOTS, 'phone'), { recursive: true });
  mkdirSync(join(SHOTS, 'desktop'), { recursive: true });

  // ---------- Phone (iPhone width): first-owner setup ----------
  const phoneCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
  const p = await phoneCtx.newPage();
  await virtualAuthenticator(phoneCtx, p);
  const phone = { page: p, watcher: watch(p), size: 'phone', counter: { n: 0 } };

  await screen(phone, 'sign-in', async () => {
    await p.goto('/app/');
    await expect(p.getByRole('button', { name: 'Sign in with a passkey' })).toBeVisible();
  });

  await screen(phone, 'first-owner-setup', async () => {
    await p.getByText('First-time setup').click();
    await p.getByLabel('Setup token').fill(readFileSync(join(STATE, 'bootstrap'), 'utf8'));
    await p.getByLabel('Your name').fill('Smoke Owner');
    await p.getByLabel('Device name').fill('Smoke phone');
    await p.getByRole('button', { name: /Create passkey/ }).click();
    // The app opens on Today (Phase 12 D2).
    await expect(p.getByRole('heading', { name: /need|Checking what needs you/ })).toBeVisible({ timeout: 30_000 });
  });

  await screen(phone, 'today', async () => {
    await expect(p.getByRole('heading', { name: 'Nothing needs you right now' })).toBeVisible({ timeout: 15_000 });
    for (const h of ['NEEDS YOU', 'TODAY', 'GUARDIAN']) await expect(p.getByRole('heading', { name: h, exact: true })).toBeVisible();
    await expect(p.getByText('All clear')).toBeVisible();
  });

  await screen(phone, 'chat-empty', async () => {
    await open(p, '/chat');
    await expect(p.getByText(/Nothing leaves the system without your approval/)).toBeVisible();
  });

  await screen(phone, 'chat-turn', async () => {
    await p.getByLabel('Message', { exact: true }).fill("I promised Sam I'd return the drill today, remind me to call Niha.");
    await p.getByRole('button', { name: 'Send' }).click();
    await expect(p.getByText('Started a task: A promise to keep').first()).toBeVisible({ timeout: TURN_MS });
    await expect(p.getByRole('link', { name: 'Open the task this started' })).toHaveCount(1);
  });

  await screen(phone, 'tasks', async () => {
    await open(p, '/tasks');
    await expect(p.getByText('A promise to keep').first()).toBeVisible({ timeout: TURN_MS });
  });

  await screen(phone, 'task-detail-suggestions', async () => {
    await p.getByText('A promise to keep').first().click();
    await expect(p.getByLabel(/^Accept: /).first()).toBeVisible({ timeout: TURN_MS });
    await p.getByLabel(/^Accept: /).first().click();
  });

  await screen(phone, 'task-detail-back', async () => {
    // One Back control, named Back, that goes back (#624).
    await expect(p.getByRole('button', { name: 'Back', exact: true })).toBeVisible();
    await expect(p.getByRole('link', { name: /\(tabs\)/ })).toHaveCount(0);
    await p.getByRole('button', { name: 'Back', exact: true }).click();
    await expect(p).toHaveURL(/\/app\/tasks$/);
  });

  await screen(phone, 'today-needs-you', async () => {
    await open(p, '/');
    await expect(p.getByRole('heading', { name: /\d+ things? needs? you/ })).toBeVisible({ timeout: 15_000 });
  });

  await screen(phone, 'business-task', async () => {
    await open(p, '/chat');
    await p.getByLabel('Message', { exact: true }).fill('What are my pricing options for the course?');
    await p.getByRole('button', { name: 'Send' }).click();
    const started = p.getByRole('link', { name: 'Open the task this started' });
    await expect(started).toHaveCount(2, { timeout: TURN_MS });
    await started.nth(1).click();
    await expect(p.getByLabel('Page links')).toBeVisible({ timeout: TURN_MS });
  });

  await screen(phone, 'propose-web-pages', async () => {
    // Two proposals: one to approve, one to reject.
    for (const url of ['https://example.com/pricing', 'https://example.org/plans']) {
      await p.getByLabel('Page links').fill(url);
      await p.getByRole('button', { name: 'Ask to read these pages' }).click();
      await p.waitForTimeout(1500);
    }
  });

  await screen(phone, 'approvals', async () => {
    // Summaries only (Phase 12 D10): no Approve or Reject in the list.
    await open(p, '/approvals');
    await expect(p.getByRole('button', { name: /^Open approval: / })).toHaveCount(2, { timeout: 15_000 });
    await expect(p.getByRole('button', { name: /^Approve: / })).toHaveCount(0);
    await expect(p.getByRole('button', { name: /^Reject: / })).toHaveCount(0);
  });

  await screen(phone, 'approval-card', async () => {
    await p.getByRole('button', { name: /^Open approval: / }).first().click();
    await expect(p).toHaveURL(/\/app\/approval\/[0-9a-f-]+$/);
    // Above the buttons: risk in words, the verifier result, the labelled
    // diff, what will not happen, expiry; Details under the diff.
    // The list stays mounted behind the card: look inside the card only.
    const card = p.getByTestId('approval-scroll');
    await expect(card.getByText(/^(Low|Medium|High) risk$/)).toBeVisible();
    await expect(card.getByText('Not verified')).toBeVisible();
    await expect(card.getByTestId('approval-diff')).toBeVisible();
    await expect(card.getByText(/^\+ https:\/\/example\./)).toBeVisible();
    await expect(card.getByText(/Nothing is sent to these pages/)).toBeVisible();
    await expect(card.getByText(/^Expires /)).toBeVisible();
    await expect(card.getByText('Action: web.fetch')).toBeVisible();
    const approve = p.getByRole('button', { name: /^Approve: / });
    const diff = await p.getByTestId('approval-diff').boundingBox();
    const button = await approve.boundingBox();
    if (!diff || !button || button.y < diff.y) throw new Error('Approve is not after the diff');
    // Enabled once the whole card has been on screen.
    await p.getByTestId('approval-scroll').evaluate((e) => e.scrollTo(0, e.scrollHeight));
    await expect(approve).toBeEnabled();
  });

  await screen(phone, 'approval-approve', async () => {
    await p.getByRole('button', { name: /^Approve: / }).click();
    // Passkey over the payload, then the executor runs it (done, failed or refused).
    await expect(p.getByText(/Running now|Done\.|didn't go through|Not run:/).first()).toBeVisible({ timeout: 60_000 });
  });

  await screen(phone, 'approval-reject', async () => {
    await open(p, '/approvals');
    const waiting = p.getByRole('button', { name: /waiting for you\.$/ });
    await expect(waiting).toHaveCount(1, { timeout: 15_000 });
    await waiting.click();
    await p.getByRole('button', { name: /^Reject: / }).click();
    await expect(p.getByRole('button', { name: /^Reject: / })).toHaveCount(0, { timeout: 15_000 });
    await expect(p.getByText('rejected', { exact: true })).toBeVisible();
  });

  await screen(phone, 'more', async () => {
    await open(p, '/more');
    for (const h of ['WORK', 'RECORDS', 'CONNECTIONS', 'SETTINGS']) await expect(p.getByRole('heading', { name: h, exact: true })).toBeVisible();
    await expect(p.getByRole('link', { name: /^Open Settings/ })).toBeVisible();
  });

  await screen(phone, 'more-back', async () => {
    // A screen opened from More has Back to More, and so does the browser (#623).
    await p.getByRole('link', { name: /^Open People/ }).click();
    await expect(p).toHaveURL(/\/app\/people$/);
    await p.getByRole('button', { name: 'Back', exact: true }).click();
    await expect(p).toHaveURL(/\/app\/more$/);
    await p.getByRole('link', { name: /^Open Inbox/ }).click();
    await expect(p).toHaveURL(/\/app\/inbox$/);
    await p.goBack();
    await expect(p).toHaveURL(/\/app\/more$/);
  });

  await screen(phone, 'tab-bar-labels', async () => {
    // Every phone tab label is inside the window, not cut off at the bottom.
    const cut = await p.evaluate(() =>
      ['Today', 'Chat', 'Approvals', 'Tasks', 'More'].flatMap((label) => {
        const el = [...document.querySelectorAll('div,span')].find(
          (e) => e.children.length === 0 && e.textContent === label && e.getBoundingClientRect().top > window.innerHeight / 2,
        );
        if (!el) return [`${label}: missing`];
        const r = el.getBoundingClientRect();
        const size = parseFloat(getComputedStyle(el).fontSize);
        return [
          ...(r.bottom > window.innerHeight + 0.5 ? [`${label}: bottom ${Math.round(r.bottom)} > ${window.innerHeight}`] : []),
          ...(size < 11 ? [`${label}: ${size}px label (F3: 11 or more)`] : []),
          // Not cut off by the bar or the item around it.
          ...[...(function* up(e) { for (let x = e.parentElement; x; x = x.parentElement) yield x; })(el)]
            .filter((x) => getComputedStyle(x).overflow !== 'visible' && x.getBoundingClientRect().bottom < r.bottom - 0.5)
            .slice(0, 1)
            .map((x) => `${label}: clipped at ${Math.round(x.getBoundingClientRect().bottom)} < ${Math.round(r.bottom)}`),
        ];
      }),
    );
    expect(cut).toEqual([]);
  });

  for (const [name, path, text] of PLAIN) {
    await screen(phone, name, async () => {
      await open(p, path);
      await expect(p.getByText(text).first()).toBeVisible();
    });
  }

  // Motion (slice 6): the bar's pill sits on the open tab; under the
  // browser's reduced-motion setting, cards are in place at once.
  await screen(phone, 'motion', async () => {
    await open(p, '/');
    await expect(p.getByTestId('tab-pill')).toBeAttached();
    await p.waitForTimeout(MOTION_MS);
    const settled = await p.getByTestId('rise-in').first().evaluate((el) => getComputedStyle(el).opacity);
    expect(settled).toBe('1');
  });

  await screen(phone, 'reduced-motion', async () => {
    await p.emulateMedia({ reducedMotion: 'reduce' });
    try {
      await open(p, '/');
      const now = await p.getByTestId('rise-in').first().evaluate((el) => getComputedStyle(el).opacity);
      expect(now).toBe('1');
    } finally {
      await p.emulateMedia({ reducedMotion: 'no-preference' });
    }
  });

  // Settings in groups (Phase 12 D9): the Guardian, then a page per group.
  await screen(phone, 'settings', async () => {
    await open(p, '/settings');
    // Today stays mounted behind, with its own Guardian row: match the card's label.
    await expect(p.getByLabel(/^Guardian: All clear\. Open Security & control$/)).toBeVisible({ timeout: 15_000 });
    for (const g of ['Security & control', 'Assistant', 'Connections']) {
      await expect(p.getByRole('link', { name: `Open ${g}` }), g).toBeVisible();
    }
    await expect(p.getByRole('button', { name: 'Sign out' })).toBeVisible();
  });

  await screen(phone, 'settings-connections', async () => {
    await p.getByRole('link', { name: 'Open Connections' }).click();
    await expect(p).toHaveURL(/\/app\/settings\/connections$/);
    for (const h of ['Gmail', 'Email reading', 'Notifications']) {
      await expect(p.getByRole('heading', { name: h, exact: true }), h).toBeAttached();
    }
    await expect(p.getByRole('button', { name: 'Connect Gmail (read-only)' })).toBeVisible();
  });

  await screen(phone, 'settings-back', async () => {
    await p.getByRole('button', { name: 'Back', exact: true }).click();
    await expect(p).toHaveURL(/\/app\/settings$/);
  });

  await screen(phone, 'settings-assistant', async () => {
    await p.getByRole('link', { name: 'Open Assistant' }).click();
    await expect(p.getByLabel('Assistant name')).toBeVisible({ timeout: 15_000 });
    for (const h of ['Time zone', 'Ask before spending', 'Model spend']) {
      await expect(p.getByRole('heading', { name: h, exact: true }), h).toBeAttached();
    }
  });

  await screen(phone, 'settings-security', async () => {
    await open(p, '/settings/security');
    for (const h of ['Guardian report', 'Kill switch', 'Stop all outbound', 'Devices', 'Recovery codes', 'Emergency alerts']) {
      await expect(p.getByRole('heading', { name: h, exact: true }), h).toBeAttached();
    }
    await expect(p.getByRole('link', { name: 'Open Activity' })).toBeAttached();
  });

  await screen(phone, 'settings-devices', async () => {
    await p.getByRole('heading', { name: 'Devices', exact: true }).scrollIntoViewIfNeeded();
    await p.getByRole('button', { name: /Add a passkey on this device/ }).scrollIntoViewIfNeeded();
  });

  await screen(phone, 'settings-emergency', async () => {
    await p.getByRole('heading', { name: 'Emergency alerts', exact: true }).scrollIntoViewIfNeeded();
  });

  await screen(phone, 'kill-switch-on', async () => {
    const sw = p.getByRole('switch', { name: 'Kill switch' });
    await sw.scrollIntoViewIfNeeded();
    await sw.click();
    await expect(p.getByText('Kill switch on. Agents are stopped.')).toBeVisible({ timeout: 15_000 });
  });

  await screen(phone, 'kill-switch-off', async () => {
    await p.getByRole('switch', { name: 'Kill switch' }).click(); // step-up passkey
    await expect(p.getByText('Kill switch off.')).toBeVisible({ timeout: 15_000 });
  });

  await screen(phone, 'link-device-start', async () => {
    const b = p.getByRole('button', { name: 'Link a new device' });
    await b.scrollIntoViewIfNeeded();
    await b.click();
    await expect(p.getByLabel('Link code')).toBeVisible({ timeout: 15_000 });
  });
  const linkCode = (await p.getByLabel('Link code').innerText({ timeout: 5_000 }).catch(() => '')).trim();

  // ---------- Desktop: link this device with the code ----------
  const deskCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const d = await deskCtx.newPage();
  await virtualAuthenticator(deskCtx, d);
  const desk = { page: d, watcher: watch(d), size: 'desktop', counter: { n: 0 } };

  await screen(desk, 'sign-in', async () => {
    await d.goto('/app/');
    await expect(d.getByRole('button', { name: 'Sign in with a passkey' })).toBeVisible();
  });

  await screen(desk, 'link-this-device', async () => {
    if (!linkCode) throw new Error('no link code from the phone');
    await d.getByText('I have a link code').click();
    await d.getByLabel('Link code or link').fill(linkCode);
    await d.getByLabel('Name for this device').fill('Smoke desktop');
    await d.getByRole('button', { name: 'Link this device' }).click();
    await expect(d.getByLabel('Match number')).toBeVisible({ timeout: 15_000 });
  });

  await screen(phone, 'link-device-confirm', async () => {
    const match = (await d.getByLabel('Match number').innerText({ timeout: 5_000 })).replace(/\D/g, '');
    await p.getByLabel('Number shown on the new device').fill(match);
    await p.getByRole('button', { name: 'Confirm new device' }).click();
    await expect(p.getByRole('button', { name: 'Done' })).toBeVisible({ timeout: 30_000 });
  });

  await screen(desk, 'linked-chat', async () => {
    await expect(d.getByRole('heading', { name: /need/ })).toBeVisible({ timeout: 60_000 });
    await open(d, '/chat');
    await expect(d.getByLabel('Message', { exact: true })).toBeVisible({ timeout: 15_000 });
    await expect(d.getByText('Started a task: A promise to keep').first()).toBeVisible({ timeout: 15_000 });
  });

  await screen(desk, 'tasks', async () => {
    await open(d, '/tasks');
    await expect(d.getByText('A promise to keep').first()).toBeVisible();
  });

  await screen(desk, 'approvals', async () => {
    await open(d, '/approvals');
    await expect(d.getByRole('button', { name: /^Open approval: / }).first()).toBeVisible();
    await expect(d.getByRole('button', { name: /^Approve: / })).toHaveCount(0);
  });

  await screen(desk, 'approval-card', async () => {
    await d.getByRole('button', { name: /^Open approval: / }).first().click();
    const card = d.getByTestId('approval-scroll');
    await expect(card.getByTestId('approval-diff')).toBeVisible();
    await expect(card.getByRole('heading', { name: /^Read 1 web page for research$/ })).toBeVisible();
  });

  await screen(desk, 'side-rail-selected', async () => {
    // The open tab's label in the side rail is readable on its highlight.
    const colours = await d.evaluate(() => {
      const label = [...document.querySelectorAll('div,span')].find(
        (e) => e.children.length === 0 && e.textContent === 'Approvals' && e.getBoundingClientRect().left < 300,
      );
      if (!label) return null;
      let bg = 'rgba(0, 0, 0, 0)';
      for (let e = label; e && /rgba\(0, 0, 0, 0\)|transparent/.test(bg); e = e.parentElement) {
        bg = getComputedStyle(e).backgroundColor;
      }
      return { fg: getComputedStyle(label).color, bg };
    });
    expect(colours, 'side rail label').not.toBeNull();
    const ratio = contrast(colours.fg, colours.bg);
    expect(ratio, `selected label ${colours.fg} on ${colours.bg}`).toBeGreaterThanOrEqual(4.5);
  });

  for (const [name, path, text] of PLAIN) {
    await screen(desk, name, async () => {
      await open(d, path);
      await expect(d.getByText(text).first()).toBeVisible();
    });
  }

  await screen(desk, 'settings', async () => {
    await open(d, '/settings/security');
    await expect(d.getByRole('heading', { name: 'Devices', exact: true })).toBeVisible();
    await expect(d.getByText('Smoke desktop').first()).toBeVisible();
  });

  await screen(desk, 'chat', async () => {
    await open(d, '/chat');
    await d.getByLabel('Message', { exact: true }).fill('Hello there');
    await d.getByRole('button', { name: 'Send' }).click();
    await expect(d.getByText('Hello.').first()).toBeVisible({ timeout: TURN_MS });
  });

  await phoneCtx.close();
  await deskCtx.close();
}
