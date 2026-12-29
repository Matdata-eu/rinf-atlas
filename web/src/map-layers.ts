// The layers of the map that draw RINF's elements. TripleTrail's tiles have a source layer per
// class, so each of these is on the map once per class, as `{layer}@{class}` (map.ts
// rebuildLayers). What depends on the class or the "Colour by" theme is set there (applyStyle),
// with expressions written once for all classes: `bind` makes them those of one class.
import type { ExpressionSpecification, LayerSpecification } from 'maplibre-gl';

export const geomIs = (...types: string[]): ExpressionSpecification => ['in', ['geometry-type'], ['literal', types]];

/** Data quality highlight: worst SHACL severity of the feature (`qa`, see bind). */
/** The severities' colours: also --sev-… in style.css, and the map coloured by data quality. */
export const QA_COLORS = { 3: '#d92d20', 2: '#f79009', 1: '#2e90fa' } as const;
const QA_COLOR = ['match', ['to-number', ['coalesce', ['get', 'qa'], 0]],
  3, QA_COLORS[3], 2, QA_COLORS[2], 1, QA_COLORS[1], 'rgba(0,0,0,0)'] as unknown as ExpressionSpecification;
const hasIssue = (...types: string[]): ExpressionSpecification =>
  ['all', geomIs(...types), ['>=', ['to-number', ['coalesce', ['get', 'qa'], 0]], 1]] as unknown as ExpressionSpecification;
const QA_OF_TT = ['match', ['coalesce', ['get', 'quality'], ''],
  'violation', 3, 'warning', 2, 'info', 1, 0] as unknown as ExpressionSpecification;

/** The layers that show the elements themselves, for the pointer: lowest first. */
export const DATA_LAYERS = ['rinf-fill', 'rinf-line', 'rinf-circle'];
export const QA_LAYERS = ['qa-line', 'qa-circle'];

export const GEOM_FILTER: Record<string, ExpressionSpecification> = {
  'rinf-fill': geomIs('Polygon', 'MultiPolygon'),
  'rinf-line-casing': geomIs('LineString', 'MultiLineString'),
  'rinf-line': geomIs('LineString', 'MultiLineString'),
  'rinf-circle': geomIs('Point', 'MultiPoint'),
};

type Template = Omit<Extract<LayerSpecification, { type: 'fill' | 'line' | 'circle' }>, 'source' | 'source-layer'>;

/** The layers in drawing order, lowest first. The rings of points with an issue lie over the line
 *  profile, the others under it. */
const TEMPLATES: Template[] = [
  { id: 'rinf-fill', type: 'fill', filter: GEOM_FILTER['rinf-fill'] },
  { id: 'rinf-line-casing', type: 'line', filter: GEOM_FILTER['rinf-line-casing'],
    layout: { 'line-cap': 'round', 'line-join': 'round', visibility: 'none' } },
  { id: 'qa-line', type: 'line', filter: hasIssue('LineString', 'MultiLineString', 'Polygon', 'MultiPolygon'),
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': QA_COLOR, 'line-opacity': 0.75, 'line-width': ['interpolate', ['linear'], ['zoom'], 4, 4, 10, 7, 15, 12] } },
  { id: 'rinf-line', type: 'line', filter: GEOM_FILTER['rinf-line'], layout: { 'line-cap': 'round', 'line-join': 'round' } },
  { id: 'rinf-circle', type: 'circle', filter: GEOM_FILTER['rinf-circle'],
    paint: { 'circle-stroke-color': '#fff', 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 4, 0.4, 10, 1.2] } },
  { id: 'qa-circle', type: 'circle', filter: hasIssue('Point', 'MultiPoint'),
    paint: {
      'circle-opacity': 0, 'circle-stroke-color': QA_COLOR,
      'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 5, 10, 8, 15, 11],
      'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 4, 1.5, 10, 2.5, 15, 3],
    } },
];

/** `rinf-line@running-track`: the layer, and the class it draws. */
export const layerOf = (id: string) => id.split('@')[0];
export const classOf = (id: string) => id.slice(id.indexOf('@') + 1);

/** An expression over every class as the one of `cls`: ['get', 'class'] becomes the class, the
 *  colour value `v` is the tile's `value`, and the data quality level `qa` (0 to 3) comes from the
 *  tile's `quality` (prop.{c}=quality). */
export function bind(e: unknown, cls: string): unknown {
  if (!Array.isArray(e)) return e;
  if (e.length === 2 && e[0] === 'get' && e[1] === 'class') return cls;
  if (e.length === 2 && (e[0] === 'get' || e[0] === 'has') && e[1] === 'v') return [e[0], 'value'];
  if (e.length === 2 && e[0] === 'get' && e[1] === 'qa') return QA_OF_TT;
  if (e[0] === 'literal') return e;
  return e.map((x) => bind(x, cls));
}

/** The layers of `classes` (lowest first) on the vector source `source`, in drawing order. */
export function classLayers(source: string, classes: string[]): LayerSpecification[] {
  return TEMPLATES.flatMap((t) => classes.map((c) => {
    const bound = (o: object | undefined) => Object.fromEntries(Object.entries(o ?? {}).map(([k, v]) => [k, bind(v, c)]));
    return { ...t, id: `${t.id}@${c}`, source, 'source-layer': c, filter: bind(t.filter, c), layout: bound(t.layout), paint: bound(t.paint) } as LayerSpecification;
  }));
}
