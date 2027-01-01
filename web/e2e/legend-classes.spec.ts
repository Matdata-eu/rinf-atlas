import type { Page } from '@playwright/test';
import { classBox, expect, openApp, test } from './fixtures';

// The legend speaks only of classes that are on the map (rinf-atlas#435). Tracks are drawn from zoom 10.

const FAR = 'map=8/49.7/6.1';
const legend = (page: Page) => page.locator('#legend');
const notes = (page: Page) => legend(page).locator('.lg-note');
const open = async (page: Page, hash: string) => {
  await page.goto('about:blank');
  await openApp(page, `${FAR}&${hash}`);
  const t = legend(page).locator('.lg-toggle');
  if (await t.getAttribute('aria-expanded') === 'false') await t.click();
  await expect(legend(page).locator('.lg-row').first()).toBeVisible();
};

for (const [property, sections] of [
  ['maximumPermittedSpeed', 'Section Of Line: the highest value of its running track parts.'],
  ['minimumHorizontalRadius', 'Section Of Line: the lowest value of its running track parts.'],
  ['gaugingProfile', 'Section Of Line: the value its running track parts share'],
]) {
  test(`${property}: the legend names sections of line only when they are drawn`, async ({ page, errors: _ }) => {
    const col = `col=running-track/${property}`;
    await open(page, `c=running-track&${col}`);
    await expect(notes(page).filter({ hasText: 'Running track' })).toHaveText('Running track: drawn from zoom 10. Show at every zoom');
    await expect(notes(page).filter({ hasText: 'Section Of Line' })).toHaveCount(0);

    // Ticked too, or nothing ticked: the sections have the colour of their tracks.
    for (const c of ['c=running-track,section-of-line&', '']) {
      await open(page, `${c}${col}`);
      await expect(notes(page).filter({ hasText: sections })).toBeVisible();
      await expect(notes(page).filter({ hasText: 'drawn from zoom' })).toHaveText(
        'Running track: drawn from zoom 10; Section Of Line carries the colour until then. Show at every zoom');
    }
    // Ticking and unticking says the same as the link did.
    await classBox(page, 'running-track').check();
    await expect(notes(page).filter({ hasText: 'Section Of Line' })).toHaveCount(0);
  });
}

test('the legend names no class whose elements have no value (#457)', async ({ page, errors: _ }) => {
  let listed = 0;
  await page.route('**/tt/prod/tiles/facets?*', async (route) => {
    const r = await route.fetch();
    const d = await r.json();
    // as on all of PROD: the facet is there for tunnels, without a value
    const c = d.collections.find((x: { collection: string }) => x.collection === 'tunnel');
    if (c && !c.facets.some((f: { key: string }) => f.key === 'maximumPermittedSpeed')) {
      c.facets.push({ key: 'maximumPermittedSpeed', title: 'Maximum permitted speed', values: [], range: true, withValue: 0 });
      listed++;
    }
    await route.fulfill({ response: r, json: d });
  });
  await open(page, 'col=running-track/maximumPermittedSpeed');
  expect(listed).toBeGreaterThan(0);
  await expect(notes(page).filter({ hasText: 'parts' })).toHaveText('Section Of Line: the highest value of its running track parts.');
  await expect(legend(page)).not.toContainText('Tunnel');
});

test('coloured by sidings, the legend does not say that the sections have their value (#457)', async ({ page, errors: _ }) => {
  await open(page, 'col=siding/minimumHorizontalRadius');
  await expect(notes(page).filter({ hasText: 'drawn from zoom' })).toHaveText('Siding track: drawn from zoom 11. Show at every zoom');
  await expect(notes(page).filter({ hasText: 'parts' })).toHaveCount(0);
  await expect(legend(page)).not.toContainText('Section Of Line');
});

test('"Show at every zoom" puts the tracks on the map', async ({ page, errors: _ }) => {
  await open(page, 'c=running-track&col=running-track/maximumPermittedSpeed');
  const tile = page.waitForResponse((r) => r.url().includes('/tiles/') && new URL(r.url()).searchParams.getAll('allZoom').includes('running-track') && r.ok());
  await legend(page).getByRole('button', { name: 'Show at every zoom' }).press('Enter');
  await tile;
  await expect(notes(page).filter({ hasText: 'Running track' })).toHaveText('Running track: shown at every zoom. Only from zoom 10');
  await expect(page).toHaveURL(/[&#]az=running-track/);
});

test('the tooltip says which value of its tracks a section has', async ({ page, errors: _ }) => {
  for (const [property, end] of [['minimumHorizontalRadius', 'lowest'], ['maximumPermittedSpeed', 'highest']]) {
    await open(page, `c=section-of-line&col=running-track/${property}`);
    const tip = page.locator('.map-tip').filter({ hasText: `(${end} of its parts)` });
    const box = (await page.locator('canvas.maplibregl-canvas').boundingBox())!;
    await expect(async () => {
      // Down the middle of the map: somewhere it crosses a section.
      for (let i = 8; i < 32 && !await tip.count(); i++) {
        await page.mouse.move(box.x + box.width * 0.6, box.y + box.height * i / 40);
        await page.waitForTimeout(60);
      }
      await expect(tip).toHaveCount(1, { timeout: 500 });
    }).toPass();
  }
});
