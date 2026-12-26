import { expect, openApp, test } from './fixtures';

// Views (shapes/views/*.ttl) and their requirement checks, on the Luxembourg sample:
// RINF declares TEN-T levels and a corridor on its tracks there.

type View = { key: string; label: string; classes: string[]; checks: { key: string }[]; summary_key: string | null };

async function views(page: import('@playwright/test').Page): Promise<View[]> {
  const r = await page.request.get('/api/meta?env=prod');
  expect(r.ok()).toBeTruthy();
  return (await r.json()).views as View[];
}

test('meta lists the views with their checks', async ({ page, errors: _ }) => {
  const all = await views(page);
  expect(all.map((v) => v.key)).toEqual(expect.arrayContaining(['corridors', 'freight-corridors', 'ertms', 'electrification']));
  const tent = all.find((v) => v.key === 'corridors')!;
  expect(tent.summary_key).toBe('tent.all');
  expect(tent.checks.map((c) => c.key)).toContain('tent.electrification');
});

test('opening a view sets its classes, filters and colours, and the link keeps it', async ({ page, errors: _ }) => {
  await openApp(page);
  // the picker sits in the header; the block above the filters shows only with a view open
  await expect(page.locator('header #view-select')).toHaveValue('');
  await expect(page.locator('#view-bar')).toBeHidden();
  const search = page.waitForResponse((r) => r.url().includes('/tiles/features') && r.ok());
  await page.locator('#view-select').selectOption('corridors');
  await search;
  await expect(page).toHaveURL(/vw=corridors/);
  await expect(page).toHaveURL(/col=tent\.all/);
  await expect(page.locator('#view-section')).toBeVisible();
  await expect(page.locator('#all-filters')).toBeHidden();
  // the summary check comes first, with its fixed result colours
  const first = page.locator('#view-facets > *').first();
  await expect(first).toContainText('Meets every TEN-T requirement');
  await expect(first.locator('.lbl .swatch').first()).toBeVisible();
  await expect(page.locator('#result-count')).toHaveText(/^[1-9]/);

  await page.reload();
  await expect(page.locator('#view-select')).toHaveValue('corridors');
  await page.locator('#view-toggle-all').click();
  await expect(page.locator('#all-filters')).toBeVisible();

  await page.locator('#view-bar button[aria-label="Close the view"]').click();
  await expect(page.locator('#view-section')).toBeHidden();
  await expect(page.locator('#view-bar')).toBeHidden();
  await expect(page.locator('#view-select')).toHaveValue('');
  await expect(page).not.toHaveURL(/vw=/);
  // the view's classes, filters and colours are cleared with it
  await expect(page).not.toHaveURL(/[#&](c|f|col)=/);
});

test('the requirements table counts every check per corridor', async ({ page, errors: _ }) => {
  await openApp(page, 'vw=corridors');
  const card = page.waitForResponse((r) => r.url().includes('/api/scorecard') && r.ok());
  await page.locator('#scorecard-btn').click();
  const body = await (await card).json();
  expect(body.keys[0]).toBe('tent.all');
  const dlg = page.getByRole('dialog', { name: /requirements/ });
  await expect(dlg).toBeVisible();
  await expect(dlg.locator('tbody tr').last()).toContainText('All');
  await expect(dlg.locator('.sc-pct').first()).toHaveText(/\d+ %/);
  await dlg.getByRole('button', { name: 'Number' }).click();
  await expect(dlg.getByRole('button', { name: 'Number' })).toHaveAttribute('aria-pressed', 'true');
  await page.keyboard.press('Escape');
  await expect(dlg).toBeHidden();
});

test('a requirement check names its results in the filters, the chips, the legend and the details', async ({ page, errors: _ }) => {
  const names = { Meets: 'Meets the requirement', NoData: 'Data missing', DoesNotMeet: 'Does not meet the requirement' };
  const check = 'tent.electrification';
  const filter = (v: string) => `vw=corridors&col=${check}&f=${encodeURIComponent(JSON.stringify({ [check]: [`https://rinf-atlas.matdata.eu/ns#${v}`] }))}`;
  await openApp(page, 'vw=corridors');
  // every value of every check of the view has its name; none shows as an IRI
  const labels = page.locator('#view-facets .terms .lbl:has(.swatch)');
  await expect(labels.first()).toBeVisible();
  for (const text of await labels.allTextContents()) expect(Object.values(names)).toContain(text);
  // a link with a value that no element has shows its name too, checked with 0
  for (const [value, name] of Object.entries(names)) {
    // From an empty page: a goto in the open app can end on the app's own write of the last link, and a
    // reload then cancels the new one before the browser has opened it (#330).
    await page.goto('about:blank');
    await page.goto(`/#${filter(value)}`);
    await expect(page.locator('#chips')).toContainText(`: ${name}`);
    await expect(page.locator('#view-facets .terms input:checked').first()).toBeVisible();
    await expect(page.locator('#view-facets .terms label:has(input:checked) .lbl')).toHaveText(name);
  }
  for (const text of await page.locator('#legend .lg-row .lbl').allTextContents()) expect(text).not.toMatch(/ns#|^NoData$|^DoesNotMeet$|^Meets$/);
});

test('picking a corridor filters the map to it', async ({ page, errors: _ }) => {
  await openApp(page, 'vw=corridors');
  const group = page.locator('#view-group');
  await expect(group.locator('option')).not.toHaveCount(1);
  const search = page.waitForResponse((r) => r.url().includes('/tiles/features') && r.ok());
  await group.selectOption({ index: 1 });
  await search;
  await expect(page).toHaveURL(/corridor/);
});

test('colours by a check that could not be computed say so, and can be tried again (#350)', async ({ page, errors: _ }) => {
  let failing = true;
  await page.route('**/tt/prod/tiles/facets?*', async (route) => {
    const r = await route.fetch();
    const d = await r.json();
    if (failing) for (const c of [...d.collections, { facets: d.shared }]) {
      for (const f of c.facets) if (f.key === 'tent.all') Object.assign(f, { values: [], error: 'timed out' });
    }
    await route.fulfill({ response: r, json: d });
  });
  await openApp(page, 'vw=corridors&col=tent.all');
  const legend = page.locator('#legend');
  await expect(legend).toContainText('could not be computed');
  await expect(page.locator('#legend-status')).toContainText('could not be computed');
  await expect(page.locator('#colorby-btn')).toContainText('Meets every TEN-T requirement');
  await expect(legend).not.toContainText(/No data|does not apply/);
  await expect(page.locator('#view-facets .facet[data-facet="tent.all"]')).toContainText('Could not be computed');
  failing = false;
  await legend.getByRole('button', { name: 'Try again' }).focus();
  await page.keyboard.press('Enter');
  await expect(legend.locator('.lg-row').first()).toBeVisible();
  await expect(page.locator('#legend-status')).toBeEmpty();
});

test('with one class that could not be counted, the filters keep the values of the others (#350)', async ({ page, errors: _ }) => {
  await page.route('**/tt/prod/tiles/facets?*', async (route) => {
    const r = await route.fetch();
    const d = await r.json();
    const c = d.collections.find((x: { collection: string }) => x.collection === 'running-track');
    if (c) Object.assign(c, { counted: false, error: 'needs more memory', facets: [], features: null, unlocated: null });
    await route.fulfill({ response: r, json: d });
  });
  await openApp(page);
  const country = page.locator('#facets .facet[data-facet="country"]');
  await expect(country).not.toContainText('Could not be computed');
  await country.locator('.terms input').first().check();
  await expect(page.locator('#chips')).toContainText('Country');
});

