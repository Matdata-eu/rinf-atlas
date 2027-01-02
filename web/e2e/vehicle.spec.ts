// RINF Atlas 2.0: the vehicle check, evaluated by the api over values read from TripleTrail.
import { readFileSync } from 'node:fs';
import type { Locator, Page } from '@playwright/test';
import { classes, expect, test } from './fixtures';
import type { CompatRule } from '../src/api';
import { exampleProfiles, filledValues, importProfiles, toTurtle, type VehicleProfile } from '../src/vehicles';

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
  await expect(page).toHaveURL(/[#&]veh=/); // written a moment after the change; the link below builds on it
  await page.evaluate((sel) => { location.hash = `${location.hash.replace(/^#/, '')}&sel=${encodeURIComponent(sel)}`; }, iri);
  const block = page.locator('section.compat-detail');
  await expect(block).toBeVisible();
  await expect(block).toContainText('Not compatible');
  await expect(block).toContainText('1435');
});

test('the values of a track have their own unit, not that of the vehicle (#463)', async ({ page, errors: _ }) => {
  const profile = { brakingDeceleration: 0.5, maxSpeed: 100, minimumHorizontalRadius: 100 };
  const { features } = await (await page.request.get('/tt/prod/tiles/features?collection=section-of-line&limit=100')).json();
  let iri = '';
  let values: Record<string, number> = {};
  for (const f of features as { iri: string }[]) {
    const { tracks } = await (await page.request.post('/api/compatibility/explain', { data: { env: 'prod', profile, iri: f.iri } })).json();
    const results: { key: string; values: { value: number }[] }[] = tracks[0]?.results ?? [];
    values = Object.fromEntries(results.filter((r) => r.values.length).map((r) => [r.key, r.values[0].value]));
    if (values.brakingDeceleration && values.minimumHorizontalRadius) { iri = f.iri; break; }
  }
  expect(iri).not.toBe('');
  await openApp(page, `c=section-of-line&veh=${Object.entries(profile).map(([k, v]) => `${k}:${v}`).join(';')}&sel=${encodeURIComponent(iri)}`);
  const panel = page.locator('#vehicle-panel');
  await panel.getByText('I have read this disclaimer').click();
  await panel.getByRole('button', { name: 'Accept and continue' }).click();
  const block = page.locator('section.compat-detail');
  const track = (label: string) => block.locator('.compat-track').first().locator('tr').filter({ has: page.getByRole('rowheader', { name: label }) }).getByText(/^Track: /);
  const m = (n: number) => `Track: ${n.toLocaleString('en')} m`;
  await expect(track('Braking distance')).toHaveText(m(values.brakingDeceleration));
  await expect(track('Minimum horizontal curve radius')).toHaveText(m(values.minimumHorizontalRadius));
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
  await expect(panel.locator('.eratv-msg')).toContainText('Enter a Type ID');
  await expect(panel.getByRole('button', { name: 'Upload XML…' })).toBeEnabled();
  // a Type ID the atlas does not have: the api queues the lookup in TripleTrail for the worker
  const queued = page.waitForResponse((r) => r.url().includes('/api/eratv/types/') && r.url().endsWith('/fetch'));
  await field.fill('11-999-0000-0-001-001');
  await panel.getByRole('button', { name: 'Load', exact: true }).click();
  const body = await (await queued).json();
  expect(body.status).toBe('queued');
  expect(body.id).toMatch(/^[0-9a-f]{32}$/);
  await expect(panel.locator('.eratv-msg')).toContainText('11-999-0000-0-001-001');
});

test('a lookup that ERATV did not answer says why, also to a screen reader', async ({ page, errors: _ }) => {
  const message = 'ERATV did not answer a moment ago, so lookups are paused for everybody. Try again in 12 minutes, or upload the type\'s XML export.';
  await page.route('**/api/eratv/types/*/fetch', (r) => r.fulfill({ json: { id: null, typeId: '11-999-0000-0-001-001', status: 'failed', reason: 'blocked', message } }));
  await openApp(page);
  const panel = await openCheck(page);
  await panel.getByLabel('ERATV Type ID or the link to the type’s page').fill('11-999-0000-0-001-001');
  await panel.getByRole('button', { name: 'Load', exact: true }).click();
  await expect(panel.locator('.eratv-msg')).toHaveText(message);
  await expect(page.locator('#eratv-said')).toHaveText(message);
});

