// RINF Atlas 2.0: the Export dialog. Quick exports come straight from TripleTrail; full exports
// are jobs the worker runs (tests/smoke.sh runs one through to the download).
import { readFile } from 'node:fs/promises';
import type { Page } from '@playwright/test';
import { expect, table, test } from './fixtures';

async function openApp(page: Page, hash = '') {
  const results = page.waitForResponse((r) => r.url().includes('/tt/prod/tiles/features') && r.ok());
  await page.goto(`/${hash ? `#${hash}` : ''}`);
  await results;
  await expect(page.locator('#result-count')).toHaveText(/\d/);
}

const resultCount = async (page: Page) => Number((await page.locator('#result-count').textContent())?.replace(/\D/g, '') || 0);

test('quick CSV export downloads the current results', async ({ page, errors: _ }) => {
  await openApp(page, 'c=tunnel&side=results');
  await expect.poll(() => resultCount(page)).toBeGreaterThan(0);
  const n = await resultCount(page);
  await page.locator('#export-open').click();
  const dlg = page.locator('dialog.export-dialog');
  await expect(dlg.getByRole('button', { name: 'Prepare export' })).toBeVisible();
  await expect(dlg).toContainText('Geometries come with the full export.');
  const download = page.waitForEvent('download');
  await dlg.getByRole('button', { name: 'CSV', exact: true }).click();
  const file = await (await download).path();
  const rows = (await readFile(file, 'utf8')).replace(/^﻿/, '').trim().split(/\r?\n/);
  expect(rows[0].split(',')[0]).toBe('IRI');
  expect(rows[0]).not.toContain('Geometry');
  expect(rows.length - 1).toBe(n);
});

test('a quick CSV export holds the filtered results, and only those', async ({ page, errors: _ }) => {
  const SPEED = 'Maximum permitted speed [km/h]';
  const list = page.waitForResponse((r) => r.url().includes('/tiles/features') && r.url().includes('maximumPermittedSpeed.min=100') && r.ok());
  await openApp(page, 'c=running-track&f=running-track/maximumPermittedSpeed:100..&side=results');
  const listed: string[] = (await (await list).json()).features.map((f: { iri: string }) => f.iri);
  await expect.poll(() => resultCount(page)).toBeGreaterThan(0);
  const n = await resultCount(page);
  // the filter leaves some tracks out, else this test shows nothing
  const all = await page.request.get('/tt/prod/tiles/features?collection=running-track&limit=0');
  expect(n).toBeLessThan((await all.json()).total);

  await page.locator('#export-open').click();
  const download = page.waitForEvent('download');
  await page.locator('dialog.export-dialog').getByRole('button', { name: 'CSV', exact: true }).click();
  const [head, ...rows] = table(await readFile(await (await download).path(), 'utf8'));
  const iris = rows.map((r) => r[head.indexOf('IRI')]);
  expect(iris).toHaveLength(n);
  expect(new Set(iris).size).toBe(n);
  expect(listed.length).toBeGreaterThan(0);
  expect(iris).toEqual(expect.arrayContaining(listed));
  expect(head).toContain(SPEED);
  // a track with several speeds is a result when one of them is in the range
  for (const r of rows) expect(Math.max(...r[head.indexOf(SPEED)].split('; ').map(Number)), r[0]).toBeGreaterThanOrEqual(100);
});

test('a radius of 0 counts as not given, and the export has the 0', async ({ page, errors: _ }) => {
  await openApp(page, 'c=running-track&f=running-track/minimumHorizontalRadius:__nodata__&side=results');
  await expect.poll(() => resultCount(page)).toBeGreaterThan(0);
  await page.locator('#export-open').click();
  const download = page.waitForEvent('download');
  await page.locator('dialog.export-dialog').getByRole('button', { name: 'CSV', exact: true }).click();
  const [head, ...rows] = table(await readFile(await (await download).path(), 'utf8'));
  const radius = rows.map((r) => [r[head.indexOf('IRI')].replace(/^.*\//, ''), r[head.indexOf('Minimum radius of horizontal curve [m]')]]);
  expect(radius.filter(([, r]) => r !== '')).toEqual([['atlas-test-radius-0', '0']]);
});

test('the export dialog counts only the classes that have matches', async ({ page, errors: _ }) => {
  await openApp(page, 'q=Bettembourg-Voyageurs&side=results');
  await expect.poll(() => resultCount(page)).toBeGreaterThan(0);
  const counts = await page.locator('#class-list .count').allTextContents();
  const n = counts.filter((c) => Number(c.replace(/\D/g, '')) > 0).length;
  await page.locator('#export-open').click();
  await expect(page.locator('dialog.export-dialog .export-sum')).toContainText(`in ${n} class`);
});

test('a full export is queued as a job with a recipe', async ({ page, errors: _ }) => {
  await openApp(page, 'c=tunnel&side=results');
  await expect.poll(() => resultCount(page)).toBeGreaterThan(0);
  await page.locator('#export-open').click();
  const dlg = page.locator('dialog.export-dialog');
  await dlg.getByLabel('Format').selectOption('ttl');
  const queued = page.waitForResponse((r) => r.url().endsWith('/api/exports') && r.request().method() === 'POST');
  await dlg.getByRole('button', { name: 'Prepare export' }).click();
  expect((await queued).status()).toBe(202);
  const job = dlg.locator('.export-job').first();
  await expect(job).toBeVisible();
  await expect(job.getByRole('link', { name: 'Recipe' })).toBeVisible();
  // the job is kept in TripleTrail's `atlas` dataset and remembered across reloads
  await page.reload();
  await page.locator('#export-open').click();
  await expect(page.locator('dialog.export-dialog .export-job').first()).toBeVisible();
});

test('the recipe cites the selection, without what else is open', async ({ page, errors: _ }) => {
  await openApp(page, 'c=tunnel&side=results&veh=gauge:1435&vehn=Ours&lp=line,1');
  const queued = page.waitForRequest((r) => r.url().endsWith('/api/exports') && r.method() === 'POST');
  await page.route('**/api/exports', (route) => route.fulfill({ status: 429, json: { detail: 'busy' } }));
  await page.locator('#export-open').click();
  await page.getByRole('button', { name: 'Prepare export' }).click();
  const { link } = (await queued).postDataJSON() as { link: string };
  expect(link).toMatch(/^http.*#env=prod&map=[^&]+&c=tunnel$/);
});
