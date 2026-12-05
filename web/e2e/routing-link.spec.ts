// "Open in RINF Routing" (#211): the link builder against what RINF Routing's own encoder writes
// (e2e/data/routing-train-link.json), and the link in the vehicle check.
import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import { expect, openApp, test } from './fixtures';
import { encodePacked, eratvId, packTrain, routingLink, type Packed } from '../src/routing-link';
import type { TrainProfile, VehicleProfile } from '../src/vehicles';

const FIX = JSON.parse(readFileSync(new URL('./data/routing-train-link.json', import.meta.url), 'utf8')) as { link: string; decoded: unknown };
const A = 'https://rinf-atlas.matdata.eu/ns#';
const GAUGE = 'http://data.europa.eu/949/concepts/nominal-track-gauges/30';

/** A train link value as RINF Routing reads it: version byte 1, raw deflate, base64url. */
async function unpack(value: string): Promise<Packed> {
  const bytes = Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
  expect(bytes[0]).toBe(1);
  const out = new Blob([bytes.slice(1)]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
  return JSON.parse(await new Response(out).text()) as Packed;
}

// The fixture's train as Atlas holds it: its own option IRIs, booleans as lists, roles by its names.
const flirt: VehicleProfile = {
  id: 'flirt', name: 'FLIRT 4-car', note: 'ERATV 11-123-0001-0-001-001, configuration 1435mm, loaded 2026-12-05: https://eratv.era.europa.eu/',
  values: { wheelSetGauge: [GAUGE], maxSpeed: 160, magneticBrake: [`${A}BrakeEmergencyOnly`], redLightsRequired: [true] },
};
const trailer: VehicleProfile = { id: 'dt', name: 'Driving trailer', values: { length: 26.5 } };
const train: TrainProfile = {
  id: 't', name: 'Atlas test EMU', values: {},
  groups: [{ profile: 'flirt', count: 2, roles: ['leading', 'pantograph'] }, { profile: 'dt', count: 1, roles: [] }],
};

test('a train packs as RINF Routing writes it', async () => {
  const theirs = await unpack(FIX.link);
  const mine = packTrain({ train, profiles: [flirt, trailer] })!;
  expect(mine).toEqual(theirs);
  // and the value encodes the same, so RINF Routing's decoder reads it as it reads its own
  expect(await unpack(await encodePacked(mine))).toEqual(theirs);
  expect(await encodePacked(mine)).toBe(FIX.link);
});

test('one vehicle is a train of one, with its ERATV id', async () => {
  expect(eratvId(flirt)).toBe('11-123-0001-0-001-001');
  expect(eratvId({ ...trailer, eratv: '21-999-0000-0-000-000' })).toBe('21-999-0000-0-000-000');
  expect(packTrain({ profile: trailer })).toEqual({ v: [{ l: 'Driving trailer', x: { length: 26.5 } }], g: [{ v: 0 }] });
  const href = await routingLink('https://routing.example.org/app/', 'uat', 'FLIRT 4-car (test)', { profile: flirt });
  const [base, hash] = href!.split('#');
  expect(base).toBe('https://routing.example.org/app/');
  const keys = Object.fromEntries(hash.split('&').map((kv) => kv.split('=')));
  expect(keys).toMatchObject({ screen: 'network', env: 'uat', trn: 'FLIRT+4-car+(test)' });
  expect((await unpack(keys.train)).v[0]).toMatchObject({ l: 'FLIRT 4-car', e: '11-123-0001-0-001-001', x: { redLightsRequired: true } });
  expect(await routingLink('', 'prod', 'x', { profile: flirt })).toBeNull();
  expect(await routingLink('javascript:alert(1)', 'prod', 'x', { profile: flirt })).toBeNull();
});

async function openCheck(page: Page, routingUrl: string | null) {
  // the deployment's RINF Routing address, as /api/envs gives it
  await page.route('**/api/envs', async (route) => {
    const res = await route.fetch();
    const envs = (await res.json()) as Record<string, unknown>[];
    await route.fulfill({ response: res, json: envs.map((e) => ({ ...e, routing_url: routingUrl })) });
  });
  await openApp(page);
  await page.locator('#vehicle-btn').click();
  const panel = page.locator('#vehicle-panel');
  await panel.getByText('I have read this disclaimer').click();
  await panel.getByRole('button', { name: 'Accept and continue' }).click();
  const checked = page.waitForResponse((r) => r.url().endsWith('/api/compatibility') && r.ok());
  await panel.getByText('Show compatibility on the map').click();
  await checked;
  return panel;
}

test('the vehicle check links to RINF Routing when the deployment names it', async ({ page, errors: _ }) => {
  const panel = await openCheck(page, 'https://routing.example.org/');
  const link = panel.getByRole('link', { name: /Open in RINF Routing/ });
  await expect(link).toBeVisible();
  const href = (await link.getAttribute('href'))!;
  expect(href).toMatch(/^https:\/\/routing\.example\.org\/#screen=network&env=prod&trn=[^&]+&train=[A-Za-z0-9_-]+$/);
  expect(await link.getAttribute('target')).toBe('_blank');
  const train = await unpack(new URLSearchParams(href.split('#')[1]).get('train')!);
  expect(train.v.length).toBeGreaterThan(0);
});

test('without a RINF Routing address there is no link', async ({ page, errors: _ }) => {
  const panel = await openCheck(page, null);
  await expect(panel.locator('.compat-rows')).toBeVisible();
  await expect(panel.getByRole('link', { name: /Open in RINF Routing/ })).toHaveCount(0);
});
