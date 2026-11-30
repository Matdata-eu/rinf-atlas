import { defineConfig, devices } from '@playwright/test';

// Browser tests of RINF Atlas 2.0 (docker-compose.2.yml) with the Luxembourg sample loaded:
//   docker compose -f docker-compose.2.yml up -d --build tripletrail api web && bash tests/smoke2.sh
//   npm run test:e2e2
// ATLAS_URL points them at another instance; the default is the 2.0 compose port.
export default defineConfig({
  testDir: 'e2e2',
  timeout: 30_000,
  expect: { timeout: 10_000 },
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never', outputFolder: 'playwright-report-2' }]] : 'list',
  outputDir: 'test-results-2',
  use: {
    baseURL: process.env.ATLAS_URL || `http://localhost:${process.env.ATLAS2_PORT || 8081}`,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    ...(process.env.PW_CHANNEL ? { channel: process.env.PW_CHANNEL } : {}),
  },
  projects: [{ name: 'desktop', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } }],
});
