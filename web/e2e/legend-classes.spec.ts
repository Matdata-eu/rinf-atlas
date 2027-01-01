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

test('coloured by a requirement check, the legend does not say that sidings have parts', async ({ page, errors: _ }) => {
  let listed = 0;
  await page.route('**/tt/prod/tiles/facets?*', async (route) => {
    const r = await route.fetch();
    const d = await r.json();
    // as on all of PROD: sidings have a result of their own
    const c = d.collections.find((x: { collection: string }) => x.collection === 'siding');
    if (c) {
      const own = { key: 'tent.all', title: 'TEN-T requirements', values: [{ value: 'https://rinf-atlas.matdata.eu/ns#NoData', count: 5 }] };
      c.facets = [...c.facets.filter((f: { key: string }) => f.key !== 'tent.all'), own];
      listed++;
    }
    await route.fulfill({ response: r, json: d });
  });
  await open(page, 'col=running-track/tent.all');
  await expect(notes(page).filter({ hasText: 'drawn from zoom' })).toHaveText('Running track: drawn from zoom 10. Show at every zoom');
  expect(listed).toBeGreaterThan(0);
  await expect(notes(page).filter({ hasText: 'parts' })).toHaveCount(0);
});

/** Whether the tiles on the map bring the sections of line a colour. */
const sectionsColoured = (url: string) => new URL(url).searchParams.has('color.section-of-line');
/** Moves down the middle of the map, where it crosses a section, until the tooltip has the text. */
async function tooltip(page: Page, text: string) {
  const tip = page.locator('.map-tip:visible').filter({ hasText: text });
  const box = (await page.locator('canvas.maplibregl-canvas').boundingBox())!;
  await expect(async () => {
    for (let i = 8; i < 32 && !await tip.count(); i++) {
      await page.mouse.move(box.x + box.width * 0.6, box.y + box.height * i / 40);
      await page.waitForTimeout(60);
    }
    await expect(tip).toHaveCount(1, { timeout: 500 });
  }).toPass();
  return tip;
}

test('coloured by sidings, the sections of line are faded, and the legend does not name them (#457, #467)', async ({ page, errors: _ }) => {
  const tiles: string[] = [];
  page.on('request', (r) => { if (r.url().includes('/tiles/all/')) tiles.push(r.url()); });
  await open(page, 'c=siding,section-of-line&col=siding/minimumHorizontalRadius');
  await expect(notes(page)).toHaveText(['Siding track: drawn from zoom 11. Show at every zoom']);
  await expect(await tooltip(page, 'Section Of Line')).not.toContainText('radius');
  expect(tiles.length).toBeGreaterThan(0);
  expect(tiles.filter(sectionsColoured)).toEqual([]);

  // To a property of running tracks and back, without a reload.
  const colourBy = async (property: string, coloured: boolean) => {
    const drawn = page.waitForResponse((r) => r.url().includes('/tiles/all/') && sectionsColoured(r.url()) === coloured && r.ok());
    await page.mouse.move(0, 0); // no tooltip of the colours before
    await page.evaluate((p) => { location.hash = location.hash.replace(/col=[^&]*/, `col=${p}`); }, property);
    await drawn;
  };
  await colourBy('running-track/minimumHorizontalRadius', true);
  await expect(notes(page).filter({ hasText: 'parts' })).toHaveText('Section Of Line: the lowest value of its running track parts.');
  await tooltip(page, '(lowest of its parts)');
  await colourBy('siding/minimumHorizontalRadius', false);
  await expect(notes(page).filter({ hasText: 'parts' })).toHaveCount(0);
  await expect(await tooltip(page, 'Section Of Line')).not.toContainText('radius');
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
    await tooltip(page, `(${end} of its parts)`);
  }
});
