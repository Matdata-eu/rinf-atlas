// RINF Atlas 2.0: a view's requirements table, counted from TripleTrail's computed check facets.
import { readFile } from 'node:fs/promises';
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures';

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

/** The api's answer with one check that could not be computed, in the total and in the first group. */
async function failCheck(page: Page, key: string) {
  const st = { asked: 0, ok: false };
  await page.route('**/api/scorecard', async (route) => {
    const r = await route.fetch();
    const d = await r.json();
    st.asked++;
    if (!st.ok) for (const g of [d.total, d.groups[0]]) {
      g.errors = { [key]: 'timed out' };
      for (const c of Object.values(g.checks[key]) as { count: number | null; km: number | null }[]) c.count = c.km = null;
    }
    await route.fulfill({ response: r, json: d });
  });
  return st;
}

test('a check that could not be computed says so in the table and the CSV (#350)', async ({ page, errors: _ }) => {
  await failCheck(page, 'tent.all');
  await openApp(page, 'vw=corridors');
  await page.locator('#scorecard-btn').click();
  const dlg = page.getByRole('dialog', { name: /requirements/ });
  const total = dlg.locator('tbody tr').last().locator('td');
  await expect(total.first()).toHaveText('could not be computed');
  await expect(total.nth(1)).toHaveText(/%|n\/a/);
  await expect(dlg.locator('tbody tr').first().locator('td').first()).toHaveText('could not be computed');
  const download = page.waitForEvent('download');
  await dlg.getByRole('button', { name: 'Download CSV' }).click();
  const csv = (await readFile(await (await download).path(), 'utf8')).split('\r\n');
  // the name and the IRI, then 8 columns for the check
  expect(csv.at(-1)).toMatch(/^"All","",("could not be computed",){8}[\d.]+,/);
});


test('a requirement that could not be computed comes by itself while the table is open (#362)', async ({ page, errors: _ }) => {
  const st = await failCheck(page, 'tent.all');
  await page.clock.install();
  await openApp(page, 'vw=corridors');
  await page.locator('#scorecard-btn').click();
  const dlg = page.getByRole('dialog', { name: /requirements/ });
  const cell = dlg.locator('tbody tr').last().locator('td').first();
  await expect(cell).toHaveText('could not be computed');
  await expect(dlg).toContainText('Atlas tries again by itself.');
  await expect(dlg.getByRole('status')).toContainText('Some requirements could not be computed.');
  // closed: nobody waits for it
  await dlg.getByRole('button', { name: 'Close' }).click();
  await page.clock.fastForward(120_000);
  await page.waitForTimeout(500);
  expect(st.asked).toBe(1);

  await page.locator('#scorecard-btn').click();
  await expect(cell).toHaveText('could not be computed');
  const csv = dlg.getByRole('button', { name: 'Download CSV' });
  await csv.focus();
  await page.clock.fastForward(31_000);
  await expect.poll(() => st.asked).toBe(3);
  await page.waitForTimeout(300);
  await expect(csv).toBeFocused();
  st.ok = true;
  await page.clock.fastForward(31_000);
  await expect(cell).toHaveText(/%|n\/a/);
  await expect(csv).toBeFocused();
  await expect(dlg.getByRole('status')).toHaveText('Every requirement is computed now.');
  await expect(dlg.getByRole('button', { name: 'Try again' })).toHaveCount(0);
  await page.clock.fastForward(120_000);
  await page.waitForTimeout(500);
  expect(st.asked).toBe(4);
});
