// The main screens with the keyboard alone and with a screen reader (rinf-atlas#291).
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import type { Page } from '@playwright/test';
import { expect, openApp, resultCount, test } from './fixtures';

const SOL = 'c=section-of-line&side=results';

test('the side tabs work with the arrow keys and are one stop', async ({ page, errors: _ }) => {
  await openApp(page);
  const tab = (name: RegExp) => page.locator('#side').getByRole('tab', { name });
  await tab(/Filters/).focus();
  await page.keyboard.press('ArrowRight');
  await expect(tab(/Results/)).toBeFocused();
  await expect(tab(/Results/)).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('tabpanel', { name: /Results/ })).toBeVisible();
  await expect(page.getByRole('tabpanel', { name: 'Filters' })).toBeHidden();
  await page.keyboard.press('Tab'); // on to the panel, not to the other tab
  await expect(page.locator('#export-open')).toBeFocused();
  await tab(/Results/).focus();
  await page.keyboard.press('ArrowRight'); // round to the first
  await expect(tab(/Filters/)).toBeFocused();
});

test('the tabs of the details keep the focus when they open', async ({ page, errors: _ }) => {
  await openApp(page, 'c=tunnel&side=results');
  await page.locator('#results .result').first().click();
  const tab = (name: string) => page.locator('#detail').getByRole('tab', { name });
  await expect(page.locator('#detail .kv')).toBeVisible();
  await tab('Properties').focus();
  await page.keyboard.press('ArrowRight');
  await expect(tab('Describe')).toBeFocused();
  await expect(page.getByRole('tabpanel', { name: 'Describe' })).toBeVisible();
  await page.keyboard.press('Home');
  await expect(tab('Properties')).toBeFocused();
  await expect(page.locator('#detail .kv')).toBeVisible();
});

test('the Datasets dialog takes the focus and gives it back', async ({ page, errors: _ }) => {
  await openApp(page);
  const open = page.locator('#status button');
  await open.focus();
  await page.keyboard.press('Enter');
  const dlg = page.getByRole('dialog', { name: 'Datasets' });
  await expect(dlg.locator('.ds-list')).toBeVisible();
  await expect(dlg.getByRole('button', { name: 'Close' })).toBeFocused();
  const sort = dlg.getByRole('button', { name: 'Country' });
  await sort.focus();
  await page.keyboard.press('Enter'); // sorting makes the table again
  await expect(sort).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(open).toBeFocused();
});

test('the number of results is announced once per search', async ({ page, errors: _ }) => {
  await openApp(page);
  const said = page.locator('#results-said');
  await expect(said).toHaveRole('status');
  await expect(said).toBeEmpty();
  await said.evaluate((el) => {
    const w = window as unknown as { said: string[] };
    w.said = [];
    new MutationObserver(() => w.said.push(el.textContent!)).observe(el, { childList: true });
  });
  await page.locator('#q').fill('Luxembourg');
  await page.keyboard.press('Enter');
  await expect(said).toHaveText(/^\d+ results? for “Luxembourg”$/);
  await page.locator('#limit-view').check(); // the same search again
  await expect.poll(() => resultCount(page)).toBeGreaterThan(0);
  await page.locator('#q').fill('Channel Tunnel');
  await page.keyboard.press('Enter');
  await expect(said).toContainText('Nothing matches “Channel Tunnel”.');
  // moving the map searches again in the new view: that nothing is there is not news
  const again = page.waitForResponse((r) => r.url().includes('/tiles/features') && r.url().includes('Channel'));
  await page.getByRole('button', { name: 'Zoom in', exact: true }).click();
  await again;
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => (window as unknown as { said: string[] }).said.length)).toBe(2);
});

test('the resize handle says how wide the panel is from the start', async ({ page, errors: _ }) => {
  await openApp(page);
  const handle = page.getByRole('separator', { name: 'Resize the side panel' });
  const width = await page.locator('#side').evaluate((el) => Math.round(el.getBoundingClientRect().width));
  await expect(handle).toHaveAttribute('aria-valuenow', String(width));
});

// ---------- axe, WCAG 2.2 AA ----------
const AXE = readFileSync(createRequire(import.meta.url).resolve('axe-core/axe.min.js'), 'utf8');
interface Violation { id: string; impact: string; nodes: { target: string[]; failureSummary: string }[] }

async function serious(page: Page): Promise<string[]> {
  await page.evaluate(AXE);
  const found = await page.evaluate(async () => {
    const { axe } = window as unknown as { axe: { run: (o: object) => Promise<{ violations: Violation[] }> } };
    return (await axe.run({ runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'] })).violations;
  });
  return found.filter((v) => ['serious', 'critical'].includes(v.impact) || v.id === 'region')
    .flatMap((v) => v.nodes.map((n) => `${v.id}: ${n.target.join(' ')} ${n.failureSummary}`));
}

const SCREENS: [string, string, (page: Page) => Promise<unknown>][] = [
  ['the start screen', '', async () => undefined],
  ['results', SOL, (page) => expect(page.locator('#results .result').first()).toBeVisible()],
  ['details', 'c=tunnel&side=results', async (page) => {
    await page.locator('#results .result').first().click();
    await expect(page.locator('#detail .kv')).toBeVisible();
  }],
  ['Datasets', '', async (page) => {
    await page.locator('#status button').click();
    await expect(page.locator('.ds-list')).toBeVisible();
  }],
  ['the line profile', '', async (page) => {
    const [line] = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
    await page.locator('#profile-btn').click();
    await page.getByLabel('National line identifier').fill(line.line);
    await page.keyboard.press('Enter');
    await expect(page.getByRole('group', { name: /^Strip of Line .*Download the strip as CSV/ })).toBeVisible();
  }],
  ['a filter without effect', 'c=section-of-line&f=running-track/maximumPermittedSpeed:130..', async (page) => {
    await expect(page.locator('#chip-notes .reach-note')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Filters for Running track, 1 active' })).toBeVisible();
  }],
  ['a route across a border on a phone', '', async (page) => {
    // the sample has one country: the first point of the route gets another country's name here
    const [line] = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
    const { points } = await (await page.request.post('/api/profile', { data: { env: 'prod', line: line.line } })).json();
    await page.route('**/api/profile', async (route) => {
      const r = await route.fetch();
      const d = await r.json();
      d.points[0].same_as = { iri: 'http://ex/other', label: 'Grens', period: null };
      await route.fulfill({ response: r, json: d });
    });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`/#env=prod&lp=route,${points[0].iri},${points[points.length - 1].iri}`);
    await expect(page.locator('.op-name').first()).toBeVisible();
  }],
];
for (const scheme of ['light', 'dark'] as const) {
  for (const [name, hash, go] of SCREENS) {
    test(`axe finds nothing serious on ${name}, ${scheme}`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
      await openApp(page, hash);
      await go(page);
      expect(await serious(page)).toEqual([]);
    });
  }
}
