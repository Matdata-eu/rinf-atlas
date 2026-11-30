// RINF Atlas 2.0: a view's requirements table, counted from TripleTrail's computed check facets.
import type { Page } from '@playwright/test';
import { expect, test } from '../e2e/fixtures';

async function openApp(page: Page, hash = '') {
  const results = page.waitForResponse((r) => r.url().includes('/tt/prod/tiles/features') && r.ok());
  await page.goto(`/${hash ? `#${hash}` : ''}`);
  await results;
  await expect(page.locator('#result-count')).toHaveText(/\d/);
}

test('the requirements table counts every check per corridor', async ({ page, errors: _ }) => {
  await openApp(page, 'vw=corridors');
  const card = page.waitForResponse((r) => r.url().includes('/api/scorecard') && r.ok());
  await page.locator('#scorecard-btn').click();
  const body = await (await card).json();
  expect(body.keys[0]).toBe('tent.all');
  expect(body.groups.length).toBeGreaterThan(0);
  // every section of a corridor is in one result per check
  const g = body.groups[0];
  const all = g.checks['tent.all'];
  expect(all.meets.count + all.no_data.count + all.fails.count + all.not_applicable.count).toBe(g.count);
  const dlg = page.getByRole('dialog', { name: /requirements/ });
  await expect(dlg).toBeVisible();
  await expect(dlg.locator('tbody tr').last()).toContainText('All');
  await expect(dlg.locator('.sc-pct').first()).toHaveText(/\d+ %/);
  // without lengths from TripleTrail the table counts sections and offers no kilometres
  if (body.total.km == null) await expect(dlg.getByRole('button', { name: 'Kilometres' })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(dlg).toBeHidden();
});
