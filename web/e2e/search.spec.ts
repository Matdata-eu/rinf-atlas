import type { Page } from '@playwright/test';
import { classBox, classes, expect, openApp, resultCount, test } from './fixtures';

test('ticking a class filters the results and goes in the link', async ({ page, errors: _ }) => {
  await openApp(page);
  const tunnel = (await classes(page)).find((c) => c.class === 'tunnel')!;
  await classBox(page, 'tunnel').check();
  await expect.poll(() => resultCount(page)).toBe(tunnel.count);
  await expect(page).toHaveURL(/[#&]c=tunnel(&|$)/);

  // The link opens the same view.
  await page.reload();
  await expect(classBox(page, 'tunnel')).toBeChecked();
  await expect.poll(() => resultCount(page)).toBe(tunnel.count);

  await classBox(page, 'tunnel').uncheck();
  await expect(page).not.toHaveURL(/[#&]c=/);
});

test('a facet value narrows the results and shows a chip', async ({ page, errors: _ }) => {
  // Every feature of the sample has a data quality violation and one country, so pick a facet
  // value of the running tracks that only some have.
  await openApp(page, 'c=running-track');
  const total = await resultCount(page);
  await page.getByRole('button', { name: 'Filters for Running track' }).click();
  const head = page.getByRole('button', { name: 'Type of contact line system', exact: true });
  await head.click();
  const labels = page.locator('[data-facet="running-track/contactLineSystem.contactLineSystemType"] .terms label');
  await expect(labels.first()).toBeVisible();
  await expect(labels.locator('.count').first()).not.toHaveText('');
  const counts = await labels.evaluateAll((ls) => ls.map((l) => Number(l.querySelector('.count')?.textContent?.replace(/\D/g, '') || 0)));
  const i = counts.findIndex((n) => n > 0 && n < total);
  expect(i).toBeGreaterThanOrEqual(0);
  const facet = labels.nth(i);
  const expected = counts[i];
  const name = (await facet.locator('.lbl').innerText()).trim();
  await facet.locator('input').check();
  await expect.poll(() => resultCount(page)).toBe(expected);
  await expect(page).toHaveURL(/[#&]f=/);
  await expect(page.locator('#chips')).toContainText(name);
  await facet.locator('input').uncheck();
  await expect.poll(() => resultCount(page)).toBe(total);
});

test('search finds a station by name', async ({ page, errors: _ }) => {
  await openApp(page);
  await page.locator('#q').fill('Bettembourg');
  await expect(page).toHaveURL(/[#&]q=Bettembourg/);
  await page.getByRole('tab', { name: /Results/ }).click();
  await expect(page.locator('#results .result-row').first()).toContainText('Bettembourg');
  const n = await resultCount(page);
  expect(n).toBeGreaterThan(0);
  expect(n).toBeLessThan(10);
});

test('search finds an operational point by its code (uopid)', async ({ page, errors: _ }) => {
  await openApp(page, 'side=results');
  await page.locator('#q').fill('LUBt-V');
  await expect(page.locator('#results .result-row').first()).toContainText('Bettembourg-Voyageurs');
});

test('search finds the sections of a line by its line identifier', async ({ page, errors: _ }) => {
  // the sample's lines have names for numbers: "Bettembourg - Dudelange-Usines (Volmerange)"
  await openApp(page, 'c=section-of-line&side=results');
  await page.locator('#q').fill('Volmerange');
  await expect.poll(() => resultCount(page)).toBe(2);
  await expect(page.locator('#results')).toContainText('Bettembourg-Voyageurs <-> Dudelange-Burange');
  // what makes it searchable is not offered as a second filter
  const { facets } = await (await page.request.get('/api/meta?env=prod')).json() as { facets: { key: string; class: string }[] };
  expect(facets.filter((f) => f.class === 'section-of-line' && f.key.startsWith('nationalLine.lineId')).map((f) => f.key)).toEqual(['nationalLine.lineId']);
});

test('the details show a number with its unit', async ({ page, errors: _ }) => {
  const list = async (cls: string) => (await (await page.request.get(`/tt/prod/tiles/features?collection=${cls}&limit=1`)).json()).features[0].iri as string;
  const cell = (label: string) => page.locator('#detail table.kv tr').filter({ has: page.locator('th').getByText(label, { exact: true }) }).locator('td > div');
  // as the api gives them: each number has itself as its label
  const facets = {
    maximumPermittedSpeed: [{ value: 100, label: '100' }, { value: 80, label: '80' }],
    'contactLineSystem.maximumContactWireHeight': [{ value: 6.2, label: '6.2' }],
    'trackRaisedPantographsDistanceAndSpeed.raisedPantographsNumber': [{ value: 1, label: '1' }],
    wheelSetGauge: [{ value: 'http://data.europa.eu/949/concepts/nominal-track-gauges/30', label: '1435' }],
    hasLevelCrossings: [{ value: false, label: 'No' }],
  };
  await page.route(/\/api\/feature\?/, async (r) => {
    const body = await (await r.fetch()).json();
    if (body.classes.includes('running-track')) body.facets = facets;
    await r.fulfill({ json: body });
  });
  const { facets: meta } = await (await page.request.get('/api/meta?env=prod')).json() as { facets: { key: string; label: string }[] };
  const label = (key: string) => meta.find((f) => f.key === key)!.label;
  await openApp(page, `vw=ertms&sel=${encodeURIComponent(await list('running-track'))}`);
  await expect(cell(label('maximumPermittedSpeed'))).toHaveText(['100 km/h', '80 km/h']);
  await expect(cell(label('contactLineSystem.maximumContactWireHeight'))).toHaveText('6.2 m');
  await expect(cell(label('trackRaisedPantographsDistanceAndSpeed.raisedPantographsNumber'))).toHaveText('1');
  await expect(cell(label('wheelSetGauge'))).toHaveText('1435');
  await expect(cell(label('hasLevelCrossings'))).toHaveText('No');
  await page.goto('about:blank');
  await openApp(page, `sel=${encodeURIComponent(await list('section-of-line'))}`);
  await expect(cell(label('lengthOfSectionOfLine'))).toHaveText(/^\d+(\.\d+)?\skm$/);
});

test('a result opens its details, which close again', async ({ page, errors: _ }) => {
  await openApp(page, 'q=Bettembourg-Voyageurs&side=results');
  await page.locator('#results .result-row button').filter({ hasText: 'Bettembourg-Voyageurs' }).first().click();
  const detail = page.locator('#detail');
  await expect(detail.locator('h2')).toHaveText('Bettembourg-Voyageurs');
  await expect(detail.locator('.kicker')).toContainText('Operational Point');
  await expect(detail.locator('a.iri')).toHaveAttribute('href', /^http/);
  await expect(page).toHaveURL(/[#&]sel=/);
  // The IRI has a copy button next to it.
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const copy = detail.getByRole('button', { name: 'Copy IRI' });
  await copy.click();
  await expect(detail.getByRole('button', { name: 'IRI copied' })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(await detail.locator('a.iri').getAttribute('href'));
  // Its code in RINF is the first of its properties, with a copy button of its own.
  const id = detail.locator('.detail-body tr').first();
  await expect(id.locator('th')).toHaveText('Unique OP ID');
  await id.getByRole('button', { name: 'Copy Unique OP ID' }).click();
  await expect(id.getByRole('button', { name: 'Unique OP ID copied' })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(await id.locator('.id-value span').innerText());
  // The properties tab lists the feature's values.
  await expect(detail.locator('.detail-body')).not.toBeEmpty();

  await detail.getByRole('button', { name: 'Close details' }).click();
  await expect(detail).toBeHidden();
  await expect(page).not.toHaveURL(/[#&]sel=/);
});

test('limit to map view counts only what is in view', async ({ page, errors: _ }) => {
  // Far from Luxembourg: nothing in view.
  await openApp(page, 'map=8/40.4/-3.7');
  const total = await resultCount(page);
  expect(total).toBeGreaterThan(0);
  await page.locator('#limit-view').check();
  await expect.poll(() => resultCount(page)).toBe(0);
  await expect(page).toHaveURL(/[#&]v=1/);
  // The class counts drop to zero too, not back to the totals (#54).
  await expect(page.locator('#class-list .class-row .count').first()).toHaveText('0');
  for (const n of await page.locator('#class-list .class-row .count').allInnerTexts()) expect(n).toBe('0');
});

test('typing in a facet filter keeps the focus', async ({ page, errors: _ }) => {
  // The sample has one country; pad the list so the facet shows its filter box.
  await page.route('**/tiles/facets?*', async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    const extra = ['AUT', 'BEL', 'CHE', 'CZE', 'DEU', 'DNK', 'ESP', 'FRA', 'ITA', 'NLD', 'POL']
      .map((c) => ({ value: `http://publications.europa.eu/resource/authority/country/${c}`, label: c, count: 1 }));
    for (const f of body.shared ?? []) if (f.key === 'country' && f.values) f.values.push(...extra);
    await route.fulfill({ response: res, json: body });
  });
  await openApp(page);
  const filter = page.getByRole('searchbox', { name: 'Filter Country' });
  await filter.click();
  await page.keyboard.type('bel', { delay: 50 });
  await expect(filter).toBeFocused();
  await expect(filter).toHaveValue('bel');
  await expect(page.locator('#facets [data-facet="country"] .terms label')).toHaveText([/BEL/]);
});

test('the data quality facet lists the severities the data issues layer shows', async ({ page, errors: _ }) => {
  // TripleTrail counts each feature under its worst severity, as the layer draws it.
  await openApp(page);
  const block = page.locator('#facets [data-facet="quality"]');
  await expect(block.locator('.terms label').first()).toBeVisible();
  await expect(block).not.toContainText('No values');
  await expect(block.locator('.terms label').filter({ hasText: 'Violation' })).toHaveCount(1);
  const count = Number((await block.locator('.terms label').filter({ hasText: 'Violation' }).locator('.count').innerText()).replace(/\D/g, ''));
  const cls = ((await (await page.request.get('/api/meta?env=prod')).json()).classes as { class: string }[])
    .map((c) => `collection=${c.class}`).join('&');
  const tt = await (await page.request.get(`/tt/prod/tiles/facets?${cls}&quality=violation&validity.missing=true`)).json() as
    { collections: { facets: { key: string; values?: { value: string; count: number }[] }[] }[] };
  const sum = tt.collections.flatMap((c) => c.facets).filter((f) => f.key === 'quality')
    .flatMap((f) => f.values ?? []).filter((v) => v.value === 'violation').reduce((n, v) => n + v.count, 0);
  expect(count).toBe(sum);
});

test('picking a data quality value turns on the data issues layer', async ({ page, errors: _ }) => {
  await openApp(page);
  const toggle = page.locator('#qa-toggle');
  await expect(toggle).not.toBeChecked();
  const block = page.locator('#facets [data-facet="quality"]');
  await block.locator('.terms label').first().click();
  await expect(page).toHaveURL(/[#&]qa=1/);
  await expect(toggle).toBeChecked();
  // It can still be switched off while the filter stays.
  await page.locator('#layers-btn').click();
  await toggle.uncheck();
  await expect(page).not.toHaveURL(/[#&]qa=1/);
  await expect(block.locator('.terms input:checked')).toHaveCount(1);
});

test('Full describe opens TripleTrail\'s describe page by default', async ({ page, errors: _ }) => {
  // Without ATLAS_DESCRIBE_URL (the test stack) the link goes to /tt/{env}/describe.
  await openApp(page, 'q=Bettembourg-Voyageurs&side=results');
  await page.locator('#results .result-row button').filter({ hasText: 'Bettembourg-Voyageurs' }).first().click();
  const detail = page.locator('#detail');
  await expect(detail.locator('h2')).toHaveText('Bettembourg-Voyageurs');
  const link = detail.getByRole('link', { name: /Full describe/ }).first();
  await expect(link).toHaveAttribute('href', /\/tt\/prod\/describe\?iri=/);
  const r = await page.request.get((await link.getAttribute('href'))!);
  expect(r.status()).toBe(200);
});

test('Full describe links follow the selected feature and the Describe breadcrumb', async ({ page, errors: _ }) => {
  await page.route('**/api/envs', async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as Record<string, unknown>[];
    await route.fulfill({ response: res, json: body.map((e) => ({ ...e, describe_url: 'https://describe.example/describe?uri={iri}&env={env}' })) });
  });
  // Describe goes live to ERA: answer it here, with a link to an IRI that needs encoding.
  const odd = 'http://example.org/x?a=1&b=2#frag';
  await page.route('**/api/describe?*', (route) => {
    const iri = new URL(route.request().url()).searchParams.get('iri')!;
    return route.fulfill({ json: { iri, labels: {}, triples: iri === odd ? [] : [{ s: iri, p: 'http://www.w3.org/2000/01/rdf-schema#seeAlso', o: { type: 'uri', value: odd } }] } });
  });
  await openApp(page, 'q=Bettembourg-Voyageurs&side=results');
  await page.locator('#results .result-row button').filter({ hasText: 'Bettembourg-Voyageurs' }).first().click();
  const detail = page.locator('#detail');
  await expect(detail.locator('h2')).toHaveText('Bettembourg-Voyageurs');
  const iri = await detail.locator('a.iri').getAttribute('href');
  const link = detail.getByRole('link', { name: /Full describe/ });
  await expect(link).toHaveAttribute('href', `https://describe.example/describe?uri=${encodeURIComponent(iri!)}&env=prod`);
  await expect(link).toHaveAttribute('target', '_blank');
  await expect(link).toHaveAttribute('rel', 'noopener');

  // The Describe tab links the IRI at the end of the breadcrumb.
  await detail.getByRole('button', { name: 'Describe', exact: true }).click();
  await expect(link).toHaveAttribute('href', `https://describe.example/describe?uri=${encodeURIComponent(iri!)}&env=prod`);
  await detail.locator('.describe-table .iri-btn').first().click();
  await expect(detail.locator('.crumb.current')).toHaveAttribute('title', odd);
  await expect(link).toHaveAttribute('href', 'https://describe.example/describe?uri=http%3A%2F%2Fexample.org%2Fx%3Fa%3D1%26b%3D2%23frag&env=prod');
});

/** The map view in the link: [zoom, lat, lng]. */
const mapView = (url: string) => (new URL(url).hash.match(/[#&]map=([^&]+)/)?.[1] ?? '').split('/').map(Number);

test('a search zooms the map to the extent of what it found', async ({ page, errors: _ }) => {
  await openApp(page, 'map=4/50/10');
  const extent = page.waitForResponse((r) => r.url().includes('/tiles/features') && r.url().includes('limit=0') && r.url().includes('q=Bettembourg'));
  await page.locator('#q').fill('Bettembourg');
  await extent;
  await expect.poll(() => mapView(page.url())[0]).toBeGreaterThan(9);
  const [, lat, lng] = mapView(page.url());
  expect(lat).toBeCloseTo(49.5, 0);
  expect(lng).toBeCloseTo(6.1, 0);
});

/** Answers the extent of a search as if `elsewhere`, and nothing or something of the other classes, had matched. */
async function extents(page: Page, others: number[] | null, elsewhere: number[]) {
  await page.route((u) => u.pathname.endsWith('/tiles/features') && u.searchParams.get('limit') === '0' && u.searchParams.has('q'), (route) => {
    const p = new URL(route.request().url()).searchParams.getAll('collection');
    const [w, s, e, n] = elsewhere;
    const both = others && [Math.min(w, others[0]), Math.min(s, others[1]), Math.max(e, others[2]), Math.max(n, others[3])];
    const bbox = !p.includes('primary-location') ? others : p.length === 1 || !others ? elsewhere : both;
    return route.fulfill({ json: { total: bbox ? 1 : 0, bbox, limit: 0, offset: 0, features: [] } });
  });
}
const PARIS = [2.35, 48.87, 2.37, 48.89], SOMALIA = [48.87, 2.35, 48.89, 2.37];

test('a search goes to the station, not to its primary location written the wrong way round', async ({ page, errors: _ }) => {
  await extents(page, PARIS, SOMALIA);
  await openApp(page, 'map=6/49.7/6.1');
  await page.locator('#q').fill('Paris');
  await expect.poll(() => mapView(page.url())[1]).toBeCloseTo(48.88, 1);
  expect(mapView(page.url())[2]).toBeCloseTo(2.36, 1);
  // the button goes to the same place
  const there = mapView(page.url());
  await page.evaluate(() => { location.hash = location.hash.replace(/map=[^&]+/, 'map=6/49.7/6.1'); });
  await expect.poll(() => mapView(page.url())[0]).toBe(6);
  await page.getByRole('button', { name: 'Zoom to results' }).click();
  await expect.poll(() => mapView(page.url())).toEqual(there);
});

test('a search that only primary locations match goes to where RINF puts them', async ({ page, errors: _ }) => {
  await extents(page, null, SOMALIA);
  await openApp(page, 'map=6/49.7/6.1');
  await page.locator('#q').fill('FR00056');
  await expect.poll(() => mapView(page.url())[1]).toBeCloseTo(2.36, 1);
  expect(mapView(page.url())[2]).toBeCloseTo(48.88, 1);
});

test('a search in the class Primary Location goes to its matches', async ({ page, errors: _ }) => {
  await extents(page, PARIS, SOMALIA);
  await openApp(page, 'c=primary-location&map=6/49.7/6.1');
  await page.locator('#q').fill('Paris');
  await expect.poll(() => mapView(page.url())[1]).toBeCloseTo(2.36, 1);
});

test('a search without located matches leaves the map where it is', async ({ page, errors: _ }) => {
  await openApp(page, 'map=6/49.7/6.1');
  const extent = page.waitForResponse((r) => r.url().includes('/tiles/features') && r.url().includes('limit=0'));
  await page.locator('#q').fill('qqxxzz-nothing');
  await extent;
  await expect.poll(() => resultCount(page)).toBe(0);
  expect(mapView(page.url())).toEqual([6, 49.7, 6.1]);
});

test('a link with a search keeps its own map view', async ({ page, errors: _ }) => {
  await openApp(page, 'q=Bettembourg&map=6/49.7/6.1');
  await page.waitForTimeout(1500);
  expect(mapView(page.url())).toEqual([6, 49.7, 6.1]);
});

test('a search sends a few map tiles at a time and drops the tiles of a search left behind', async ({ page, errors: _ }) => {
  // Slow tiles, as TripleTrail answers a search-filtered tile on a large network (#150).
  await page.route(/\/tt\/prod\/tiles\/all\//, async (route) => {
    await new Promise((r) => setTimeout(r, 1000));
    await route.continue().catch(() => { /* dropped by the app meanwhile */ });
  });
  // Tiles in flight as the page sees them (an aborted fetch settles at once, its request event later).
  await page.addInitScript(() => {
    const w = window as unknown as { tilesInFlight: number; tilesMost: number };
    w.tilesInFlight = 0; w.tilesMost = 0;
    const orig = window.fetch;
    window.fetch = (input, init) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (!url.includes('/tiles/all/')) return orig(input, init);
      w.tilesMost = Math.max(w.tilesMost, ++w.tilesInFlight);
      let open = true;
      const settle = () => { if (open) { open = false; w.tilesInFlight--; } };
      init?.signal?.addEventListener('abort', settle);
      const p = orig(input, init).then((res) => {
        const body = res.arrayBuffer.bind(res);
        res.arrayBuffer = () => body().finally(settle);
        if (!res.ok) settle();
        return res;
      }, (e) => { settle(); throw e; });
      return p;
    };
  });
  const started: string[] = [];
  page.on('request', (r) => { if (r.url().includes('/tt/prod/tiles/all/')) started.push(r.url()); });
  const tilesOf = (q: string) => started.filter((u) => u.includes(`q=${q}`)).length;

  await openApp(page, 'q=Bettembourg&map=6/49.7/6.1');
  await expect.poll(() => tilesOf('Bettembourg')).toBeGreaterThan(0);
  await page.locator('#q').fill('Luxembourg');
  await expect.poll(() => tilesOf('Luxembourg'), { timeout: 15_000 }).toBeGreaterThan(0);
  const old = tilesOf('Bettembourg');
  await expect.poll(() => tilesOf('Luxembourg'), { timeout: 15_000 }).toBeGreaterThan(3);
  // No tile of the search left behind starts once the new one is on the map.
  expect(tilesOf('Bettembourg')).toBe(old);
  expect(await page.evaluate(() => (window as unknown as { tilesMost: number }).tilesMost)).toBeLessThanOrEqual(3);
});

test('tiles still loading when the search changes are asked again with the new search', async ({ page, errors: _ }) => {
  // slow tiles, so the first ones are still loading when a class is picked
  await page.route(/\/tt\/prod\/tiles\/all\//, async (route) => {
    await new Promise((r) => setTimeout(r, 1500));
    await route.continue().catch(() => { /* aborted meanwhile */ });
  });
  const asked: string[] = [];
  page.on('request', (r) => { if (r.url().includes('/tt/prod/tiles/all/')) asked.push(r.url()); });
  const zxy = (u: string) => u.match(/\/tiles\/all\/(\d+\/\d+\/\d+)/)![1];
  const query = (u: string) => u.slice(u.indexOf('?'));

  await openApp(page, 'c=running-track&map=6/49.7/6.1');
  await expect.poll(() => asked.length).toBeGreaterThan(0);
  const first = query(asked[0]);
  // a search in the link: only the tile URL changes (no zoom to the results, no new layers)
  await page.evaluate(() => { location.hash = `${location.hash.replace(/^#/, '')}&q=Luxembourg`; });
  await expect.poll(() => asked.some((u) => u.includes('q=Luxembourg'))).toBe(true);
  // every tile asked with the first filters is asked with the new ones too (none is left
  // with the old answer, or with none)
  const old = new Set(asked.filter((u) => query(u) === first).map(zxy));
  await expect.poll(() => {
    const again = new Set(asked.filter((u) => query(u) !== first).map(zxy));
    return [...old].filter((t) => !again.has(t));
  }, { timeout: 20_000 }).toEqual([]);
});

// A filter on a class that isn't ticked has no effect: the app says so and offers the one that has (#293).
const SPEED = 'running-track/maximumPermittedSpeed';
test('a track filter with only sections ticked says so, and one click applies it to the sections', async ({ page, errors: _ }) => {
  await openApp(page, 'c=section-of-line&f=maximumPermittedSpeed:130..');
  const fast = await resultCount(page);
  await page.goto('about:blank');
  await openApp(page, `c=section-of-line&f=${SPEED}:130..`);
  const all = await resultCount(page);
  expect(fast).toBeLessThan(all);
  await expect(page.locator('#chips .chip-idle')).toContainText('not applied');
  const note = page.locator('#chip-notes .reach-note');
  await expect(note).toContainText('does not apply to the ticked classes');
  const apply = note.getByRole('button', { name: 'Apply to Section Of Line' });
  await apply.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => resultCount(page)).toBe(fast);
  await expect(note).toHaveCount(0);
  await expect(page.locator('#chips .chip-idle')).toHaveCount(0);
  await expect(page).toHaveURL(/f=maximumPermittedSpeed:130\.\.(&|$)/);
  await page.goBack();
  await expect.poll(() => resultCount(page)).toBe(all);
  await expect(note).toBeVisible();
});

test('a class filter with no class ticked says that it narrows its own class only', async ({ page, errors: _ }) => {
  await openApp(page, `f=${SPEED}:130..`);
  await expect(page.locator('#chips .chip-idle')).toContainText('this class only');
  const note = page.locator('#chip-notes .reach-note');
  await expect(note).toContainText('narrows Running track only');
  await note.getByRole('button', { name: 'Show Running track only' }).click();
  await expect(classBox(page, 'running-track')).toBeChecked();
  await expect(note).toHaveCount(0);
});

test('a range with its minimum above its maximum is not applied and says so', async ({ page, errors: _ }) => {
  await openApp(page, `c=running-track&f=${SPEED}:100..`);
  const before = await resultCount(page);
  await page.locator('#class-list li:has(input[data-class="running-track"]) button[aria-expanded]').first().click();
  const facet = page.locator(`.facet[data-facet="${SPEED}"]`);
  const max = facet.getByLabel('Maximum permitted speed maximum');
  await max.fill('50');
  await max.blur();
  await expect(facet.getByRole('alert')).toContainText('The minimum is above the maximum');
  await expect(max).toHaveValue('50');
  await expect(max).toHaveAttribute('aria-invalid', 'true');
  await expect(page).toHaveURL(/maximumPermittedSpeed:100\.\.(&|$)/);
  expect(await resultCount(page)).toBe(before);
  await max.fill('120');
  await max.blur();
  await expect(facet.getByRole('alert')).toBeHidden();
  await expect(page).toHaveURL(/maximumPermittedSpeed:100\.\.120/);
});

test('a search that finds nothing says what it covers', async ({ page, errors: _ }) => {
  await openApp(page, 'q=Channel%20Tunnel&side=results');
  const none = page.locator('#results-none');
  await expect(none).toContainText('Nothing matches “Channel Tunnel”.');
  await expect(none).toContainText('in the local language, such as “Bruxelles-Midi”');
  await expect(none.getByRole('button', { name: /Remove the filters/ })).toHaveCount(0);
  await expect(none.getByRole('button', { name: 'Also look at what is not valid today' })).toBeVisible();
});

test('filters that leave nothing go in one click, and the search text stays', async ({ page, errors: _ }) => {
  await openApp(page, 'q=Luxembourg&side=results');
  const all = await resultCount(page);
  expect(all).toBeGreaterThan(0);
  await page.goto('about:blank');
  await openApp(page, 'c=kilometric-post&q=Luxembourg&v=1&map=12/40/-3&side=results');
  await expect(page.locator('#result-count')).toHaveText('0');
  await page.getByRole('button', { name: 'Remove the filters and keep the search' }).click();
  await expect.poll(() => resultCount(page)).toBe(all);
  await expect(page.locator('#q')).toHaveValue('Luxembourg');
  await expect(page.locator('#results-none')).toBeEmpty();
});
