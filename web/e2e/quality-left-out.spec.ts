import type { Page } from '@playwright/test';
import { expect, openApp, test } from './fixtures';

// A dataset whose report keeps fewer results than its check found (rinf-atlas#423). The sample has none, so
// the api's answers say so.
const GRAPH = 'http://data.europa.eu/949/graph/0082';
const NOTE = '“No issues found” can include elements with issues: some datasets have more results than their report keeps.';
const OP = 'sel=era:operationalPoint/1612530560';
const quality = (page: Page) => page.getByRole('region', { name: 'Data quality', exact: true });

async function answers(page: Page, o: { incomplete: boolean | null; results?: number; worst?: string; left_out?: number }) {
  const change = (path: string, f: (j: any) => void) => page.route((u) => u.pathname === path, async (route) => {
    const r = await route.fetch();
    const j = await r.json();
    f(j);
    await route.fulfill({ response: r, json: j });
  });
  await change('/api/meta', (j) => { j.quality.incomplete = o.incomplete === null ? null : o.incomplete ? [GRAPH] : []; });
  await change('/api/datasets', (j) => { if (o.incomplete) j[0].quality.kept = 1000; });
  await change('/api/feature', (j) => { Object.assign(j.quality, { incomplete: o.incomplete, results: j.quality.results.slice(0, o.results ?? 0),
    ...(o.left_out ? { worst: o.worst, left_out: o.left_out } : {}) }); });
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

test('an element whose results are all left out gives its worst severity and their number', async ({ page, errors: _ }) => {
  await answers(page, { incomplete: false, worst: 'violation', left_out: 9 });
  await openApp(page, OP);
  await expect(quality(page)).toContainText('Worst severity: violation');
  await expect(quality(page)).toContainText('Its 9 results are not in the report, which keeps a limited number per dataset.');
  await expect(quality(page)).not.toContainText(/No issues found|Not known/);
  await expect(quality(page).getByRole('button', { name: 'Problems of the dataset' })).toBeVisible();
});

test('a list says how many of the results it has, and when the worst is not among them', async ({ page, errors: _ }) => {
  await answers(page, { incomplete: false, results: 1, worst: 'violation', left_out: 11 });
  await page.route((u) => u.pathname === '/api/feature', async (route) => {
    const r = await route.fetch();
    const j = await r.json();
    const results = [{ ...j.quality.results[0], severity: 'warning' }];
    await route.fulfill({ response: r, json: { ...j, quality: { ...j.quality, incomplete: false, results, worst: 'violation', left_out: 11 } } });
  });
  await openApp(page, OP);
  await expect(quality(page)).toContainText('1 of 12 results is in the report. The worst of the others is a violation.');
  await expect(quality(page).locator('.qa-results li')).toHaveCount(1);
});

test('an element in two datasets shows the results of both', async ({ page, errors: _ }) => {
  await page.route((u) => u.pathname === '/api/feature', async (route) => {
    const r = await route.fetch();
    const j = await r.json();
    const q = { ...j.quality, results: [], worst: null, left_out: 0, incomplete: false };
    const other = { ...q, graph_iri: 'http://data.europa.eu/949/graph/3109', provider: 'Another manager', dataset: 'x.ttl', results: j.quality.results.slice(0, 1), worst: 'violation', left_out: 2 };
    const unchecked = { ...q, graph_iri: 'http://data.europa.eu/949/graph/0010', provider: 'A third manager', dataset: 'y.ttl', status: null, report: false };
    await route.fulfill({ response: r, json: { ...j, provider: 'First manager', quality: { ...q, others: [other, unchecked] } } });
  });
  await openApp(page, OP);
  await expect(quality(page)).toContainText('3 datasets have data about this feature. Worst severity: violation');
  await expect(quality(page).getByRole('heading', { level: 4 })).toHaveText(['First manager 0082', 'Another manager 3109', 'A third manager 0010']);
  const groups = quality(page).locator('.qa-dataset');
  await expect(groups.nth(0)).toContainText('No issues found on this feature.');
  await expect(groups.nth(1)).toContainText('1 of 3 results is in the report.');
  await expect(groups.nth(2)).toContainText('This dataset has not been validated yet.');
  await expect(quality(page).getByRole('button', { name: 'Show issues on map' })).toHaveCount(1);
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
  await expect(page.locator('#legend')).toContainText('Violation');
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
