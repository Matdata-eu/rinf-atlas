import { classBox, expect, openApp, resultCount, test } from './fixtures';
import type { Page } from '@playwright/test';

// Links with values that do not exist (docs/urls.md): dropped, and the rest of the link applies.

const INITIAL = '3.6/50.5/10';
const param = (page: Page, key: string) => new URLSearchParams(new URL(page.url()).hash.slice(1)).get(key);
/** TripleTrail refuses a request that names an unknown class; none may be sent, for the map's tiles neither. */
function requests(page: Page) {
  const seen = { refused: [] as string[], tiles: 0 };
  page.on('response', (r) => {
    if (r.url().includes('/tiles/') && r.status() >= 400) seen.refused.push(`${r.status()} ${r.url()}`);
    if (r.url().includes('/tiles/all/')) seen.tiles++;
  });
  return seen;
}
async function expectNoneRefused(seen: ReturnType<typeof requests>) {
  await expect.poll(() => seen.tiles).toBeGreaterThan(0);
  expect(seen.refused).toEqual([]);
}
/** Puts a hash in the address bar as somebody pasting a link over the current one. */
const paste = (page: Page, hash: string) => page.evaluate((h) => { location.hash = h; }, hash);

for (const map of ['99/200/500', '8/91/6', '8/49.6/181', '-1/49.6/6.1', '23/49.6/6.1', '8/49.6', 'abc/def/ghi']) {
  test(`a map position that does not exist opens the initial view: ${map}`, async ({ page, errors: _ }) => {
    await openApp(page, `map=${map}&c=tunnel`);
    await expect(page.locator('#env-select option')).not.toHaveCount(0);
    await expect(classBox(page, 'tunnel')).toBeChecked();
    await expect.poll(() => param(page, 'map')).toBe(INITIAL);
  });
}

test('a map position that does not exist opens the initial view on Back and Forward too', async ({ page, errors: _ }) => {
  await openApp(page, 'map=8/49.6/6.1');
  await paste(page, 'env=prod&map=99/200/500');
  await expect.poll(() => param(page, 'map')).toBe(INITIAL);
  await page.goBack();
  await expect.poll(() => param(page, 'map')).toBe('8/49.6/6.1');
  // An entry with the broken position itself, as an older version of the app left them.
  await page.evaluate(() => {
    history.replaceState(null, '', '#env=prod&map=99/200/500');
    history.pushState(null, '', '#env=prod&map=8/49.6/6.1');
  });
  await page.goBack();
  await expect.poll(() => param(page, 'map')).toBe(INITIAL);
  await page.goForward();
  await expect.poll(() => param(page, 'map')).toBe('8/49.6/6.1');
});

test('unknown classes are dropped from a link, the known one stays', async ({ page, errors: _ }) => {
  const seen = requests(page);
  await openApp(page, 'c=tunnel');
  const tunnels = await resultCount(page);
  await page.goto('about:blank');
  await openApp(page, 'c=siding-track,tunnel&az=siding-track,tunnel&f=siding-track/gauge:1435;country:cty:LUX,cty:BEL');
  await expect(classBox(page, 'tunnel')).toBeChecked();
  await expect(page.locator('#chips')).not.toContainText('siding-track');
  expect(await resultCount(page)).toBeLessThanOrEqual(tunnels);
  await expect.poll(() => param(page, 'c')).toBe('tunnel');
  expect(param(page, 'az')).toBe('tunnel');
  expect(param(page, 'f')).toBe('country:cty:LUX,cty:BEL');
  await expect(page.locator('#results .error')).toHaveCount(0);
  await expectNoneRefused(seen);
});

test('a link with only unknown classes opens as if it named none', async ({ page, errors: _ }) => {
  const seen = requests(page);
  await openApp(page);
  const all = await resultCount(page);
  await page.goto('about:blank');
  await openApp(page, 'c=siding-track&az=siding-track&f=siding-track/gauge:1435');
  expect(await resultCount(page)).toBe(all);
  await expect.poll(() => ['c', 'az', 'f'].map((k) => param(page, k))).toEqual([null, null, null]);
  await expectNoneRefused(seen);
});

test('unknown classes are dropped from a link pasted over the current one', async ({ page, errors: _ }) => {
  const seen = requests(page);
  await openApp(page);
  await paste(page, 'env=prod&map=8/49.6/6.1&c=siding-track,tunnel');
  await expect(classBox(page, 'tunnel')).toBeChecked();
  await expect.poll(() => param(page, 'c')).toBe('tunnel');
  // Dropped again when the state itself does not change.
  await paste(page, 'env=prod&map=8/49.6/6.1&c=tunnel,nonsense');
  await expect.poll(() => param(page, 'c')).toBe('tunnel');
  await expectNoneRefused(seen);
});

test('classes that become known late are still checked, without an extra step for Back', async ({ page, errors: _ }) => {
  const seen = requests(page);
  await page.route('**/api/meta?*', async (route) => {
    await new Promise((done) => setTimeout(done, 1500));
    await route.continue();
  });
  await page.goto('about:blank');
  const before = await page.evaluate(() => history.length);
  await openApp(page, 'map=8/49.6/6.1&c=siding-track,tunnel');
  await expect.poll(() => param(page, 'c')).toBe('tunnel');
  expect(await page.evaluate(() => history.length)).toBe(before + 1);
  await expectNoneRefused(seen);
});

