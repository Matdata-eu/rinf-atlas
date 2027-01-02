// RINF Atlas 2.0: the line profile, read from TripleTrail over SPARQL.
import { readFile } from 'node:fs/promises';
import type { Page, Route } from '@playwright/test';
import type { PointCode, ProfileSpec } from '../src/api';
import { store } from '../src/state';
import { buildHash, parseHash } from '../src/url';
import { expect, table, test } from './fixtures';

async function openApp(page: Page, hash = '') {
  const results = page.waitForResponse((r) => r.url().includes('/tt/prod/tiles/features') && r.ok());
  await page.goto(`/${hash ? `#${hash}` : ''}`);
  await results;
  await expect(page.locator('#result-count')).toHaveText(/\d/);
}

test('line profile shows a national line with its sections and track parameters', async ({ page, errors: _ }) => {
  const lines = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  expect(lines.length).toBeGreaterThan(0);
  const line = lines[0] as { line: string; sections: number };
  await openApp(page);
  await page.locator('#profile-btn').click();
  const panel = page.locator('#profile');
  await expect(panel).toBeVisible();
  await panel.getByLabel('National line identifier').fill(line.line);
  await panel.getByLabel('National line identifier').press('Enter');
  await expect(panel.locator('.profile-summary')).toContainText(`${line.sections} section`);
  await expect(panel).toContainText('Maximum permitted speed');
  await expect(page).toHaveURL(/[#&]lp=line,/);
  // The link reopens the same profile.
  await page.reload();
  await expect(page.locator('#profile .profile-summary')).toContainText(`${line.sections} section`);
});

test('a route between two operational points follows the line', async ({ page }) => {
  const lines = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  const line = await (await page.request.post('/api/profile', { data: { env: 'prod', line: lines[0].line } })).json();
  const [a, b] = [line.points[0].iri, line.points[line.points.length - 1].iri];
  const route = await (await page.request.post('/api/profile', { data: { env: 'prod', from: a, to: b } })).json();
  expect(route.mode).toBe('route');
  expect(route.sections.length).toBeGreaterThan(0);
  expect(route.points[0].iri).toBe(a);
  expect(route.points[route.points.length - 1].iri).toBe(b);
});

test('the vehicle check adds a row with the operational points', async ({ page, errors: _ }) => {
  // rinf-atlas#165: sections coloured as on the map, and a dot per operational point from its own tracks
  const lines = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  await openApp(page);
  await page.locator('#vehicle-btn').click();
  const check = page.locator('#vehicle-panel');
  await check.getByText('I have read this disclaimer').click();
  await check.getByRole('button', { name: 'Accept and continue' }).click();
  const profiles = check.getByLabel('Vehicle profile');
  await profiles.selectOption((await profiles.locator('option').filter({ hasText: 'Iberian-gauge' }).getAttribute('value'))!);
  await check.getByText('Show compatibility on the map').click();
  await page.getByRole('region', { name: 'Vehicle compatibility legend' }).waitFor();
  const points = page.waitForResponse((r) => r.url().endsWith('/api/compatibility/points') && r.ok());
  await page.locator('#profile-btn').click();
  const panel = page.locator('#profile');
  await panel.getByLabel('National line identifier').fill(lines[0].line);
  await panel.getByLabel('National line identifier').press('Enter');
  const row = panel.locator('.strip-check');
  await expect(row).toContainText('Vehicle check');
  // an Iberian-gauge vehicle fits none of the standard-gauge sample
  await expect(row.locator('.cell-check').first()).toHaveAttribute('style', /background:\s*#e5484d/);
  const body = await (await points).json();
  expect(Object.keys(body.points).length).toBeGreaterThan(0);
  await expect(row.locator('.op-check').first()).toBeVisible();
});

/** The ends of the first national line of the sample, and the profile of the route between them. */
async function sampleRoute(page: Page) {
  const lines = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  const line = await (await page.request.post('/api/profile', { data: { env: 'prod', line: lines[0].line } })).json();
  const [from, to] = [line.points[0], line.points[line.points.length - 1]];
  const route = await (await page.request.post('/api/profile', { data: { env: 'prod', from: from.iri, to: to.iri } })).json();
  return { from, to, route };
}

test('a route that does not exist keeps both fields and says what RINF may lack', async ({ page, errors: _ }) => {
  const { from, to } = await sampleRoute(page);
  await page.route('**/api/profile', (r) => r.fulfill({ status: 404, json: { detail: 'no connected sections of line between these '
    + 'operational points. At a border, RINF may lack the link between the border points of the two countries' } }));
  await openApp(page, `lp=route,${from.iri},${to.iri}`);
  const panel = page.locator('#profile');
  await expect(panel.locator('.profile-summary .error')).toContainText('At a border');
  await expect(panel.getByLabel('From operational point')).toHaveValue(from.label);
  await expect(panel.getByLabel('To operational point')).toHaveValue(to.label);
});

test('a route to a point that does not exist says which one, and leaves its field empty', async ({ page, errors: _ }) => {
  const { from } = await sampleRoute(page);
  const gone = 'http://data.europa.eu/949/operationalPoint/doesnotexist';
  await openApp(page, `lp=route,${from.iri},${gone}`);
  const panel = page.locator('#profile');
  await expect(panel.locator('.profile-summary[aria-live] .error')).toHaveText('RINF Atlas has no operational point with the '
    + `address of the end, ${gone}. It may have been removed or renamed in RINF.`);
  await expect(panel.getByLabel('From operational point')).toHaveValue(from.label);
  await expect(panel.getByLabel('To operational point')).toHaveValue('');
});

test('a route from a point to itself says so and keeps both fields', async ({ page, errors: _ }) => {
  const { from, to } = await sampleRoute(page);
  // from a link
  await openApp(page, `lp=route,${from.iri},${from.iri}`);
  const panel = page.locator('#profile');
  const said = panel.locator('.profile-summary[aria-live] .error');
  const [a, b] = [panel.getByLabel('From operational point'), panel.getByLabel('To operational point')];
  await expect(said).toHaveText('start and end are the same operational point');
  await expect(a).toHaveValue(from.label);
  await expect(b).toHaveValue(from.label);
  // picked by hand
  const pick = async (el: typeof a, name: string) => {
    await el.fill(name);
    await expect(page.locator(`#profile-ops option[value^="${name}"]`).first()).toBeAttached();
    await el.press('Enter');
  };
  await pick(b, to.label);
  await expect(said).toHaveCount(0);
  await pick(a, to.label);
  await expect(said).toHaveText('start and end are the same operational point');
  await expect(a).toHaveValue(to.label);
  await expect(b).toHaveValue(to.label);
});

test('a border point of a route shows the names of both countries', async ({ page, errors: _ }) => {
  // the sample has one country: the first point of the route gets another country's name here
  const { from, to, route } = await sampleRoute(page);
  route.points[0].same_as = { iri: 'http://ex/other', label: 'Grens', period: null };
  await page.route('**/api/profile', (r) => r.fulfill({ json: route }));
  await openApp(page, `lp=route,${from.iri},${to.iri}`);
  const panel = page.locator('#profile');
  await expect(panel.locator('.profile-summary')).toContainText(`${from.label} / Grens → ${to.label}`);
  await expect(panel.locator('.op-label').first()).toHaveText(`${from.label} / Grens`);
  await expect(panel.getByLabel('From operational point')).toHaveValue(from.label);
});

test('a route says that it uses the same stations as they are valid today', async ({ page, errors: _ }) => {
  const { from, to, route } = await sampleRoute(page);
  // the addresses of last year's edition, which the sample doesn't have
  const old = (n: number) => `http://data.europa.eu/949/operationalPoint/old${n}`;
  const replaced = [from, to].map((by, i) => ({ iri: old(i), label: by.label, status: 'no_longer',
    period: { from: '2026-01-01', until: '2026-12-31' }, by: { ...by, period: { from: '2027-01-01', until: null } } }));
  let some = replaced;
  const named: string[] = [];
  page.on('request', (r) => { if (r.url().includes('/api/feature') && r.url().includes('old')) named.push(r.url()); });
  await page.route('**/api/profile', (r) => r.fulfill({ json: { ...route, replaced: some } }));
  const lp = `lp=route,${old(0)},${old(1)}`;
  const panel = page.locator('#profile');
  const note = panel.locator('.profile-summary[aria-live] .profile-replaced');
  await openApp(page, lp);
  await expect(note).toHaveText(`Uses ${from.label} and ${to.label} as they are valid today.`);
  await expect(note).toHaveAttribute('title', new RegExp(`^${from.label}: From 2027-01-01, instead of 2026-01-01 to 2026-12-31`));
  await expect(panel.getByLabel('From operational point')).toHaveValue(from.label);
  await expect(panel.getByLabel('To operational point')).toHaveValue(to.label);
  expect(decodeURIComponent(page.url())).toContain('lp=route,era:operationalPoint/old0,era:operationalPoint/old1');
  expect(named).toEqual([]);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(note).toBeVisible();
  const wide = await note.evaluate((e) => e.scrollWidth - e.clientWidth);
  expect(wide).toBeLessThanOrEqual(0);

  some = [replaced[0]];
  await page.reload();
  await expect(note).toHaveText(`Uses ${from.label} as it is valid today.`);
  some = [...replaced, replaced[0]];
  await page.reload();
  await expect(note).toHaveText('Uses 3 operational points as they are valid today.');
  some = [];
  await page.reload();
  await expect(panel.locator('.profile-summary')).toContainText('km');
  await expect(note).toHaveCount(0);
});

test('the CSV of a line profile holds the sections of the strip, also in reverse', async ({ page, errors: _ }) => {
  const SPEED = 'Maximum permitted speed';
  const lines: { line: string; graph_iri: string; sections: number }[] =
    await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  const { line, graph_iri: graph } = lines.reduce((a, b) => (b.sections > a.sections ? b : a));
  const ask = { env: 'prod', line, graph, params: ['maximumPermittedSpeed'] };
  const panel = page.locator('#profile');

  /** Per section: its address, name, ends, kilometres, and the speeds of its own tracks. */
  const wanted = async (reverse: boolean) => {
    const d = await (await page.request.post('/api/profile', { data: { ...ask, reverse } })).json();
    const name = (iri: string) => d.points.find((p: { iri: string }) => p.iri === iri).label;
    return d.sections.map((s: any) => {
      const speeds = s.tracks.flatMap((t: any) => (t.values.maximumPermittedSpeed ?? []).map((v: any) => v.value));
      return [s.iri, s.label, name(s.from), name(s.to), s.start_km, s.end_km, s.length_km, s.tracks.length,
        ...(speeds.length ? [Math.min(...speeds), Math.max(...speeds)] : ['', ''])].map(String);
    });
  };
  const downloaded = async () => {
    const download = page.waitForEvent('download');
    await panel.getByRole('button', { name: 'Download the strip as CSV' }).click();
    const [head, ...rows] = table(await readFile(await (await download).path(), 'utf8'));
    const columns = ['Section IRI', 'Section', 'From', 'To', 'Start km', 'End km', 'Length km', 'Tracks',
      `${SPEED} min [km/h]`, `${SPEED} max [km/h]`].map((c) => head.indexOf(c));
    expect(columns).not.toContain(-1);
    return rows.map((r) => columns.map((c) => r[c]));
  };

  await openApp(page, `lp=line,${encodeURIComponent(line)},${encodeURIComponent(graph)}&lpr=maximumPermittedSpeed`);
  await expect(panel.locator('.profile-summary')).toContainText('section');
  const there = await wanted(false);
  expect(there.length).toBeGreaterThan(1);
  expect(await downloaded()).toEqual(there);

  const turned = page.waitForResponse((r) => r.url().endsWith('/api/profile') && r.request().postDataJSON().reverse === true && r.ok());
  await panel.getByRole('button', { name: 'Reverse the direction' }).click();
  await turned;
  const back = await wanted(true);
  expect(back.map((r: string[]) => r[0])).toEqual(there.map((r: string[]) => r[0]).reverse());
  await expect.poll(downloaded).toEqual(back);
});

test('the codes of the ends of a route in a link', () => {
  const route: ProfileSpec = { mode: 'route', from: 'http://ex/a', to: 'http://ex/b' };
  const graph = 'http://data.europa.eu/949/graph/0080';
  const a = { iri: 'http://ex/a', uopid: 'DE Kö+1;2,%', graph };
  const b = { iri: 'http://ex/b', uopid: '00123', graph: null };
  const there = (codes: PointCode[]) => {
    const hash = buildHash({ ...store.get(), env: 'prod', profileOpen: true, profile: route, profileCodes: codes });
    return [new URLSearchParams(hash.slice(1)).get('lpc'), parseHash(hash).profileCodes];
  };
  expect(there([a, b])).toEqual(["DE Kö+1%3B2%2C%25,era:graph/0080;'00123", [a, b]]);
  // an end without a code leaves its place empty
  expect(there([b])).toEqual([";'00123", [b]]);
  expect(there([a])[1]).toEqual([a]);
  // the codes of another route stay out of the link
  expect(there([{ ...a, iri: 'http://ex/c' }])).toEqual([null, undefined]);
  // read only with a route, and not when it can't be a code
  expect(parseHash('#lp=line,0500&lpc=X').profileCodes ?? null).toBeNull();
  expect(parseHash(`#lp=route,a,b&lpc=${'x'.repeat(201)}`).profileCodes).toBeNull();
});

test('the link of a route gets the codes of its stations', async ({ page, errors: _ }) => {
  const { from, to, route } = await sampleRoute(page);
  expect(route.codes).toHaveLength(2);
  const lp = `lp=route,${from.iri},${to.iri}`;
  const [one, two] = route.codes.map((c: PointCode) => `${c.uopid},era:graph/0082`);
  const lpc = () => new URLSearchParams(new URL(page.url()).hash.slice(1)).get('lpc');
  const panel = page.locator('#profile');
  const mode = (name: string) => panel.getByRole('button', { name, exact: true });
  const sent: unknown[] = [];
  page.on('request', (r) => { if (r.url().endsWith('/api/profile')) sent.push(r.postDataJSON().codes); });

  // the metadata comes in while the route is still loading, which must not start it again
  const slow = (ms: number) => async (r: Route) => { await new Promise((d) => setTimeout(d, ms)); await r.continue(); };
  await page.route('**/api/meta?*', slow(300));
  await page.route('**/api/profile', slow(700));

  // an older link opens as before, and then has them without another step for Back
  await openApp(page, lp);
  await expect(panel.locator('.profile-summary')).toContainText('km');
  const steps = await page.evaluate(() => history.length);
  await expect.poll(lpc).toBe(`${one};${two}`);
  expect(await page.evaluate(() => history.length)).toBe(steps);
  expect(sent).toEqual([undefined]); // and without asking the api again

  // opened again, it sends them and keeps both
  await page.reload();
  await expect(panel.locator('.profile-summary')).toContainText('km');
  expect(sent).toEqual([undefined, route.codes]);
  expect(lpc()).toBe(`${one};${two}`);
  expect(page.url()).toContain('lp=route,');

  // another mode has none, and another station has its own
  await mode('National line').click();
  await expect.poll(lpc).toBeNull();
  await mode('From → to').click();
  await expect.poll(lpc).toBe(`${one};${two}`);
  const other = route.points[1];
  await panel.getByLabel('To operational point').fill(other.label);
  await expect(page.locator(`#profile-ops option[value^="${other.label}"]`).first()).toBeAttached();
  await panel.getByLabel('To operational point').press('Enter');
  await expect.poll(lpc).toMatch(new RegExp(`^${one};(?!${two}$).+,era:graph/0082$`));
});

test('a route finds its stations by their codes when their addresses are gone', async ({ page, errors: _ }) => {
  const { from, to, route } = await sampleRoute(page);
  const codes = route.codes.map((c: PointCode) => `${c.uopid},era:graph/0082`);
  const [lp, lpc] = ['lp=route,era:operationalPoint/gone0,era:operationalPoint/gone1', `lpc=${codes.join(';')}`];
  await page.setViewportSize({ width: 390, height: 844 });
  await openApp(page, `${lp}&${lpc}`);
  const panel = page.locator('#profile');
  const note = panel.locator('.profile-summary[aria-live] .profile-replaced');
  await expect(note).toHaveText(`Uses ${from.label} and ${to.label} as they are valid today.`);
  await expect(note).toHaveAttribute('title', /instead of an address that is no longer in RINF/);
  await expect(panel.getByLabel('From operational point')).toHaveValue(from.label);
  await expect(panel.getByLabel('To operational point')).toHaveValue(to.label);
  // the link keeps what it came with
  await expect(page).toHaveURL(/lp=route,era:operationalPoint\/gone0,era:operationalPoint\/gone1/);
  expect(new URLSearchParams(new URL(page.url()).hash.slice(1)).get('lpc')).toBe(codes.join(';'));

  // a code that no station has: the message says so, fits a phone, and the link keeps the code
  await openApp(page, `${lp}&lpc=${codes[0]};NOWHERE,era:graph/0082`);
  const said = panel.locator('.profile-summary[aria-live] .error');
  await expect(said).toContainText('the address of the end');
  await expect(said).toContainText('No operational point with its UOPID NOWHERE is valid today.');
  expect(await panel.evaluate((e) => e.scrollWidth - e.clientWidth)).toBeLessThanOrEqual(0);
  await expect(page).toHaveURL(/NOWHERE/);
});
