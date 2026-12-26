import { expect, test } from './fixtures';

// After a start with other shapes TripleTrail makes its indexes first (rinf-atlas#328): the api has no
// class counts yet and TripleTrail answers 503. The app opens all the same, says so, and fills in later.
test('the app opens while the data is being prepared, and fills in by itself', async ({ page }) => {
  let ready = false;
  const failed = new Set<string>();
  const loaded = new Set<string>();
  await page.route('**/api/meta?*', async (route) => {
    const r = await route.fetch();
    const m = await r.json();
    if (!ready) for (const c of m.classes) c.count = null;
    await route.fulfill({ response: r, json: m });
  });
  await page.route('**/tt/*/tiles/**', async (route) => {
    const tile = /\/tiles\/all\/(\d+\/\d+\/\d+)/.exec(route.request().url())?.[1];
    if (tile) (ready ? loaded : failed).add(tile);
    if (!ready) return route.fulfill({ status: 503, body: 'the indexes are being built' });
    return route.continue();
  });
  await page.goto('/#env=prod&side=results');

  const text = 'The data is still being prepared.';
  await expect(page.locator('#map-msg')).toContainText(text);
  await expect(page.locator('#results')).toContainText(text);
  await expect(page.locator('#result-count')).not.toHaveText(/\d/);
  const counts = page.locator('#class-list .count');
  expect(await counts.count()).toBeGreaterThan(0);
  expect((await counts.allTextContents()).join('')).toBe(''); // unknown, not 0

  await expect.poll(() => failed.size).toBeGreaterThan(0);
  ready = true;
  await expect(page.locator('#map-msg')).toBeHidden({ timeout: 20_000 });
  await expect(page.locator('#result-count')).toHaveText(/[1-9]/);
  await expect(page.locator('#results .result').first()).toBeVisible();
  await expect(counts.first()).toHaveText(/\d/);
  // every tile that failed is asked again, without a move of the map
  await expect.poll(() => [...failed].filter((t) => !loaded.has(t))).toEqual([]);
});
