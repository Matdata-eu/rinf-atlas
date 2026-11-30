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
  // TripleTrail measures the sections (tripletrail#591): kilometres, as 1.x
  expect(body.total.km).toBeGreaterThan(0);
  expect(all.meets.km + all.no_data.km + all.fails.km + all.not_applicable.km).toBeCloseTo(g.km, 1);
  await expect(dlg.getByRole('button', { name: 'Kilometres' })).toHaveCount(1);
  // the sections without a corridor have their own row, last, as 1.x
  const none = body.groups.filter((x: { value: string | null }) => x.value == null);
  expect(none.length).toBeLessThanOrEqual(1);
  if (none.length) {
    expect(body.groups.at(-1).value).toBeNull();
    await expect(dlg.locator('tbody tr').nth(-2)).toContainText(/^No .* declared/);
  }
  await page.keyboard.press('Escape');
  await expect(dlg).toBeHidden();
});
