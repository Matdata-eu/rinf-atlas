// MapLibre map: basemap, data layer (TripleTrail's vector tiles), hover, selection.
import * as maplibregl from 'maplibre-gl';
import type { ExpressionSpecification, GeoJSONSource, MapGeoJSONFeature } from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
// MapLibre 6 loads its worker relative to its own module URL, which bundling breaks.
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';

maplibregl.setWorkerUrl(workerUrl);
import { api, type ClassMeta } from './api';
import { changed, debounce, preparing, queryState, store, type AppState, type MapView } from './state';
import { hasPrivacy, PRIVACY_URL } from './privacy';
import { isDark, onThemeChange } from './theme';
import { isApplyingUrl } from './url';
import { casingColor, describeValue, onThemeStyleChange, themeStyle } from './thematic';
import { queuedTiles } from './tile-queue';


const SRC = 'rinf';
const SOURCE_LAYER = 'features';
const DATA_LAYERS = ['rinf-fill', 'rinf-line', 'rinf-circle'];
const EMPTY: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };
const PROFILE_COLOR = '#d6336c';

let map: maplibregl.Map;
let loaded = false;
const loadWaiters: ((m: maplibregl.Map) => void)[] = [];

/** Runs fn with the map once its style has loaded (overlays such as the compatibility layer). */
export function onMapReady(fn: (m: maplibregl.Map) => void) {
  if (loaded) fn(map); else loadWaiters.push(fn);
}

/** Extra clickable line layers (overlays); picked like the data lines. */
const overlayLayers: string[] = [];
export function addPickableLayer(id: string) { if (!overlayLayers.includes(id)) overlayLayers.push(id); }

/** Optional extra line in the hover tooltip for a feature (e.g. its compatibility status). */
let tipNote: ((f: MapGeoJSONFeature) => string | null) | null = null;
export function setTipNote(fn: typeof tipNote) { tipNote = fn; }

/** Layer id the overlays are inserted below (the selection highlight stays on top). */
export const OVERLAY_BEFORE = 'sel-fill';

const geomIs = (...types: string[]): ExpressionSpecification => ['in', ['geometry-type'], ['literal', types]];

/** Data quality highlight: worst SHACL severity of the feature (tile property `qa`). */
export const QA_COLORS = { 3: '#d92d20', 2: '#f79009', 1: '#2e90fa' } as const;
const QA_COLOR = ['match', ['to-number', ['coalesce', ['get', 'qa'], 0]],
  3, QA_COLORS[3], 2, QA_COLORS[2], 1, QA_COLORS[1], 'rgba(0,0,0,0)'] as unknown as ExpressionSpecification;
const hasIssue = (...types: string[]): ExpressionSpecification =>
  ['all', geomIs(...types), ['>=', ['to-number', ['coalesce', ['get', 'qa'], 0]], 1]] as unknown as ExpressionSpecification;
const QA_LAYERS = ['qa-line', 'qa-circle'];
const QA_LEVEL: Record<string, number> = { violation: 3, warning: 2, info: 1 };
const QA_OF_TT = ['match', ['coalesce', ['get', 'quality'], ''],
  'violation', 3, 'warning', 2, 'info', 1, 0] as unknown as ExpressionSpecification;

// ---------- TripleTrail tiles (2.0): a source layer per class ----------
// The layers above stay as they are (source layer `features`, empty in TripleTrail's tiles) and
// keep their place in the stack; each gets a copy per class right below it, `{layer}@{class}`.
// Expressions are written once for one layer holding every class: in a copy, ['get', 'class']
// becomes the copy's class and the colour value `v` is TripleTrail's `value`.
const CLONED = ['rinf-fill', 'rinf-line-casing', 'qa-line', 'rinf-line', 'rinf-circle', 'qa-circle'];
let clones: Record<string, string[]> = {};
const classOfLayer = (id: string): string | null => (id.includes('@') ? id.slice(id.indexOf('@') + 1) : null);
const logicalOf = (id: string) => id.split('@')[0];
/** The layer and its copies per class. */
const ids = (logical: string) => [logical, ...(clones[logical] ?? [])];

function bind(e: unknown, cls: string): unknown {
  if (!Array.isArray(e)) return e;
  if (e.length === 2 && e[0] === 'get' && e[1] === 'class') return cls;
  if (e.length === 2 && (e[0] === 'get' || e[0] === 'has') && e[1] === 'v') return [e[0], 'value'];
  // The data quality level `qa` (0 to 3) is TripleTrail's `quality` property (prop.{c}=quality).
  if (e.length === 2 && e[0] === 'get' && e[1] === 'qa') return QA_OF_TT;
  if (e[0] === 'literal') return e;
  return e.map((x) => bind(x, cls));
}
const forLayer = (id: string, v: unknown) => { const c = classOfLayer(id); return c ? bind(v, c) : v; };
function setPaint(logical: string, prop: string, v: unknown) {
  for (const id of ids(logical)) map.setPaintProperty(id, prop as never, forLayer(id, v) as never);
}
function setLayout(logical: string, prop: string, v: unknown) {
  for (const id of ids(logical)) map.setLayoutProperty(id, prop as never, forLayer(id, v) as never);
}
function setFilterAll(logical: string, f: ExpressionSpecification) {
  for (const id of ids(logical)) map.setFilter(id, forLayer(id, f) as ExpressionSpecification);
}

