// RINF Atlas 2.0: the line profile, read from TripleTrail over SPARQL.
import type { Page } from '@playwright/test';
import { expect, test } from '../e2e/fixtures';

async function openApp(page: Page, hash = '') {
  const results = page.waitForResponse((r) => r.url().includes('/tt/prod/tiles/features') && r.ok());
  await page.goto(`/${hash ? `#${hash}` : ''}`);
  await results;
  await expect(page.locator('#result-count')).toHaveText(/\d/);
}

test('line profile shows a national line with its sections and track parameters', async ({ page, errors: _ }) => {
  const lines = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  expect(lines.length).toBeGreaterThan(0);
  const line = lines[0] as { line: string; sections: number };
  await openApp(page);
  await page.locator('#profile-btn').click();
  const panel = page.locator('#profile');
  await expect(panel).toBeVisible();
  await panel.getByLabel('National line identifier').fill(line.line);
  await panel.getByLabel('National line identifier').press('Enter');
  await expect(panel.locator('.profile-summary')).toContainText(`${line.sections} section`);
  await expect(panel).toContainText('Maximum permitted speed');
  await expect(page).toHaveURL(/[#&]lp=line,/);
  // The link reopens the same profile.
  await page.reload();
  await expect(page.locator('#profile .profile-summary')).toContainText(`${line.sections} section`);
});

test('a route between two operational points follows the line', async ({ page }) => {
  const lines = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  const line = await (await page.request.post('/api/profile', { data: { env: 'prod', line: lines[0].line } })).json();
  const [a, b] = [line.points[0].iri, line.points[line.points.length - 1].iri];
  const route = await (await page.request.post('/api/profile', { data: { env: 'prod', from: a, to: b } })).json();
  expect(route.mode).toBe('route');
  expect(route.sections.length).toBeGreaterThan(0);
  expect(route.points[0].iri).toBe(a);
  expect(route.points[route.points.length - 1].iri).toBe(b);
});
