// Portfolio screenshots (docs/portfolio/smoke-test-v1.md): its own config, so
// the CI UI smoke (playwright.config.js, *.spec.js) never runs it. Run it on a
// fresh core from run-core.sh, the same way as the UI smoke:
//   UI_SMOKE_URL=http://localhost:8770 npx playwright test -c portfolio.config.js
import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: '.',
  testMatch: /portfolio\.pw\.js/,
  timeout: 10 * 60 * 1000,
  workers: 1,
  reporter: [['list']],
  outputDir: './.state/portfolio-results',
  use: {
    baseURL: process.env.UI_SMOKE_URL ?? 'http://localhost:8770',
    channel: process.env.UI_SMOKE_CHANNEL ?? 'msedge',
    headless: process.env.UI_SMOKE_HEADED !== '1',
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
  },
});
