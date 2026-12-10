// UI smoke test config (e2e/ui-smoke/README.md). Uses the browser already on
// the machine (Edge by default; UI_SMOKE_CHANNEL=chrome for Chrome), so
// Playwright downloads nothing.
import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: '.',
  testMatch: /.*\.spec\.js/,
  timeout: 10 * 60 * 1000,
  workers: 1,
  reporter: [['list']],
  outputDir: './.state/test-results',
  use: {
    baseURL: process.env.UI_SMOKE_URL ?? 'http://localhost:8770',
    channel: process.env.UI_SMOKE_CHANNEL ?? 'msedge',
    headless: process.env.UI_SMOKE_HEADED !== '1',
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
  },
});
