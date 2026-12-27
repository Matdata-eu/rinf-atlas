import { expect, openApp, test } from './fixtures';

// Details of an element that a link names and RINF no longer has (#378).
const NO_ELEMENT = 'RINF Atlas has no element with this address. It may have been removed or renamed in RINF.';

test('the details of an element that does not exist say so', async ({ page, errors: _ }) => {
  await openApp(page, 'sel=era:operationalPoint/doesnotexist');
  await expect(page.locator('#detail-pane')).toHaveText(NO_ELEMENT);
  await expect(page.locator('#detail-said')).toHaveText(NO_ELEMENT); // read out
  await expect(page.locator('#detail .zoom-btn')).toHaveAccessibleName('RINF Atlas has no element with this address');
  await page.getByRole('button', { name: 'Close details' }).click();
  await expect(page.locator('#detail-said')).toBeEmpty();
});

test('details that could not be loaded are not called missing', async ({ page }) => {
  await page.route('**/api/feature?*', (r) => r.fulfill({ status: 503, json: { detail: 'TripleTrail does not answer' } }));
  await openApp(page, 'sel=era:operationalPoint/doesnotexist');
  await expect(page.locator('#detail-pane')).toHaveText('TripleTrail does not answer');
  await expect(page.locator('#detail-said')).toHaveText('TripleTrail does not answer');
  await expect(page.locator('#detail .zoom-btn')).toHaveAccessibleName('The details could not be loaded');
});
