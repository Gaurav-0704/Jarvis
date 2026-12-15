// Shared helpers for the staging end-to-end test (README.md).
//
// The test browser is a linked device ("e2e-test") whose passkey lives in
// Chrome's virtual WebAuthn authenticator. The credential (with its private
// key) is saved to .state/credential.json, git-ignored and mode 0600, so every
// later run signs in with the same passkey and can do step-ups on its own.
import { execFileSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect } from '@playwright/test';

export const HERE = dirname(fileURLToPath(import.meta.url));
export const STATE = join(HERE, '.state');
export const CREDENTIAL = join(STATE, 'credential.json');
export const BASE = process.env.STAGING_URL ?? 'https://faithful-truth-staging.up.railway.app';

/** Add a virtual authenticator to the page; restore the saved passkey if there is one. */
export async function virtualAuthenticator(context, page, { restore = true } = {}) {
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
  if (restore && existsSync(CREDENTIAL)) {
    const credential = JSON.parse(readFileSync(CREDENTIAL, 'utf8'));
    // The server refuses a sign count that doesn't go up. A run that crashed
    // before saving leaves a stale count, so start from the clock (seconds;
    // fits the 32-bit counter), which is always ahead of any earlier run.
    credential.signCount = Math.max(credential.signCount ?? 0, Math.floor(Date.now() / 1000));
    await cdp.send('WebAuthn.addCredential', { authenticatorId, credential });
  }
  return { cdp, authenticatorId };
}

/** Save the authenticator's credentials (the sign count moves on every use). */
export async function saveCredential({ cdp, authenticatorId }) {
  const { credentials } = await cdp.send('WebAuthn.getCredentials', { authenticatorId });
  if (credentials.length === 0) return false;
  mkdirSync(STATE, { recursive: true });
  writeFileSync(CREDENTIAL, JSON.stringify(credentials[0]), { mode: 0o600 });
  try {
    chmodSync(CREDENTIAL, 0o600);
  } catch {
    // Windows: the file is in a git-ignored folder under the user's profile.
  }
  return true;
}

// ---------- Sign-in, watching and recording ----------

export const PHONE = { width: 390, height: 844 };
export const DESKTOP = { width: 1440, height: 900 };
export const SHOTS = join(STATE, 'screenshots');

/** A context at the given size with the saved passkey, signed in. */
export async function signedIn(browser, size, { touch = false } = {}) {
  const context = await browser.newContext({
    viewport: size,
    deviceScaleFactor: size.width < 700 ? 2 : 1,
    hasTouch: touch,
    isMobile: touch,
    baseURL: BASE,
  });
  const page = await context.newPage();
  const auth = await virtualAuthenticator(context, page);
  const watcher = watch(page);
  await page.goto('/app/');
  await page.getByRole('button', { name: 'Sign in with a passkey' }).click();
  await expect(page.getByLabel('Message', { exact: true })).toBeVisible({ timeout: 30_000 });
  await saveCredential(auth);
  return { context, page, auth, watcher };
}

