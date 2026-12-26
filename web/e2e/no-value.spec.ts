import type { Request } from '@playwright/test';
import { expect, openApp, resultCount, test } from './fixtures';

// "Not given in RINF" as a value of a filter (rinf-atlas#352).

const IM = 'infrastructureManager';
const counts = (r: Request) => new URL(r.url()).pathname.endsWith('/tiles/features') && new URL(r.url()).searchParams.has(`${IM}.missing`);

test('the manager filter offers the elements without a manager, next to a manager', async ({ page, errors: _ }) => {
  // every element of the sample names its manager: TripleTrail's answer gets 12 without one
  await page.route((u) => u.pathname.endsWith('/tiles/features') && u.searchParams.has(`${IM}.missing`) && !u.searchParams.has(IM),
    async (route) => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...await r.json(), total: 12 } }); });
  await openApp(page);
  const facet = page.locator(`section.facet[data-facet="${IM}"]`);
  const none = facet.locator('.term-nodata');
  await expect(none).toContainText('Not given in RINF');
  await expect(none.locator('.count')).toHaveText('12');
  const first = facet.locator('.terms li').first();
  await expect(facet.locator('.terms li').last()).toHaveClass('term-nodata');
  await first.locator('input').check();
  const both = page.waitForRequest((r) => counts(r) && !!new URL(r.url()).searchParams.get(IM));
  await none.locator('input').check();
  expect(new URL((await both).url()).searchParams.get(`${IM}.missing`)).toBe('true');
  await expect(page.locator('#chips')).toContainText('Infrastructure manager: Not given in RINF');
  await expect.poll(() => decodeURIComponent(page.url())).toMatch(/infrastructureManager:[^;&]+,__nodata__/);
  await page.getByRole('button', { name: 'Remove Infrastructure manager: Not given in RINF' }).click();
  await expect(none.locator('input')).not.toBeChecked();
  await expect(first.locator('input')).toBeChecked();
});

test('a link can ask for the elements without a value of any terms filter', async ({ page, errors: _ }) => {
  const of = async (values: string) => {
    await page.goto('about:blank');
    await openApp(page, `c=operational-point&f=operational-point/opType:${values}`);
    return resultCount(page);
  };
  const station = await of('erac:op-types/10');
  const none = await of('__nodata__');
  expect(none).toBeGreaterThan(0);
  expect(await of('erac:op-types/10,__nodata__')).toBe(station + none);
  await expect(page.locator('#chips')).toContainText('Not given in RINF');
  // the same selection in the OGC API
  await page.getByRole('tab', { name: 'Results' }).click();
  await page.getByRole('button', { name: 'Open in GIS' }).click();
  const url = await page.getByLabel('GeoJSON of this class').inputValue();
  expect(new URL(url).searchParams.get('filter')).toMatch(/\(opType = '[^']+' OR opType IS NULL\)/);
  const items = await (await page.request.get(`${url}&limit=100`)).json();
  expect(items.features.length).toBe(station + none);
});

test('a filter on a manager says what it leaves out, and includes it in one step', async ({ page, errors: _ }) => {
  const without = (u: URL) => u.pathname.endsWith('/tiles/facets') && u.searchParams.has(`${IM}.missing`) && !u.searchParams.has(IM);
  // every element of the sample names its manager: TripleTrail's answer gets some without one
  await page.route(without, async (route) => {
    const graphs = new URL(route.request().url()).searchParams.getAll('graph');
    expect(graphs).toEqual(['http://data.europa.eu/949/graph/0082']);
    const r = await route.fetch();
    const json = await r.json();
    for (const c of json.collections) if (c.collection === 'operational-point') c.features = 1323;
    await route.fulfill({ response: r, json });
  });
  // Right after a start TripleTrail does not know the manager's datasets yet: the note comes when it does.
  let asked = 0;
  await page.route((u) => u.pathname === '/api/manager-datasets', (route) => (asked++ ? route.continue()
    : route.fulfill({ status: 503, json: { detail: 'TripleTrail does not answer yet' } })));
  await openApp(page, `f=${IM}:era:body/organisation/organisationRole/0082_IM`);
  const note = page.locator('#chip-notes [data-gap]');
  await expect(note).toContainText('elements in this manager’s dataset for which RINF gives no infrastructure manager. Operational Point: 1,323', { timeout: 15_000 });
  await expect(page.locator(`section.facet[data-facet="${IM}"] [data-gap]`)).toBeVisible();
  await note.getByRole('button', { name: 'Include them' }).click();
  await expect(page.locator('#chips')).toContainText('Infrastructure manager: Not given in RINF');
  await expect(page.locator('#chips')).toContainText('Dataset: ');
  await expect(page.locator('[data-gap]')).toHaveCount(0);
  await expect.poll(() => decodeURIComponent(page.url())).toMatch(/&ds=/);
});

test('counts that arrive later leave the focus where it is', async ({ page, errors: _ }) => {
  let go = () => {};
  const wait = new Promise<void>((r) => { go = r; });
  await page.route((u) => u.pathname.endsWith('/tiles/features') && u.searchParams.has(`${IM}.missing`),
    async (route) => { await wait; const r = await route.fetch(); await route.fulfill({ response: r, json: { ...await r.json(), total: 12 } }); });
  await openApp(page);
  const facet = page.locator(`section.facet[data-facet="${IM}"]`);
  const first = facet.locator('.terms input').first();
  await first.focus();
  go();
  await expect(facet.locator('.term-nodata')).toBeVisible();
  await expect(first).toBeFocused();
});
