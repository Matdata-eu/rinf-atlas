// RINF Atlas 2.0: the vehicle check, evaluated by the api over values read from TripleTrail.
import type { Page } from '@playwright/test';
import { classes, expect, test } from './fixtures';

async function openApp(page: Page, hash = '') {
  const results = page.waitForResponse((r) => r.url().includes('/tt/prod/tiles/features') && r.ok());
  await page.goto(`/${hash ? `#${hash}` : ''}`);
  await results;
  await expect(page.locator('#result-count')).toHaveText(/\d/);
}

async function openCheck(page: Page) {
  await page.locator('#vehicle-btn').click();
  const panel = page.locator('#vehicle-panel');
  await expect(panel).toBeVisible();
  await panel.getByText('I have read this disclaimer').click();
  await panel.getByRole('button', { name: 'Accept and continue' }).click();
  return panel;
}

test('vehicle check colours the sections of line by their IRIs', async ({ page, errors: _ }) => {
  const sections = (await classes(page)).find((c) => c.class === 'section-of-line')!.count;
  await openApp(page);
  const panel = await openCheck(page);
  const legend = page.getByRole('region', { name: 'Vehicle compatibility legend' });
  const counts = async () => (await legend.locator('.compat-rows li:not(.compat-some-row) .count').allInnerTexts()).map(Number);

  // An Iberian-gauge train fits none of the standard-gauge sample.
  const profiles = panel.getByLabel('Vehicle profile');
  const iberian = await profiles.locator('option').filter({ hasText: 'Iberian-gauge' }).getAttribute('value');
  await profiles.selectOption(iberian!);
  const checked = page.waitForResponse((r) => r.url().endsWith('/api/compatibility') && r.ok());
  // the coloured layer reads TripleTrail's tiles of the sections of line
  const tiles = page.waitForRequest((r) => /\/tt\/prod\/tiles\/all\/.*collection=section-of-line/.test(r.url()));
  await panel.getByText('Show compatibility on the map').click();
  const res = await (await checked).json();
  await tiles;
  expect(res.red.length).toBe(sections);
  expect(res.red[0]).toMatch(/^http/);
  // the points come only when the map shows them (rinf-atlas#202)
  expect(res.points).toBeUndefined();
  await expect(legend).toBeVisible();
  // green, yellow, orange (with conditions, rinf-atlas#163), red
  await expect.poll(counts).toEqual([0, 0, 0, sections]);

  // A standard-gauge one is not red everywhere, and every section is counted once.
  await profiles.selectOption({ index: 0 });
  await expect.poll(async () => (await counts())[3]).toBeLessThan(sections);
  expect((await counts()).reduce((a, b) => a + b, 0)).toBe(sections);
});

test('a section of line explains its colour per track', async ({ page, errors: _ }) => {
  const iri = (await (await page.request.get('/tt/prod/tiles/features?collection=section-of-line&limit=1')).json()).features[0].iri;
  await openApp(page);
  const panel = await openCheck(page);
  const profiles = panel.getByLabel('Vehicle profile');
  const iberian = await profiles.locator('option').filter({ hasText: 'Iberian-gauge' }).getAttribute('value');
  await profiles.selectOption(iberian!);
  await panel.getByText('Show compatibility on the map').click();
  await page.getByRole('region', { name: 'Vehicle compatibility legend' }).waitFor();
  await page.evaluate((sel) => { location.hash = `${location.hash.replace(/^#/, '')}&sel=${encodeURIComponent(sel)}`; }, iri);
  const block = page.locator('section.compat-detail');
  await expect(block).toBeVisible();
  await expect(block).toContainText('Not compatible');
  await expect(block).toContainText('1435');
});

test('the rules list the values the infrastructure has', async ({ page }) => {
  const rules = await (await page.request.get('/api/compatibility/rules?env=prod')).json();
  const gauge = rules.rules.find((r: { key: string }) => r.key === 'wheelSetGauge');
  expect(gauge.values[0].count).toBeGreaterThan(0);
  expect(gauge.values[0].label).toBeTruthy();
  expect(gauge.explanation).toBeTruthy();
});

test('a type from ERATV is looked up by the worker', async ({ page, errors: _ }) => {
  await openApp(page);
  const panel = await openCheck(page);
  const field = panel.getByLabel('ERATV Type ID or the link to the type’s page');
  await field.fill('not a type');
  await panel.getByRole('button', { name: 'Load', exact: true }).click();
  await expect(panel.locator('.eratv [role=status]')).toContainText('Enter a Type ID');
  await expect(panel.getByRole('button', { name: 'Upload XML…' })).toBeEnabled();
  // a Type ID the atlas does not have: the api queues the lookup in TripleTrail for the worker
  const queued = page.waitForResponse((r) => r.url().includes('/api/eratv/types/') && r.url().endsWith('/fetch'));
  await field.fill('11-999-0000-0-001-001');
  await panel.getByRole('button', { name: 'Load', exact: true }).click();
  const body = await (await queued).json();
  expect(body.status).toBe('queued');
  expect(body.id).toMatch(/^[0-9a-f]{32}$/);
  await expect(panel.locator('.eratv [role=status]')).toContainText('11-999-0000-0-001-001');
});

test('an ERA vehicle type with a magnetic track brake imports as emergency brake only', async ({ page, errors: _ }) => {
  await openApp(page);
  const panel = await openCheck(page);
  // ERA records only that the brakes are fitted (era:has...Brake true), not how they are used
  const ttl = [
    'PREFIX era: <http://data.europa.eu/949/>',
    'PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>',
    '<urn:rinf-atlas:vehicle-type:brakes> a era:VehicleType ; rdfs:label "Brakes fitted" ;',
    '  era:hasMagneticBrake true ; era:hasEddyCurrentBrake true ; era:hasRegenerativeBrake false .',
  ].join('\n');
  await panel.locator('input[type=file][accept*=".ttl"]').setInputFiles({ name: 'brakes.ttl', mimeType: 'text/turtle', buffer: Buffer.from(ttl) });
  await expect(panel.getByText('Imported 1 profile from brakes.ttl.')).toBeVisible();
  await expect(panel.locator('.compat-select')).toHaveValue('brakes');
  const head = (key: string) => panel.locator(`[data-rule="${key}"] .compat-filled`);
  await expect(head('magneticBrake')).toHaveText('Emergency brake only');
  await expect(head('eddyCurrentBrake')).toHaveText('Emergency brake only');
});

test('axle load without mass per metre says it is only an estimate (rinf-atlas#166)', async ({ page, errors: _ }) => {
  await openApp(page);
  const panel = await openCheck(page);
  const block = (label: string) => panel.locator('section.facet').filter({ has: page.getByRole('button', { name: new RegExp(`^${label}`) }) });
  const axle = block('Axle load');
  const mass = block('Mass per metre');
  for (const b of [axle, mass]) {
    if (await b.evaluate((s) => s.classList.contains('collapsed'))) await b.locator('.facet-head').click();
  }
  const note = axle.getByRole('note');
  await mass.getByRole('spinbutton').fill('');
  await axle.getByRole('spinbutton').fill('');
  await expect(note).toBeHidden();
  await axle.getByRole('spinbutton').fill('22.5');
  await expect(note).toBeVisible();
  await expect(note).toContainText('only an estimate');
  await expect(note).toContainText('EN 15528');
  await mass.getByRole('spinbutton').fill('8');
  await expect(note).toBeHidden();
});