// ETR 160 as the api answers it: three supply systems, each with ETCS only, PZB 90 or SCMT + RSC.
const ETR = JSON.parse(readFileSync(new URL('./data/eratv-etr160.json', import.meta.url), 'utf8')) as { typeId: string; ttl: string };

/** Loads the type through the ERATV block. */
async function loadType(page: Page, type: typeof ETR) {
  await page.route(`**/api/eratv/types/${type.typeId}/fetch`, (r) => r.fulfill({ json: { id: null, typeId: type.typeId, status: 'done' } }));
  await page.route(`**/api/eratv/types/${type.typeId}`, (r) => r.fulfill({ json: type }));
  await openApp(page);
  const panel = await openCheck(page);
  // The panel draws itself again when its rules and known types arrive, which can lose a value typed that moment.
  const field = panel.getByLabel('ERATV Type ID or the link to the type’s page');
  await expect(async () => {
    await field.fill(type.typeId);
    await expect(field).toHaveValue(type.typeId, { timeout: 500 });
  }).toPass();
  await panel.getByRole('button', { name: 'Load', exact: true }).click();
  await expect(panel.locator('.eratv-result')).toBeVisible();
  return panel;
}

/** Loads the type and adds a profile per configuration. */
async function addType(page: Page, type: typeof ETR) {
  const panel = await loadType(page, type);
  const gaps = panel.locator('.eratv').getByRole('note').filter({ hasText: 'not converted' });
  await expect(gaps).toContainText('ETCS level on board not converted. ERATV says “Implementing Regulation (EU) 2023/1695');
  await expect(gaps).toContainText('Fill it in on the profile yourself');
  await panel.getByRole('button', { name: 'Add 9 profiles' }).click();
  return panel;
}

/** The class B systems of the added profiles, by what the configuration names last. */
async function classB(page: Page, panel: Locator) {
  const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('atlas-vehicle-profiles')!).profiles) as
    { name: string; note: string; values: Record<string, string[]> }[];
  const added = saved.filter((p) => p.name.includes('1435mm /'));
  expect(added.length).toBe(9);
  const out: Record<string, string[]> = {};
  for (const p of added) {
    expect(p.values.etcsLevel).toBeUndefined();
    expect(p.note).toContain('Fill in ETCS level on board yourself: ERATV\'s value could not be converted');
    const systems = (p.values.protectionLegacySystem ?? []).map((x) => x.split('/').pop()!).sort();
    const kind = p.name.split(' / ').pop()!;
    expect(out[kind] ?? systems).toEqual(systems); // the same for each of the three supply systems
    out[kind] = systems;
  }
  // the first one is open: its ETCS level reads as not checked, not as none
  await expect(panel.locator('[data-rule="etcsLevel"] .compat-filled')).toHaveText('not checked');
  return out;
}
const ETCS_ONLY = 'Implementing Regulation (EU) 2023/1695, Appendix B transition regime former set #3';

test('an ERATV configuration with ETCS only gets no class B system of the others', async ({ page, errors: _ }) => {
  const panel = await addType(page, ETR);
  expect(await classB(page, panel)).toEqual({ [ETCS_ONLY]: [], 'PZB 90': ['56'], 'SCMT + RSC': ['57'] });
});

test('an ERATV type whose configurations name no class B system keeps its list on each', async ({ page, errors: _ }) => {
  const ttl = ETR.ttl.replace(/^\tera:forOnBoardClassB .*;\n/gm, '');
  expect(ttl.length).toBeLessThan(ETR.ttl.length);
  const panel = await addType(page, { ...ETR, ttl });
  expect(await classB(page, panel)).toEqual({ [ETCS_ONLY]: ['56', '57'], 'PZB 90': ['56', '57'], 'SCMT + RSC': ['56', '57'] });
});

