import type { Page } from '@playwright/test';
import { expect, openApp, test } from './fixtures';

// The Describe tab: following links from element to element, back and forward, and the link to it.
const table = (page: Page) => page.locator('.describe-table');
const here = (page: Page) => page.locator('.crumbs .crumb.current');

test('Describe follows a link, goes back and forward, and its link opens at the same place', async ({ page, errors: _ }) => {
  // A section of line names the operational point it starts at, which is in the sample as well.
  const section = (await (await page.request.get('/tt/prod/tiles/features?collection=section-of-line&limit=1')).json()).features[0].iri as string;
  const out = await (await page.request.get(`/api/describe?env=prod&iri=${encodeURIComponent(section)}`)).json();
  const point = out.triples.find((t: { p: string }) => t.p.endsWith('/opStart')).o.value as string;

  await openApp(page, `sel=${section}&tab=describe`);
  await expect(here(page)).toHaveAttribute('title', section);
  await expect(table(page).locator('p').first()).toHaveText(`${out.triples.length} triples`);

  await table(page).locator(`.iri-btn[title="${point}"]`).first().click();
  await expect(here(page)).toHaveAttribute('title', point);

  // With the keyboard: the panel keeps the focus after a step.
  await page.keyboard.press('Alt+ArrowLeft');
  await expect(here(page)).toHaveAttribute('title', section);
  await page.keyboard.press('Alt+ArrowRight');
  await expect(here(page)).toHaveAttribute('title', point);

  // What points to the operational point has the section it came from.
  await page.getByRole('button', { name: 'Incoming' }).click();
  await expect(table(page).locator(`.iri-btn[title="${section}"]`).first()).toBeVisible();

  await expect(page).toHaveURL(/nav=.*dir=in/);
  const link = page.url();
  await page.goto('about:blank');
  await page.goto(link);
  await expect(here(page)).toHaveAttribute('title', point);
  await expect(page.getByRole('button', { name: 'Incoming' })).toHaveAttribute('aria-pressed', 'true');
  await expect(table(page).locator(`.iri-btn[title="${section}"]`).first()).toBeVisible();
});
