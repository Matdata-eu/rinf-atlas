import type { Page } from '@playwright/test';
import { expect, openApp, resultCount, test } from './fixtures';

// A curve radius of 0 means that it is unknown: no value on the map (rinf-atlas#455). The sample has one
// such track (tests/fixtures/radius-zero.nt).

const RADIUS = 'running-track/minimumHorizontalRadius';
const ZERO = 'http://data.europa.eu/949/functionalInfrastructure/tracks/atlas-test-radius-0';
const facet = (page: Page, key: string) => page.locator(`section.facet[data-facet="${key}"]`);
const none = (page: Page) => facet(page, RADIUS).getByRole('checkbox', { name: 'Not given in RINF' });
const count = async (page: Page) => Number((await facet(page, RADIUS).locator('.range-none .count').innerText()).replace(/\D/g, ''));
const nodata = (page: Page) => page.locator('#legend .lg-row[data-key="__nodata__"] .count');
const panel = (page: Page) => page.getByRole('button', { name: 'Filters for Running track' }).click();
const open = async (page: Page, hash: string) => { await page.goto('about:blank'); await openApp(page, hash); };

for (const [size, viewport] of [['desktop', { width: 1280, height: 800 }], ['phone', { width: 390, height: 844 }]] as const) {
  test(`the filter on the radius offers the tracks without one (${size})`, async ({ page, errors: _ }) => {
    await page.setViewportSize(viewport);
    await open(page, `c=running-track&col=${RADIUS}&f=${RADIUS}:100..400`);
    const ranged = await resultCount(page);
    expect(ranged).toBeGreaterThan(0);
    await panel(page);
    const f = facet(page, RADIUS);
    await expect(f.locator('.range-none')).toContainText('0 m means unknown in RINF, and counts as not given.');
    await expect(none(page)).toHaveAccessibleDescription(/^0 m means unknown/);
    await expect(none(page)).not.toBeChecked();
    await expect(f.locator('.range-none .count')).not.toHaveText('');
    const without = await count(page);

    // Either a range or this.
    await none(page).focus();
    await page.keyboard.press('Space');
    await expect.poll(() => resultCount(page)).toBe(without);
    await expect(none(page)).toBeChecked();
    await expect(none(page)).toBeFocused();
    await expect(f.getByLabel(/minimum$/)).toHaveValue('');
    await expect(page.locator('#chips')).toContainText('Not given in RINF');
    await expect(nodata(page)).toHaveText(String(without));
    const box = (await f.locator('.range-none').boundingBox())!;
    expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);

    // The link opens the same selection, and a number unticks the box.
    await expect(page).toHaveURL(/minimumHorizontalRadius:__nodata__/);
    const link = page.url();
    await open(page, link.split('#')[1]);
    await panel(page);
    await expect(none(page)).toBeChecked();
    await expect.poll(() => resultCount(page)).toBe(without);
    await f.getByLabel(/maximum$/).fill('400');
    await f.getByLabel(/maximum$/).press('Enter');
    await expect(none(page)).not.toBeChecked();
    await expect.poll(() => resultCount(page)).toBe(ranged);
  });
}

test('only a property with unknown values has the box', async ({ page, errors: _ }) => {
  await open(page, 'c=running-track&f=running-track/maximumPermittedSpeed:1..');
  await panel(page);
  await expect(facet(page, 'running-track/maximumPermittedSpeed').locator('.range input').first()).toBeVisible();
  await expect(facet(page, 'running-track/maximumPermittedSpeed').locator('.range-none')).toHaveCount(0);
});

test('a radius of 0 is not in a range, and stays in the details and the OGC API', async ({ page, errors: _ }) => {
  const env = new URLSearchParams({ collection: 'running-track', limit: '500' });
  const found = async (extra: string) => {
    const r = await (await page.request.get(`/tt/prod/tiles/features?${env}&${extra}`)).json() as { total: number; features: { iri: string }[] };
    return { total: r.total, zero: r.features.some((f) => f.iri === ZERO) };
  };
  expect((await found('minimumHorizontalRadius.max=400')).zero).toBe(false);

  for (const filter of [`${RADIUS}:..400`, `${RADIUS}:__nodata__`]) {
    await open(page, `c=running-track&val=all&f=${filter}&side=results`);
    const shown = await resultCount(page);
    await page.getByRole('button', { name: 'Open in GIS' }).click();
    const url = await page.getByLabel('GeoJSON of this class').inputValue();
    const items = await (await page.request.get(`${url}&limit=1`)).json() as { numberMatched: number };
    expect(items.numberMatched, url).toBe(shown);
  }

  await open(page, `c=running-track&sel=${encodeURIComponent(ZERO)}`);
  await expect(page.locator('#detail')).toContainText(/Minimum radius of horizontal curve\s*0\s*m/);
});
