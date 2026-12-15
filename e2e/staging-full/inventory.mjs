// Dev aid: sign in with the saved test passkey and dump each screen's
// accessibility tree to .state/inventory/, so the spec covers every control.
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { chromium } from '@playwright/test';
import { BASE, STATE, saveCredential, virtualAuthenticator } from './lib.js';

const SCREENS = (process.env.SCREENS ?? '/,/tasks,/approvals,/commitments,/more,/people,/inbox,/decisions,/drafts,/engineering,/assistants,/activity,/calendar,/settings').split(',');
const width = Number(process.env.W ?? 390);
const out = join(STATE, 'inventory', String(width));
mkdirSync(out, { recursive: true });
const browser = await chromium.launch({ channel: 'chrome' });
const context = await browser.newContext({ viewport: { width, height: width < 700 ? 844 : 900 } });
const page = await context.newPage();
const auth = await virtualAuthenticator(context, page);
const errs = [];
page.on('console', (m) => m.type() === 'error' && errs.push(`${page.url()} console: ${m.text().slice(0, 200)}`));
page.on('pageerror', (e) => errs.push(`${page.url()} pageerror: ${e.message.slice(0, 200)}`));
page.on('response', (r) => r.status() >= 400 && errs.push(`${page.url()} ${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`));
await page.goto(`${BASE}/app/`);
await page.getByRole('button', { name: 'Sign in with a passkey' }).click();
await page.waitForTimeout(4000);
writeFileSync(join(out, 'after-signin.txt'), await page.locator('body').ariaSnapshot());
for (const s of SCREENS) {
  // Client-side navigation keeps the in-memory session.
  await page.evaluate((p) => { window.history.pushState({}, '', `/app${p}`); window.dispatchEvent(new PopStateEvent('popstate')); }, s);
  await page.waitForTimeout(3500);
  const name = s === '/' ? 'chat' : s.slice(1).replace(/\//g, '_');
  writeFileSync(join(out, `${name}.txt`), `URL ${page.url()}\n` + (await page.locator('body').ariaSnapshot()));
  await page.screenshot({ path: join(out, `${name}.png`), fullPage: true });
}
writeFileSync(join(out, 'errors.txt'), errs.join('\n'));
await saveCredential(auth);
await browser.close();
console.log('done', errs.length, 'errors');
