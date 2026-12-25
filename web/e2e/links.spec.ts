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