// Tank wagon Zacns: ERATV gives its maximum design speed for the configuration "1435mm" (#302).
const ZACNS = JSON.parse(readFileSync(new URL('./data/eratv-zacns.json', import.meta.url), 'utf8')) as typeof ETR;
const noSpeed = (panel: Locator) => panel.locator('.eratv').getByRole('note').filter({ hasText: 'Maximum speed not filled in' });

/** The maximum speed of each profile added from ERATV, by the profile's name. */
const speeds = async (page: Page, typeId: string) => Object.fromEntries((await page.evaluate(() =>
  JSON.parse(localStorage.getItem('atlas-vehicle-profiles')!).profiles) as { name: string; eratv?: string; values: Record<string, unknown> }[])
  .filter((p) => p.eratv === typeId).map((p) => [p.name, p.values.maxSpeed]));

test('an ERATV speed given for the configuration is the maximum speed of its profile', async ({ page, errors: _ }) => {
  const panel = await loadType(page, ZACNS);
  await expect(noSpeed(panel)).toHaveCount(0);
  await panel.getByRole('button', { name: 'Add as a profile' }).click();
  await expect(panel.locator('[data-rule="maxSpeed"] .compat-filled')).toHaveText('100 km/h');
});

test('an ERATV speed on the vehicle type is used where the configuration has none of its own', async ({ page, errors: _ }) => {
  // 160 km/h on the type, 140 for its configurations on AC 15 kV; without the speed per cant deficiency, which comes first
  const ttl = ETR.ttl.replace(/^\tera:vehicleTypeMaximumSpeed .*;\n/gm, '')
    + '\nera-vtcps:cps-13-142-0008-8-001-001-ac-15kv-16-7hz era:maximumDesignSpeed "140"^^xsd:decimal .\n';
  expect(ETR.ttl).toContain('era-vtcps:cps-13-142-0008-8-001-001-ac-15kv-16-7hz ');
  await addType(page, { ...ETR, ttl });
  const got = Object.entries(await speeds(page, ETR.typeId));
  expect(got.length).toBe(9);
  for (const [name, v] of got) expect(v, name).toBe(name.includes('AC 15kV') ? 140 : 160);
});

test('an ERATV type without a speed says so and leaves it empty', async ({ page, errors: _ }) => {
  const panel = await loadType(page, { ...ZACNS, ttl: ZACNS.ttl.replace(/era:maximumDesignSpeed "100"/, 'era:unused "100"') });
  await expect(noSpeed(panel)).toContainText('ERATV gives none.');
  await panel.getByRole('button', { name: 'Add as a profile' }).click();
  expect(Object.values(await speeds(page, ZACNS.typeId))).toEqual([undefined]);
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
  await expect(panel.getByText('Magnetic track brake: the file says only that it is fitted, so “Emergency brake only” was assumed.')).toBeVisible();
  await expect(panel.getByText('Regenerative brake: the file says')).toHaveCount(0); // false leaves nothing open
});

