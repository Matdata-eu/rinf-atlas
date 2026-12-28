// RINF Atlas 2.0: the map, facets, search, colours and details answered by TripleTrail.
import type { Page } from '@playwright/test';
import { classBox, classes, expect, resultCount, test } from './fixtures';

const TT = '/tt/prod';

/** Open the app and wait until the classes and the first results (from TripleTrail) are in. */
async function openApp(page: Page, hash = '') {
  const results = page.waitForResponse((r) => r.url().includes(`${TT}/tiles/features`) && r.ok());
  await page.goto(`/${hash ? `#${hash}` : ''}`);
  await results;
  await expect(page.locator('#class-list input[type=checkbox]').first()).toBeAttached();
  await expect(page.locator('#result-count')).toHaveText(/\d/);
}

/** How many features TripleTrail counts for these parameters. */
async function ttTotal(page: Page, params: string): Promise<number> {
  const r = await page.request.get(`${TT}/tiles/features?limit=0&${params}`);
  expect(r.ok()).toBeTruthy();
  return (await r.json()).total;
}

test('the environment names its TripleTrail map API', async ({ page }) => {
  const envs = await (await page.request.get('/api/envs')).json();
  expect(envs[0].tripletrail).toBe(TT);
});

test('an api that names no TripleTrail address gives one clear message', async ({ page, errors: _ }) => {
  await page.route('**/api/envs', async (route) => {
    const res = await route.fetch();
    await route.fulfill({ response: res, json: (await res.json()).map((e: object) => ({ ...e, tripletrail: null })) });
  });
  const asked: string[] = [];
  page.on('request', (r) => { if (/\/tiles\/|undefined/.test(new URL(r.url()).pathname)) asked.push(r.url()); });
  await page.goto('/');
  await expect(page.getByText(/^The API names no TripleTrail address for .+: run the web app and the API in the same version\.$/)).toBeVisible();
  expect(asked).toEqual([]);
});

test('loads every class with its count, and the results are TripleTrail’s', async ({ page, errors: _ }) => {
  // the API counts every element; the app shows what is valid today unless asked (validity.spec.ts)
  await openApp(page, 'val=all');
  const all = await classes(page);
  expect(all.length).toBeGreaterThan(3);
  for (const c of all) {
    const row = page.locator('#class-list li.class-row').filter({ has: page.locator(`input[data-class="${c.class}"]`) });
    await expect(row.locator('.count')).toHaveText(c.count.toLocaleString('en'));
  }
  const every = all.map((c) => `collection=${c.class}`).join('&');
  await expect.poll(() => resultCount(page)).toBe(await ttTotal(page, every));
  await expect(page.locator('#status')).toContainText(/\d+\/\d+ datasets processed/);
});

test('draws the map from TripleTrail tiles', async ({ page, errors: _ }) => {
  const sizes: number[] = [];
  const bad: string[] = [];
  page.on('response', async (r) => {
    if (!r.url().includes(`${TT}/tiles/all/`)) return;
    if (r.status() >= 300) bad.push(`${r.status()} ${r.url()}`);
    else sizes.push((await r.body().catch(() => Buffer.alloc(0))).length);
  });
  await openApp(page, 'map=10/49.6/6.12');
  await expect.poll(() => Math.max(0, ...sizes)).toBeGreaterThan(0);
  expect(bad).toEqual([]);
});

// The environment's tile URL is known before MapLibre has read the empty first tiles: that order
// left the map empty (#271). Holding back MapLibre's worker, which reads tiles, forces it.
for (const [name, link] of [
  ['a position', 'env=prod&map=10/49.6/6.12'],
  ['a view and a class', 'env=prod&vw=ertms&c=section-of-line'],
  ['a selected element', 'sel'],
]) {
  test(`a link with ${name} asks for its tiles, also when the map starts slowly`, async ({ page, errors: _ }) => {
    let hash = link;
    if (link === 'sel') {
      const r = await page.request.get(`${TT}/tiles/features?collection=operational-point&limit=1`);
      hash = `sel=${encodeURIComponent((await r.json()).features[0].iri)}`;
    }
    const asked: string[] = [];
    page.on('request', (r) => { if (/\/tiles\/all\/\d/.test(r.url())) asked.push(r.url()); });
    let meta = false;
    page.on('response', (r) => { if (r.url().includes('/api/meta')) meta = true; });
    let metaFirst = false;
    await page.route(/maplibre-gl-worker/, async (route) => {
      await expect.poll(() => meta).toBe(true);
      await page.waitForTimeout(500); // the app has the answer and a frame or two to act on it
      metaFirst = asked.length === 0;
      await route.continue();
    });
    await openApp(page, hash);
    await expect.poll(() => asked.length).toBeGreaterThan(0);
    expect(metaFirst).toBe(true);
    await page.waitForLoadState('networkidle');
    expect(asked.filter((u) => !u.includes('/tt/prod/'))).toEqual([]);
    expect(asked.length, 'every tile is asked once').toBe(new Set(asked).size);
  });
}

test('a class and a range filter narrow the results as TripleTrail counts them', async ({ page, errors: _ }) => {
  const f = encodeURIComponent(JSON.stringify({ 'running-track/maximumPermittedSpeed': { min: 100, max: null } }));
  await openApp(page, `c=running-track&f=${f}`);
  await expect(classBox(page, 'running-track')).toBeChecked();
  const want = await ttTotal(page, 'collection=running-track&running-track.maximumPermittedSpeed.min=100');
  expect(want).toBeGreaterThan(0);
  expect(want).toBeLessThan(await ttTotal(page, 'collection=running-track'));
  await expect.poll(() => resultCount(page)).toBe(want);
});

test('a filter on a facet of the tracks narrows sections of line as 1.x does', async ({ page, errors: _ }) => {
  // A plain key (a link, a view) narrows the sections through their tracks; the sidebar's
  // class-scoped key stays on its class (api/app/query.py Where, tts:rollsUpTo).
  const sections = await ttTotal(page, 'collection=section-of-line');
  const fast = await ttTotal(page, 'collection=section-of-line&maximumPermittedSpeed.min=130');
  expect(fast).toBeGreaterThan(0);
  expect(fast).toBeLessThan(sections);
  const plain = encodeURIComponent(JSON.stringify({ maximumPermittedSpeed: { min: 130, max: null } }));
  await openApp(page, `c=section-of-line&f=${plain}`);
  await expect.poll(() => resultCount(page)).toBe(fast);
  const scoped = encodeURIComponent(JSON.stringify({ 'running-track/maximumPermittedSpeed': { min: 130, max: null } }));
  await openApp(page, `c=section-of-line&f=${scoped}`);
  await expect.poll(() => resultCount(page)).toBe(sections);
});

test('search finds a station by name', async ({ page, errors: _ }) => {
  await openApp(page);
  await page.locator('#q').fill('Bettembourg');
  await page.getByRole('tab', { name: /Results/ }).click();
  await expect(page.locator('#results .result-row').first()).toContainText('Bettembourg');
  const n = await resultCount(page);
  expect(n).toBeGreaterThan(0);
  expect(n).toBeLessThan(10);
});

test('speed colours: the fixed bands, counted by TripleTrail', async ({ page, errors: _ }) => {
  // The facets count each band (tripletrail#590): the legend asks no feature counts of its own.
  // The filter on the manager does ask one, of the tracks without a manager (#352).
  const counted: string[] = [];
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname.endsWith(`${TT}/tiles/features`) && u.searchParams.get('limit') === '0'
      && !u.searchParams.has('infrastructureManager.missing')) counted.push(r.url());
  });
  await openApp(page, 'c=running-track&col=running-track/maximumPermittedSpeed');
  const legend = page.locator('#legend');
  await expect(legend).toBeVisible();
  if (await legend.locator('.lg-toggle[aria-expanded="false"]').count()) await legend.locator('.lg-toggle').click();
  const rows = legend.locator('.lg-list .lg-row[data-key^="bin:"]');
  await expect(rows.locator('.lbl')).toHaveText([
    '≤ 40 km/h · Very very low speed', '41 – 80 km/h · Very low speed', '81 – 120 km/h · Low speed',
    '121 – 160 km/h · Conventional main line', '161 – 200 km/h · Enhanced conventional', '201 – 250 km/h · Fast line',
    '251 – 300 km/h · High-speed rail', '> 300 km/h · Very high-speed rail',
  ]);
  // A band holds the values above the band below it, up to and including its own bound.
  const upto = async (max: number) => ttTotal(page, `collection=running-track&running-track.maximumPermittedSpeed.max=${max}`);
  const [a40, a80, a120] = [await upto(40), await upto(80), await upto(120)];
  const counts = rows.locator('.count');
  await expect(counts.nth(0)).toHaveText(a40.toLocaleString('en'));
  await expect(counts.nth(1)).toHaveText((a80 - a40).toLocaleString('en'));
  await expect(counts.nth(2)).toHaveText((a120 - a80).toLocaleString('en'));
  expect(counted).toEqual([]);
  // The tiles ask TripleTrail for the colour value of running tracks.
  const tile = page.waitForRequest((r) => r.url().includes(`${TT}/tiles/all/`) && r.url().includes('color.running-track=maximumPermittedSpeed'));
  await page.locator('#zoom-in').click();
  await tile;
});

