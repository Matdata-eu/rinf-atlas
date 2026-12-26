import { expect, openApp, test } from './fixtures';

// Pixel 7 viewport: the side panel is a bottom sheet over the map.
test('side panel is a sheet that expands and collapses', async ({ page, errors: _ }) => {
  await openApp(page);
  const side = page.locator('#side');
  await expect(side).not.toHaveClass(/\bexpanded\b/);
  await page.locator('#sheet-toggle').click();
  await expect(side).toHaveClass(/\bexpanded\b/);
  await expect(page.locator('#class-list')).toBeVisible();
  await page.locator('#sheet-toggle').click();
  await expect(side).not.toHaveClass(/\bexpanded\b/);

  // A tab opens the sheet on that pane.
  await page.getByRole('tab', { name: /Results/ }).click();
  await expect(side).toHaveClass(/\bexpanded\b/);
  await expect(page.locator('#results .result-row').first()).toBeVisible();
});

test('no horizontal scrolling at phone width', async ({ page, errors: _ }) => {
  await openApp(page);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(0);
});

test('compact header, small collapsed sheet, and every map layer in reach', async ({ page, errors: _ }) => {
  await page.setViewportSize({ width: 360, height: 560 });
  await openApp(page);
  // Two rows of header at most, and the collapsed sheet leaves the map most of the screen.
  expect((await page.locator('.topbar').boundingBox())!.height).toBeLessThanOrEqual(96);
  expect((await page.locator('#side').boundingBox())!.height).toBeLessThanOrEqual(120);
  // The layers menu opens over the sheet, so its last option can be ticked.
  await page.locator('#layers-btn').click();
  const last = page.locator('#layers-menu .layer-opt:not([hidden])').last();
  await last.locator('input').click();
  await expect(last.locator('input')).toBeChecked();
});

test('the datasets dialog shows cards without horizontal scrolling on a phone', async ({ page, errors: _ }) => {
  await openApp(page);
  await page.locator('#status button').click();
  const scroll = page.getByRole('dialog', { name: 'Datasets' }).locator('.dlg-scroll');
  await expect(scroll.locator('tbody tr').first()).toBeVisible();
  expect(await scroll.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
});

test('the credits and the scale of the map stay above the collapsed sheet', async ({ page, errors: _ }) => {
  await openApp(page);
  const top = (await page.locator('#side').boundingBox())!.y;
  for (const c of ['.maplibregl-ctrl-attrib', '.maplibregl-ctrl-scale']) {
    const b = (await page.locator(c).boundingBox())!;
    expect(b.y + b.height, c).toBeLessThanOrEqual(top);
  }
});

test('small buttons are at least 24 px on a touch screen, and do not overlap', async ({ page, errors: _ }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/site/privacy.status', (r) => r.fulfill({ contentType: 'text/plain', body: 'yes' }));
  await openApp(page);
  await page.locator('#sheet-toggle').click();
  const line = page.locator('.class-row').filter({ hasText: 'Running track' });
  await expect(line.locator('.zoom-hint')).toBeVisible();
  const side = page.locator('#side');
  await line.locator('.filter-btn').click();
  await side.getByRole('button', { name: 'Gradient profile', exact: true }).click(); // more than ten values
  const targets = [line.locator('.zoom-hint'), line.locator('.filter-btn'), side.locator('.facet-paint').first(),
    side.getByRole('button', { name: /^Show \d+ more$/ }).first(), page.locator('.status-btn'),
    page.locator('.maplibregl-ctrl-attrib a').filter({ hasText: 'OpenStreetMap' }), page.locator('.maplibregl-ctrl-attrib a').filter({ hasText: 'Privacy' })];
  const boxes = [];
  for (const t of targets) {
    await t.scrollIntoViewIfNeeded();
    const b = (await t.boundingBox())!;
    expect(b.width, String(t)).toBeGreaterThanOrEqual(24);
    expect(b.height, String(t)).toBeGreaterThanOrEqual(24);
    boxes.push(b);
  }
  const [eye, funnel] = await Promise.all(targets.slice(0, 2).map((t) => t.boundingBox()));
  expect(eye!.x + eye!.width).toBeLessThanOrEqual(funnel!.x);
  const [osm, privacy] = boxes.slice(-2).sort((a, b) => a.x - b.x);
  expect(osm.x + osm.width).toBeLessThanOrEqual(privacy.x);
});

test('a result opens its details on a phone', async ({ page, errors: _ }) => {
  await openApp(page, 'q=Bettembourg-Voyageurs&side=results');
  await page.locator('#sheet-toggle').click();
  await page.locator('#results .result-row button').filter({ hasText: 'Bettembourg-Voyageurs' }).first().click();
  await expect(page.locator('#detail h2')).toHaveText('Bettembourg-Voyageurs');
  await expect(page.locator('#detail h2')).toBeInViewport();
});

test.describe('first visit on a phone', () => {
  test.use({ tour: true });

  test('the tour fits the screen and its buttons stay in reach', async ({ page, errors: _ }) => {
    await openApp(page);
    const tour = page.getByRole('dialog', { name: 'How RINF Atlas works' });
    await expect(tour).toBeVisible();
    const vp = page.viewportSize()!;
    for (let i = 0; i < 4; i++) {
      const box = (await tour.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(vp.width);
      expect(box.y + box.height).toBeLessThanOrEqual(vp.height);
      const next = tour.getByRole('button', { name: i < 3 ? 'Next' : 'Start exploring' });
      await expect(next).toBeInViewport();
      await next.click();
    }
    await expect(tour).toBeHidden();
  });
});