test('a profile keeps every value through Turtle', async ({ page }) => {
  const { rules } = await (await page.request.get('/api/compatibility/rules?env=prod')).json() as { rules: CompatRule[] };
  // every field filled in: the last choice (the most demanding brake use), numbers with decimals
  const full = Object.fromEntries(rules.map((r, i) => [r.key,
    r.kind === 'number' ? 1.1 + i : r.kind === 'boolean' ? [i % 2 === 0]
      : r.options?.length ? [r.options.at(-1)!.value] : [`http://data.europa.eu/949/concepts/test/${i}`, 'http://data.europa.eu/949/concepts/test/a%2Fb']]));
  const brake = (v: string) => ({ magneticBrake: [`https://rinf-atlas.matdata.eu/ns#${v}`], eddyCurrentBrake: [`https://rinf-atlas.matdata.eu/ns#${v}`] });
  const profiles: VehicleProfile[] = [
    ...exampleProfiles().map(({ example: _, ...p }) => p),
    { id: 'v-full', name: 'Every "field"', note: 'Two\nlines, a \\ and é', eratv: '13-142-0008-8-001-001', values: full },
    ...['BrakeNotFitted', 'BrakeEmergencyOnly', 'BrakeService'].map((b) => ({ id: `v-${b}`, name: b, note: undefined, values: brake(b) })),
  ];
  const ttl = toTurtle(profiles, rules);
  expect(ttl).toContain('era:hasMagneticBrake true');
  const back = importProfiles(ttl, rules);
  expect(back.assumed).toEqual([]);
  expect(back.profiles.length).toBe(profiles.length);
  for (const [i, p] of profiles.entries()) expect(back.profiles[i], p.name).toEqual({ ...p, values: filledValues(p) });
});

test('a brake use saved as Turtle comes back the same', async ({ page, errors: _ }) => {
  await openApp(page);
  const panel = await openCheck(page);
  const block = panel.locator('[data-rule="magneticBrake"]');
  if (await block.evaluate((s) => s.classList.contains('collapsed'))) await block.locator('.facet-head').click();
  await block.getByLabel('Service and emergency brake').check();
  await expect(block.locator('.compat-filled')).toHaveText('Service and emergency brake');
  const saved = page.waitForEvent('download');
  await panel.getByRole('button', { name: 'Turtle', exact: true }).click();
  await panel.locator('input[type=file][accept*=".ttl"]').setInputFiles(await (await saved).path().then((path) => ({
    name: 'mine.ttl', mimeType: 'text/turtle', buffer: readFileSync(path) })));
  await expect(panel.getByText('Imported 1 profile from mine.ttl.', { exact: true })).toBeVisible();
  await expect(panel.locator('[data-rule="magneticBrake"] .compat-filled')).toHaveText('Service and emergency brake');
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

test('standstill current, contact force, axle bearing monitoring and snow, ice and hail come from ERATV and can be edited (rinf-atlas#364, #213)', async ({ page, errors: _ }) => {
  const panel = await addType(page, ETR);
  const ABM = 'http://data.europa.eu/949/concepts/axle-monitoring/eratv/';
  const saved = async () => (await page.evaluate(() => JSON.parse(localStorage.getItem('atlas-vehicle-profiles')!).profiles) as
    { name: string; values: Record<string, unknown> }[]).filter((p) => p.name.includes('1435mm /'));
  for (const { name, values } of await saved()) {
    expect(values.contactForce, name).toBe(70);
    expect(values.hotAxleBox, name).toEqual([`${ABM}Trackside`]);
    expect(values.snowIceHail, name).toEqual(['http://data.europa.eu/949/concepts/ice-conditions/Severe']);
    expect(values.standstillCurrent, name).toBe(name.includes('DC 3kV') ? 182 : undefined); // given for DC only
  }
  const open = async (key: string) => {
    const block = panel.locator(`[data-rule="${key}"]`);
    if (await block.evaluate((s) => s.classList.contains('collapsed'))) await block.locator('.facet-head').click();
    return block;
  };
  await expect(panel.locator('[data-rule="contactForce"] .compat-filled')).toHaveText('70 N');
  const current = await open('standstillCurrent');
  await current.locator('input[type=number]').fill('150');
  await current.locator('input[type=number]').blur();
  await expect(current.locator('.compat-filled')).toHaveText('150 A');
  const axle = await open('hotAxleBox');
  await axle.getByLabel('On-board monitoring').check();
  await expect(axle.locator('.compat-filled')).toHaveText('On-board monitoring');
  // by keyboard
  const snow = await open('snowIceHail');
  await snow.getByLabel(/^Severe/).focus();
  await page.keyboard.press('ArrowUp');
  await expect(snow.locator('.compat-filled')).toHaveText('Nominal, S3');
});