test('sections of line take the colour of their tracks', async ({ page, errors: _ }) => {
  await openApp(page, 'c=section-of-line,running-track&col=running-track/maximumPermittedSpeed');
  // The tiles ask TripleTrail for the sections' rolled-up value too (tts:rollsUpTo). Waited for on
  // the tiles of a zoom, after the app has settled: the wait on the first tiles of the page timed
  // out now and then (PRs 199 and 209), the wait on a zoom's tiles never has.
  const tile = page.waitForRequest((r) => r.url().includes(`${TT}/tiles/all/`)
    && r.url().includes('color.section-of-line=maximumPermittedSpeed'));
  await page.locator('#zoom-in').click();
  const legend = page.locator('#legend');
  await expect(legend).toBeVisible();
  if (await legend.locator('.lg-toggle[aria-expanded="false"]').count()) await legend.locator('.lg-toggle').click();
  await expect(legend.locator('.lg-note').first()).toHaveText(/^Section Of Line: the highest value of its running track parts\.$/i);
  // A tile of sections alone carries a value for them.
  await tile;
  const only = new URLSearchParams({ collection: 'section-of-line', 'color.section-of-line': 'maximumPermittedSpeed' });
  const r = await page.request.get(`${TT}/tiles/all/9/264/174.mvt?${only}`);
  expect(r.ok()).toBeTruthy();
  expect((await r.body()).includes(Buffer.from('value'))).toBeTruthy();
  // A terms facet: the parts' shared value, "mixed" when they differ (TripleTrail's `__mixed__`).
  await openApp(page, 'c=section-of-line,running-track&col=running-track/trackDirection');
  await expect(page.locator('#legend .lg-note').first()).toHaveText('Section Of Line: the value its running track parts share; “Mixed” when they differ, or when one of them has several values.');
  await expect(page.locator('#legend .lg-row[data-key="__mixed__"] .lbl')).toHaveText('Mixed (several values)');
  // A property with several values per track: the sections are "mixed" while their tracks don't differ (#351).
  await page.goto('about:blank');
  await openApp(page, 'c=section-of-line,running-track&col=running-track/lineCategory');
  await expect(page.locator('#legend .lg-note').first()).toContainText('or when one of them has several values');
  await expect(page.locator('#legend .lg-row[data-key="__mixed__"]')).toBeVisible();
});

