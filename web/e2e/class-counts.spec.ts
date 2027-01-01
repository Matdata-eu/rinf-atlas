// The numbers in the class list: what matches the filters, also for the classes that are not ticked.
import type { Page } from '@playwright/test';
import { classBox, expect, openApp, test } from './fixtures';

const row = (page: Page, cls: string) => page.locator('#class-list li.class-row').filter({ has: page.locator(`input[data-class="${cls}"]`) });
const count = (page: Page, cls: string) => row(page, cls).locator('.count');
const numbers = (page: Page) => page.locator('#class-list li.class-row').evaluateAll((rows) => Object.fromEntries(rows.map((r) => [
  r.querySelector<HTMLInputElement>('input[data-class]')!.dataset.class!, r.querySelector('.count')!.textContent!])) as Record<string, string>);

/** TripleTrail cannot count running tracks while `fails()`. */
async function uncounted(page: Page, fails: () => boolean) {
  await page.route('**/tt/prod/tiles/facets?*', async (route) => {
    const r = await route.fetch();
    const d = await r.json();
    const c = d.collections.find((x: { collection: string }) => x.collection === 'running-track');
    if (c && fails()) {
      d.features -= c.features;
      d.unlocated -= c.unlocated;
      Object.assign(c, { counted: false, error: 'needs more memory', facets: [], features: null, unlocated: null });
    }
    await route.fulfill({ response: r, json: d });
  });
}

for (const [name, hash] of [['a country', 'f=country:cty:LUX'], ['a search', 'q=Luxembourg']]) {
  test(`with one class ticked, the others keep the number that they would add: ${name}`, async ({ page, errors: _ }) => {
    await openApp(page, hash);
    await expect(count(page, 'running-track')).toHaveText(/\d/);
    const before = await numbers(page);
    expect(Object.values(before).filter((n) => n !== '0').length).toBeGreaterThan(1);
    expect(Object.values(before)).not.toContain('');

    // from a link, so that the numbers were not there before the class was ticked
    await openApp(page, `c=section-of-line&${hash}`);
    await expect.poll(() => numbers(page)).toEqual(before);
    await expect(page.locator('#result-count')).toHaveText(before['section-of-line']);

    await classBox(page, 'section-of-line').uncheck();
    await expect(page.locator('#result-count')).not.toHaveText(before['section-of-line']);
    expect(await numbers(page)).toEqual(before);
  });
}

test('the class list has no number until a class that is not ticked is counted', async ({ page, errors: _ }) => {
  let answer = () => {};
  const held = new Promise<void>((r) => { answer = r; });
  await page.route('**/tt/prod/tiles/facets?*', async (route) => {
    if (!new URL(route.request().url()).searchParams.getAll('collection').includes('section-of-line')) await held;
    await route.continue();
  });
  await openApp(page, 'c=section-of-line');
  await expect(count(page, 'section-of-line')).toHaveText(/[1-9]/);
  await expect(count(page, 'running-track')).toHaveText('');
  await expect(classBox(page, 'running-track')).toHaveAccessibleName('Running track');
  await expect(classBox(page, 'running-track')).toBeEnabled();
  answer();
  await expect(count(page, 'running-track')).toHaveText(/[1-9]/);
});

test('a class that could not be counted has no number, until it has one (#460)', async ({ page, errors: _ }) => {
  let fails = true;
  await uncounted(page, () => fails);
  await openApp(page, 'side=results');
  await expect(count(page, 'section-of-line')).toHaveText(/[1-9]/);
  await expect(count(page, 'running-track')).toHaveText('');
  await expect(row(page, 'running-track').locator('label.check')).not.toHaveClass(/zero/);
  await page.locator('#export-open').click();
  const dialog = page.locator('dialog.export-dialog');
  await expect(dialog.getByRole('button', { name: 'CSV', exact: true })).toBeVisible();
  // the total is of the results, which count the class too
  await expect(dialog.locator('.export-sum')).toContainText(`${await page.locator('#result-count').textContent()} elements match`);
  await dialog.getByRole('button', { name: 'Close' }).click();

  fails = false; // and nobody changes the filters
  await expect(count(page, 'running-track')).toHaveText(/[1-9]/, { timeout: 15_000 });
});
