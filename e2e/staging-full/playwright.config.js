// Staging end-to-end test config (README.md). Uses the Chrome already on the
// machine, so Playwright downloads nothing. Headed with E2E_HEADED=1.
import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: '.',
  testMatch: /.*\.spec\.js/,
  timeout: 60 * 60 * 1000,
  workers: 1,
  fullyParallel: false,
  reporter: [['list']],
  outputDir: './.state/test-results',
  use: {
    channel: process.env.E2E_CHANNEL ?? 'chrome',
    headless: process.env.E2E_HEADED !== '1',
    actionTimeout: 20_000,
    navigationTimeout: 45_000,
  },
});