test('the data quality halo reads each feature\'s quality from the tiles', async ({ page, errors: _ }) => {
  await openApp(page, 'c=operational-point,running-track&col=running-track/maximumPermittedSpeed');
  // Every tile carries the features' `quality` beside the colour value (tripletrail#589): the
  // tiles of a zoom, asked once the app has settled.
  const tile = page.waitForRequest((r) => r.url().includes(`${TT}/tiles/all/`)
    && r.url().includes('prop.operational-point=quality') && r.url().includes('color.running-track=maximumPermittedSpeed'));
  await page.locator('#zoom-in').click();
  const only = new URLSearchParams({ collection: 'operational-point', 'prop.operational-point': 'quality' });
  const r = await page.request.get(`${TT}/tiles/all/9/264/174.mvt?${only}`);
  expect((await r.body()).includes(Buffer.from('violation'))).toBeTruthy();
  await tile;
  await page.locator('#layers-btn').click();
  await page.locator('#qa-toggle').check();
  await expect(page.locator('#qa-legend')).toBeVisible();
});

test('a result opens its details, read over SPARQL, with its data quality', async ({ page, errors: _ }) => {
  await openApp(page, 'q=Bettembourg-Voyageurs');
  await page.getByRole('tab', { name: /Results/ }).click();
  await page.locator('#results .result-row button').filter({ hasText: 'Bettembourg-Voyageurs' }).first().click();
  const detail = page.locator('#detail');
  await expect(detail.locator('h2')).toHaveText('Bettembourg-Voyageurs');
  await expect(detail.locator('.kicker')).toContainText('Operational Point');
  await expect(detail.locator('.detail-body')).toContainText('Country');
  await expect(detail.locator('.detail-body')).toContainText(/\d+ violations?/);
  const iri = await detail.locator('a.iri').getAttribute('href');
  const f = await (await page.request.get(`/api/feature?env=prod&iri=${encodeURIComponent(iri!)}`)).json();
  expect(f.geometry?.type).toBe('Point');
  expect(f.quality.status).not.toBeNull();
  // shacl-report's viewer of the whole dataset report, rendered by the worker
  const report = detail.getByRole('link', { name: 'Dataset report' });
  await expect(report).toHaveAttribute('href', /format=html/);
  const r = await page.request.get((await report.getAttribute('href'))!);
  expect(r.status()).toBe(200);
  expect(r.headers()['content-security-policy']).toContain('sandbox');
  expect(await r.text()).toContain('<html');
});

