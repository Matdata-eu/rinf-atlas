import { expect, openApp, test } from './fixtures';

// One name for each answer of the data quality check (rinf-atlas#437). TripleTrail names none of them, and the
// sample has violations only, so its counts get the other values.
const NAMES = { ok: 'No issues found', info: 'Info', warning: 'Warning', violation: 'Violation', unchecked: 'Not checked' };
const COUNTS = { ok: 40, info: 30, warning: 20, violation: 10, unchecked: 5 };

for (const [device, viewport] of [['desktop', { width: 1280, height: 800 }], ['phone', { width: 390, height: 844 }]] as const) {
  test(`the filter, its chip and the legend use the same names (${device})`, async ({ page, errors: _ }) => {
    await page.setViewportSize(viewport);
    await page.route((u) => u.pathname.endsWith('/tiles/facets'), async (route) => {
      const r = await route.fetch();
      const j = await r.json();
      for (const f of [...(j.shared ?? []), ...(j.collections ?? []).flatMap((c: any) => c.facets)]) {
        if (f.key === 'quality') f.values = Object.entries(COUNTS).map(([value, count]) => ({ value, label: null, count }));
      }
      await route.fulfill({ response: r, json: j });
    });
    // a link from before
    await openApp(page, 'col=quality&f=quality:ok');
    const toggle = page.locator('#legend .lg-toggle');
    if (await toggle.getAttribute('aria-expanded') === 'false') await toggle.click();
    for (const [value, name] of Object.entries(NAMES)) await expect(page.locator(`#legend [data-key="${value}"] .lbl`)).toHaveText(name);
    // "Not checked" is no answer of the check: it has the colour of "No data" (rinf-atlas#428).
    const swatch = page.locator('#legend [data-key="unchecked"] .lg-swatch');
    expect(await swatch.evaluate((e) => (e as HTMLElement).style.getPropertyValue('--sw'))).toBe('#b4b2ab');
    const chip = page.locator('#chips .chip').filter({ hasText: 'Data quality' });
    await expect(chip).toContainText(': No issues found');
    const terms = page.locator('section.facet[data-facet="quality"] .terms .lbl');
    await expect(terms).toHaveText(Object.values(NAMES));
    await expect(page).toHaveURL(/f=quality:ok/);
    // Nothing is cut off or runs out of its box.
    for (const el of [chip, page.locator('#legend [data-key="ok"]')]) {
      expect(await el.evaluate((e) => [e, ...e.querySelectorAll('*')].every((x) => x.scrollWidth <= x.clientWidth || getComputedStyle(x).display === 'inline'))).toBe(true);
    }
  });
}