/** (Re)makes the per-class copies for the environment's classes; none for a 1.x environment. */
function rebuildClones(s: AppState = store.get()) {
  if (!map || !loaded) return;
  for (const id of Object.values(clones).flat()) if (map.getLayer(id)) map.removeLayer(id);
  clones = {};
  const cls = s.env && api.isTripleTrail(s.env) ? [...(s.meta?.classes ?? [])] : [];
  if (!cls.length) return;
  // Lowest draw order first: later layers are drawn on top.
  const order = cls.map((c, i) => ({ c: c.class, rank: drawOrder(c, i) })).sort((a, b) => a.rank - b.rank).map((x) => x.c);
  const specs = map.getStyle().layers;
  for (const logical of CLONED) {
    const spec = specs.find((l) => l.id === logical) as maplibregl.LayerSpecification & { 'source-layer'?: string; filter?: unknown };
    if (!spec) continue;
    clones[logical] = order.map((c) => `${logical}@${c}`);
    for (const c of order) {
      // Paint and layout too: the data quality halo's colour reads `qa` (TripleTrail's `quality`).
      const bound = (o: unknown) => (o ? Object.fromEntries(Object.entries(o as Record<string, unknown>).map(([k, v]) => [k, bind(v, c)])) : o);
      map.addLayer({ ...spec, id: `${logical}@${c}`, 'source-layer': c, ...(spec.filter ? { filter: bind(spec.filter, c) } : {}),
        ...('paint' in spec && spec.paint ? { paint: bound(spec.paint) } : {}),
        ...('layout' in spec && spec.layout ? { layout: bound(spec.layout) } : {}) } as maplibregl.LayerSpecification, logical);
    }
  }
  applyStyle(s);
}
const QA_SEVERITY: Record<number, 'violation' | 'warning' | 'info'> = { 3: 'violation', 2: 'warning', 1: 'info' };

function colorExpr(s: AppState): ExpressionSpecification | string {
  const cls = s.meta?.classes ?? [];
  if (!cls.length) return '#888';
  return ['match', ['get', 'class'], ...cls.flatMap((c) => [c.class, c.color]), '#888'] as unknown as ExpressionSpecification;
}

/** Draw order of a class (higher on top) from its shape's atlas:drawOrder; without one,
 *  classes earlier in the class list are drawn on top. Equal numbers are split by the class
 *  list too: with a tie MapLibre keeps the tile's feature order, which differs per tile. */
function drawOrder(c: ClassMeta, i: number): number {
  return c.draw_order != null ? c.draw_order - i / 1000 : -1000 - i;
}

function sortKeyExpr(s: AppState): ExpressionSpecification | number {
  const cls = s.meta?.classes ?? [];
  if (!cls.length) return 0;
  return ['match', ['get', 'class'], ...cls.flatMap((c, i) => [c.class, drawOrder(c, i)]), -2000] as unknown as ExpressionSpecification;
}

const LINE_W = [4, 1.2, 10, 2.5, 15, 5];
const CIRCLE_R = [4, 2.5, 10, 4.5, 15, 7];
/** Zoom-interpolated size, multiplied per feature by `mul` (an expression) in colour mode. */
function sized(stops: number[], mul?: ExpressionSpecification, add = 0): ExpressionSpecification {
  const out: unknown[] = ['interpolate', ['linear'], ['zoom']];
  for (let i = 0; i < stops.length; i += 2) {
    const v = mul ? ['*', stops[i + 1], mul] : stops[i + 1];
    out.push(stops[i], add ? ['+', v, add] : v);
  }
  return out as ExpressionSpecification;
}

const GEOM_FILTER: Record<string, ExpressionSpecification> = {
  'rinf-fill': geomIs('Polygon', 'MultiPolygon'),
  'rinf-line': geomIs('LineString', 'MultiLineString'),
  'rinf-line-casing': geomIs('LineString', 'MultiLineString'),
  'rinf-circle': geomIs('Point', 'MultiPoint'),
};

/** Paint, layout and filters of the data layers: class colours, or the "Colour by" theme. */
function applyStyle(s: AppState = store.get()) {
  if (!map || !map.getLayer('rinf-line')) return;
  const cls = colorExpr(s);
  const t = themeStyle(cls);
  const sort = sortKeyExpr(s);
  const sortKey = t ? (['+', sort, t.boost] as ExpressionSpecification) : sort;
  const op = t?.opacity ?? 1;
  setPaint('rinf-fill', 'fill-color', t?.color ?? cls);
  setPaint('rinf-fill', 'fill-outline-color', t?.color ?? cls);
  setPaint('rinf-fill', 'fill-opacity', t ? ['*', 0.45, t.opacity] : 0.35);
  setPaint('rinf-line', 'line-color', t?.color ?? cls);
  setPaint('rinf-line', 'line-opacity', op);
  setPaint('rinf-line', 'line-width', sized(LINE_W, t?.width));
  setPaint('rinf-circle', 'circle-color', t?.color ?? cls);
  setPaint('rinf-circle', 'circle-opacity', op);
  setPaint('rinf-circle', 'circle-stroke-opacity', op);
  setPaint('rinf-circle', 'circle-radius', sized(CIRCLE_R, t?.width));
  // A dark casing under coloured lines keeps light colours readable on the light map and
  // separates neighbouring lines on the dark one.
  setLayout('rinf-line-casing', 'visibility', t ? 'visible' : 'none');
  if (t) {
    setPaint('rinf-line-casing', 'line-color', casingColor());
    setPaint('rinf-line-casing', 'line-width', sized(LINE_W, t.width, 2));
    setPaint('rinf-line-casing', 'line-opacity', ['case', ['has', 'v'], t.opacity, 0]);
  }
  for (const id of [...DATA_LAYERS, 'rinf-line-casing']) {
    setFilterAll(id, t ? ['all', GEOM_FILTER[id], t.visible] : GEOM_FILTER[id]);
    const sk = id === 'rinf-fill' ? 'fill-sort-key' : id === 'rinf-circle' ? 'circle-sort-key' : 'line-sort-key';
    setLayout(id, sk, sortKey);
  }
}

/** Index of a class in the class list (lower = more important). */
function classRank(c: unknown): number {
  const i = (store.get().meta?.classes ?? []).findIndex((m) => m.class === c);
  return i < 0 ? 999 : i;
}

/** Draw order of a class on the map (higher = drawn on top). */
function drawRank(c: unknown): number {
  const cls = store.get().meta?.classes ?? [];
  const i = cls.findIndex((m) => m.class === c);
  return i < 0 ? -2000 : drawOrder(cls[i], i);
}

/** The query state of the map tiles: the app's query plus the classes forced on at every zoom. */
/** Search text shorter than this leaves the map's tiles unfiltered: one or two letters match
 *  most of RINF, and each change of the text redraws every tile on screen. */
