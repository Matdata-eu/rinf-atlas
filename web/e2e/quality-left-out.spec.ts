import type { Page } from '@playwright/test';
import { expect, openApp, test } from './fixtures';

// A dataset whose report keeps fewer results than its check found (rinf-atlas#423). The sample has none, so
// the api's answers say so.
const GRAPH = 'http://data.europa.eu/949/graph/0082';
const NOTE = '“Ok” can include elements with issues: some datasets have more results than their report keeps.';
const OP = 'sel=era:operationalPoint/1612530560';
const quality = (page: Page) => page.getByRole('region', { name: 'Data quality', exact: true });

async function answers(page: Page, o: { incomplete: boolean | null; results?: number }) {
  const change = (path: string, f: (j: any) => void) => page.route((u) => u.pathname === path, async (route) => {
    const r = await route.fetch();
    const j = await r.json();
    f(j);
    await route.fulfill({ response: r, json: j });
  });
  await change('/api/meta', (j) => { j.quality.incomplete = o.incomplete === null ? null : o.incomplete ? [GRAPH] : []; });
  await change('/api/datasets', (j) => { if (o.incomplete) j[0].quality.kept = 1000; });
  await change('/api/feature', (j) => { Object.assign(j.quality, { incomplete: o.incomplete, results: j.quality.results.slice(0, o.results ?? 0) }); });
}

test('an element whose results may have been left out does not say that it has no issues', async ({ page, errors: _ }) => {
  await answers(page, { incomplete: true });
  await openApp(page, OP);
  await expect(quality(page)).toContainText('Not known. The check of this dataset found more results than its report keeps, so this feature may have issues that are not listed here.');
  await expect(quality(page)).not.toContainText('No issues found');
  await expect(quality(page).locator('.qa-ok')).toHaveCount(0);

  // The link opens the most frequent problems of the dataset, which are counted in full.
  await quality(page).getByRole('button', { name: 'Problems of the dataset' }).press('Enter');
  const dlg = page.getByRole('dialog', { name: 'Datasets' });
  await expect(dlg.locator('.qa-rules tr').first()).toBeVisible();
  await expect(dlg.getByRole('button', { name: /violations/ })).toBeFocused();
  await expect(dlg).toContainText(/The report keeps 1,000 of [\d,]+ results/);
});

test('a list of results that may be incomplete says so', async ({ page, errors: _ }) => {
  await answers(page, { incomplete: true, results: 1 });
  await openApp(page, OP);
  await expect(quality(page).locator('.qa-results li')).toHaveCount(1);
  await expect(quality(page)).toContainText('This list may be incomplete');
});

test('says "may" while the api does not know whether results were left out', async ({ page, errors: _ }) => {
  await answers(page, { incomplete: null });
  await openApp(page, `${OP}&col=quality`);
  await expect(quality(page)).toContainText('Not known. The check of this dataset may have found more results than its report keeps');
  await expect(page.locator('#legend')).toContainText('some datasets may have more results than their report keeps.');
});

test('a dataset with a complete report looks as it did', async ({ page, errors: _ }) => {
  await answers(page, { incomplete: false });
  await openApp(page, `${OP}&col=quality`);
  await expect(quality(page)).toContainText('No issues found on this feature.');
  await expect(quality(page)).not.toContainText('Problems of the dataset');
  await expect(page.locator('#legend')).toContainText('violation');
  await expect(page.getByText(NOTE)).toHaveCount(0);
});

test('the Data quality filter and the legend say that Ok can include elements with issues', async ({ page, errors: _ }) => {
  await answers(page, { incomplete: true });
  await openApp(page, 'col=quality');
  await expect(page.locator('#legend')).toContainText(NOTE);
  const facet = page.locator('.facet').filter({ has: page.getByText('Data quality (ERA SHACL)') });
  await expect(facet).toContainText(NOTE);
  await expect(facet.getByText(NOTE)).toBeVisible();
});

test('a selection of datasets with complete reports has no such note', async ({ page, errors: _ }) => {
  await answers(page, { incomplete: true });
  await openApp(page, 'col=quality&ds=era:graph/0088');
  await expect(page.locator('#legend')).toBeVisible();
  await expect(page.locator('#chips')).toContainText('Dataset:');
  await expect(page.getByText(NOTE)).toHaveCount(0);
});
