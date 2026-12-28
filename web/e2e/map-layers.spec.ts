// The layers of the map: one of each kind per class, in drawing order (rinf-atlas#394).
import { expect, test } from '@playwright/test';
import { classLayers } from '../src/map-layers';

test('every layer draws one class of the tiles, the classes in their draw order', () => {
  const layers = classLayers('rinf', ['section-of-line', 'running-track']) as { id: string; 'source-layer': string; filter: unknown }[];
  expect(layers.map((l) => l.id)).toEqual([
    'rinf-fill', 'rinf-line-casing', 'qa-line', 'rinf-line', 'rinf-circle', 'qa-circle',
  ].flatMap((id) => [`${id}@section-of-line`, `${id}@running-track`]));
  for (const l of layers) expect(l['source-layer']).toBe(l.id.split('@')[1]);
  // the data quality level comes from the tiles' `quality`
  const text = JSON.stringify(layers);
  expect(text).toContain('["get","quality"]');
  expect(text).not.toContain('["get","qa"]');
});