const MAP_SEARCH_MIN_CHARS = 3;
/** Wait this long after the search text changes before the map's tiles follow it, so a word
 *  being typed doesn't send a round of tiles per letter (TripleTrail draws them a few at a time). */
const MAP_SEARCH_DELAY_MS = 600;
/** A click lists at most this many features of a spot that low-zoom tiles draw as one dot
 *  (a main station has a few dozen: its platform edges, tracks and locations). */
const MAX_SPOT = 60;
/** ... out of at most this many features of those classes in the click's box (lines included). */
const MAX_SPOT_LOOKUP = 300;

function tileState(s: AppState = store.get()) {
  const st = queryState(s, false);
  if (st.q && st.q.length < MAP_SEARCH_MIN_CHARS) delete st.q;
  return s.allZoom.length ? { ...st, all_zoom: s.allZoom } : st;
}

/** The tiles before an environment and its meta are known: an empty tile, not a URL on an
 *  unknown TripleTrail base (`undefined/tiles/…`), which a server may answer with its HTML page. */
const NO_TILES = 'data:application/x-protobuf;base64,';

function sourceSpec(): maplibregl.SourceSpecification {
  const s = store.get();
  return { type: 'vector', tiles: [s.env && s.meta ? queuedTiles(api.tilesUrl(tileState(s), s.colorBy)) : NO_TILES], minzoom: 0, maxzoom: 14 };
}

type RasterPaintKey = 'raster-brightness-max' | 'raster-saturation' | 'raster-contrast';

function basemapPaint(): Partial<Record<RasterPaintKey, number>> {
  return isDark()
    ? { 'raster-brightness-max': 0.72, 'raster-saturation': -0.5, 'raster-contrast': 0.1 }
    : { 'raster-saturation': -0.35 };
}