/** Collect what goes wrong in a page (console and page errors, failed requests, 4xx/5xx). */
export function watch(page) {
  const seen = { console: [], page: [], failed: [], status: [] };
  page.on('console', (m) => {
    if (m.type() !== 'error') return;
    const text = m.text();
    if (text.startsWith('Failed to load resource')) return; // the response listener has the URL
    seen.console.push(text.slice(0, 300));
  });
  page.on('pageerror', (e) => seen.page.push(String(e.message).slice(0, 300)));
  page.on('requestfailed', (r) => {
    const why = r.failure()?.errorText ?? '';
    if (why.includes('ERR_ABORTED')) return;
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

export async function settle(page) {
  await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => undefined);
  await expect(page.getByLabel('Loading', { exact: true })).toHaveCount(0, { timeout: 20_000 });
}

export async function open(page, path) {
  await page.goto(`/app${path}`);
  await settle(page);
}

/** Controls cut off at the right edge of the window. */
export async function offscreenControls(page) {
  return page
    .evaluate(() => {
      const out = [];
      for (const el of document.querySelectorAll('[role="button"],button,input,textarea,[role="switch"],a,[role="link"]')) {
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

/**
 * This run's marker. Everything the suites create carries it (a task title,
 * a page link, a draft's text, a passkey's name), and they act only on
 * items that carry it: never on the owner's own items.
 */
export const RUN = process.env.E2E_RUN ?? `e2e-${Date.now().toString(36)}-${randomBytes(3).toString('hex')}`;
// A short or common marker could match the owner's own items.
if (!/^e2e-[a-z0-9]{6,}(-[a-z0-9]{4,})?$/.test(RUN)) {
  throw new Error('E2E_RUN must look like e2e-<at least 6 letters or digits>[-<suffix>], as a run generates it');
}

/** Text as a literal inside a RegExp. */
export const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** Thrown by a check that has nothing of its own to act on: recorded as skipped, not passed. */
export class Skip extends Error {}
export const skip = (why) => {
  throw new Skip(why);
};

/**
 * A recorder of checks: each `check` runs its body, then takes a screenshot
 * and the page's errors, and records pass or fail. A failing check does not
 * stop the run. `allow` lists 4xx/console patterns expected for this check.
 */
export function recorder(suite) {
  const results = [];
  let n = 0;
  return {
    results,
    async check(view, name, body, { allow = [] } = {}) {
      const { page, watcher, size } = view;
      const shot = join(SHOTS, suite, size, `${String(++n).padStart(3, '0')}-${name.replace(/[^\w-]+/g, '_')}.png`);
      mkdirSync(dirname(shot), { recursive: true });
      let error = null;
      let note = null;
      let skipped = false;
      const t0 = Date.now();
      try {
        note = (await body()) ?? null;
        await settle(page);
      } catch (e) {
        if (e instanceof Skip) {
          skipped = true;
          note = e.message;
        } else error = String(e.message ?? e).split('\n')[0].slice(0, 400);
      }
      await page.screenshot({ path: shot }).catch(() => undefined);
      const seen = watcher.take();
      seen.offscreen = await offscreenControls(page);
      const ok = (s) => !allow.some((a) => (a instanceof RegExp ? a.test(s) : s.includes(a)));
      const bad = [
        ...seen.page,
        ...seen.console.filter(ok),
        ...seen.failed.filter(ok),
        ...seen.status.filter((s) => s.startsWith('5') || (s.startsWith('4') && ok(s) && !/\/auth\/me$/.test(s))),
        ...seen.offscreen,
      ];
      const pass = !skipped && !error && bad.length === 0;
      const status = skipped && bad.length === 0 ? 'skip' : pass ? 'pass' : 'fail';
      results.push({ suite, size, check: name, status, pass, error, bad, note, ms: Date.now() - t0, ...seen, screenshot: shot });
      const why = status === 'skip' ? ` :: ${note}` : `${error ? ` :: ${error}` : ''}${bad.length ? ` :: ${bad.join(' | ')}` : ''}`;
      console.log(`${status.toUpperCase()} ${size} ${name}${why}`);
      return pass;
    },
    save() {
      mkdirSync(STATE, { recursive: true });
      writeFileSync(join(STATE, `${suite}.json`), JSON.stringify(results, null, 2));
      const count = (st) => results.filter((r) => r.status === st).length;
      console.log(`\n${suite}: ${count('pass')} passed, ${count('fail')} failed, ${count('skip')} skipped. Report: e2e/staging-full/.state/${suite}.json`);
    },
  };
}

/** Today's staging model spend in USD (read-only, spend.sh), or null if it can't be read. */
export function spendToday() {
  try {
    const out = execFileSync('bash', [join(HERE, 'spend.sh')], { encoding: 'utf8', timeout: 120_000 });
    const m = out.match(/spend_usd ([\d.]+)/);
    return m ? Number(m[1]) : null;
  } catch {
    return null;
  }
}

/**
 * Stop the suite when the day's spend passes the limit (default $3). Fails
 * closed: when the spend can't be read, the suite stops too.
 */
export function guardSpend() {
  const limit = Number(process.env.SPEND_LIMIT_USD ?? 3);
  const usd = spendToday();
  if (usd === null) throw new Error("can't read staging's model spend (spend.sh); stopping rather than spend blind");
  if (usd > limit) throw new Error(`staging model spend today ${usd.toFixed(2)} is over ${limit}; stopping`);
  return usd;
}

// ---------- Settings: snapshot, restore ----------

const FIELDS = [
  ['Assistant name', 'Save name'],
  ['Time zone', 'Save time zone'],
  ['Ask me first above (US dollars)', 'Save amount'],
  ['Emails Jarvis reads per day', 'Save limit'],
];
const SWITCHES = ['Kill switch', 'Stop all outbound'];

/** The owner's settings as the Settings screen shows them. */
export async function snapshotSettings(page) {
  await open(page, '/settings');
  const snap = { fields: {}, switches: {} };
  for (const [field] of FIELDS) snap.fields[field] = await page.getByLabel(field, { exact: true }).inputValue();
  for (const name of SWITCHES) snap.switches[name] = await page.getByRole('switch', { name }).isChecked();
  return snap;
}

/**
 * Put every setting back to the snapshot (step-ups run on the test passkey),
 * then check it. Returns what had to be restored.
 */
export async function restoreSettings(page, snap) {
  const fixed = [];
  const errors = [];
  // Every setting gets its try, even when an earlier one fails.
  const attempt = async (what, step) => {
    try {
      await open(page, '/settings');
      if (await step()) fixed.push(what);
    } catch (e) {
      errors.push(`${what}: ${String(e.message ?? e).split('\n')[0]}`);
    }
  };
  for (const name of SWITCHES) {
    await attempt(name, async () => {
      const sw = page.getByRole('switch', { name });
      if ((await sw.isChecked()) === snap.switches[name]) return false;
      await sw.scrollIntoViewIfNeeded();
      await sw.click();
      await expect(sw).toBeChecked({ checked: snap.switches[name], timeout: 30_000 });
      return true;
    });
  }
  for (const [field, button] of FIELDS) {
    await attempt(field, async () => {
      const input = page.getByLabel(field, { exact: true });
      if ((await input.inputValue()) === snap.fields[field]) return false;
      await input.scrollIntoViewIfNeeded();
      await input.fill(snap.fields[field]);
      await page.getByRole('button', { name: button }).click();
      await expect(page.getByRole('button', { name: button })).toBeDisabled({ timeout: 30_000 });
      return true;
    });
  }
  const now = await snapshotSettings(page);
  expect(now, `settings after restore${errors.length ? ` (errors: ${errors.join('; ')})` : ''}`).toEqual(snap);
  if (errors.length) throw new Error(`settings match the snapshot, but restore steps failed: ${errors.join('; ')}`);
  return fixed;
}

// ---------- Approvals: only the run's own ----------

/** An approval card (static cards carry no label): the innermost box with this text and a risk badge. */
export const approvalCard = (page, text) =>
  page.locator('div').filter({ hasText: text }).filter({ hasText: / risk/ }).last();

/** How many approvals wait for a decision. */
export async function pendingApprovals(page) {
  await open(page, '/approvals');
  return page.getByRole('button', { name: /^Approve: / }).count();
}

/** Save the passkey (its sign count moved with every step-up), then close. */
export async function closeView(view) {
  await saveCredential(view.auth).catch(() => undefined);
  await view.context.close();
}
