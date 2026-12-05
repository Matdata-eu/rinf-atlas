// RINF Atlas 2.0: the line profile, read from TripleTrail over SPARQL.
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures';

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

test('the vehicle check adds a row with the operational points', async ({ page, errors: _ }) => {
  // rinf-atlas#165: sections coloured as on the map, and a dot per operational point from its own tracks
  const lines = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  await openApp(page);
  await page.locator('#vehicle-btn').click();
  const check = page.locator('#vehicle-panel');
  await check.getByText('I have read this disclaimer').click();
  await check.getByRole('button', { name: 'Accept and continue' }).click();
  const profiles = check.getByLabel('Vehicle profile');
  await profiles.selectOption((await profiles.locator('option').filter({ hasText: 'Iberian-gauge' }).getAttribute('value'))!);
  await check.getByText('Show compatibility on the map').click();
  await page.getByRole('region', { name: 'Vehicle compatibility legend' }).waitFor();
  const points = page.waitForResponse((r) => r.url().endsWith('/api/compatibility/points') && r.ok());
  await page.locator('#profile-btn').click();
  const panel = page.locator('#profile');
  await panel.getByLabel('National line identifier').fill(lines[0].line);
  await panel.getByLabel('National line identifier').press('Enter');
  const row = panel.locator('.strip-check');
  await expect(row).toContainText('Vehicle check');
  // an Iberian-gauge vehicle fits none of the standard-gauge sample
  await expect(row.locator('.cell-check').first()).toHaveAttribute('style', /background:\s*#e5484d/);
  const body = await (await points).json();
  expect(Object.keys(body.points).length).toBeGreaterThan(0);
  await expect(row.locator('.op-check').first()).toBeVisible();
});