export function initMap(container: HTMLElement) {
  const s = store.get();
  const sl = { 'source-layer': SOURCE_LAYER };
  map = new maplibregl.Map({
    container,
    center: [s.view.lng, s.view.lat],
    zoom: s.view.zoom,
    attributionControl: false,
    style: {
      version: 8,
      sources: {
        osm: {
          type: 'raster', tileSize: 256, maxzoom: 19,
          tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
          attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        },
        orm: {
          type: 'raster', tileSize: 256, maxzoom: 19,
          tiles: ['a', 'b', 'c'].map((x) => `https://${x}.tiles.openrailwaymap.org/standard/{z}/{x}/{y}.png`),
          attribution: 'Rail overlay: &copy; <a href="https://www.openrailwaymap.org/">OpenRailwayMap</a> (CC-BY-SA 2.0)',
        },
        [SRC]: sourceSpec(),
        selection: { type: 'geojson', data: EMPTY },
        profile: { type: 'geojson', data: EMPTY },
        'profile-ops': { type: 'geojson', data: EMPTY },
      },
      layers: [
        { id: 'osm', type: 'raster', source: 'osm', paint: basemapPaint() },
        { id: 'orm', type: 'raster', source: 'orm', layout: { visibility: s.orm ? 'visible' : 'none' } },
        { id: 'rinf-fill', type: 'fill', source: SRC, ...sl, filter: geomIs('Polygon', 'MultiPolygon'),
          layout: { 'fill-sort-key': sortKeyExpr(s) },
          paint: { 'fill-color': colorExpr(s), 'fill-opacity': 0.35, 'fill-outline-color': colorExpr(s) } },
        { id: 'rinf-line-casing', type: 'line', source: SRC, ...sl, filter: geomIs('LineString', 'MultiLineString'),
          layout: { 'line-cap': 'round', 'line-join': 'round', visibility: 'none' },
          paint: { 'line-color': '#000', 'line-width': 4 } },
        { id: 'qa-line', type: 'line', source: SRC, ...sl, filter: hasIssue('LineString', 'MultiLineString', 'Polygon', 'MultiPolygon'),
          layout: { 'line-cap': 'round', 'line-join': 'round', visibility: s.qa ? 'visible' : 'none' },
          paint: { 'line-color': QA_COLOR, 'line-opacity': 0.75, 'line-width': ['interpolate', ['linear'], ['zoom'], 4, 4, 10, 7, 15, 12] } },
        { id: 'rinf-line', type: 'line', source: SRC, ...sl, filter: geomIs('LineString', 'MultiLineString'),
          layout: { 'line-cap': 'round', 'line-join': 'round', 'line-sort-key': sortKeyExpr(s) },
          paint: { 'line-color': colorExpr(s), 'line-width': ['interpolate', ['linear'], ['zoom'], 4, 1.2, 10, 2.5, 15, 5] } },
        { id: 'rinf-circle', type: 'circle', source: SRC, ...sl, filter: geomIs('Point', 'MultiPoint'),
          layout: { 'circle-sort-key': sortKeyExpr(s) },
          paint: {
            'circle-color': colorExpr(s),
            'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 2.5, 10, 4.5, 15, 7],
            'circle-stroke-color': '#fff', 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 4, 0.4, 10, 1.2],
          } },
        // Line profile: the sections in the strip, the hovered one, and their operational points.
        { id: 'profile-casing', type: 'line', source: 'profile', layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': '#111', 'line-width': ['interpolate', ['linear'], ['zoom'], 4, 4, 12, 9], 'line-opacity': 0.45 } },
        { id: 'profile-line', type: 'line', source: 'profile', layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': PROFILE_COLOR, 'line-width': ['interpolate', ['linear'], ['zoom'], 4, 2.5, 12, 5.5] } },
        { id: 'profile-hover', type: 'line', source: 'profile', filter: ['==', ['get', 'i'], -1],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': '#ffd400', 'line-width': ['interpolate', ['linear'], ['zoom'], 4, 5, 12, 10] } },
        { id: 'profile-ops', type: 'circle', source: 'profile-ops',
          paint: { 'circle-color': '#fff', 'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 2.5, 12, 5],
            'circle-stroke-color': PROFILE_COLOR, 'circle-stroke-width': 2 } },
        { id: 'qa-circle', type: 'circle', source: SRC, ...sl, filter: hasIssue('Point', 'MultiPoint'),
          layout: { visibility: s.qa ? 'visible' : 'none' },
          paint: {
            'circle-opacity': 0, 'circle-stroke-color': QA_COLOR,
            'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 5, 10, 8, 15, 11],
            'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 4, 1.5, 10, 2.5, 15, 3],
          } },
        { id: 'sel-fill', type: 'fill', source: 'selection', filter: geomIs('Polygon', 'MultiPolygon'),
          paint: { 'fill-color': '#ffd400', 'fill-opacity': 0.45 } },
        { id: 'sel-line-casing', type: 'line', source: 'selection', filter: geomIs('LineString', 'MultiLineString', 'Polygon', 'MultiPolygon'),
          layout: { 'line-cap': 'round', 'line-join': 'round' }, paint: { 'line-color': '#111', 'line-width': 9, 'line-opacity': 0.55 } },
        { id: 'sel-line', type: 'line', source: 'selection', filter: geomIs('LineString', 'MultiLineString', 'Polygon', 'MultiPolygon'),
          layout: { 'line-cap': 'round', 'line-join': 'round' }, paint: { 'line-color': '#ffd400', 'line-width': 5 } },
        { id: 'sel-circle', type: 'circle', source: 'selection', filter: geomIs('Point', 'MultiPoint'),
          paint: { 'circle-color': '#ffd400', 'circle-radius': 9, 'circle-stroke-color': '#111', 'circle-stroke-width': 2.5 } },
      ],
    },
  });
  if (import.meta.env.DEV) (window as unknown as { __map: maplibregl.Map }).__map = map; // for debugging / e2e
  // Zoom buttons (with "zoom to results") and the layers menu live in index.html; stack them top right.
  for (const id of ['map-ctrl-nav', 'map-ctrl-layers']) {
    const el = document.getElementById(id);
    if (el) map.addControl({ onAdd: () => el, onRemove: () => el.remove() }, 'top-right');
  }
  const zoomIn = document.getElementById('zoom-in') as HTMLButtonElement | null;
  const zoomOut = document.getElementById('zoom-out') as HTMLButtonElement | null;
  zoomIn?.addEventListener('click', (e) => map.zoomIn({}, { originalEvent: e }));
  zoomOut?.addEventListener('click', (e) => map.zoomOut({}, { originalEvent: e }));
  const zoomLimits = () => {
    const z = map.getZoom();
    if (zoomIn) zoomIn.disabled = z >= map.getMaxZoom();
    if (zoomOut) zoomOut.disabled = z <= map.getMinZoom();
  };
  map.on('zoom', zoomLimits);
  zoomLimits();
  map.addControl(new maplibregl.ScaleControl({ unit: 'metric' }), 'bottom-left');
  // The current zoom, by the scale: classes appear from their own zoom (see the class list).
  const zoomLevel = document.createElement('div');
  zoomLevel.className = 'maplibregl-ctrl zoom-level';
  zoomLevel.title = 'Map zoom level (the first number after map= in the link)';
  const showZoom = () => { zoomLevel.textContent = `Zoom ${map.getZoom().toFixed(1)}`; };
  map.on('zoom', showZoom);
  showZoom();
  map.addControl({ onAdd: () => zoomLevel, onRemove: () => zoomLevel.remove() }, 'bottom-left');
  // Raster basemap failures (offline, blocked hosts) are not fatal; keep the console clean.
  map.on('error', (e) => {
    const { sourceId: src, tile } = e as { sourceId?: string; tile?: maplibregl.Tile };
    if (src === SRC && tile) { const { z, x, y } = tile.tileID.canonical; failedTiles.set(`${z}/${x}/${y}`, { z, x, y }); }
    if (src === 'osm' || src === 'orm' || src?.startsWith('x-')) return; // x-: deployer layers (extra-layers.ts)
    console.warn('map:', e.error?.message ?? e);
  });
  onThemeChange((dark) => {
    for (const [k, v] of Object.entries(basemapPaint()) as [RasterPaintKey, number][]) map.setPaintProperty('osm', k, v);
    if (!dark) for (const k of ['raster-brightness-max', 'raster-contrast'] as const) map.setPaintProperty('osm', k, undefined);
  });
  // Theme colours, hidden legend entries and the highlighted entry (also called on theme switch).
  onThemeStyleChange(() => applyStyle());

  wireInteraction(container);

  const onMoveEnd = debounce(() => {
    const c = map.getCenter();
    const b = map.getBounds();
    store.set({
      view: { lng: c.lng, lat: c.lat, zoom: map.getZoom() },
      bbox: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map((v) => +v.toFixed(5)) as AppState['bbox'],
    });
  }, 300);
  map.on('moveend', onMoveEnd);
  // Added once we know whether this instance has a privacy statement to link.
  hasPrivacy.then((ok) => map.addControl(new maplibregl.AttributionControl({
    compact: true,
    customAttribution: ok ? `<a href="${PRIVACY_URL}" target="_blank" rel="noopener">Privacy</a>` : undefined,
  })));
  // The first real tile URL waits for the empty first tiles (refreshData); 'idle' covers tiles
  // dropped by a move of the map, which end without an event of their own.
  const firstTiles = () => { if (!tilesUrlNow) refreshData(); };
  map.on('sourcedata', (e) => { if (e.sourceId === SRC) firstTiles(); });
  map.on('idle', firstTiles);
  map.on('load', () => {
    loaded = true; applyStyle(); rebuildClones(); onMoveEnd(); refreshData();
    for (const fn of loadWaiters.splice(0)) fn(map);
  });

  store.subscribe((s, prev) => {
    if (changed(s, prev, 'meta', 'env')) rebuildClones(s);
    if (changed(s, prev, 'meta', 'colorBy')) applyStyle(s); // theme / hidden entries: onThemeStyleChange
    if (changed(s, prev, 'orm')) map.setLayoutProperty('orm', 'visibility', s.orm ? 'visible' : 'none');
    if (changed(s, prev, 'qa')) for (const id of QA_LAYERS) setLayout(id, 'visibility', s.qa ? 'visible' : 'none');
    // `meta` too: the tile URL lists the environment's classes, known only once its meta is in
    // (after a switch of environment the tiles otherwise kept asking without them).
    if (s.env === prev.env && preparing(prev) && !preparing(s)) tilesUrlNow = ''; // its tiles can have failed: ask again
    if (changed(s, prev, 'env', 'meta', 'classes', 'filters', 'validity', 'graphs', 'colorBy', 'allZoom')) refreshData();
    else if (changed(s, prev, 'q')) refreshDataSoon();
    if (changed(s, prev, 'q') && !isApplyingUrl()) void zoomToSearch(s); // a link or Back keeps its own view
  });
  return map;
}

let tilesUrlNow = '';
/** Tiles that ended in an error since the last tile URL. */
const failedTiles = new Map<string, { z: number; x: number; y: number }>();
let refreshTimer: ReturnType<typeof setTimeout> | undefined;

/** Point the data source at the current query state. */
function refreshData() {
  clearTimeout(refreshTimer);
  const s = store.get();
  // Wait for the environment's meta: the tile URL lists its classes, and a URL without them
  // would load every tile on screen twice after each switch of environment.
  if (!s.env || !s.meta) return;
  const url = api.tilesUrl(tileState(s), s.colorBy);
  if (url === tilesUrlNow) return; // e.g. a search text still too short for the map
  // As soon as the source exists (before 'load'), so no tiles are fetched without an environment.
  // Remembered only once set: an environment known before the map's style is in would otherwise
  // never reach the source (the 'load' handler's refreshData saw the same URL and stopped there).
  const src = map.getSource(SRC) as maplibregl.VectorTileSource | undefined;
  if (!src) return;
  // Not while the empty first tiles (NO_TILES) are loading: MapLibre would only read their data
  // again once they are in, not fetch the new URL, and the map stayed empty (#271). The source's
  // events call this again when they are. Later tiles go through the queue, which redirects them.
  if (!tilesUrlNow && !map.isSourceLoaded(SRC)) return;
  tilesUrlNow = url;
  src.setTiles([queuedTiles(url)]);
  // MapLibre never asks a failed tile again after setTiles (it marks the tile as loading and then
  // waits for a load that nobody started), so its place on the map stayed empty.
  const failed = [...failedTiles.values()];
  failedTiles.clear();
  if (failed.length) map.refreshTiles(SRC, failed);
}

let searchZoom: AbortController | undefined;

/** After a new search text, fit the map to the extent of everything it matches (the same
 *  extent as the "Zoom to results" button). A text too short for the map, or one that matches
 *  nothing located, leaves the map where it is. */
async function zoomToSearch(s: AppState) {
  searchZoom?.abort();
  if (!s.env || s.q.trim().length < MAP_SEARCH_MIN_CHARS) return;
  const ctl = searchZoom = new AbortController();
  try {
    const { bbox } = await api.extent(queryState(s, false), ctl.signal);
    if (bbox && !ctl.signal.aborted && store.get().q === s.q) fitBbox(bbox);
  } catch { /* aborted, or the extent failed: the results list shows the error */ }
}

/** refreshData once the search text has stopped changing for MAP_SEARCH_DELAY_MS. */
function refreshDataSoon() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(refreshData, MAP_SEARCH_DELAY_MS);
}

function wireInteraction(container: HTMLElement) {
  const tip = document.createElement('div');
  tip.className = 'map-tip';
  tip.hidden = true;
  container.append(tip);

  /** Distinct features under the pointer, the one drawn on top first. */
  const pickFeatures = (pt: maplibregl.PointLike): MapGeoJSONFeature[] => {
    const [x, y] = Array.isArray(pt) ? pt : [(pt as maplibregl.Point).x, (pt as maplibregl.Point).y];
    const pad = 5;
    const layers = [...DATA_LAYERS.flatMap(ids), ...overlayLayers.filter((id) => map.getLayer(id) && map.getLayoutProperty(id, 'visibility') !== 'none')];
    const fs = map.queryRenderedFeatures([[x - pad, y - pad], [x + pad, y + pad]], { layers });
    // TripleTrail tiles: the class is the source layer and the colour value is `value`.
    // Generalised low-zoom tiles carry a number in place of the IRI: the id /tiles/iris resolves.
    for (const f of fs) {
      if (!classOfLayer(f.layer.id) && (f.properties.class != null || !f.sourceLayer || f.sourceLayer === 'features')) continue;
      const { iri, ...p } = f.properties;
      f.properties = { ...p, class: f.sourceLayer, ...(typeof iri === 'number' ? { id: iri } : iri != null ? { iri } : {}),
        ...(p.value != null ? { v: p.value } : {}) };
    }
    // Prefer points over lines over polygons (points are drawn on top), then the class
    // drawn on top (its draw order). Overlay lines rank like data lines. The line profile
    // (sections of line while picking sections) and the vehicle check can ask for one class first.
    const prefer = preferClass ?? softPrefer;
    const rank = (f: MapGeoJSONFeature) => (prefer && f.properties.class === prefer ? -100 : 0)
      + DATA_LAYERS.length - DATA_LAYERS.indexOf(overlayLayers.includes(f.layer.id) ? 'rinf-line' : logicalOf(f.layer.id));
    fs.sort((a, b) => rank(a) - rank(b) || drawRank(b.properties.class) - drawRank(a.properties.class));
    // A feature comes back once per tile (and per layer) it is drawn in.
    const seen = new Set<string>();
    return fs.filter((f) => {
      const k = String(f.properties.iri ?? `${f.properties.class}#${f.properties.id ?? f.id}`);
      if (seen.has(k)) return false;
      seen.add(k);
      return true;
    });
  };
  /** TripleTrail's tiles carry no labels: look them up by IRI in a box around the pointer,
   *  as 1.x's tiles had them. Low-zoom tiles carry numbers, not IRIs: those stay unlabelled. */
  const labels = new Map<string, string>();
  let labelsEnv = '';
  const withLabels = async (fs: MapGeoJSONFeature[], pt: maplibregl.Point, signal?: AbortSignal) => {
    const env = store.get().env;
    if (!env || !api.isTripleTrail(env)) return fs;
    const { validity } = store.get(); // says whether the names carry their period
    if (labelsEnv !== `${env}|${validity}`) { labels.clear(); labelsEnv = `${env}|${validity}`; }
    const missing = fs.filter((f) => f.properties.iri && f.properties.label == null && !labels.has(String(f.properties.iri)));
    if (missing.length) {
      // The box of the drawn geometries (as cut to their tiles): it meets every one of them.
      const pad = 6;
      const sw = map.unproject([pt.x - pad, pt.y + pad]);
      const ne = map.unproject([pt.x + pad, pt.y - pad]);
      const box: [number, number, number, number] = [sw.lng, sw.lat, ne.lng, ne.lat];
      const grow = (c: unknown): void => {
        if (Array.isArray(c) && typeof c[0] === 'number') {
          box[0] = Math.min(box[0], c[0]); box[1] = Math.min(box[1], c[1] as number);
          box[2] = Math.max(box[2], c[0]); box[3] = Math.max(box[3], c[1] as number);
        } else if (Array.isArray(c)) c.forEach(grow);
      };
      for (const f of missing) if ('coordinates' in f.geometry) grow(f.geometry.coordinates);
      const cols = [...new Set(missing.map((f) => String(f.properties.class)))];
      const got = await api.labelsIn(env, cols, box, validity, signal).catch((e) => {
        if (signal?.aborted && !(signal.reason instanceof DOMException && signal.reason.name === 'TimeoutError')) throw e;
        return new Map<string, string>(); // failed or timed out: label from the IRIs below
      });
      if (labels.size > 5000) labels.clear();
      for (const [iri, l] of got) labels.set(iri, l);
    }
    // Not found (past the lookup's 500 features, or it timed out): its IRI's last part for now,
    // not cached, so the next hover or click asks again.
    for (const f of fs) {
      const iri = f.properties.iri;
      if (iri == null || f.properties.label != null) continue;
      f.properties = { ...f.properties, label: labels.get(String(iri)) ?? String(iri).replace(/^.*[/#]/, '') };
    }
    return fs;
  };
  /** Features a click can choose between: those drawn like the top one (point, line or area)
   *  with a label. Tracks share their section of line's geometry, so without a choice
   *  only the top one could ever be opened. A click first lists the points behind a low-zoom dot (unthin). */
  const clickChoices = (fs: MapGeoJSONFeature[]): MapGeoJSONFeature[] => {
    if (fs.length < 2 || clickHook || (softPrefer && fs[0].properties.class === softPrefer)) return fs.slice(0, 1);
    const kind = (f: MapGeoJSONFeature) => overlayLayers.includes(f.layer.id) ? 'rinf-line' : logicalOf(f.layer.id);
    const same = fs.filter((f) => kind(f) === kind(fs[0]));
    if (!same.every((f) => f.properties.label)) return fs.slice(0, 1);
    return same.sort((a, b) => classRank(a.properties.class) - classRank(b.properties.class)
      || String(a.properties.label).localeCompare(String(b.properties.label), undefined, { numeric: true }));
  };

  /** A point of a low-zoom tile: TripleTrail draws one dot per spot and class there, numbered
   *  (no IRI), so the points of that class that share its spot are not in the tile at all. */
  const isThinned = (f: MapGeoJSONFeature) => f.properties.iri == null && f.geometry.type === 'Point'
    && !overlayLayers.includes(f.layer.id);
  /** The thinned points under a click, listed one by one (with their labels) from TripleTrail:
   *  every point of their classes in the click's box that the filters let through. More than
   *  MAX_SPOT there (a click on a country-wide view) keeps the dots as they are. */
  const unthin = async (fs: MapGeoJSONFeature[], pt: maplibregl.Point, signal: AbortSignal): Promise<MapGeoJSONFeature[]> => {
    const thin = fs.filter(isThinned);
    const env = store.get().env;
    if (!thin.length || !env || !api.isTripleTrail(env)) return fs;
    const byClass = new Map(thin.map((f) => [String(f.properties.class), f]));
    const pad = 5; // as pickFeatures
    const sw = map.unproject([pt.x - pad, pt.y + pad]);
    const ne = map.unproject([pt.x + pad, pt.y - pad]);
    let found: { iri: string; collection: string; label: string }[];
    try {
      const r = await api.featuresIn(tileState(), [...byClass.keys()], [sw.lng, sw.lat, ne.lng, ne.lat], MAX_SPOT_LOOKUP, signal);
      if (r.total > MAX_SPOT_LOOKUP) return fs;
      // Only the points in the box: a line of the same class that crosses it (a running track)
      // is in the tile already, and its position here (a point along it) lies elsewhere.
      const m = 2e-5; // the list's coordinates are rounded
      const inBox = (x: { lon: number | null; lat: number | null }) => x.lon != null && x.lat != null
        && x.lon >= sw.lng - m && x.lon <= ne.lng + m && x.lat >= sw.lat - m && x.lat <= ne.lat + m;
      found = r.features.filter((x) => byClass.has(x.collection) && inBox(x));
      if (found.length > MAX_SPOT) return fs;
    } catch { return fs; } // failed or timed out: the dots as drawn
    const listed = new Set(found.map((x) => x.collection));
    const spread = found.map((x) => {
      const dot = byClass.get(x.collection)!;
      // The dot's own geometry and layer; its number and data quality were for one of them only.
      const f = Object.assign(Object.create(Object.getPrototypeOf(dot)), dot) as MapGeoJSONFeature;
      f.id = undefined;
      f.properties = { class: x.collection, iri: x.iri, label: x.label, listed: true };
      return f;
    });
    // The listed features take the place of the first dot they replace, in the draw order.
    const out: MapGeoJSONFeature[] = [];
    for (const f of fs) {
      if (!isThinned(f) || !listed.has(String(f.properties.class))) out.push(f);
      else if (spread.length) out.push(...spread.splice(0));
    }
    return out;
  };

  const picker = document.createElement('div');
  picker.className = 'map-picker';
  picker.setAttribute('role', 'menu');
  picker.hidden = true;
  container.append(picker);
  const closePicker = () => { if (!picker.hidden) { picker.hidden = true; picker.replaceChildren(); } };
  picker.addEventListener('keydown', (e) => {
    const items = [...picker.querySelectorAll<HTMLButtonElement>('button')];
    const i = items.indexOf(document.activeElement as HTMLButtonElement);
    if (e.key === 'Escape') { e.stopPropagation(); closePicker(); map.getCanvas().focus(); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length]?.focus();
    }
  });
  document.addEventListener('pointerdown', (e) => { if (!picker.contains(e.target as Node)) closePicker(); }, true);
  map.on('movestart', closePicker);

  const classMeta = (f: MapGeoJSONFeature) => store.get().meta?.classes.find((c) => c.class === f.properties.class);

  const openFeature = (f: MapGeoJSONFeature, detailTab: 'describe' | 'properties') => {
    if (clickHook?.({ iri: f.properties.iri as string | undefined, id: (f.properties.id ?? f.id) as string | number | undefined,
      class: String(f.properties.class ?? '') })) return;
    if (f.properties.iri) { store.set({ selected: String(f.properties.iri), detailTab }); return; }
    // Low-zoom tiles only carry id + class.
    const id = f.properties.id ?? f.id;
    if (id == null) return;
    api.featureById(store.get().env, id as number, undefined, String(f.properties.class ?? '')).then((ft) => store.set({ selected: ft.iri, detailTab }))
      .catch((err) => console.warn('feature lookup failed', err));
  };

  const showPicker = (fs: MapGeoJSONFeature[], at: maplibregl.Point, detailTab: 'describe' | 'properties') => {
    picker.replaceChildren();
    const head = document.createElement('div');
    head.className = 'map-picker-head';
    // With the data quality layer on, mark the features that have issues, as the map does.
    // Features listed from behind a low-zoom dot carry no data quality: nothing is said about it then.
    const qaOn = store.get().qa && !!store.get().meta?.quality?.enabled && !fs.some((f) => f.properties.listed);
    const level = (f: MapGeoJSONFeature) => Number(f.properties.qa ?? QA_LEVEL[String(f.properties.quality)] ?? 0);
    const sevOf = (f: MapGeoJSONFeature) => qaOn ? QA_SEVERITY[level(f)] : undefined;
    const issues = fs.filter((f) => sevOf(f)).length;
    head.textContent = `${fs.length} features here` + (qaOn ? `, ${issues || 'none'} with data issues` : '');
    picker.append(head);
    for (const f of fs) {
      const meta = classMeta(f);
      const b = document.createElement('button');
      b.type = 'button';
      b.setAttribute('role', 'menuitem');
      const sw = document.createElement('span');
      sw.className = 'swatch';
      sw.style.background = meta?.color ?? '#888';
      const name = document.createElement('span');
      name.className = 'map-picker-label';
      name.textContent = String(f.properties.label);
      const cls = document.createElement('small');
      cls.textContent = meta?.label ?? String(f.properties.class ?? '');
      b.append(sw, name, cls);
      const sev = sevOf(f);
      if (sev) {
        const dot = document.createElement('i');
        dot.className = `qa-dot sev-${sev}`;
        dot.title = `Data quality: worst issue is a ${sev}`;
        dot.setAttribute('role', 'img');
        dot.setAttribute('aria-label', `Data quality ${sev}`);
        b.append(dot);
      }
      b.addEventListener('click', (e) => {
        closePicker();
        openFeature(f, e.ctrlKey || e.metaKey ? 'describe' : detailTab);
      });
      picker.append(b);
    }
    tip.hidden = true;
    picker.hidden = false;
    const x = at.x + 4 + picker.offsetWidth > container.clientWidth ? Math.max(0, at.x - 4 - picker.offsetWidth) : at.x + 4;
    const y = at.y + 4 + picker.offsetHeight > container.clientHeight ? Math.max(0, at.y - 4 - picker.offsetHeight) : at.y + 4;
    picker.style.transform = `translate(${x}px, ${y}px)`;
    picker.querySelector('button')?.focus({ preventScroll: true });
  };

  let hoverAbort: AbortController | null = null;
  let hoverAt: maplibregl.Point | null = null;
  const fetchHoverLabels = debounce(() => {
    const at = hoverAt;
    if (!at || !picker.hidden) return;
    hoverAbort?.abort();
    hoverAbort = new AbortController();
    const signal = hoverAbort.signal;
    void withLabels(pickFeatures(at), at, signal).then(() => {
      if (!signal.aborted && hoverAt === at && !tip.hidden) showTip(at, false);
    }).catch(() => { /* the tooltip keeps the class name */ });
  }, 120);
  map.on('mousemove', (e) => { hoverAt = e.point; showTip(e.point, true); });
  const showTip = (point: maplibregl.Point, fetchLabels: boolean) => {
    const e = { point };
    if (!picker.hidden) return;
    const fs = pickFeatures(e.point);
    for (const f of fs) {
      const l = f.properties.iri != null && f.properties.label == null ? labels.get(String(f.properties.iri)) : undefined;
      if (l != null) f.properties = { ...f.properties, label: l };
    }
    if (fetchLabels && fs.some((f) => f.properties.iri != null && f.properties.label == null)) fetchHoverLabels();
    const f = fs[0];
    map.getCanvas().style.cursor = f ? 'pointer' : '';
    if (!f) { tip.hidden = true; return; }
    const meta = store.get().meta?.classes.find((c) => c.class === f.properties.class);
    tip.replaceChildren();
    const sw = document.createElement('span');
    sw.className = 'swatch';
    sw.style.background = meta?.color ?? '#888';
    const strong = document.createElement('strong');
    strong.textContent = String(f.properties.label ?? meta?.label ?? f.properties.class ?? '');
    const small = document.createElement('small');
    small.textContent = f.properties.label ? meta?.label ?? String(f.properties.class ?? '') : 'Click for details';
    tip.append(strong, document.createElement('br'), sw, small);
    const val = describeValue(f.properties);
    if (val) {
      const vs = document.createElement('span');
      vs.className = 'swatch';
      vs.style.background = val[0];
      const vt = document.createElement('small');
      vt.textContent = val[1];
      tip.append(document.createElement('br'), vs, vt);
    }
    const more = clickChoices(fs).length - 1;
    if (more > 0) {
      const m = document.createElement('small');
      m.className = 'tip-note';
      m.textContent = `+${more} more here, click to choose`;
      tip.append(document.createElement('br'), m);
    }
    const note = tipNote?.(f);
    if (note) {
      const n = document.createElement('small');
      n.className = 'tip-note';
      n.textContent = note;
      tip.append(document.createElement('br'), n);
    }
    tip.hidden = false;
    // Keep the tooltip inside the map: flip to the left/top near the edges.
    const x = e.point.x + 14 + tip.offsetWidth > container.clientWidth ? e.point.x - 14 - tip.offsetWidth : e.point.x + 14;
    const y = e.point.y + 14 + tip.offsetHeight > container.clientHeight ? e.point.y - 14 - tip.offsetHeight : e.point.y + 14;
    tip.style.transform = `translate(${x}px, ${y}px)`;
  };
  map.getCanvas().addEventListener('mouseleave', () => { tip.hidden = true; hoverAt = null; hoverAbort?.abort(); });

  map.on('mousemove', 'profile-line', (e) => {
    const i = e.features?.[0]?.properties?.i;
    profileHoverCb?.(typeof i === 'number' ? i : null);
  });
  map.on('mouseleave', 'profile-line', () => profileHoverCb?.(null));

  map.on('click', async (e) => {
    let picked = pickFeatures(e.point);
    if (!clickHook && (picked.length > 1 || picked.some(isThinned))) {
      // At most 2 s for the names: then the menu shows IRIs rather than waiting on.
      const signal = AbortSignal.timeout(2000);
      picked = await withLabels(await unthin(picked, e.point, signal), e.point, signal);
    }
    const fs = clickChoices(picked);
    if (!fs.length) return;
    const detailTab = e.originalEvent.ctrlKey || e.originalEvent.metaKey ? 'describe' : 'properties';
    if (fs.length > 1) showPicker(fs, e.point, detailTab);
    else openFeature(fs[0], detailTab);
  });
}

// ---------- line profile ----------
export interface ClickedFeature { iri?: string; id?: string | number; class: string }
let clickHook: ((f: ClickedFeature) => boolean) | null = null;
let preferClass: string | null = null;
let profileHoverCb: ((i: number | null) => void) | null = null;

/** While set, map clicks on data features go here first; returning true skips opening the detail panel.
 *  `prefer`: a class picked before any other under the pointer (hover and click). */
export function setClickHook(fn: ((f: ClickedFeature) => boolean) | null, prefer: string | null = null) {
  clickHook = fn;
  preferClass = fn ? prefer : null;
}
let softPrefer: string | null = null;
/** A class picked before any other under the pointer, opened straight away without the
 *  "features here" menu (sections of line while the vehicle check is on). */
export function setPreferredClass(cls: string | null) { softPrefer = cls; }
export function onProfileHover(fn: (i: number | null) => void) { profileHoverCb = fn; }

/** Sections (with property `i` = index in the strip) and operational points of the line profile. */
export function setProfileData(sections: GeoJSON.FeatureCollection, points: GeoJSON.FeatureCollection) {
  const set = () => {
    (map.getSource('profile') as GeoJSONSource).setData(sections);
    (map.getSource('profile-ops') as GeoJSONSource).setData(points);
  };
  if (loaded) set(); else map.once('load', set);
}

export function setProfileHover(i: number | null) {
  if (map?.getLayer('profile-hover')) map.setFilter('profile-hover', ['==', ['get', 'i'], i ?? -1]);
}

/** Pick up a container size change (panel opened or resized). */
export function resizeMap() { map?.resize(); }

export function setSelectionGeometry(g: GeoJSON.Geometry | null) {
  if (!map) return;
  const src = map.getSource('selection') as GeoJSONSource | undefined;
  src?.setData(g ? { type: 'Feature', geometry: g, properties: {} } : EMPTY);
}

/** Moves the map to a view from a link (Back / Forward), unless it is already there. */
export function jumpToView(v: MapView) {
  if (!map) return;
  const c = map.getCenter();
  if (Math.abs(c.lng - v.lng) < 1e-5 && Math.abs(c.lat - v.lat) < 1e-5 && Math.abs(map.getZoom() - v.zoom) < 0.01) return;
  map.jumpTo({ center: [v.lng, v.lat], zoom: v.zoom });
}

/** Flies to a place. Without MapLibre's `essential`, so that it (and fitBounds) jumps for who asked
 *  their system for less motion. */
export function flyTo(lon: number, lat: number, minZoom = 12) {
  map.resize(); // pick up layout changes (e.g. detail panel just opened) before animating
  map.flyTo({ center: [lon, lat], zoom: Math.max(map.getZoom(), minZoom) });
}

export function fitGeometry(g: GeoJSON.Geometry) {
  const coords: number[][] = [];
  const walk = (c: unknown): void => {
    if (Array.isArray(c) && typeof c[0] === 'number') coords.push(c as number[]);
    else if (Array.isArray(c)) c.forEach(walk);
  };
  walk('coordinates' in g ? g.coordinates : []);
  if (!coords.length) return;
  const xs = coords.map((c) => c[0]), ys = coords.map((c) => c[1]);
  fitBbox([Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], 13);
}

export function fitBbox(b: [number, number, number, number], maxZoom = 14) {
  if (b[0] === b[2] && b[1] === b[3]) { flyTo(b[0], b[1], Math.min(maxZoom, 13)); return; }
  map.resize();
  map.fitBounds([[b[0], b[1]], [b[2], b[3]]], { padding: 40, maxZoom });
}
