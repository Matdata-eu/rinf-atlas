import { expect, openApp, test } from './fixtures';
import type { Page } from '@playwright/test';

// The names of the chosen values in a link without results (#377). The sample has names for ERA's code lists, but
// not for countries and infrastructure managers, so the api's answer gets those here.

const COUNTRY = 'http://publications.europa.eu/resource/authority/country/BEL';
const MANAGER = 'http://data.europa.eu/949/body/organisation/organisationRole/0088_IM';
const NONE = 'section-of-line/lengthOfSectionOfLine:100000..';
const chip = (page: Page, text: string) => page.locator('#chips .chip', { hasText: text });
const chosen = (page: Page, value: string) => page.locator(`#facets li:has(input[data-value="${value}"])`);

async function named(page: Page, labels: Record<string, string>, wait: Promise<void> = Promise.resolve()) {
  await page.route('**/api/labels', async (route) => {
    await wait;
    const { iris } = route.request().postDataJSON() as { iris: string[] };
    await route.fulfill({ json: { env: 'prod', labels: Object.fromEntries(iris.filter((i) => labels[i]).map((i) => [i, labels[i]])) } });
  });
}

test('a country and a manager in a link without results have their names', async ({ page, errors: _ }) => {
  await named(page, { [COUNTRY]: 'Belgium', [MANAGER]: 'Infrabel' });
  await openApp(page, `c=section-of-line&f=country:cty:BEL;infrastructureManager:era:body/organisation/organisationRole/0088_IM;${NONE}`);
  await expect(page.locator('#result-count')).toContainText('0');
  await expect(chip(page, 'Country: Belgium')).toHaveAttribute('title', `Country: Belgium\n${COUNTRY}`);
  await expect(chip(page, 'Infrastructure manager: Infrabel')).toBeVisible();
  await expect(chosen(page, COUNTRY)).toHaveText('Belgium0');
  await expect(chosen(page, MANAGER)).toHaveText('Infrabel0');
  await page.getByRole('button', { name: 'Remove Country: Belgium' }).click();
  await expect(chip(page, 'Country')).toHaveCount(0);
});

test('a value of an ERA code list has its name without results, and one without a name its address', async ({ page, errors: _ }) => {
  await openApp(page, 'c=section-of-line&f=trackDirection:erac:track-running-directions/30,erac:track-running-directions/nothing;'
    + `section-of-line/trackDirection:erac:track-running-directions/30,erac:track-running-directions/nothing;${NONE}`);
  await expect(page.locator('#chips')).toContainText(': track-running-directions/30');
  await expect(page.locator('#chips')).toContainText(': http://data.europa.eu/949/concepts/track-running-directions/nothing');
  await expect(page.locator('#chips')).not.toContainText('Loading');
});

test('while a name loads the chip shows no address, and the filter works', async ({ page, errors: _ }) => {
  let go = () => {};
  await named(page, { [COUNTRY]: 'Belgium' }, new Promise((done) => { go = done; }));
  await openApp(page, 'c=section-of-line&f=country:cty:BEL,cty:LUX');
  await expect(page.locator('#result-count')).toContainText('10');
  await expect(chip(page, 'Country: Loading…')).not.toHaveCount(0);
  expect(await page.locator('#chips').textContent()).not.toContain('BEL');
  await expect(chosen(page, COUNTRY)).toContainText('Loading…');
  await chosen(page, COUNTRY).locator('input').click(); // with no results left to count it, the value goes away
  await expect(chip(page, 'Country')).toHaveCount(1);
  go();
  await chosen(page, COUNTRY.replace('BEL', 'LUX')).locator('input').click();
  await expect(chip(page, 'Country')).toHaveCount(0);
});

test('names that cannot be read leave the address and a filter that can be removed', async ({ page }) => {
  await page.route('**/api/labels', (route) => route.fulfill({ status: 500, json: { detail: 'no' } }));
  await openApp(page, `c=section-of-line&f=country:cty:BEL;${NONE}`);
  await expect(chip(page, `Country: ${COUNTRY}`)).toBeVisible();
  await page.getByRole('button', { name: `Remove Country: ${COUNTRY}` }).click();
  await expect(chip(page, 'Country')).toHaveCount(0);
});
