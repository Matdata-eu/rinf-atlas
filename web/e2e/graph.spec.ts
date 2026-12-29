import type { Page, Route } from '@playwright/test';
import { expect, openApp, test } from './fixtures';

// The Graph tab of an element with many links (rinf-atlas#296). The graph is a canvas, so the tests look
// at its pixels: resources are light blue (#97C2FC in graph.ts).
const OP = 'sel=era:operationalPoint/1612530560&tab=graph';

/** Where the canvas is light blue, in CSS pixels: half the height of the node in the middle (0 when there is
 *  none), and a point on another node that lies free in the view. */
const look = (page: Page) => page.locator('.graph canvas').evaluate((c: HTMLCanvasElement) => {
  const k = c.width / c.clientWidth;
  const img = c.getContext('2d')!.getImageData(0, 0, c.width, c.height).data;
  const blue = (x: number, y: number) => {
    const i = (Math.round(y * k) * c.width + Math.round(x * k)) * 4;
    return Math.abs(img[i] - 0x97) < 6 && Math.abs(img[i + 1] - 0xc2) < 6 && Math.abs(img[i + 2] - 0xfc) < 6;
  };
  const cx = c.clientWidth / 2, cy = c.clientHeight / 2;
  let half = 0;
  for (let d = 0; d < cy && d - half < 8; d += 0.5) if (blue(cx - 4, cy - d)) half = d;
  let other: { x: number; y: number } | null = null;
  for (let y = 12; y < c.clientHeight - 12 && !other; y += 3) {
    for (let x = 12; x < c.clientWidth - 12 && !other; x += 3) {
      if (Math.abs(y - cy) > half + 20 && blue(x, y) && blue(x - 4, y) && blue(x + 4, y) && blue(x, y - 4)) other = { x, y };
    }
  }
  return { half, other };
});

/** Opens the tab and waits until the layout stands still. */
async function openGraph(page: Page) {
  await openApp(page, OP);
  await expect(page.locator('.graph canvas')).toBeVisible();
  await expect.poll(async () => (await look(page)).half, { timeout: 15_000 }).toBeGreaterThan(8);
}

const back = (page: Page) => page.getByRole('button', { name: /^Undo the last expansion/ });

test.describe('with a mouse', () => {
  test('opens at a size that can be read, and has zoom buttons', async ({ page, errors: _ }) => {
    await openGraph(page);
    await expect(page.locator('.graph-help')).toContainText('Double-click a blue node');
    await expect(page.locator('.graph')).toHaveAccessibleDescription('The same links are listed under Describe.');
    const opened = (await look(page)).half;
    await page.getByRole('button', { name: 'Show all of the graph' }).press('Enter');
    await expect.poll(async () => (await look(page)).half).toBeLessThan(opened * 0.75);
    await page.waitForTimeout(500); // the view has stopped moving
    const all = (await look(page)).half;
    await page.getByRole('button', { name: 'Zoom in on the graph' }).press('Enter');
    await expect.poll(async () => (await look(page)).half).toBeGreaterThan(all * 1.2);
    await page.waitForTimeout(500);
    await page.getByRole('button', { name: 'Zoom out of the graph' }).press('Enter');
    await expect.poll(async () => (await look(page)).half).toBeLessThan(all * 1.15);
  });

  const fail = (r: Route) => r.fulfill({ status: 503, json: { detail: 'TripleTrail is busy' } });
  const describes = (u: URL) => u.pathname === '/api/describe';
  const note = (page: Page) => page.locator('.graph-note').getByRole('status');
  const again = (page: Page) => page.getByRole('button', { name: 'Try again' });

  test('says that its data could not be loaded, and tries again', async ({ page, errors: _ }) => {
    await page.route(describes, fail);
    await openApp(page, OP);
    await expect(note(page)).toHaveText('Graph failed: TripleTrail is busy');
    await again(page).press('Enter');
    await expect(note(page)).toHaveText('Graph failed: TripleTrail is busy'); // still down
    await page.unroute(describes);
    await again(page).press('Enter');
    await expect(note(page)).toHaveText('');
    await expect(again(page)).toBeHidden();
    await expect(page.locator('.graph')).toBeFocused();
    await expect.poll(async () => (await look(page)).other, { timeout: 15_000 }).not.toBeNull(); // the links are there
    await expect(back(page)).toBeDisabled(); // opening is no expansion
  });

  test('says that a node could not be expanded, and keeps the graph', async ({ page, errors: _ }) => {
    await openGraph(page);
    await page.route(describes, fail);
    await page.getByRole('button', { name: 'Show all of the graph' }).click();
    await page.waitForTimeout(500);
    const { other } = await look(page);
    await page.locator('.graph canvas').dblclick({ position: other! });
    await expect(note(page)).toHaveText(/^Expanding .+ failed: TripleTrail is busy$/);
    await expect(back(page)).toBeDisabled();
    await expect.poll(async () => (await look(page)).other).not.toBeNull();
    await page.unroute(describes);
    await again(page).click();
    await expect(back(page)).toBeEnabled();
    await expect(note(page)).toHaveText('');
  });

  test('says that an element has no outgoing triples', async ({ page, errors: _ }) => {
    await page.route(describes, (r) => r.fulfill({ json: { iri: 'http://data.europa.eu/949/operationalPoint/1612530560', triples: [], labels: {}, truncated: false } }));
    await openApp(page, OP);
    await expect(note(page)).toHaveText('No outgoing triples.');
    await expect(again(page)).toBeHidden();
  });

  test('a graph that is closed before its data came gives no error', async ({ page, errors: _ }) => {
    let answer = () => {};
    const held = new Promise<void>((done) => { answer = done; });
    await page.route('**/api/describe?**', async (r) => { await held; await r.continue(); });
    await openApp(page, OP);
    await expect(page.locator('.graph canvas')).toBeVisible();
    await page.getByRole('tab', { name: 'Properties' }).click();
    const came = page.waitForResponse((r) => r.url().includes('/describe'));
    answer();
    await came;
    await page.waitForTimeout(500); // an error would come after the answer
  });
});

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, contextOptions: { reducedMotion: 'reduce' } });

  test('the hint speaks of tapping, and a double tap expands a node', async ({ page, errors: _ }) => {
    await openGraph(page);
    await expect(page.locator('.graph-help')).toContainText('Double-tap a blue node to expand it. Drag to rearrange, pinch to zoom.');
    await page.getByRole('button', { name: 'Show all of the graph' }).tap();
    await page.waitForTimeout(500);
    await expect(back(page)).toBeDisabled();
    const { other } = await look(page);
    const box = (await page.locator('.graph canvas').boundingBox())!;
    for (let i = 0; i < 2; i++) await page.touchscreen.tap(box.x + other!.x, box.y + other!.y);
    await expect(back(page)).toBeEnabled();
  });
});
