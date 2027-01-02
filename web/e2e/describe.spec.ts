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

test('Describe says when its list is cut, and choosing a direction with the keyboard keeps the focus', async ({ page, errors: _ }) => {
  const section = (await (await page.request.get('/tt/prod/tiles/features?collection=section-of-line&limit=1')).json()).features[0].iri as string;
  // The sample has no element with this many triples: outgoing is cut, then incoming, each time the other is complete.
  let cut = 'out';
  await page.route((u) => u.pathname === '/api/describe', (route) => {
    const direction = new URL(route.request().url()).searchParams.get('direction') ?? 'out';
    const triples = Array.from({ length: 1000 }, (_x, i) => ({ s: direction === 'in' ? `http://ex/${i}` : section, p: 'http://ex/p',
      o: { type: 'uri', value: direction === 'in' ? section : `http://ex/${i}` } }));
    return route.fulfill({ json: { iri: section, direction, triples, labels: {}, truncated: direction === cut } });
  });
  const list = page.locator('.describe-table table');
  for (cut of ['out', 'in']) {
    await openApp(page, `sel=${section}&tab=describe`);
    await expect(list).toHaveAccessibleDescription(cut === 'out' ? 'First 1,000 triples; there are more' : '1,000 triples');
    const incoming = page.getByRole('button', { name: 'Incoming' });
    await incoming.focus();
    await page.keyboard.press('Enter');
    await expect(incoming).toHaveAttribute('aria-pressed', 'true');
    await expect(incoming).toBeFocused();
    await expect(list).toHaveAccessibleDescription(cut === 'in' ? 'First 1,000 triples; there are more' : '1,000 triples');
    await expect(incoming).toBeFocused();
    await page.goto('about:blank');
  }
});

test('Alt+arrows work right after choosing a direction with the keyboard', async ({ page, errors: _ }) => {
  const section = (await (await page.request.get('/tt/prod/tiles/features?collection=section-of-line&limit=1')).json()).features[0].iri as string;
  await openApp(page, `sel=${section}&tab=describe`);
  const link = table(page).locator('td:last-child .iri-btn').first();
  const next = await link.getAttribute('title');
  await link.click();
  await expect(here(page)).toHaveAttribute('title', next!);
  await page.getByRole('button', { name: 'Incoming' }).focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button', { name: 'Incoming' })).toBeFocused();
  await page.keyboard.press('Alt+ArrowLeft');
  await expect(here(page)).toHaveAttribute('title', section);
  await page.keyboard.press('Alt+ArrowRight');
  await expect(here(page)).toHaveAttribute('title', next!);
});

test('Describe says Loading while it waits', async ({ page, errors: _ }) => {
  const section = (await (await page.request.get('/tt/prod/tiles/features?collection=section-of-line&limit=1')).json()).features[0].iri as string;
  let answer = () => {};
  const held = new Promise<void>((go) => { answer = go; });
  await page.route((u) => u.pathname === '/api/describe', async (route) => { await held; await route.continue(); });
  await openApp(page, `sel=${section}&tab=describe`);
  await expect(table(page)).toHaveText('Loading…');
  answer();
  await expect(table(page)).toContainText('triples');
});

test('the full describe page has the same outgoing triples as the Describe tab', async ({ page, errors: _ }) => {
  const section = (await (await page.request.get('/tt/prod/tiles/features?collection=section-of-line&limit=1')).json()).features[0].iri as string;
  await openApp(page, `sel=${section}&tab=describe`);
  const link = page.locator('#detail').getByRole('link', { name: /Full describe/ });
  const shown = async () => Number(/^([\d,]+) triples?$/.exec(await table(page).locator('p').first().innerText())![1].replace(',', ''));

  // of the section, and of the operational point that its list leads to
  const point = table(page).locator('tr', { hasText: 'era:opStart' }).locator('.iri-btn').last();
  for (const follow of [false, true]) {
    if (follow) {
      const iri = (await point.getAttribute('title'))!;
      await point.click();
      await expect(here(page)).toHaveAttribute('title', iri);
    }
    await expect(table(page).locator('p').first()).toHaveText(/^[\d,]+ triples?$/);
    const n = await shown();
    expect(n).toBeGreaterThan(0);
    const full = await page.context().newPage();
    await full.goto((await link.getAttribute('href'))!);
    await expect(full.getByRole('tab', { name: /^All properties/ })).toHaveText(`All properties${n}`);
    await full.close();
  }
});
