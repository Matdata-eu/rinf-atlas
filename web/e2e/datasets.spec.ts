// From the Datasets dialog to the map: "Show on map" and "Issues on map" of one dataset.
import type { Page } from '@playwright/test';
import { expect, openApp, resultCount, test } from './fixtures';

const GRAPH = 'http://data.europa.eu/949/graph/0082';

async function openDatasets(page: Page) {
  await page.locator('#status button').click();
  const dlg = page.getByRole('dialog', { name: 'Datasets' });
  const row = dlg.locator('tbody tr').filter({ hasText: '0082' });
  await expect(row).toBeVisible();
  return { dlg, row };
}

/** The next results list that TripleTrail gives for this dataset alone: its total. */
const listed = async (page: Page) => {
  // limit=0 is the zoom to the dataset, which leaves primary locations out of its total
  const list = (p: URLSearchParams) => p.get('graph') === GRAPH && p.get('limit') !== '0';
  const r = await page.waitForResponse((x) => x.url().includes('/tiles/features?') && x.ok()
    && list(new URL(x.url()).searchParams));
  return (await r.json()).total as number;
};

const mapCentre = (page: Page) => {
  const [, lat, lng] = (new URLSearchParams(new URL(page.url()).hash.slice(1)).get('map') ?? '').split('/').map(Number);
  return { lat, lng };
};

test('the datasets dialog finds a dataset by manager code and says when none matches', async ({ page, errors: _ }) => {
  await openApp(page);
  const { dlg, row } = await openDatasets(page);
  const filter = dlg.getByRole('searchbox', { name: 'Filter datasets' });
  await filter.fill('no such manager');
  await expect(row).toHaveCount(0);
  await expect(dlg).toContainText('No datasets match.');
  await expect(filter).toBeFocused();
  await filter.fill('0082');
  await expect(row).toBeVisible();
});

test('Show on map narrows the results and the map to the dataset', async ({ page, errors: _ }) => {
  await openApp(page, 'map=4/40/-3');
  const { dlg, row } = await openDatasets(page);
  const total = listed(page);
  await row.getByRole('button', { name: 'Show on map' }).click();
  await expect(dlg).toBeHidden();
  const n = await total;
  expect(n).toBeGreaterThan(0);
  await expect.poll(() => resultCount(page)).toBe(n);
  await expect(page.locator('#chips')).toContainText('Dataset:');
  await expect(page).toHaveURL(/[#&]ds=era:graph\/0082(&|$)/);
  // The map leaves Spain for the dataset's extent, Luxembourg.
  await expect.poll(() => { const c = mapCentre(page); return c.lat > 49 && c.lat < 50.5 && c.lng > 5.5 && c.lng < 6.8; }).toBe(true);
});

test('Issues on map shows only the features of the dataset with violations or warnings', async ({ page, errors: _ }) => {
  await openApp(page);
  const { dlg, row } = await openDatasets(page);
  await row.getByRole('button', { name: 'Issues on map' }).click();
  await expect(dlg).toBeHidden();
  await expect(page).toHaveURL(/[#&]f=quality:sh:Violation,sh:Warning&ds=era:graph\/0082&qa=1/);
  await expect(page.locator('#qa-legend')).toBeVisible();
  for (const chip of ['Dataset:', 'Violation', 'Warning']) await expect(page.locator('#chips')).toContainText(chip);
  // Every feature of the sample has an issue, so the count alone would not show a missing filter.
  const asked = await page.request.get(`/tt/prod/tiles/features?${new URLSearchParams([
    ...(await page.locator('#class-list input[data-class]').evaluateAll((e) => e.map((x) => (x as HTMLElement).dataset.class!)))
      .map((c) => ['collection', c]),
    ['graph', GRAPH], ['quality', 'violation'], ['quality', 'warning'],
    ['validity.missing', 'true'], ['limit', '0'],
  ])}`);
  const n = (await asked.json()).total as number;
  expect(n).toBeGreaterThan(0);
  await expect.poll(() => resultCount(page)).toBe(n);
});

test('the elements with issues are those that the report of the dataset names', async ({ page }) => {
  const report = await page.request.get(`/api/quality/report?${new URLSearchParams({ env: 'prod', graph: GRAPH, format: 'ttl' })}`);
  expect(report.ok()).toBe(true);
  // The worst result of each element: a result is a block of Turtle with one focus node and one severity.
  const named = new Map<string, string>();
  for (const block of (await report.text()).split(/\s\.\s*\n/)) {
    const iri = /shacl#focusNode>\s+<([^>]+)>/.exec(block)?.[1];
    const severity = /shacl#resultSeverity>\s+<[^>]*#(\w+)>/.exec(block)?.[1].toLowerCase();
    if (iri && severity && named.get(iri) !== 'violation') named.set(iri, severity);
  }
  expect(named.size).toBeGreaterThan(0);

  const classes = ((await (await page.request.get('/api/meta?env=prod')).json()).classes as { class: string; count: number }[])
    .filter((c) => c.count > 0).map((c) => ['collection', c.class]);
  let withIssue = 0;
  for (const quality of ['violation', 'warning', 'ok']) {
    for (let offset = 0, total = 1; offset < total; offset += 500) {
      const r = await page.request.get(`/tt/prod/tiles/features?${new URLSearchParams([
        ...classes, ['graph', GRAPH], ['quality', quality], ['limit', '500'], ['offset', String(offset)],
      ])}`);
      const d = await r.json() as { total: number; features: { iri: string }[] };
      total = d.total;
      for (const f of d.features) expect(named.get(f.iri) ?? 'ok', f.iri).toBe(quality);
      if (quality !== 'ok') withIssue += d.features.length;
    }
  }
  expect(withIssue).toBeGreaterThan(0);
});
