import type { Page } from '@playwright/test';
import { expect, openApp, resultCount, test } from './fixtures';

// Elements without a position are not in TripleTrail's counts of values (rinf-atlas#434). The sample
// has six kilometric posts (tests/fixtures/kp-*.nt), three of them without a position:
//   with a country: 2 with a position, 1 without; without a country: 1 and 2.
//   with a kilometer number: 3 with a position, 2 without; without one: 0 and 1.

const KP = 'c=kilometric-post';
const LUX = 'country/LUX';
const legend = (page: Page) => page.locator('#legend');
const nodata = (page: Page) => legend(page).locator('.lg-row[data-key="__nodata__"] .count');
const legendNote = (page: Page) => legend(page).locator('[data-note="no-position"]');
const unfold = async (page: Page) => {
  const t = legend(page).locator('.lg-toggle');
  if (await t.getAttribute('aria-expanded') === 'false') await t.click();
};
const missing = (key: string) => (u: URL) => u.pathname.endsWith('/tiles/features') && u.searchParams.has(`${key}.missing`);

test('"No data" in the legend is what "Not given in RINF" finds', async ({ page, errors: _ }) => {
  await openApp(page, `${KP}&col=country`);
  await unfold(page);
  await expect(nodata(page)).toHaveText('3');
  await expect(legend(page).locator(`.lg-row[data-key$="${LUX}"] .count`)).toHaveText('2');
  await expect(legendNote(page)).toHaveText('1 element has a value but no position in RINF. The numbers of the values leave it out.');
  expect(await resultCount(page)).toBe(2 + 3 + 1);

  // The same with a filter on the property itself, which the numbers of its values disregard.
  await page.goto('about:blank');
  await openApp(page, `${KP}&col=country&f=country:__nodata__`);
  await unfold(page);
  expect(await resultCount(page)).toBe(3);
  await expect(nodata(page)).toHaveText('3');
  await expect(legendNote(page)).toBeHidden();
});

test('the legend of a number counts an element without a position by its value', async ({ page, errors: _ }) => {
  await openApp(page, `${KP}&col=kilometric-post/kilometer`);
  await unfold(page);
  await expect(nodata(page)).toHaveText('1');
  await expect(legendNote(page)).toHaveText('2 elements have a value but no position in RINF. The numbers of the values leave them out.');
});

test('the filters say which numbers leave out elements without a position', async ({ page, errors: _ }) => {
  await openApp(page, KP);
  const shared = page.locator('#facets-no-position');
  await expect(shared).toHaveText('The numbers of the filter values below leave out elements without a position in RINF. Kilometric Post: 3.');
  // The number follows the filters.
  await page.locator(`section.facet[data-facet="country"] input[data-value$="${LUX}"]`).check();
  await expect(page.locator('#result-count')).toHaveText('3');
  await expect(shared).toContainText('Kilometric Post: 1.');
  // A class where every element has a position has no such line.
  await page.goto('about:blank');
  await openApp(page, 'c=running-track&col=country');
  await expect(page.locator('section.facet[data-facet="country"] .terms li').first()).toBeVisible();
  await expect(shared).toBeHidden();
  await unfold(page);
  await expect(legend(page).locator('.lg-row').first()).toBeVisible();
  await expect(legendNote(page)).toHaveCount(0);
});

test('data quality has the line too', async ({ page, errors: _ }) => {
  await openApp(page, `${KP}&col=quality`);
  await unfold(page);
  await expect(legendNote(page)).toHaveText('3 elements have a value but no position in RINF. The numbers of the values leave them out.');
});

test('"No data" has no number while it is counted, and none when the count fails', async ({ page, errors: _ }) => {
  let answer = () => {};
  const asked = new Promise<void>((r) => { answer = r; });
  await page.route(missing('country'), async (route) => { await asked; await route.fulfill({ status: 503, body: 'busy' }); });
  await openApp(page, `${KP}&col=country`);
  await unfold(page);
  await expect(legend(page).locator(`.lg-row[data-key$="${LUX}"] .count`)).toHaveText('2');
  await expect(nodata(page)).toHaveText('');
  await expect(legendNote(page)).toHaveCount(0);
  answer();
  await expect(legendNote(page)).toHaveText('The numbers of the values leave out elements without a position in RINF.');
  await expect(nodata(page)).toHaveText('');
});
