import type { Page } from '@playwright/test';
import { expect, openApp, test } from './fixtures';

/** The zoom levels the map passes through while `act` moves it (the zoom label follows every frame). */
async function zooms(page: Page, act: () => Promise<unknown>): Promise<string[]> {
  const label = page.locator('.zoom-level');
  const before = await label.innerText();
  await label.evaluate((el) => {
    const seen: string[] = [];
    (window as unknown as { seen: string[] }).seen = seen;
    new MutationObserver(() => { if (seen[seen.length - 1] !== el.textContent) seen.push(el.textContent!); }).observe(el, { childList: true, characterData: true, subtree: true });
  });
  await act();
  await expect(label).not.toHaveText(before);
  let last = '';
  await expect.poll(async () => { const now = await label.innerText(); const still = now === last; last = now; return still; }, { intervals: [400] }).toBe(true);
  return page.evaluate(() => (window as unknown as { seen: string[] }).seen);
}
const START = 'map=3.6/52/8';
const openFirst = (page: Page) => page.locator('#results .result-row .result').first().click();

test('the map flies to a result', async ({ page, errors: _ }) => {
  await openApp(page, `${START}&q=Bettembourg-Voyageurs&side=results`);
  expect((await zooms(page, () => openFirst(page))).length).toBeGreaterThan(3);
});

test.describe('with reduced motion', () => {
  test.beforeEach(({ page }) => page.emulateMedia({ reducedMotion: 'reduce' }));

  test('the map jumps to a result, the results, a search and a line', async ({ page, errors: _ }) => {
    // A result first jumps to its point, and then to its geometry once that is read: never more than two steps.
    const jumps = async (act: () => Promise<unknown>) => expect((await zooms(page, act)).length).toBeLessThanOrEqual(2);
    await openApp(page, `${START}&q=Bettembourg-Voyageurs&side=results`);
    await jumps(() => openFirst(page));
    await page.goto('about:blank'); // each link in a fresh app
    await openApp(page, `${START}&c=section-of-line`);
    await jumps(() => page.locator('#zoom-results').click());
    await page.goto('about:blank');
    await openApp(page, START);
    await jumps(() => page.locator('#q').fill('Bettembourg-Voyageurs'));
    await page.goto('about:blank');
    await openApp(page, START);
    const [{ line }] = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
    await page.locator('#profile-btn').click();
    await page.locator('#profile').getByLabel('National line identifier').fill(line);
    await jumps(() => page.locator('#profile').getByLabel('National line identifier').press('Enter'));
  });

  test('panels open without sliding', async ({ page, errors: _ }) => {
    await openApp(page);
    expect(await page.locator('#side').evaluate((el) => getComputedStyle(el).transitionProperty)).toBe('none');
  });
});

test('a change of the setting counts at once', async ({ page, errors: _ }) => {
  await openApp(page, `${START}&q=Bettembourg-Voyageurs&side=results`);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  expect((await zooms(page, () => openFirst(page))).length).toBeLessThanOrEqual(2);
});
