// An element is called by its name; its validity period, which RINF puts at the end of the label,
// is there without being in the way (rinf-atlas#297).
import { expect, openApp, test } from './fixtures';

test('the profile names points without their period, except two of the same name', async ({ page, errors: _ }) => {
  const [line] = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  // The sample has no periods: they are put in here, on the first points of the line.
  const periods = [{ from: '2020-06-14', until: '2078-12-31' }, { from: '2019-01-01', until: '2027-06-30' }, { from: '2027-07-01', until: null }];
  await page.route('**/api/profile', async (route) => {
    const r = await route.fetch();
    const d = await r.json();
    periods.forEach((period, i) => { d.points[i].period = period; });
    d.points[0].label = 'Halle (Saale) Hbf';
    d.points[1].label = d.points[2].label = 'Lede';
    d.sections[0].period = periods[0];
    await route.fulfill({ response: r, json: d });
  });
  await openApp(page, `lp=line,${encodeURIComponent(line.line)}`);
  const ticks = page.locator('#profile .op-tick');
  await expect(ticks.nth(0)).toHaveAttribute('title', /^Halle \(Saale\) Hbf · km 0 · From 2020-06-14, no end date$/);
  await expect(ticks.nth(1)).toHaveAttribute('title', /^Lede · km [\d.,]+ · 2019-01-01 to 2027-06-30$/);
  await expect(page.locator('#profile .op-label').first()).toHaveText('Halle (Saale) Hbf');
  // both editions of Lede are in the profile: here the period tells them apart
  await page.locator('#profile [data-i="1"]').first().hover();
  const tip = page.locator('.profile-tip');
  await expect(tip).toContainText('Lede (2019-01-01 to 2027-06-30) → Lede (From 2027-07-01)');
  await page.locator('#profile [data-i="0"]').first().hover();
  await expect(tip).toContainText('From 2020-06-14, no end date');
});

test('a result says where it is, not its address', async ({ page, errors: _ }) => {
  await openApp(page, 'c=operational-point&side=results');
  const result = page.locator('#results .result').first();
  await expect(result.locator('small')).toHaveText(/^Operational Point · .+ · .+$/);
  await expect(result.locator('small')).not.toContainText('http');
  await expect(result).toHaveAttribute('title', /^http/);
});

test('without that answer a result still has its class', async ({ page }) => {
  await page.route('**/api/places', (route) => route.fulfill({ status: 503, body: '{}' }));
  await openApp(page, 'c=operational-point&side=results');
  await expect(page.locator('#results .result small').first()).toHaveText('Operational Point');
});