test('TripleTrail is reachable read only, and not its state dataset', async ({ page }) => {
  expect((await page.request.get(`${TT}/ogc/collections`)).ok()).toBeTruthy();
  const iri = encodeURIComponent('http://data.europa.eu/949/graph/0082');
  const page2 = await page.request.get(`${TT}/describe?iri=${iri}`, { headers: { accept: 'text/html' } });
  expect(page2.status()).toBe(200);
  // TripleTrail runs under /tt (--base-path): its pages link there, and their scripts load
  const html = await page2.text();
  expect(html).toContain('/tt/$/ui/');
  expect(html).not.toMatch(/(src|href)="\/\$\/ui\//);
  expect((await page.request.get('/tt/$/ui/base.js')).status()).toBe(200);
  expect((await page.request.get('/tt/atlas/tiles/facets')).status()).toBe(404);
  expect((await page.request.get(`${TT}/query?query=ASK%7B%7D`)).status()).toBe(404);
  expect((await page.request.post(`${TT}/tiles/features`, { data: '' })).status()).toBe(403);
});

test('Open in GIS gives TripleTrail\'s OGC API, with the filters of one class as CQL2', async ({ page, errors: _ }) => {
  const f = encodeURIComponent(JSON.stringify({ 'running-track/maximumPermittedSpeed': { min: 100, max: null } }));
  await openApp(page, `c=running-track&f=${f}&side=results`);
  await page.locator('#export-gis').click();
  const dlg = page.getByRole('dialog', { name: 'Open in GIS' });
  const origin = new URL(page.url()).origin;
  await expect(dlg.getByRole('textbox', { name: 'OGC API – Features' })).toHaveValue(`${origin}${TT}/ogc`);
  await expect(dlg.getByRole('textbox', { name: 'Vector tile style' })).toHaveValue(`${origin}${TT}/tiles/style.json`);
  const items = dlg.getByRole('textbox', { name: 'GeoJSON of this class' });
  await expect(items).toHaveValue(/\/tt\/prod\/ogc\/collections\/running-track\/items\?filter=/);
  const url = new URL(await items.inputValue());
  expect(url.searchParams.get('filter')).toBe('maximumPermittedSpeed >= 100 AND validity IS NULL');
  url.searchParams.set('limit', '1');
  const r = await page.request.get(url.href);
  expect(r.ok()).toBeTruthy();
  expect((await r.json()).numberMatched).toBe(await ttTotal(page, 'collection=running-track&running-track.maximumPermittedSpeed.min=100&validity.missing=true'));
  const all = await page.request.get(`${TT}/ogc/collections/running-track/items?limit=1`);
  expect((await all.json()).numberMatched).toBe(await ttTotal(page, 'collection=running-track'));
});

test('Open in GIS keeps the map view in the GeoJSON link when the results are limited to it', async ({ page, errors: _ }) => {
  await openApp(page, 'c=operational-point&map=12/49.6/6.13&side=results');
  const dlg = page.getByRole('dialog', { name: 'Open in GIS' });
  const link = async () => {
    await page.locator('#export-gis').click();
    const url = await dlg.getByRole('textbox', { name: 'GeoJSON of this class' }).inputValue();
    await expect(dlg.getByRole('textbox', { name: 'Vector tiles', exact: true })).not.toHaveValue(/bbox/);
    return new URL(url);
  };
  const count = async (url: URL) => {
    url.searchParams.set('limit', '1');
    return (await (await page.request.get(url.href)).json()).numberMatched as number;
  };
  const all = await resultCount(page);
  const whole = await link();
  expect(whole.searchParams.has('bbox')).toBe(false);
  await expect(dlg).not.toContainText('map view');
  expect(await count(whole)).toBe(all);
  await page.keyboard.press('Escape');

  await page.locator('#tab-filters').click();
  await page.locator('#limit-view').check();
  await page.locator('#tab-results').click();
  await expect.poll(() => resultCount(page)).toBeLessThan(all);
  const part = await link();
  await expect(dlg).toContainText('keeps its filters and the map view');
  await expect(dlg).toContainText('The vector tiles do not keep the map view.');
  const shown = await resultCount(page);
  expect(shown).toBeGreaterThan(0);
  expect(await count(part)).toBe(shown);
});

test('a click on overlapping features offers them by name, looked up as the tiles carry none', async ({ page, errors: _ }) => {
  await openApp(page, 'map=16/49.599722/6.134722');
  const canvas = page.locator('canvas.maplibregl-canvas');
  const box = (await canvas.boundingBox())!;
  const at = { x: box.width / 2, y: box.height / 2 };
  // Hover the station until its tiles are drawn and the names are in.
  await expect(async () => {
    await canvas.hover({ position: { x: at.x + 1, y: at.y } });
    await canvas.hover({ position: at });
    await expect(page.locator('.map-tip')).toContainText(/more here, click to choose/, { timeout: 1000 });
  }).toPass();
  await expect(page.locator('.map-tip strong')).not.toHaveText(/^[0-9a-f]{10}$/);
  await canvas.click({ position: at });
  const picker = page.locator('.map-picker');
  await expect(picker).toBeVisible();
  await expect(picker.locator('.map-picker-head')).toHaveText(/\d+ features here/);
  await expect(picker.getByRole('menuitem').filter({ hasText: 'Luxembourg' })).toHaveCount(1);
  const track = picker.getByRole('menuitem').filter({ hasText: 'Voie 13' }).filter({ hasText: 'Running track' });
  await expect(track).toBeVisible();
  await track.click();
  await expect(page.locator('#detail h2')).toHaveText('Voie 13');
});

test('below zoom 14 a click lists every point a dot stands for', async ({ page, errors: _ }) => {
  // Low-zoom tiles draw one numbered dot per spot and class: the points behind it come from
  // TripleTrail's list of the click's box, with the app's filters.
  const lists: string[] = [];
  page.on('request', (r) => { if (/\/tiles\/features\?.*bbox=.*limit=300/.test(r.url())) lists.push(r.url()); });
  await openApp(page, 'map=12.5/49.599722/6.134722');
  const canvas = page.locator('canvas.maplibregl-canvas');
  const box = (await canvas.boundingBox())!;
  const at = { x: box.width / 2, y: box.height / 2 };
  await expect(async () => {
    await page.keyboard.press('Escape');
    await canvas.click({ position: at });
    await expect(page.locator('.map-picker')).toBeVisible({ timeout: 3000 });
  }).toPass({ timeout: 30_000 });
  expect(lists.length).toBeGreaterThan(0);
  const items = page.locator('.map-picker').getByRole('menuitem');
  await expect(items.filter({ hasText: 'Luxembourg' }).first()).toBeVisible();
  expect(await items.count()).toBeGreaterThan(1);
});

test('the menu of overlapping features still opens when the name lookup fails', async ({ page, errors: _ }) => {
  await page.route(/\/tt\/prod\/tiles\/features\?.*bbox=.*limit=500/, (r) => r.abort());
  await openApp(page, 'map=16/49.599722/6.134722');
  const canvas = page.locator('canvas.maplibregl-canvas');
  const box = (await canvas.boundingBox())!;
  const at = { x: box.width / 2, y: box.height / 2 };
  await expect(async () => {
    await canvas.click({ position: at });
    await expect(page.locator('.map-picker')).toBeVisible({ timeout: 1000 });
  }).toPass();
  // the names are not known: each feature shows its IRI's last part
  await expect(page.locator('.map-picker .map-picker-label').first()).toHaveText(/^[0-9a-f]{10}$|^\d+$/);
});

test('a country filter narrows the map tiles too', async ({ page, errors: _ }) => {
  const tiles = new Map<string, number>(); // the last size per tile URL
  page.on('response', async (r) => {
    if (r.url().includes(`${TT}/tiles/all/`) && r.ok()) tiles.set(r.url(), (await r.body().catch(() => Buffer.alloc(0))).length);
  });
  await openApp(page, 'map=10/49.6/6.12&f=country:cty:BEL');
  await expect(page.locator('#result-count')).toHaveText(/^\D*0\D*$/);
  // once, by its plain key (TripleTrail 0.3.4, tripletrail#733), not repeated per class
  await expect.poll(() => [...tiles.keys()].filter((u) => /[?&]country=/.test(u)).length).toBeGreaterThan(0);
  expect([...tiles.keys()].filter((u) => u.includes('.country='))).toEqual([]);
  await page.waitForLoadState('networkidle');
  const sized = [...tiles].filter(([u]) => u.includes('country='));
  expect(sized.length).toBeGreaterThan(0);
  expect(Math.max(...sized.map(([, n]) => n))).toBe(0); // nothing in Belgium in the Luxembourg test data
  // Many filter values make a long URL (16 kB here), which nginx has to let through.
  const long = new URLSearchParams({ collection: 'running-track' });
  for (let i = 0; i < 200; i++) long.append('running-track.country', `http://publications.europa.eu/resource/authority/country/X${i}`);
  const r = await page.request.get(`${TT}/tiles/all/10/529/349.mvt?${long}`);
  expect(r.url().length).toBeGreaterThan(16000);
  expect(r.ok()).toBeTruthy();
});

test('the data quality layer draws its halo around features with issues', async ({ page, errors: _ }) => {
  // Red (violation) pixels of the halo in a screenshot of the map, with the layer off and on.
  const red = async () => {
    const png = await page.locator('canvas.maplibregl-canvas').screenshot();
    return page.evaluate(async (b64) => {
      const img = new Image();
      img.src = `data:image/png;base64,${b64}`;
      await img.decode();
      const c = document.createElement('canvas');
      c.width = img.width; c.height = img.height;
      const g = c.getContext('2d')!;
      g.drawImage(img, 0, 0);
      const d = g.getImageData(0, 0, c.width, c.height).data;
      let n = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i] > 180 && d[i + 1] < 90 && d[i + 2] < 80) n++;
      return n;
    }, png.toString('base64'));
  };
  await openApp(page, 'c=operational-point&map=12/49.6/6.13');
  await page.waitForLoadState('networkidle');
  const off = await red();
  await page.locator('#layers-btn').click();
  await page.locator('#qa-toggle').check();
  await expect.poll(red, { timeout: 10000 }).toBeGreaterThan(off + 50);
});
