import { expect, openApp, test } from './fixtures';

// The map coloured by data quality (rinf-atlas#429): a severity has the colour that it has in the details and the
// Datasets window. The sample has violations only, so TripleTrail's counts get the other values.
const COUNTS = { ok: 40, info: 30, warning: 20, violation: 10 };
const SEVERITIES = { violation: 'rgb(217, 45, 32)', warning: 'rgb(247, 144, 9)', info: 'rgb(46, 144, 250)' };

for (const [scheme, ok] of [['light', 'rgb(92, 127, 116)'], ['dark', 'rgb(159, 220, 198)']] as const) {
  test(`the legend of data quality has the colours of the severities (${scheme})`, async ({ page, errors: _ }) => {
    await page.emulateMedia({ colorScheme: scheme });
    await page.route((u) => u.pathname.endsWith('/tiles/facets'), async (route) => {
      const r = await route.fetch();
      const j = await r.json();
      for (const f of [...(j.shared ?? []), ...(j.collections ?? []).flatMap((c: any) => c.facets)]) {
        if (f.key === 'quality') f.values = Object.entries(COUNTS).map(([value, count]) => ({ value, label: value, count }));
      }
      await route.fulfill({ response: r, json: j });
    });
    // The row's own style: the computed one is empty when the legend is redrawn between finding and reading it.
    const colours = async () => Object.fromEntries(await page.locator('#legend .lg-row').evaluateAll((rows) => rows
      .map((r) => [r.getAttribute('data-key'), r.querySelector<HTMLElement>('.lg-swatch')!.style.getPropertyValue('--sw')])));
    const rgb = (o: Record<string, string>) => page.evaluate((c) => Object.fromEntries(Object.entries(c).map(([k, v]) => {
      const e = document.createElement('i');
      e.style.color = v;
      document.body.append(e);
      const out = getComputedStyle(e).color;
      e.remove();
      return [k, out];
    })), o);
    await openApp(page, 'col=quality');
    await expect(page.locator('#legend [data-key="info"]')).toBeVisible();
    expect(await rgb(await colours())).toMatchObject({ ...SEVERITIES, ok });
    // the same as the details and the Datasets window have
    const css = await page.evaluate(() => Object.fromEntries(['violation', 'warning', 'info'].map((s) => [s, getComputedStyle(document.documentElement).getPropertyValue(`--sev-${s}`)])));
    expect(await rgb(css)).toEqual(SEVERITIES);

    // filtering doesn't repaint them
    await openApp(page, 'col=quality&f=quality:ok');
    await expect(page.locator('#legend [data-key="ok"]')).toBeVisible();
    expect(await rgb(await colours())).toMatchObject({ ok });
  });
}
