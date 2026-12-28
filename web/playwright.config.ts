import { defineConfig, devices } from '@playwright/test';

// Browser regression tests against a running stack with the Luxembourg sample loaded
// (`docker compose up -d --build tripletrail api web && bash tests/smoke.sh`, as in CI).
// ATLAS_URL points them at another instance; the default is the compose port.
export default defineConfig({
  testDir: 'e2e',
  timeout: 30_000,
  expect: { timeout: 10_000 },
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: 0,
  // Playwright takes half of the processors by itself; the runner has 4.
  workers: process.env.CI ? 4 : undefined,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: process.env.ATLAS_URL || `http://localhost:${process.env.ATLAS_PORT || 8080}`,
    // Every test records its trace. Without the film of the page that costs half as much.
    trace: { mode: 'retain-on-failure', screenshots: false, snapshots: true, sources: false },
    screenshot: 'only-on-failure',
    // PW_CHANNEL=chrome uses the installed Google Chrome (as CI does) instead of
    // Playwright's own Chromium download.
    ...(process.env.PW_CHANNEL ? { channel: process.env.PW_CHANNEL } : {}),
  },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } }, testIgnore: /phone/ },
    { name: 'phone', use: { ...devices['Pixel 7'] }, testMatch: /phone/ },
  ],
});
