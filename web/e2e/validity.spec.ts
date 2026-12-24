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
