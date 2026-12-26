import { classes, expect, openApp, resultCount, test } from './fixtures';

test('loads with every indexed class and its count', async ({ page, errors: _ }) => {
  // the API counts every element; the app shows what is valid today unless asked (validity.spec.ts)
  await openApp(page, 'val=all');
  const all = await classes(page);
  expect(all.length).toBeGreaterThan(0);
  for (const c of all) {
    const row = page.locator('#class-list li.class-row').filter({ has: page.locator(`input[data-class="${c.class}"]`) });
    await expect(row.locator('.lbl')).toContainText(c.label);
    await expect(row.locator('.count')).toHaveText(String(c.count));
  }
  await expect.poll(() => resultCount(page)).toBe(all.reduce((n, c) => n + c.count, 0));
  await expect(page.locator('#status')).toContainText(/\d+\/\d+ datasets processed/);
});

test('theme button cycles light, dark and system', async ({ page, errors: _ }) => {
  await openApp(page);
  const html = page.locator('html');
  await expect(html).not.toHaveAttribute('data-theme');
  await page.locator('#theme-btn').click();
  await expect(html).toHaveAttribute('data-theme', 'light');
  await page.locator('#theme-btn').click();
  await expect(html).toHaveAttribute('data-theme', 'dark');
  await page.reload();
  await expect(html).toHaveAttribute('data-theme', 'dark');
  await page.locator('#theme-btn').click();
  await expect(html).not.toHaveAttribute('data-theme');
});

test('help, about and datasets dialogs open and close', async ({ page, errors: _ }) => {
  await openApp(page);
  for (const [open, name] of [['#help-btn', 'Help'], ['#about-btn', 'About RINF Atlas'], ['#status button', 'Datasets']]) {
    await page.locator(open).click();
    const dlg = page.getByRole('dialog', { name });
    await expect(dlg).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(dlg).toBeHidden();
  }
});

test('datasets dialog lists the loaded sample', async ({ page, errors: _ }) => {
  await openApp(page);
  await page.locator('#status button').click();
  const dlg = page.getByRole('dialog', { name: 'Datasets' });
  await expect(dlg).toContainText('0082');
  await expect(dlg).toContainText(/processed/i);
});

test('the datasets dialog says what its number of features counts (#299)', async ({ page, errors: _ }) => {
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 800 });
    await openApp(page);
    await page.locator('#status button').click();
    const dlg = page.getByRole('dialog', { name: 'Datasets' });
    await expect(dlg.locator('.ds-stats')).toContainText('all datasets added up');
    await expect(dlg.getByText(/counted per dataset, whether or not they are valid today.*counts twice here/)).toBeInViewport();
    await expect(dlg.getByRole('button', { name: /^Features/ })).toHaveAccessibleDescription(/counted per dataset/);
  }
});

test('the datasets dialog says that a dataset which shrank is held back', async ({ page, errors: _ }) => {
  await page.route('**/api/datasets?*', async (route) => {
    const r = await route.fetch();
    const list = await r.json();
    Object.assign(list[0], { triples: 11915675, held_since: '2026-12-21T11:00:00Z', held_triples: 700000 });
    await route.fulfill({ response: r, json: list });
  });
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 800 });
    await openApp(page);
    await page.locator('#status button').click();
    const scroll = page.getByRole('dialog', { name: 'Datasets' }).locator('.dlg-scroll');
    await expect(scroll.locator('.held')).toHaveCount(1);
    await expect(scroll.locator('.held')).toContainText(/Held back since .*2026.*: ERA has 700,000 of 11,915,675 triples/);
    expect(await scroll.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
  }
});

test('the datasets table fits the dialog without a horizontal scrollbar', async ({ page, errors: _ }) => {
  for (const width of [1440, 900]) {
    await page.setViewportSize({ width, height: 800 });
    await openApp(page);
    await page.locator('#status button').click();
    const scroll = page.getByRole('dialog', { name: 'Datasets' }).locator('.dlg-scroll');
    await expect(scroll.locator('tbody tr').first()).toBeVisible();
    expect(await scroll.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
  }
});

test('the zoom eye sits next to the filter button, rows line up, and the side panel resizes', async ({ page, errors: _ }) => {
  await page.setViewportSize({ width: 1100, height: 800 });
  await openApp(page, 'map=6/49.7/6.1');
  // Every row keeps the eye's slot, visible or not, so the filter buttons form one column.
  const xs = await page.locator('#class-list .class-line').evaluateAll((lines) =>
    lines.map((l) => l.lastElementChild!.getBoundingClientRect().right));
  expect(new Set(xs.map(Math.round)).size).toBe(1);
  // A class not drawn at this zoom shows the eye; clicking it draws the class at every zoom.
  const eye = page.locator('#class-list .zoom-hint:not(.idle)').first();
  await expect(eye).toBeVisible();
  await expect(eye).toHaveAttribute('title', /Zoom in to see/);
  await eye.click();
  await expect(eye).toHaveAttribute('aria-pressed', 'true');
  await expect(eye).toHaveAttribute('title', /Drawn at every zoom/);
  await eye.click();
  await expect(eye).toHaveAttribute('aria-pressed', 'false');
  const side = page.locator('#side');
  const handle = page.getByRole('separator', { name: 'Resize the side panel' });
  const w0 = (await side.boundingBox())!.width;
  const hb = (await handle.boundingBox())!;
  await page.mouse.move(hb.x + hb.width / 2, hb.y + 200);
  await page.mouse.down();
  await page.mouse.move(hb.x + 150, hb.y + 200, { steps: 5 });
  await page.mouse.up();
  await expect.poll(async () => (await side.boundingBox())!.width).toBeGreaterThan(w0 + 100);
  // Remembered in this browser, and a double click goes back to the default width.
  await page.reload();
  await expect.poll(async () => (await side.boundingBox())!.width).toBeGreaterThan(w0 + 100);
  await handle.dblclick();
  await expect.poll(async () => (await side.boundingBox())!.width).toBe(w0);
});

test('a class without locations says so in a tooltip on its count, on one line', async ({ page, errors: _ }) => {
  // Say half the operational points have no location. The sample's own kilometric post
  // without geometry is gone once tests/smoke.sh has loaded the sample again without it.
  await page.route('**/tiles/facets?*', async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    for (const c of body.collections ?? []) if (c.collection === 'operational-point') c.unlocated = Math.ceil(c.features / 2);
    await route.fulfill({ response: res, json: body });
  });
  await openApp(page);
  const row = page.locator('#class-list li.class-row').filter({ has: page.locator('input[data-class="operational-point"]') });
  const mark = row.locator('.nomap-hint');
  await expect(mark).toBeVisible();
  await expect(mark).toHaveAttribute('aria-label', /^\d+ without location, not on the map/);
  const line = (await row.locator('.class-line').boundingBox())!;
  expect((await row.boundingBox())!.height).toBeLessThanOrEqual(line.height + 1);
  const tip = () => mark.evaluate((e) => getComputedStyle(e, '::after').visibility);
  expect(await tip()).toBe('hidden');
  await mark.hover();
  await expect.poll(tip).toBe('visible');
  // A click on it does not tick the class.
  await mark.click();
  await expect(row.locator('input[type=checkbox]')).not.toBeChecked();
});
