// Portfolio screenshots at 1280x800 (#669), on a fresh core with the scripted
// fake model (run-core.sh): no model API is called. The names are made up
// ("Alex Morgan", Sam, Niha); nothing here is anyone's real data. Writes
// docs/portfolio/screenshots/NN-name.png.
import { mkdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect, test } from '@playwright/test';

const HERE = dirname(fileURLToPath(import.meta.url));
const OUT = join(HERE, '..', '..', 'docs', 'portfolio', 'screenshots');
const STATE = join(HERE, '.state');
const TURN_MS = 120_000;

async function virtualAuthenticator(context, page) {
  const cdp = await context.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  await cdp.send('WebAuthn.addVirtualAuthenticator', {
    options: {
      protocol: 'ctap2',
      transport: 'internal',
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
}

async function settle(page) {
  await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => undefined);
  await expect(page.getByLabel('Loading', { exact: true })).toHaveCount(0, { timeout: 15_000 });
  await page.waitForTimeout(800); // entrance motion finishes
}

async function open(page, path) {
  await page.goto(`/app${path}`);
  await settle(page);
}

async function shot(page, name) {
  await settle(page);
  await page.screenshot({ path: join(OUT, `${name}.png`) });
}

test('portfolio screenshots', async ({ browser }) => {
  mkdirSync(OUT, { recursive: true });
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const p = await context.newPage();
  await virtualAuthenticator(context, p);

  // First-owner setup with a made-up owner.
  await p.goto('/app/');
  await p.getByText('First-time setup').click();
  await p.getByLabel('Setup token').fill(readFileSync(join(STATE, 'bootstrap'), 'utf8'));
  await p.getByLabel('Your name').fill('Alex Morgan');
  await p.getByLabel('Device name').fill('Laptop');
  await p.getByRole('button', { name: /Create passkey/ }).click();
  await expect(p.getByRole('heading', { name: /need|Checking what needs you/ })).toBeVisible({ timeout: 30_000 });

  // A personal request, then a business one, both answered by the fake model.
  await open(p, '/chat');
  await p.getByLabel('Message', { exact: true }).fill("I promised Sam I'd return the drill today, remind me to call Niha.");
  await p.getByRole('button', { name: 'Send' }).click();
  await expect(p.getByText('Started a task: A promise to keep').first()).toBeVisible({ timeout: TURN_MS });
  await p.getByLabel('Message', { exact: true }).fill('What are my pricing options for the course?');
  await p.getByRole('button', { name: 'Send' }).click();
  // Both answers in, each with the desk's check: the business one shows.
  await expect(p.getByText(/^Verified \(/)).toHaveCount(2, { timeout: TURN_MS });
  await p.getByText(/^Verified \(/).last().scrollIntoViewIfNeeded();
  await shot(p, '01-chat');

  // The personal task: its plan, progress and suggestions.
  await open(p, '/tasks');
  await p.getByText('A promise to keep').first().click();
  await expect(p.getByLabel(/^Accept: /).first()).toBeVisible({ timeout: TURN_MS });
  await shot(p, '02-task-card');
  while ((await p.getByLabel(/^Accept: /).count()) > 0) {
    await p.getByLabel(/^Accept: /).first().click();
    await p.waitForTimeout(700);
  }

  // The Business CEO's task: findings, options and the desk's check.
  await open(p, '/tasks');
  await p.getByText('Pricing options').first().click();
  await expect(p.getByLabel('Page links')).toBeVisible({ timeout: TURN_MS });
  await shot(p, '06-business-ceo');

  // An approval: reading a web page is proposed, then approved with the passkey.
  await p.getByLabel('Page links').fill('https://example.com/pricing');
  await p.getByRole('button', { name: 'Ask to read these pages' }).click();
  await p.waitForTimeout(1500);
  await open(p, '/approvals');
  await p.getByRole('button', { name: /^Open approval: / }).first().click();
  await expect(p.getByTestId('approval-diff')).toBeVisible({ timeout: 15_000 });
  await shot(p, '03-approval');
  await p.getByTestId('approval-scroll').evaluate((e) => e.scrollTo(0, e.scrollHeight));
  await p.getByRole('button', { name: /^Approve: / }).click();
  await expect(p.getByText(/Running now|Done\.|didn't go through|Not run:/).first()).toBeVisible({ timeout: 60_000 });

  // The activity log: every step above, written by code.
  await open(p, '/activity');
  await shot(p, '04-activity-log');

  // Security & control: the Guardian report, then the kill switch and outbound stop.
  await open(p, '/settings/security');
  await expect(p.getByRole('heading', { name: 'Guardian report', exact: true })).toBeVisible({ timeout: 15_000 });
  await shot(p, '05-guardian');
  // Both stops on (turning them on needs no passkey; off would).
  await p.getByRole('switch', { name: 'Kill switch' }).click();
  await expect(p.getByText('Kill switch on. Agents are stopped.')).toBeVisible({ timeout: 15_000 });
  await p.getByRole('switch', { name: /Stop all outbound/ }).click();
  await p.waitForTimeout(1500);
  await p.getByRole('heading', { name: 'Kill switch', exact: true }).evaluate((e) => e.scrollIntoView({ block: 'start' }));
  await shot(p, '07-settings');

  // What the assistant remembers about people: their People card.
  await open(p, '/people');
  await p.getByText('Niha', { exact: true }).click();
  await shot(p, '08-memory');

  await context.close();
});
