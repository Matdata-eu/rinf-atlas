import { expect, openApp, test } from './fixtures';

// Data quality under other versions of ERA's shapes (rinf-atlas#262). The browser tests' stack does
// not reach GitLab, so the api's answers get the versions added here, as the worker writes them.
const V = (tag: string, current: boolean, violations: number, warnings: number) => ({
  tag, label: `era-ontology ${tag} (era-shacl/ERA-RINF-shapes.ttl)`, version: tag.slice(1),
  url: `https://gitlab.com/era/-/raw/${tag}/era-shacl/ERA-RINF-shapes.ttl`, current, error: null,
  validated: 1, violations, warnings, infos: 0, too_large: 0, checked_at: '2026-12-22T15:00:00Z',
});

test('the datasets window shows the data quality under each shapes version and side by side', async ({ page, errors: _ }) => {
  const asked: string[] = [];
  await page.route('**/api/meta?*', async (route) => {
    const r = await route.fetch();
    const m = await r.json();
    m.quality.versions = [V('v4.0.2', true, m.quality.violations, m.quality.warnings), V('v3.3.4', false, 8, 1468), V('v3.2.2', false, 169, 1245)];
    await route.fulfill({ response: r, json: m });
  });
  await page.route('**/api/datasets?*', async (route) => {
    const r = await route.fetch();
    const list = await r.json();
    for (const d of list) {
      d.quality_versions = {
        'v4.0.2': d.quality,
        'v3.3.4': { status: 'violations', violations: 8, warnings: 1468, infos: 0, checked_at: '2026-12-22T15:00:00Z', note: null, shapes: 'era-ontology v3.3.4', report: true, html: false },
        'v3.2.2': null,
      };
    }
    await route.fulfill({ response: r, json: list });
  });
  await page.route('**/api/quality/summary?*', async (route) => {
    asked.push(new URL(route.request().url()).searchParams.get('version') ?? '');
    await route.fulfill({ json: [{ shape: 'http://data.europa.eu/949/shapes/OffsetShape', component: 'http://www.w3.org/ns/shacl#DatatypeConstraintComponent', severity: 'violation', count: 8, message: 'offset under 3.3.4' }] });
  });

  await openApp(page);
  await page.locator('#status button').click();
  const dlg = page.getByRole('dialog', { name: 'Datasets' });
  const pick = dlg.getByLabel('Shapes version');
  await expect(pick).toHaveValue('');
  await expect(pick.locator('option')).toHaveText(['ERA shapes v4.0.2 (current)', 'ERA shapes v3.3.4', 'ERA shapes v3.2.2', 'Compare versions']);

  // One older version: its counts, its report links, no "Issues on map" (the map stays on the current shapes).
  await pick.selectOption('v3.3.4');
  const row = dlg.locator('tbody tr').filter({ hasText: '0082' }).first();
  await expect(dlg.locator('.ds-quality-counts')).toContainText('8 violations');
  await expect(dlg.locator('.ds-quality-counts')).toContainText('1,468 warnings');
  await expect(dlg.locator('.ds-quality-links')).toContainText('ERA ontology v3.3.4');
  await expect(dlg).toContainText('always use the current shapes');
  await expect(row.locator('.qa-links a', { hasText: '.ttl' })).toHaveAttribute('href', /version=v3\.3\.4/);
  await expect(row.getByRole('button', { name: 'Issues on map' })).toHaveCount(0);
  await row.locator('.qa-counts').click();
  await expect(dlg).toContainText('offset under 3.3.4');
  expect(asked).toEqual(['v3.3.4']);

  // Not checked against this one yet.
  await pick.selectOption('v3.2.2');
  await expect(row.locator('.c-quality')).toContainText('Waiting');

  // Side by side.
  await pick.selectOption('compare');
  const totals = dlg.locator('.qa-compare-totals');
  await expect(totals.locator('thead th')).toHaveText(['', 'v4.0.2', 'v3.3.4', 'v3.2.2']);
  await expect(totals.locator('tr', { hasText: 'Datasets checked' }).locator('td').nth(2)).toHaveText(/^0 of /);
  const cells = row.locator('.qa-compare tr');
  await expect(cells).toHaveCount(3);
  await expect(cells.nth(1)).toContainText('8 V');
  await expect(cells.nth(2)).toContainText('Waiting');
  await page.screenshot({ path: test.info().outputPath('compare.png') });

  // Back to the current shapes: as before.
  await pick.selectOption('');
  await expect(row.locator('.qa-compare')).toHaveCount(0);
});

test('without compared versions the datasets window has no version picker', async ({ page, errors: _ }) => {
  await page.route('**/api/meta?*', async (route) => {
    const r = await route.fetch();
    const m = await r.json();
    m.quality.versions = []; // quality.compare_tags: none
    await route.fulfill({ response: r, json: m });
  });
  await openApp(page);
  await page.locator('#status button').click();
  const dlg = page.getByRole('dialog', { name: 'Datasets' });
  await expect(dlg.locator('tbody tr').first()).toBeVisible();
  await expect(dlg.getByLabel('Shapes version')).toHaveCount(0);
});
