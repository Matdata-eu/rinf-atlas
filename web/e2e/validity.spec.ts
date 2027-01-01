// Only what is valid today is shown by default (rinf-atlas#272). The sample has a made-up
// operational point that is valid from 2999 (tests/fixtures/op-future.nt).
import { expect, openApp, resultCount, test } from './fixtures';

const FUTURE = 'era:functionalInfrastructure/operationalPoints/atlas-test-future';

test('leaves out what is not valid yet until asked for it', async ({ page, errors: _ }) => {
  await openApp(page, 'c=operational-point');
  const show = page.locator('#validity');
  await expect(show).toHaveValue('today');
  const today = await resultCount(page);
  await show.selectOption('not_yet');
  await expect(page.locator('#result-count')).toHaveText('1');
  await expect(page).toHaveURL(/[#&]val=not_yet(&|$)/);
  await expect(page.locator('#chips')).toContainText('Not valid yet');
  await show.selectOption('all');
  await expect.poll(() => resultCount(page)).toBeGreaterThan(today);
  await page.locator('#chips .chip', { hasText: 'Everything' }).locator('.chip-x').click();
  await expect(show).toHaveValue('today');
  await expect.poll(() => resultCount(page)).toBe(today);
  await expect(page).not.toHaveURL(/[#&]val=/);
});

test('an empty search offers to look at everything', async ({ page, errors: _ }) => {
  await openApp(page, 'q=Atlas-Zukunft&side=results');
  await expect(page.locator('#result-count')).toHaveText('0');
  await page.getByRole('button', { name: 'Also look at what is not valid today' }).click();
  await expect(page.locator('#results .result')).toContainText('Atlas-Zukunft');
});

test('the period is a property of the element, not part of its name', async ({ page, errors: _ }) => {
  await openApp(page, `sel=${FUTURE}`);
  const panel = page.locator('.detail-head');
  await expect(panel.locator('h2')).toHaveText('Atlas-Zukunft');
  await expect(panel).toContainText('Not valid yet');
  await expect(page.locator('.kv tr', { hasText: 'Valid' })).toContainText('From 2999-01-01');
});

test('an element that is no longer valid offers the one that is valid today', async ({ page, errors: _ }) => {
  // the sample has no element of last year's edition: one of its points gets one here
  const [{ line: id }] = await (await page.request.get('/api/lines?env=prod&q=Luxembourg')).json();
  const { points: [now] } = await (await page.request.post('/api/profile', { data: { env: 'prod', line: id } })).json();
  const feature = await (await page.request.get(`/api/feature?env=prod&iri=${encodeURIComponent(now.iri)}`)).json();
  const old = 'http://data.europa.eu/949/operationalPoint/old';
  let successor: object | null = { iri: now.iri, label: feature.label, period: { from: '2027-01-01', until: null } };
  await page.route((u) => u.pathname === '/api/feature' && u.searchParams.get('iri') === old, (r) => r.fulfill({ json: { ...feature, iri: old,
    validity: { status: 'no_longer', periods: [{ from: '2026-01-01', until: '2026-12-31' }], successor } } }));
  const panel = page.locator('#detail');
  const line = panel.locator('.successor');
  await openApp(page, 'sel=era:operationalPoint/old');
  await expect(panel.locator('.validity-badge')).toHaveText('No longer valid');
  await expect(line).toHaveText(`Valid today: ${feature.label} (from 2027-01-01)`);
  await line.getByRole('button').click();
  await expect(panel.locator('a.iri')).toHaveText(now.iri);
  await expect(panel.locator('.validity-badge')).toHaveCount(0);
  await expect(line).toHaveCount(0);
  await expect(page).not.toHaveURL(/operationalPoint\/old/); // written a moment after the click
  await page.goBack();
  await expect(panel.locator('a.iri')).toHaveText(old);
  await expect(line).toBeVisible();

  successor = null;
  await page.reload();
  await expect(panel.locator('.validity-badge')).toHaveText('No longer valid');
  await expect(line).toHaveCount(0);
});