test('a link that is valid stays as it is', async ({ page, errors: _ }) => {
  const seen = requests(page);
  const hash = 'env=prod&map=8/49.6/6.1&c=running-track,tunnel&f=country:cty:LUX;running-track/maximumPermittedSpeed:100..&az=tunnel';
  await openApp(page, hash);
  await expectNoneRefused(seen);
  await page.waitForTimeout(300); // the address is written a moment after a change
  expect(new URL(page.url()).hash).toBe(`#${hash}`);
});

// The forms from before the scheme of docs/urls.md ("Older links"): read as before, and rewritten.
test('links in the older forms open as before, and the address bar gets the new form', async ({ page, errors: _ }) => {
  const [line] = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json() as { line: string; sections: number }[];
  const country = 'http://publications.europa.eu/resource/authority/country/LUX';
  const lux = await (await page.request.get(`/tt/prod/tiles/features?collection=section-of-line&country=${country}&limit=1`)).json();
  const { iri } = lux.features[0];
  expect(iri).toMatch(/^http:\/\/data\.europa\.eu\/949\//);
  const enc = (v: unknown) => encodeURIComponent(typeof v === 'string' ? v : JSON.stringify(v));

  // filters and the line as JSON, whole addresses, lists separated by spaces, a map with fixed decimals
  await openApp(page, 'env=prod&map=8.00/49.60000/6.10000&c=section-of-line'
    + `&f=${enc({ country: [country], 'section-of-line/lengthOfSectionOfLine': { min: 0 } })}`
    + `&ds=${enc('http://data.europa.eu/949/graph/0082')}+${enc('http://data.europa.eu/949/graph/0088')}`
    + `&sel=${enc(iri)}&col=running-track/maximumPermittedSpeed&colh=bin:0+bin:1`
    + `&lp=${enc({ mode: 'line', line: line.line })}`);
  await expect(page.locator('#chips')).toContainText('Country: ');
  // the filters count: every section of the sample that states a length
  const wanted = await (await page.request.get(`/tt/prod/tiles/features?collection=section-of-line&country=${country}&lengthOfSectionOfLine.min=0&limit=1`)).json();
  expect(wanted.total).toBeGreaterThan(0);
  await expect.poll(() => resultCount(page)).toBe(wanted.total);
  await expect(page.locator('#detail')).toContainText(iri);
  await expect(page.locator('#profile .profile-summary')).toContainText(`${line.sections} section`);
  await expect.poll(() => param(page, 'map')).toBe('8/49.6/6.1');
  expect(param(page, 'f')).toBe('country:cty:LUX;section-of-line/lengthOfSectionOfLine:0..');
  expect(param(page, 'ds')).toBe('era:graph/0082,era:graph/0088');
  expect(param(page, 'sel')).toBe(iri.replace('http://data.europa.eu/949/', 'era:'));
  expect(param(page, 'colh')).toBe('bin:0,bin:1');
  expect(param(page, 'lp')).toMatch(/^line,/);

  // the vehicle check was a tab of the side panel
  await page.goto('about:blank');
  await openApp(page, 'env=prod&side=vehicle');
  await expect(page.locator('#vehicle-panel')).toBeVisible();
  await expect.poll(() => param(page, 'vp')).toBe('1');
  expect(param(page, 'side')).toBeNull();
});

// A link that is opened wins from what was still waiting (#330).
test('a link opened right after typing a search keeps its own search, also after a reload', async ({ page, errors: _ }) => {
  await openApp(page, 'c=tunnel');
  await page.locator('#q').pressSequentially('typed');
  await paste(page, 'env=prod&c=siding&q=linked');
  await expect(page.locator('#q')).toHaveValue('linked');
  await expect(classBox(page, 'siding')).toBeChecked();
  await page.waitForTimeout(600); // the typed text was due after 350 ms, and the address bar 150 ms later
  await expect(page.locator('#q')).toHaveValue('linked');
  expect(param(page, 'q')).toBe('linked');
  await page.reload();
  await expect(classBox(page, 'siding')).toBeChecked();
  await expect(page.locator('#q')).toHaveValue('linked');
});

test('a link opened right after a filter was set wins from the write to the address bar', async ({ page, errors: _ }) => {
  await openApp(page, 'c=tunnel');
  // in one go, so that the write is overdue when the link comes in
  await page.evaluate(() => {
    document.querySelector<HTMLInputElement>('#class-list input[data-class="section-of-line"]')!.click();
    const start = performance.now();
    while (performance.now() - start < 200);
    location.hash = 'env=prod&c=siding';
  });
  await expect(classBox(page, 'siding')).toBeChecked();
  await expect.poll(() => param(page, 'map')).toBe(INITIAL); // written since
  expect(param(page, 'c')).toBe('siding');
  await page.goBack();
  await expect(classBox(page, 'tunnel')).toBeChecked();
});

test('a link opened while the app is still starting is shown', async ({ page, errors: _ }) => {
  let release = () => {};
  const held = new Promise<void>((r) => { release = r; });
  await page.route('**/api/envs', async (route) => { await held; await route.continue(); });
  await page.goto('/#env=prod&c=tunnel');
  await expect(page.locator('#q')).toBeVisible();
  await paste(page, 'env=prod&c=siding');
  release();
  await expect(classBox(page, 'siding')).toBeChecked();
  await expect(classBox(page, 'tunnel')).not.toBeChecked();
  await expect.poll(() => param(page, 'map')).toBe(INITIAL);
  expect(param(page, 'c')).toBe('siding');
});
