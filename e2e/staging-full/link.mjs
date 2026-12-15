// One-time: link this test browser to the staging account as a new device.
//
//   LINK_CODE=<code from Settings -> Devices -> Link a new device> node link.mjs
//
// Prints the match number for the owner to confirm on their own device, waits
// for the confirmation, then saves the new passkey to .state/credential.json.
// The code itself is never printed.
import { chromium } from '@playwright/test';

import { BASE, saveCredential, virtualAuthenticator } from './lib.js';

const code = (process.env.LINK_CODE ?? '').trim();
if (!code) throw new Error('set LINK_CODE');
const name = process.env.DEVICE_NAME ?? 'e2e-test';

const browser = await chromium.launch({ channel: process.env.E2E_CHANNEL ?? 'chrome', headless: process.env.E2E_HEADED !== '1' });
const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
const page = await context.newPage();
const auth = await virtualAuthenticator(context, page, { restore: false });

await page.goto(`${BASE}/app/`);
await page.getByText('I have a link code').click();
await page.getByLabel('Link code or link').fill(code);
await page.getByLabel('Name for this device').fill(name);
await page.getByRole('button', { name: 'Link this device' }).click();
const match = (await page.getByLabel('Match number').innerText({ timeout: 30_000 })).replace(/\D/g, '');
console.log(`MATCH NUMBER: ${match}`);

// The owner confirms on their device; then this device registers its passkey.
await page.getByLabel('Message', { exact: true }).waitFor({ timeout: 10 * 60 * 1000 });
const saved = await saveCredential(auth);
console.log(saved ? 'LINKED: passkey saved to .state/credential.json' : 'LINKED, but no credential to save');
await browser.close();
