// The results list while a new search is on its way, and after it failed (rinf-atlas#390).
import type { Page } from '@playwright/test';
import { expect, openApp, resultCount, test } from './fixtures';

const SLOW = 'Rodange';
/** Holds back the answers to the search for Rodange until the function that it returns is called. */
async function hold(page: Page) {
  let answer = () => {};
  const held = new Promise<void>((done) => { answer = done; });
  await page.route((u) => u.pathname.endsWith('/tiles/features') && u.searchParams.get('q') === SLOW,
    async (route) => { await held; await route.continue().catch(() => {}); });
  return answer;
}
const parts = (page: Page) => ({
  list: page.locator('#results'), count: page.locator('#result-count'), wait: page.locator('#results-wait'),
  said: page.locator('#results-wait-said'), more: page.locator('#results-more'),
});

test('an old list does not read as the answer to a new search', async ({ page, errors: _ }) => {
  await openApp(page, 'env=prod&side=results');
  const { list, count, wait, said, more } = parts(page);
  const before = await resultCount(page);
  await expect(more).toBeEnabled();
  const answer = await hold(page);
  await page.locator('#q').fill(SLOW);
  await expect(wait).toBeVisible();
  await expect(wait).toHaveText('Searching…');
  await expect(said).toHaveText('Searching…');
  for (const el of [list, count]) {
    await expect(el).toHaveAttribute('aria-busy', 'true');
    await expect(el).toHaveCSS('opacity', '0.45');
  }
  await expect(more).toBeDisabled();
  await page.locator('#export-open').click();
  await expect(page.locator('.export-sum')).toHaveText('All elements that match the current filters.');
  await page.keyboard.press('Escape');

  answer();
  await expect(wait).toBeHidden();
  await expect(list).toHaveAttribute('aria-busy', 'false');
  await expect(count).toHaveCSS('opacity', '1');
  await expect(list.locator('.result').first()).toContainText(SLOW);
  expect(await resultCount(page)).toBeLessThan(before);
  await expect(said).toBeEmpty(); // the number of results is said with the search
  await expect(page.locator('#results-said')).toContainText(`for “${SLOW}”`);
});

test('a phone dims the count in the closed sheet too', async ({ page, errors: _ }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openApp(page, 'env=prod&side=results');
  const { count } = parts(page);
  const answer = await hold(page);
  await page.locator('#q').fill(SLOW);
  await expect(count).toBeInViewport();
  await expect(count).toHaveCSS('opacity', '0.45');
  answer();
  await expect(count).toHaveCSS('opacity', '1');
});

test('while TripleTrail prepares its indexes a new search says so', async ({ page, errors: _ }) => {
  await page.route('**/api/meta?*', async (route) => {
    const r = await route.fetch();
    const m = await r.json();
    for (const c of m.classes) c.count = null;
    await route.fulfill({ response: r, json: m });
  });
  await openApp(page, 'env=prod&side=results');
  await hold(page);
  await page.locator('#q').fill(SLOW);
  await expect(parts(page).wait).toContainText('The data is still being prepared.');
});

test('a quick answer changes the list at once, without a sign of waiting', async ({ page, errors: _ }) => {
  await openApp(page, 'env=prod&side=results');
  // Answered from the test after 200 ms on the page's clock, which only the test moves: a slow
  // machine is no slow answer.
  let asked = false;
  let answer = () => {};
  const held = new Promise<void>((done) => { answer = done; });
  const body = await (await page.request.get(`/tt/prod/tiles/features?collection=operational-point&q=${SLOW}&limit=50`)).text();
  await page.route((u) => u.pathname.endsWith('/tiles/features') && u.searchParams.get('q') === SLOW,
    async (route) => {
      asked ||= route.request().url().includes('limit=50'); // the list, not the extent for the map
      await held;
      await route.fulfill({ contentType: 'application/json', body });
    });
  await page.clock.install();
  await page.clock.pauseAt(Date.now() + 1000);
  await page.evaluate(() => {
    const w = window as unknown as { signs: string[] };
    w.signs = [];
    const pane = document.getElementById('pane-results')!;
    new MutationObserver((all) => { for (const m of all) w.signs.push(`${(m.target as Element).id} ${m.attributeName}`); })
      .observe(pane, { subtree: true, attributes: true, attributeFilter: ['aria-busy', 'disabled'] });
  });
  await page.locator('#q').fill(SLOW);
  await expect(async () => {
    if (!asked) await page.clock.runFor(50); // the search waits for the end of the typing
    expect(asked).toBe(true);
  }).toPass({ intervals: [100] });
  await page.clock.runFor(200);
  answer();
  await expect(page.locator('#results .result').first()).toContainText(SLOW);
  await page.clock.runFor(1000);
  expect(await page.evaluate(() => (window as unknown as { signs: string[] }).signs)).toEqual([]);
});

test('a failed search leaves no old count and no next page', async ({ page, errors: _ }) => {
  await openApp(page, 'env=prod&side=results');
  const { list, count, wait, said, more } = parts(page);
  await expect(more).toBeVisible();
  await page.route((u) => u.pathname.endsWith('/tiles/features') && u.searchParams.get('q') === SLOW,
    (route) => route.fulfill({ status: 503, body: 'no answer' }));
  await page.locator('#q').fill(SLOW);
  await expect(list).toContainText('Search failed');
  await expect(list.locator('.result')).toHaveCount(0);
  await expect(count).toBeEmpty();
  await expect(more).toBeHidden();
  await expect(wait).toBeHidden();
  await expect(said).toContainText('Search failed'); // also when the answer comes before "Searching…"
  await page.locator('#q').fill('Luxembourg');
  await expect(list.locator('.result').first()).toBeVisible();
  await expect(count).toHaveText(/\d/);
});

test('a next page that fails leaves the list, and can be asked for again', async ({ page, errors: _ }) => {
  await openApp(page, 'env=prod&side=results');
  const { list, count, said, more } = parts(page);
  const failure = page.locator('#results-more-failed');
  await expect(list.locator('.result')).toHaveCount(50);
  const before = (await count.textContent())!;
  let asked = 0;
  await page.route((u) => u.pathname.endsWith('/tiles/features') && u.searchParams.get('offset') === '50',
    (route) => (asked++ ? route.continue() : route.fulfill({ status: 503, body: 'no answer' })));
  await more.click();
  await expect(failure).toContainText('Loading more failed');
  await expect(said).toContainText('Loading more failed');
  await expect(list.locator('.result')).toHaveCount(50);
  await expect(count).toHaveText(before);
  await expect(more).toBeEnabled();
  await more.click();
  await expect.poll(() => list.locator('.result').count()).toBeGreaterThan(50);
  await expect(failure).toBeHidden();
  await expect(said).toBeEmpty();
  await expect(count).toHaveText(before);
});
