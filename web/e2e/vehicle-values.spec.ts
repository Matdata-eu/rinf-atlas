import { expect, test } from './fixtures';

// What the vehicle check compares is what the tracks themselves say, and a track without a value
// is "unknown", never compatible or not compatible.

type Check = { key: string; result: string; values: { value: unknown }[] };
type Explained = { tracks: { iri: string; status: string; results: Check[] }[] };
const concept = (path: string) => `http://data.europa.eu/949/concepts/${path}`;

test('the vehicle check compares the values of the tracks themselves', async ({ page }) => {
  const get = async (url: string) => {
    const r = await page.request.get(url);
    expect(r.ok(), url).toBeTruthy();
    return r.json();
  };
  const { features } = await get('/tt/prod/tiles/features?collection=section-of-line&limit=5');
  expect(features.length).toBeGreaterThan(0);
  // no track is compared with the maximum speed: the gauge is the only check here
  const vehicle = (gauge: string) => ({ wheelSetGauge: [concept(`nominal-track-gauges/${gauge}`)], maxSpeed: 100 });
  const profiles = { standard: vehicle('30'), iberian: vehicle('70') };
  let compared = 0;
  for (const { iri } of features as { iri: string }[]) {
    for (const profile of Object.values(profiles)) {
      const r = await page.request.post('/api/compatibility/explain', { data: { env: 'prod', profile, iri } });
      expect(r.ok()).toBeTruthy();
      for (const track of ((await r.json()) as Explained).tracks) {
        const own = ((await get(`/api/feature?env=prod&iri=${encodeURIComponent(track.iri)}`)).facets.wheelSetGauge ?? [])
          .map((v: { value: string }) => v.value) as string[];
        const check = track.results.find((c) => c.key === 'wheelSetGauge')!;
        expect(check.values.map((v) => v.value).sort(), track.iri).toEqual([...own].sort());
        const expected = !own.length ? 'unknown' : own.includes(profile.wheelSetGauge[0]) ? 'ok' : 'fail';
        expect(check.result, track.iri).toBe(expected);
        compared += 1;
      }
    }
  }
  expect(compared).toBeGreaterThan(0);
});
