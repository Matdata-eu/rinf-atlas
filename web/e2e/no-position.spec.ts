import type { Page } from '@playwright/test';
import { expect, openApp, resultCount, test } from './fixtures';

// Elements without a position are not in TripleTrail's counts of values (rinf-atlas#434). The sample
// has six kilometric posts (tests/fixtures/kp-*.nt), three of them without a position:
//   with a country: 2 with a position, 1 without; without a country: 1 and 2.
//   with a kilometer number: 3 with a position, 2 without; without one: 0 and 1.

const KP = 'c=kilometric-post';
const NOT_LISTED = 'A value that only such elements have is not listed';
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
  await expect(legendNote(page)).toHaveText(`1 element has a value but no position in RINF. The numbers of the values leave it out. ${NOT_LISTED}.`);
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
  await expect(shared).toHaveText(`The numbers of the filter values below leave out elements without a position in RINF. Kilometric Post: 3. ${NOT_LISTED}, except in the data quality filter.`);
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
  await expect(legendNote(page)).toHaveText(`The numbers of the values leave out elements without a position in RINF. ${NOT_LISTED}.`);
  await expect(nodata(page)).toHaveText('');
});

// ---------- data quality results that only elements without a position have (rinf-atlas#452) ----------
const quality = (page: Page) => page.locator('section.facet[data-facet="quality"]');
const VIOLATION = 'http://www.w3.org/ns/shacl#Violation';
const names = (page: Page) => quality(page).locator('.terms .lbl');
const lrows = (page: Page) => legend(page).locator('.lg-list .lg-row');
const counted = (value?: string) => (u: URL) => u.pathname.endsWith('/tiles/features') && u.searchParams.get('limit') === '0'
  && (value ? u.searchParams.get('quality') === value : u.searchParams.has('quality'));

for (const [device, viewport] of [['desktop', { width: 1280, height: 800 }], ['phone', { width: 390, height: 844 }]] as const) {
  test(`a violation that only elements without a position have is offered, counted and found (${device})`, async ({ page, errors: _ }) => {
    await page.setViewportSize(viewport);
    // the two posts from kilometer 4 on: without a position, both with a violation
    const some = `${KP}&f=kilometric-post/kilometer:4..`;
    await openApp(page, `${some}&col=quality`);
    await unfold(page);
    expect(await resultCount(page)).toBe(2);
    await expect(legend(page).locator('.lg-row[data-key="violation"]')).toHaveText(/Violation\s*2/);
    await expect(names(page)).toHaveText(['Violation']);
    await expect(quality(page).locator('.terms .count')).toHaveText('2');
    await expect(quality(page).locator('[data-note="absent"]')).toHaveText('No element with “Violation” has a position in RINF: they are in the results, not on the map.');
    const input = quality(page).locator(`input[data-value="${VIOLATION}"]`);
    await input.focus();
    await page.keyboard.press('Space');
    await expect(page.locator('#chips')).toContainText('Violation');
    await expect(input).toBeChecked();
    await expect(legend(page).locator('.lg-row[data-key="__mixed__"]')).toHaveCount(0);
    await expect(quality(page).locator('.terms .count')).toHaveText('2');
    expect(await resultCount(page)).toBe(2);
    // Nothing runs out of the panel or the legend.
    for (const [el, box] of [[quality(page).locator('[data-note="absent"]'), page.locator('#side')], [legend(page).locator('.lg-row[data-key="violation"] .count'), legend(page)]]) {
      const [a, b] = [(await el.boundingBox())!, (await box.boundingBox())!];
      expect(a.x >= b.x && a.x + a.width <= b.x + b.width).toBe(true);
    }
  });
}

test('a link to such a value never says 0, and the value has no number when its count fails', async ({ page, errors: _ }) => {
  let answer = () => {};
  const asked = new Promise<void>((r) => { answer = r; });
  await page.route(counted('violation'), async (route) => { await asked; await route.fulfill({ status: 503, body: 'busy' }); });
  await openApp(page, `${KP}&f=kilometric-post/kilometer:4..;quality:sh:Violation&col=quality`);
  await unfold(page);
  await expect(names(page)).toHaveText(['Violation']);
  await expect(quality(page).locator('.terms .count')).toHaveText('');
  answer();
  await expect(legend(page).locator('.lg-row[data-key="violation"] .count')).toHaveText('');
  await expect(quality(page).locator('.terms .count')).toHaveText('');
  await expect(quality(page).locator(`input[data-value="${VIOLATION}"]`)).toBeChecked();
});

test('the other values keep their numbers, and "Not checked" is offered too', async ({ page, errors: _ }) => {
  // As on PROD: the posts with a position have no issues, the others have. And one more dataset was not checked.
  await page.route((u) => u.pathname === '/api/meta', async (route) => {
    const r = await route.fetch();
    const j = await r.json();
    j.datasets.total += 1;
    await route.fulfill({ response: r, json: j });
  });
  await page.route((u) => u.pathname.endsWith('/tiles/facets'), async (route) => {
    const r = await route.fetch();
    const j = await r.json();
    for (const f of [...(j.shared ?? []), ...(j.collections ?? []).flatMap((c: any) => c.facets)]) {
      if (f.key === 'quality') f.values = [{ value: 'ok', label: null, count: 3 }];
    }
    await route.fulfill({ response: r, json: j });
  });
  await page.route(counted(), async (route) => {
    const r = await route.fetch();
    const total = { violation: 1, unchecked: 1 }[new URL(route.request().url()).searchParams.get('quality')!] ?? 0;
    await route.fulfill({ response: r, json: { ...await r.json(), total } });
  });
  await openApp(page, `${KP}&col=quality`);
  await unfold(page);
  await expect(names(page)).toHaveText(['No issues found', 'Violation', 'Not checked']);
  await expect(quality(page).locator('.terms .count')).toHaveText(['3', '1', '1']);
  await expect(lrows(page).locator('.lbl')).toHaveText(['No issues found', 'Violation', 'Not checked']);
  await expect(legendNote(page)).toHaveText('The number of “No issues found” leaves out 1 element without a position in RINF.');
});

test('a class where every element has a position asks for nothing more', async ({ page, errors: _ }) => {
  const extra: string[] = [];
  page.on('request', (r) => { if (counted()(new URL(r.url()))) extra.push(r.url()); });
  await openApp(page, 'c=running-track&col=quality');
  await unfold(page);
  await expect(lrows(page).first()).toBeVisible();
  await expect(names(page).first()).toBeVisible();
  await page.waitForLoadState('load');
  await expect(quality(page).locator('[data-note="absent"]')).toHaveCount(0);
  expect(extra).toEqual([]);
});
