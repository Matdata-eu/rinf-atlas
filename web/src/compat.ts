// Vehicle compatibility: the "Vehicle check" map panel (profiles kept in this browser), the
// green / yellow / orange / red thematic layer of sections of line, its map legend, and the
// explanation shown in the detail panel. Self-contained: its own source and layers.
// The profile shown on the map is mirrored in store.vehicle (its content, so a shared link
// carries it); a profile that arrives with a link is used as is and can be saved.
// In train mode the check runs for a train of vehicle profiles; the API combines their
// values, and a link carries the combined values (the composition is shared as a JSON file).
import type * as maplibregl from 'maplibre-gl';
import type { ExpressionSpecification, FilterSpecification, MapGeoJSONFeature } from 'maplibre-gl';
import {
  api, isAbort, routingBase, type CompatCheck, type CompatColour, type CompatCombined, type CompatExplain, type CompatInput,
  type CompatResponse, type CompatRule, type CompatRules, type Feature, type TermCount, type TermValue, type VehicleValues,
} from './api';
import { routingLink } from './routing-link';
import {
  acceptDisclaimer, COMPAT_DISCLAIMER, COMPAT_DISCLAIMER_SHORT, COMPAT_DISCLAIMER_TITLE, disclaimerAccepted,
} from './disclaimer';
import { addPickableLayer, onMapReady, OVERLAY_BEFORE, setPreferredClass, setTipNote } from './map';
import { changed, debounce, fmt, h, store, unitLabel, type SharedVehicle } from './state';
import * as V from './vehicles';
import { explainButton } from './compat-explain';
import { eratvSection } from './eratv';
import * as TE from './train-editor';

const SRC = 'compat';
/** TripleTrail only: the same tiles again, for their generalised features (see ensureLayers). */
const SRC_LOW = 'compat-low';
const LAYERS = ['compat-casing', 'compat-line', 'compat-some', 'compat-low-casing', 'compat-low-line', 'compat-low-some', 'compat-op'];
/** Operational points coloured from their own tracks (rinf-atlas#202), from TripleTrail's tiles of the class. */
const SRC_OP = 'compat-op';
const OP_CLASS = 'operational-point';
const OP_MINZOOM = 8;
const COLOUR: Record<CompatColour, string> = { green: '#12b76a', yellow: '#f5b301', orange: '#c2410c', red: '#e5484d' };
const CODE: Record<CompatColour, number> = { green: 0, yellow: 1, red: 2, orange: 3 };
/** Best first, as the legend lists them (rinf-atlas#163: orange between unknown and not compatible). */
const ORDER = ['green', 'yellow', 'orange', 'red'] as const;
const STATUS_TEXT: Record<CompatColour, string> = {
  green: 'Compatible', yellow: 'Compatible as far as known', orange: 'Compatible with conditions', red: 'Not compatible',
};
const STATUS_HELP: Record<CompatColour, string> = {
  green: 'at least one running track meets every filled-in characteristic',
  yellow: 'no track fails, but some characteristics are not certain (RINF has no data, or what it has does not settle it)',
  orange: 'the best running track fails only operational characteristics (a condition the railway undertaking handles in its planning) or limits the infrastructure manager can accept on request (an exceptional transport)',
  red: 'every running track fails at least one technical characteristic (an electric vehicle fails on a track without a contact line)',
};
const RESULT_TEXT: Record<CompatCheck['result'], string> = { ok: 'Compatible', unknown: 'No data', conditions: 'With conditions', fail: 'Not compatible' };
/** Unknown next to a value of the track is not a gap in the data: the value does not settle it. */
const resultText = (c: CompatCheck) => (c.result === 'unknown' && c.values.length ? 'Not certain' : RESULT_TEXT[c.result]);
const RESULT_ICON: Record<CompatCheck['result'], string> = { ok: '✓', unknown: '?', conditions: '!', fail: '✗' };
/** The kinds of rule, in the order the detail lists them (rinf-atlas#163). */
const KIND_TEXT = {
  technical: 'Technical: the vehicle cannot run there',
  exceptional: 'Exceptional transport: the infrastructure manager can accept it on request',
  operational: 'Operational: the railway undertaking handles it in its planning',
} as const;
type RuleKind = keyof typeof KIND_TEXT;
const kindOf = (x: { category?: string; derogable?: boolean } | undefined): RuleKind =>
  x?.category === 'operational' ? 'operational' : x?.derogable ? 'exceptional' : 'technical';
export const RULE_HELP = 'A section of line is green when at least one of its running tracks is compatible with every ' +
  'characteristic you filled in, yellow when no track is incompatible but some characteristics could not be checked ' +
  'because the section has no data for them, orange when the best track fails only characteristics that leave the ' +
  'vehicle compatible with conditions (an operational condition the railway undertaking handles, such as a lower speed ' +
  'or a brake switched off, or an exceptional transport the infrastructure manager can accept, such as out of gauge or ' +
  'above the line category), and red when every track fails at least one technical characteristic. ' +
  'A track without a contact line is incompatible with an electric vehicle (energy supply, pantograph, contact wire and ' +
  'current), unless you add “Not electrified” to its energy supply systems for a bi-mode vehicle. ' +
  'Characteristics left empty are not checked.';
const TOP_N = 8;

const pane = document.getElementById('pane-vehicle') as HTMLElement;

let saved = V.loadSaved();
let rules: CompatRules | null = null;
let rulesEnv = '';
let rulesErr: string | null = null;
let result: CompatResponse | null = null;
let resultErr: string | null = null;
let busy = false;
let ctl: AbortController | null = null;
/** feature id (as string) -> colour, from the last result. */
const statusById = new Map<string, CompatColour>();
/** TripleTrail's low-zoom number of each section (featureNumber), for the hover tooltip. */
const statusByNumber = new Map<number, CompatColour>();
/** Operational point IRI -> colour from its own tracks, and its worst track's where only some fit (rinf-atlas#202). */
const opById = new Map<string, CompatColour>();
const opWorstById = new Map<string, CompatColour>();
/** Points already asked for with the current result, and the request under way. */
const opAsked = new Set<string>();
let opCtl: AbortController | null = null;

/** The status of the operational points the map shows (rinf-atlas#202): only those in view from
 *  zoom OP_MINZOOM, so a check does not send every point of the network. */
async function loadPoints() {
  const m = mapRef;
  const env = store.get().env;
  if (!m || !result || !saved.show || !env || m.getZoom() < OP_MINZOOM || !m.getSource(SRC_OP)) return;
  const iris = [...new Set(m.querySourceFeatures(SRC_OP, { sourceLayer: OP_CLASS })
    .map((f) => f.properties?.iri).filter((x): x is string => typeof x === 'string' && !opAsked.has(x)))].slice(0, 5000);
  if (!iris.length) return;
  for (const x of iris) opAsked.add(x);
  const mine = result;
  opCtl = new AbortController();
  try {
    const r = await api.compatPoints(env, checkInput(), iris, opCtl.signal);
    if (mine !== result || mapRef !== m) return;
    for (const [id, pt] of Object.entries(r.points)) {
      if (!pt) continue;
      opById.set(id, pt.status);
      if (pt.worst) opWorstById.set(id, pt.worst);
      m.setFeatureState({ source: SRC_OP, sourceLayer: OP_CLASS, id }, { s: CODE[pt.status], ...(pt.worst ? { w: CODE[pt.worst] } : {}) });
    }
  } catch (e) {
    if (!isAbort(e)) for (const x of iris) opAsked.delete(x);
  }
}
const loadPointsSoon = debounce(loadPoints, 300);
/** feature id -> the colour of its worst track, where only some tracks have its status (rinf-atlas#165). */
const worstById = new Map<string, CompatColour>();
const SOME_TEXT = 'Some tracks only';
const SOME_HELP = 'striped: only some running tracks have the colour, the stripes show the worst track. A train in normal operation uses the track of its direction, so check which tracks pass';
const OP_HELP = `dots, from zoom level ${OP_MINZOOM}: an operational point in the colour of its best own track or siding, ringed in the worst one's where only some fit; points without indexed tracks have no dot`;
const someSwatch = () => h('span', { class: 'compat-swatch compat-some', 'aria-hidden': 'true' });
/** Detail-panel blocks to refresh when the result changes. */
const liveBlocks = new Set<{ el: HTMLElement; feature: Feature }>();
const expandedRules = new Set<string>();
const openRules = new Set<string>();
const needles = new Map<string, string>();
let message: { text: string; error?: boolean } | null = null;
let exportAll = false;
/** A profile that came with a link: used for the check, not stored until the user saves it. */
let shared: V.VehicleProfile | null = null;
const SHARED_ID = 'shared-link';
/** The active train's values as the API combined them, and where each comes from. */
let combined: CompatCombined | null = null;
let combineErr: string | null = null;
let combineCtl: AbortController | null = null;

const active = () => (shared && saved.active === SHARED_ID ? shared
  : saved.profiles.find((p) => p.id === saved.active) ?? saved.profiles[0]);
const trainMode = () => saved.mode === 'train';
const activeTrain = () => saved.trains.find((t) => t.id === saved.activeTrain) ?? saved.trains[0];
/** The name of what is checked: the train or the vehicle profile. */
const checkName = () => (trainMode() ? activeTrain()?.name : active()?.name) ?? (trainMode() ? 'Train' : 'Vehicle');
/** What the API checks: the active train, or the active vehicle profile's values. */
function checkInput(): CompatInput {
  const t = activeTrain();
  return trainMode() && t ? { train: V.trainRequest(t, saved.profiles) } : { profile: V.filledValues(active()) };
}
const sectionClass = () => rules?.section_class ?? 'section-of-line';
const persist = () => V.save(saved.active === SHARED_ID
  ? { ...saved, active: saved.profiles.some((p) => p.id === lastSavedActive) ? lastSavedActive : saved.profiles[0]?.id ?? null }
  : saved);
let lastSavedActive: string | null = saved.active;
/** Until the disclaimer is accepted the check stays off; what would have been shown waits here. */
let accepted = disclaimerAccepted();
let pending: { vehicle: SharedVehicle | null; show: boolean } | null = null;
if (!accepted && saved.show) { saved.show = false; pending = { vehicle: null, show: true }; }

// ---------- the link (store.vehicle) ----------
const canon = (v: V.VehicleProfile['values']) => JSON.stringify(Object.keys(v).sort().map((k) => [k, v[k]]));
const sameVehicle = (a: SharedVehicle | null, b: SharedVehicle | null) =>
  a === b || (!!a && !!b && a.name === b.name && canon(a.values) === canon(b.values));
const current = (): SharedVehicle | null => {
  if (!saved.show) return null;
  if (trainMode()) {
    const t = activeTrain();
    return t && combined ? { name: t.name, values: combined.profile } : null;
  }
  const p = active();
  return p ? { name: p.name, values: V.filledValues(p) } : null;
};
/** Mirrors the check shown on the map into the store, so it is part of the URL. */
function publish() {
  const v = current();
  if (!sameVehicle(v, store.get().vehicle)) store.set({ vehicle: v });
}
/** Shows the check for a vehicle from a link: an identical saved profile, else a temporary one. */
function adopt(v: SharedVehicle | null) {
  if (!accepted) {
    pending = v ? { vehicle: v, show: true } : null;
    if (v) setPanelOpen(true);
    return;
  }
  if (!v) {
    if (saved.show) { saved.show = false; setVisible(false); renderPane(); recompute(); }
    return;
  }
  // a link carries one set of values: a train's arrive as a vehicle profile
  if (trainMode() && combined && activeTrain()?.name === v.name && canon(combined.profile) === canon(v.values)) {
    if (!saved.show) { saved.show = true; setVisible(true); renderPane(); recompute(); }
    return;
  }
  saved.mode = 'vehicle';
  const same = saved.profiles.find((p) => p.name === v.name && canon(V.filledValues(p)) === canon(v.values));
  if (same) { shared = null; saved.active = same.id; lastSavedActive = same.id; }
  else {
    shared = { id: SHARED_ID, name: v.name, values: structuredClone(v.values) };
    saved.active = SHARED_ID;
  }
  saved.show = true;
  openRules.clear();
  for (const r of rules?.rules ?? []) if (V.isFilled(active()?.values[r.key])) openRules.add(r.key);
  setVisible(true);
  renderPane();
  recompute();
}

function saveShared() {
  if (!shared) return;
  const p: V.VehicleProfile = { ...shared, id: V.newId(), values: structuredClone(shared.values) };
  saved.profiles.push(p);
  shared = null;
  message = { text: `“${p.name}” was saved to your profiles in this browser.` };
  setActive(p.id);
}
/** The names of retired ERA codes, as the worker writes them (worker/atlas/codes.py). */
const RETIRED = / \(retired code [^)]+\)$/;
/** A code with its list: "gsmr-versions/30". */
const codeName = (iri: string) => iri.split('/949/concepts/')[1] ?? localName(iri);
const localName = (iri: string) => iri.replace(/[/#]$/, '').split(/[/#]/).pop() ?? iri;

function valueLabel(v: TermValue, fromServer?: string): string {
  if (typeof v === 'boolean') return v ? 'Yes' : 'No';
  if (typeof v === 'number') return fmt.format(v);
  const known = V.KNOWN_LABELS[v];
  // ERA's own name wins. A code that ERA's vocabulary doesn't name comes back as the code itself,
  // with its list, or as "3 (retired code 40)": the picker has its own wording for some of those.
  const code = codeName(v);
  if (fromServer && !(known && (fromServer === localName(v) || fromServer === code || RETIRED.test(fromServer)))) return fromServer;
  return known ?? code;
}

function ruleValues(r: CompatRule): Map<string, TermCount> {
  return new Map((r.values ?? []).map((v) => [String(v.value), v]));
}

// ---------- computing ----------
function hasFilled(): boolean {
  if (!rules) return false;
  const keys = new Set(rules.rules.filter((r) => r.constraint !== 'input').map((r) => r.key));
  if (trainMode()) {
    const t = activeTrain();
    if (!t) return false;
    const req = V.trainRequest(t, saved.profiles);
    return req.vehicles.length > 0 && [req.values, ...req.vehicles.map((x) => x.values)].some((vals) => Object.keys(vals).some((k) => keys.has(k)));
  }
  const vals = V.filledValues(active());
  return Object.keys(vals).some((k) => keys.has(k));
}

/** The active train's combined values, for the panel, the editor and the link. */
async function recombine() {
  combineCtl?.abort();
  const t = activeTrain();
  if (!trainMode() || !t) { combined = null; return; }
  const req = V.trainRequest(t, saved.profiles);
  if (!req.vehicles.length) { combined = null; combineErr = null; renderTrainDerived(); publish(); return; }
  combineCtl = new AbortController();
  try {
    combined = await api.compatCombine(req, combineCtl.signal);
    combineErr = null;
  } catch (e) {
    if (isAbort(e)) return;
    combined = null; combineErr = (e as Error).message;
  }
  renderTrainDerived();
  publish();
}
const recombineSoon = debounce(recombine, 250);

async function recompute() {
  ctl?.abort();
  const env = store.get().env;
  if (!saved.show || !env || !rules || rulesEnv !== env) { applyResult(null); return; }
  if (!hasFilled()) { result = null; resultErr = null; busy = false; applyResult(null); renderResult(); return; }
  ctl = new AbortController();
  busy = true; resultErr = null; renderStatus();
  try {
    result = await api.compat(env, checkInput(), store.get().validity, ctl.signal);
    busy = false;
    applyResult(result);
  } catch (e) {
    if (isAbort(e)) return;
    busy = false; result = null; resultErr = (e as Error).message;
    applyResult(null);
  }
  renderResult();
}
const recomputeSoon = debounce(recompute, 350);

async function loadRules(env: string) {
  rules = null; rulesErr = null; rulesEnv = '';
  renderPane();
  try {
    const r = await api.compatRules(env);
    if (store.get().env !== env) return;
    rules = r; rulesEnv = env;
    for (const ru of r.rules) if (V.isFilled(active()?.values[ru.key])) openRules.add(ru.key);
    updateSource();
  } catch (e) {
    rulesErr = (e as Error).message;
  }
  renderPane();
  recompute();
}

// ---------- map layer ----------
let mapRef: maplibregl.Map | null = null;

// Data version of the last result. The tile URL carries it, so the coloured tiles
// always come from the same index as the ids in the result: after a sync the map
// reloads them instead of keeping (or the browser serving) tiles from before.
let tilesVersion = '';

function sourceTiles(): string {
  const url = api.tilesUrl({ env: store.get().env, classes: [sectionClass()], filters: {} });
  return tilesVersion ? `${url}&v=${encodeURIComponent(tilesVersion)}` : url;
}

/** TripleTrail tiles have a layer per collection; sections are coloured by feature state, by
 *  their IRI or their number (ensureLayers), as 1.x's by numeric id. (A match expression over
 *  every IRI made MapLibre copy the whole list with each tile it parsed: seconds of a busy page
 *  on all of PROD, and generalised tiles were not coloured at all.) */
const onTT = () => api.isTripleTrail(store.get().env);
const sourceLayer = () => (onTT() ? sectionClass() : 'features');

const utf8 = new TextEncoder();
/** The number generalised low-zoom TripleTrail tiles carry in place of an IRI: the low 40 bits of
 *  its 64-bit FNV-1a hash (as TripleTrail computes it), in four 16-bit limbs (no BigInt: 5 times
 *  faster, which counts for 70,000 sections). */
export function featureNumber(iri: string): number {
  let h0 = 0x2325, h1 = 0x8422, h2 = 0x9ce4, h3 = 0xcbf2; // offset basis 0xcbf29ce484222325
  for (const b of utf8.encode(iri)) {
    h0 ^= b;
    // times the prime 0x100000001b3 = 2^40 + 0x1b3, modulo 2^64
    const t0 = h0 * 0x1b3;
    let t1 = h1 * 0x1b3;
    let t2 = h2 * 0x1b3 + (h0 << 8);
    let t3 = h3 * 0x1b3 + (h1 << 8);
    t1 += t0 >>> 16; h0 = t0 & 0xffff;
    t2 += t1 >>> 16; h1 = t1 & 0xffff;
    t3 += t2 >>> 16; h2 = t2 & 0xffff;
    h3 = t3 & 0xffff;
  }
  return (h2 & 0xff) * 0x100000000 + h1 * 0x10000 + h0;
}

/** The status (0, 1, 2 or -1) of a section on the map: its feature state, else `base`. Only the
 *  sections whose status is not the most common one get a feature state (MapLibre goes through
 *  every state of a source for each tile it loads: 70,000 states made each tile cost 100 ms). */
let baseCode = -1;
const statusExpr = (base: number) => ['coalesce', ['feature-state', 's'], base] as ExpressionSpecification;
const lineColour = (st: ExpressionSpecification) =>
  ['match', st, 0, COLOUR.green, 1, COLOUR.yellow, 2, COLOUR.red, 3, COLOUR.orange, 'rgba(0,0,0,0)'] as ExpressionSpecification;
const casingOpacity = (st: ExpressionSpecification) => ['case', ['>=', st, 0], 0.45, 0] as ExpressionSpecification;
/** Where only some tracks have the section's status (rinf-atlas#165), dashes in the colour of the
 *  worst track (feature state `w`) over the section's colour: green and red stripes. */
const someColour = lineColour(['coalesce', ['feature-state', 'w'], -1] as ExpressionSpecification);
const SOME_DASH = [1.2, 1.4];

function ensureLayers(m: maplibregl.Map) {
  if (m.getSource(SRC)) {
    // another kind of tiles (environment switched between a 1.x and a TripleTrail api): start again
    const layer = m.getLayer('compat-line') as { sourceLayer?: string } | undefined;
    if (!layer || layer.sourceLayer === sourceLayer()) return;
    for (const id of LAYERS) if (m.getLayer(id)) m.removeLayer(id);
    for (const id of [SRC, SRC_LOW, SRC_OP]) if (m.getSource(id)) m.removeSource(id);
  }
  const vis = saved.show ? 'visible' : 'none';
  const sl = sourceLayer();
  const st = statusExpr(baseCode);
  const layout = { 'line-cap': 'round', 'line-join': 'round', visibility: vis } as const;
  const casing = { 'line-color': '#101828', 'line-opacity': casingOpacity(st),
    'line-width': ['interpolate', ['linear'], ['zoom'], 4, 3.6, 10, 6, 15, 10] as ExpressionSpecification };
  const line = { 'line-color': lineColour(st), 'line-width': ['interpolate', ['linear'], ['zoom'], 4, 2.2, 10, 4, 15, 7] as ExpressionSpecification };
  const add = (src: string, prefix: string, filter?: FilterSpecification) => {
    m.addLayer({ id: `${prefix}-casing`, type: 'line', source: src, 'source-layer': sl, layout, paint: casing, ...(filter ? { filter } : {}) }, OVERLAY_BEFORE);
    m.addLayer({ id: `${prefix}-line`, type: 'line', source: src, 'source-layer': sl, layout, paint: line, ...(filter ? { filter } : {}) }, OVERLAY_BEFORE);
    m.addLayer({ id: `${prefix}-some`, type: 'line', source: src, 'source-layer': sl, layout: { ...layout, 'line-cap': 'butt' },
      paint: { ...line, 'line-color': someColour, 'line-dasharray': SOME_DASH }, ...(filter ? { filter } : {}) }, OVERLAY_BEFORE);
    addPickableLayer(`${prefix}-line`);
  };
  if (!onTT()) {
    m.addSource(SRC, { type: 'vector', tiles: [sourceTiles()], minzoom: 0, maxzoom: 14 });
    add(SRC, 'compat');
    return;
  }
  // A TripleTrail tile has a section's IRI in its `iri` property, or, where the tile is
  // generalised (low zoom, dense areas), only its number as the feature id. One source promotes
  // the IRI to the feature id; MapLibre then drops the numbers, so a second source over the same
  // tiles keeps them for the generalised features.
  m.addSource(SRC, { type: 'vector', tiles: [sourceTiles()], minzoom: 0, maxzoom: 14, promoteId: { [sl]: 'iri' } });
  m.addSource(SRC_LOW, { type: 'vector', tiles: [sourceTiles()], minzoom: 0, maxzoom: 14 });
  add(SRC, 'compat', ['has', 'iri']);
  add(SRC_LOW, 'compat-low', ['!', ['has', 'iri']]);
  // Operational points from their own tracks and sidings (rinf-atlas#202): a dot in the colour of
  // the best track, ringed in the worst one's where only some fit; points without tracks stay bare.
  m.addSource(SRC_OP, { type: 'vector', tiles: [opTiles()], minzoom: 0, maxzoom: 14, promoteId: { [OP_CLASS]: 'iri' } });
  const s = ['coalesce', ['feature-state', 's'], -1] as ExpressionSpecification;
  const w = ['coalesce', ['feature-state', 'w'], -1] as ExpressionSpecification;
  m.addLayer({ id: 'compat-op', type: 'circle', source: SRC_OP, 'source-layer': OP_CLASS, minzoom: OP_MINZOOM, layout: { visibility: vis },
    filter: ['has', 'iri'],
    paint: {
      'circle-radius': ['interpolate', ['linear'], ['zoom'], OP_MINZOOM, 3.5, 14, 7] as ExpressionSpecification,
      'circle-color': lineColour(s),
      'circle-stroke-color': ['case', ['>=', w, 0], lineColour(w), '#101828'] as ExpressionSpecification,
      'circle-stroke-width': ['case', ['>=', w, 0], 2.5, 1] as ExpressionSpecification,
      'circle-stroke-opacity': ['case', ['>=', s, 0], 1, 0] as ExpressionSpecification,
    } }, OVERLAY_BEFORE);
}

function opTiles(): string {
  const url = api.tilesUrl({ env: store.get().env, classes: [OP_CLASS], filters: {} });
  return tilesVersion ? `${url}&v=${encodeURIComponent(tilesVersion)}` : url;
}

function updateSource() {
  if (!mapRef) return;
  for (const id of [SRC, SRC_LOW]) (mapRef.getSource(id) as maplibregl.VectorTileSource | undefined)?.setTiles([sourceTiles()]);
  (mapRef.getSource(SRC_OP) as maplibregl.VectorTileSource | undefined)?.setTiles([opTiles()]);
}

function setVisible(on: boolean) {
  // While the check is shown, a map click opens the section of line (with its check) under it.
  setPreferredClass(on ? sectionClass() : null);
  if (!mapRef) return;
  for (const id of LAYERS) if (mapRef.getLayer(id)) mapRef.setLayoutProperty(id, 'visibility', on ? 'visible' : 'none');
}

const resultListeners = new Set<() => void>();
/** Called whenever the check's result changes (or the check is turned off): the line profile's row. */
export function onCompatResult(fn: () => void): () => void {
  resultListeners.add(fn);
  return () => resultListeners.delete(fn);
}

/** What the line profile shows of the vehicle check (rinf-atlas#165), or null while it is off or has no result. */
export interface CompatView {
  name: string; input: CompatInput;
  status(iri: string): CompatColour | undefined; worst(iri: string): CompatColour | undefined;
  colour: Readonly<Record<CompatColour, string>>; text: Readonly<Record<CompatColour, string>>;
}
export function compatView(): CompatView | null {
  if (!saved.show || !result) return null;
  return { name: checkName(), input: checkInput(), status: (i) => statusById.get(i), worst: (i) => worstById.get(i),
    colour: COLOUR, text: STATUS_TEXT };
}

function applyResult(r: CompatResponse | null) {
  queueMicrotask(() => { for (const fn of resultListeners) fn(); });
  statusById.clear();
  worstById.clear();
  if (r) for (const c of ORDER) for (const id of r[c] ?? []) statusById.set(String(id), c);
  if (r?.some_tracks) for (const c of ORDER) for (const id of r.some_tracks[c] ?? []) worstById.set(String(id), c);
  setVisible(saved.show);
  if (r?.version && r.version !== tilesVersion) { tilesVersion = r.version; updateSource(); }
  if (!mapRef) return;
  ensureLayers(mapRef);
  // the most common status is the layers' default; the other sections get a feature state
  const counts = { green: 0, yellow: 0, orange: 0, red: 0 };
  for (const c of statusById.values()) counts[c]++;
  const base = r ? ORDER.reduce((a, c) => (counts[c] > counts[a] ? c : a)) : null;
  const code = base ? CODE[base] : -1;
  if (code !== baseCode) {
    baseCode = code;
    const st = statusExpr(code);
    for (const p of ['compat', 'compat-low']) {
      if (mapRef.getLayer(`${p}-line`)) mapRef.setPaintProperty(`${p}-line`, 'line-color', lineColour(st));
      if (mapRef.getLayer(`${p}-casing`)) mapRef.setPaintProperty(`${p}-casing`, 'line-opacity', casingOpacity(st));
    }
  }
  // the operational points' dots are asked for when the map shows them (loadPoints)
  opById.clear();
  opWorstById.clear();
  opAsked.clear();
  opCtl?.abort();
  if (mapRef.getSource(SRC_OP)) mapRef.removeFeatureState({ source: SRC_OP, sourceLayer: OP_CLASS });
  if (r) loadPointsSoon();
  const sl = sourceLayer();
  mapRef.removeFeatureState({ source: SRC, sourceLayer: sl });
  if (mapRef.getSource(SRC_LOW)) mapRef.removeFeatureState({ source: SRC_LOW, sourceLayer: sl });
  statusByNumber.clear();
  for (const [id, c] of statusById) {
    const w = worstById.get(id);
    const state = { ...(c === base ? {} : { s: CODE[c] }), ...(w ? { w: CODE[w] } : {}) };
    if (onTT()) {
      // the tooltip finds a low-zoom section by its number; two with the same number keep the first colour
      const n = featureNumber(id);
      const first = !statusByNumber.has(n);
      if (first) statusByNumber.set(n, c);
      if (c === base && !w) continue;
      mapRef.setFeatureState({ source: SRC, sourceLayer: sl, id }, state);
      if (first) mapRef.setFeatureState({ source: SRC_LOW, sourceLayer: sl, id: n }, state);
      continue;
    }
    const n = Number(id);
    if ((c !== base || w) && Number.isFinite(n)) mapRef.setFeatureState({ source: SRC, sourceLayer: sl, id: n }, state);
  }
}

function tipNote(f: MapGeoJSONFeature): string | null {
  if (saved.show && f.properties.class === OP_CLASS && f.properties.iri) {
    const c = opById.get(String(f.properties.iri)), w = opWorstById.get(String(f.properties.iri));
    return c ? `${STATUS_TEXT[c]}${w ? ` (some tracks only; worst: ${STATUS_TEXT[w].toLowerCase()})` : ''} · ${checkName()}` : null;
  }
  if (!saved.show || f.properties.class !== sectionClass()) return null;
  const id = f.properties.id ?? f.id;
  const c = (id != null ? statusById.get(String(id)) : undefined) ?? (f.properties.iri ? statusById.get(String(f.properties.iri)) : undefined)
    ?? (typeof id === 'number' ? statusByNumber.get(id) : undefined);
  const key = id != null && statusById.has(String(id)) ? String(id) : f.properties.iri ? String(f.properties.iri) : null;
  const w = key ? worstById.get(key) : undefined;
  return c ? `${STATUS_TEXT[c]}${w ? ` (some tracks only; worst: ${STATUS_TEXT[w].toLowerCase()})` : ''} · ${checkName()}` : null;
}

// ---------- map legend ----------
const legend = h('div', { class: 'compat-legend', hidden: true, role: 'region', 'aria-label': 'Vehicle compatibility legend' });

function renderLegend() {
  legend.hidden = !saved.show;
  if (!saved.show) return;
  const name = checkName();
  const rows = ORDER.map((c) => h('li', { title: STATUS_HELP[c] },
    h('span', { class: 'compat-swatch', style: `background:${COLOUR[c]}` }),
    h('span', { class: 'lbl' }, STATUS_TEXT[c]),
    h('span', { class: 'count' }, result ? fmt.format(result.counts[c] ?? 0) : '')));
  if (result?.some_tracks_count) rows.push(h('li', { class: 'compat-some-row', title: SOME_HELP }, someSwatch(), h('span', { class: 'lbl' }, SOME_TEXT),
    h('span', { class: 'count' }, fmt.format(result.some_tracks_count))));
  if (result) rows.push(h('li', { class: 'compat-some-row', title: OP_HELP }, h('span', { class: 'compat-swatch compat-op-dot', 'aria-hidden': 'true' }),
    h('span', { class: 'lbl' }, `Operational points (from zoom ${OP_MINZOOM})`), h('span', { class: 'count' }, '')));
  const body = !rules ? h('p', { class: 'muted small' }, rulesErr ? 'Compatibility rules unavailable.' : 'Loading…')
    : !hasFilled() ? h('p', { class: 'muted small' }, trainMode() ? 'Add vehicles with at least one characteristic filled in.' : 'Fill in at least one characteristic of the vehicle.')
    : resultErr ? h('p', { class: 'error small' }, resultErr)
    : h('ul', { class: 'compat-rows' + (busy ? ' busy' : '') }, ...rows);
  legend.replaceChildren(
    h('div', { class: 'compat-legend-head' },
      h('span', { class: 'compat-legend-name', title: name }, trainMode() ? `Train: ${name}` : name),
      h('button', { class: 'btn btn-small compat-legend-edit', type: 'button', title: 'Open the vehicle check panel to edit the profile',
        'aria-expanded': String(store.get().vehicleOpen), 'aria-controls': 'vehicle-panel', onclick: () => setPanelOpen(true) }, 'Edit'),
      h('button', { class: 'icon-btn', type: 'button', title: 'Turn the vehicle check off', 'aria-label': 'Turn the vehicle check off', onclick: () => setShow(false) }, '×')),
    shared && saved.active === SHARED_ID ? h('p', { class: 'compat-shared-note small' }, 'Profile from a shared link. ',
      h('button', { class: 'link small', type: 'button', onclick: saveShared }, 'Save to my profiles')) : '',
    body,
    h('p', { class: 'muted small compat-legend-help' }, 'Sections of line, by their running tracks. ',
      h('button', { class: 'link small', type: 'button', title: RULE_HELP, onclick: () => setPanelOpen(true, true) }, 'How?')));
}

// ---------- panel ----------
const panel = document.getElementById('vehicle-panel') as HTMLElement;
const panelBtn = document.getElementById('vehicle-btn') as HTMLButtonElement;

/** Open or close the vehicle check panel (store.vehicleOpen). `help`: also unfold "How sections are coloured". */
export function setPanelOpen(open: boolean, help = false) {
  store.set({ vehicleOpen: open });
  if (open && help) {
    const d = pane.querySelector<HTMLDetailsElement>('.compat-help');
    if (d) { d.open = true; d.scrollIntoView({ block: 'nearest' }); }
  }
}

function applyPanel(focus: boolean) {
  const open = store.get().vehicleOpen;
  const wasOpen = !panel.hidden;
  panel.hidden = !open;
  document.body.classList.toggle('vehicle-open', open);
  panelBtn.setAttribute('aria-pressed', String(open));
  panelBtn.setAttribute('aria-expanded', String(open));
  panelBtn.classList.toggle('compat-on', saved.show);
  if (!open) panel.classList.remove('expanded');
  renderLegend();
  if (!focus || open === wasOpen) return;
  if (open) (pane.querySelector<HTMLElement>('.compat-show input, .compat-accept input') ?? panel).focus();
  else if (panel.contains(document.activeElement) || document.activeElement === document.body) panelBtn.focus();
}

function setShow(on: boolean) {
  if (on && !accepted) return;
  saved.show = on; persist(); publish();
  setVisible(on);
  panelBtn.classList.toggle('compat-on', on);
  const box = pane.querySelector<HTMLInputElement>('.compat-show input');
  if (box) box.checked = on;
  renderResult();
  recompute();
}

function setActive(id: string) {
  if (id !== SHARED_ID) lastSavedActive = id;
  saved.active = id; persist(); publish();
  openRules.clear();
  for (const r of rules?.rules ?? []) if (V.isFilled(active()?.values[r.key])) openRules.add(r.key);
  renderPane();
  recompute();
}

function updateValue(key: string, v: VehicleValues[string] | undefined) {
  const p = active();
  if (!p) return;
  setValue(p, key, v);
  persist(); publish();
  renderEditorHeads();
  renderLegend();
  if (saved.show) { busy = true; renderStatus(); recomputeSoon(); }
}

function setValue(target: { values: VehicleValues }, key: string, v: VehicleValues[string] | undefined) {
  if (v === undefined || !V.isFilled(v)) delete target.values[key];
  else target.values[key] = v;
}

/** The train (its groups, its values or one of its vehicles) changed: save, combine, check. */
function trainChanged() {
  persist();
  recombineSoon();
  renderLegend();
  if (saved.show) { busy = true; renderStatus(); recomputeSoon(); }
}

function setMode(mode: V.Mode) {
  if (saved.mode === mode) return;
  saved.mode = mode;
  if (mode === 'train' && saved.active === SHARED_ID) { shared = null; saved.active = lastSavedActive ?? saved.profiles[0]?.id ?? null; }
  combined = null;
  persist();
  if (mode === 'train') recombine(); else publish();
  renderPane();
  recompute();
}

function setActiveTrain(id: string) {
  saved.activeTrain = id;
  combined = null;
  persist();
  recombine();
  renderPane();
  recompute();
}

const editorCtx = (): TE.EditorCtx | null => {
  const t = activeTrain();
  if (!rules || !t) return null;
  return {
    rules, train: t, profiles: saved.profiles, combined,
    label: (_r, v) => valueLabel(v, labelOf(_r, v)),
    changed: () => { trainChanged(); renderPane(); },
    setVehicleValue: (id, key, v) => {
      const p = saved.profiles.find((x) => x.id === id);
      if (!p) return;
      setValue(p, key, v);
      trainChanged();
    },
    setTrainValue: (key, v) => { setValue(t, key, v); trainChanged(); renderPane(); },
    newVehicle: () => {
      const n: V.VehicleProfile = { id: V.newId(), name: 'New vehicle', values: {} };
      saved.profiles.push(n);
      persist();
      return n.id;
    },
    close: () => { TE.closeEditor(); renderPane(); pane.querySelector<HTMLElement>('.train-open')?.focus(); },
    showOnMap: () => { TE.closeEditor(); if (!saved.show) setShow(true); renderPane(); },
  };
};

function openTrainEditor() {
  const c = editorCtx();
  if (c) TE.openEditor(c);
}

/** After new combined values: the panel's summary and the editor. */
function renderTrainDerived() {
  const el = pane.querySelector<HTMLElement>('.train-checked');
  if (el) el.replaceWith(trainChecked());
  TE.refreshEditor({ combined });
}

/** The label the index has for a value of a rule, when it has one. */
function labelOf(r: CompatRule, v: TermValue): string | undefined {
  return r.values?.find((x) => String(x.value) === String(v))?.label;
}

function download(name: string, type: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = h('a', { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'vehicle';

function exportProfiles(fmtName: 'json' | 'ttl') {
  const t = trainMode() ? activeTrain() : undefined;
  // a train goes with its vehicle profiles
  const trains = exportAll ? saved.trains : t ? [t] : [];
  const list = exportAll ? saved.profiles
    : t ? saved.profiles.filter((p) => t.groups.some((g) => g.profile === p.id))
    : [active()].filter(Boolean) as V.VehicleProfile[];
  const base = exportAll ? 'rinf-atlas-vehicles' : slug((t ?? list[0])?.name ?? 'vehicle');
  if (fmtName === 'json') download(`${base}.json`, 'application/json', V.toJson(list, trains));
  else download(`${base}.ttl`, 'text/turtle', V.toTurtle(list, rules?.rules ?? []));
}

async function importFile(file: File) {
  try {
    if (!rules) throw new Error('the compatibility rules have not loaded yet');
    const { profiles: list, trains, assumed = [] } = V.importProfiles(await file.text(), rules.rules);
    const ids = new Set(saved.profiles.map((p) => p.id));
    const renamed = new Map<string, string>();
    for (const p of list) {
      if (ids.has(p.id)) { const id = V.newId(); renamed.set(p.id, id); p.id = id; }
      p.example = undefined;
      ids.add(p.id);
    }
    const tids = new Set(saved.trains.map((t) => t.id));
    for (const t of trains) {
      if (tids.has(t.id)) t.id = V.newId();
      t.example = undefined;
      tids.add(t.id);
      for (const g of t.groups) g.profile = renamed.get(g.profile) ?? g.profile;
    }
    saved.profiles.push(...list);
    saved.trains.push(...trains);
    const n = (k: number, what: string) => `${k} ${what}${k === 1 ? '' : 's'}`;
    message = { text: `Imported ${[list.length ? n(list.length, 'profile') : '', trains.length ? n(trains.length, 'train') : ''].filter(Boolean).join(' and ')} from ${file.name}.${
      assumed.map((a) => ` ${a.label}: the file says only that it is fitted, so “${a.choice}” was assumed.`).join('')}` };
    if (trains.length) { saved.mode = 'vehicle'; setMode('train'); setActiveTrain(trains[0].id); }
    else setActive(list[0].id);
  } catch (e) {
    message = { text: `Import failed: ${(e as Error).message}`, error: true };
    renderPane();
  }
}

function restoreExamples() {
  const ex = V.exampleProfiles();
  const exT = V.exampleTrains();
  saved.profiles = [...saved.profiles.filter((p) => !ex.some((x) => x.id === p.id)), ...ex];
  saved.trains = [...saved.trains.filter((t) => !exT.some((x) => x.id === t.id)), ...exT];
  if (trainMode()) recombine();
  message = { text: 'The example profiles were restored.' };
  setActive(saved.active && saved.profiles.some((p) => p.id === saved.active) ? saved.active : ex[0].id);
}

let statusEl: HTMLElement | null = null;
let headEls = new Map<string, HTMLElement>();
/** Warnings under a rule whose value alone is only an estimate (rinf-atlas#166), by rule key. */
let estimateEls = new Map<string, HTMLElement>();

function renderStatus() {
  renderLegend();
  if (!statusEl) return;
  const parts: (Node | string)[] = [];
  if (!saved.show) parts.push(h('p', { class: 'muted small' }, 'Turn on to colour the sections of line on the map.'));
  else if (!rules) parts.push(h('p', { class: 'muted small' }, rulesErr ? '' : 'Loading the rules…'));
  else if (!hasFilled()) parts.push(h('p', { class: 'muted small' }, trainMode()
    ? 'Add vehicles to the train with at least one characteristic filled in.' : 'Fill in at least one characteristic below.'));
  else if (resultErr) parts.push(h('p', { class: 'error small' }, `Check failed: ${resultErr}`));
  else {
    parts.push(h('ul', { class: 'compat-rows' + (busy ? ' busy' : '') }, ...ORDER.map((c) =>
      h('li', {}, h('span', { class: 'compat-swatch', style: `background:${COLOUR[c]}` }),
        h('span', { class: 'lbl' }, h('strong', {}, STATUS_TEXT[c]), h('small', { class: 'muted' }, ` · ${STATUS_HELP[c]}`)),
        h('span', { class: 'count' }, result ? fmt.format(result.counts[c] ?? 0) : '…'))),
      result?.some_tracks_count ? h('li', { class: 'compat-some-row' }, someSwatch(),
        h('span', { class: 'lbl' }, h('strong', {}, SOME_TEXT), h('small', { class: 'muted' }, ` · ${SOME_HELP}`)),
        h('span', { class: 'count' }, fmt.format(result.some_tracks_count))) : null));
    if (result?.ignored.length) parts.push(h('p', { class: 'muted small' }, `Not checked (no rule): ${result.ignored.join(', ')}`));
    const toRouting = routingLinkEl();
    if (toRouting) parts.push(toRouting);
  }
  statusEl.replaceChildren(...parts);
}

/** "Open in RINF Routing" (#211): where this vehicle or train may run on the whole network, in
 *  RINF Routing's network view, on the same environment. Only when the deployment names RINF
 *  Routing's address (ATLAS_ROUTING_URL), so nothing points at a host that is not live. */
function routingLinkEl(): HTMLElement | null {
  const env = store.get().env;
  const base = routingBase(env);
  const t = activeTrain();
  const p = active();
  if (!base || !env || (trainMode() ? !t : !p)) return null;
  const a = h('a', { class: 'compat-routing', target: '_blank', rel: 'noopener' },
    'Open in RINF Routing', h('span', { class: 'sr-only' }, ' (opens in a new tab)'));
  const row = h('p', { class: 'small', hidden: true }, a, h('span', { class: 'muted' }, ' · where it may run on the whole network'));
  const what = trainMode() && t ? { train: t, profiles: saved.profiles } : { profile: p! };
  void routingLink(base, env, checkName(), what).then((href) => {
    if (!href) return;
    a.setAttribute('href', href);
    row.hidden = false;
  });
  return row;
}

function renderEditorHeads() {
  const p = active();
  for (const r of rules?.rules ?? []) {
    const warn = estimateEls.get(r.key);
    // rinf-atlas#166: e.g. axle load without mass per metre is only an estimate, and only for a wagon
    if (warn) warn.hidden = !(V.isFilled(p?.values[r.key]) && !V.isFilled(p?.values[r.estimate_without ?? '']));
    const el = headEls.get(r.key);
    if (!el) continue;
    const v = p?.values[r.key];
    el.textContent = !V.isFilled(v) ? 'not checked'
      : typeof v === 'number' ? `${fmt.format(v)}${r.unit ? ` ${unitLabel(r.unit)}` : ''}`
      : r.options?.length || r.constraint === 'requires' ? TE.formatValue(r, v, (rr, x) => valueLabel(x, labelOf(rr, x)))
      : `${(v as unknown[]).length} selected`;
    el.classList.toggle('filled', V.isFilled(v));
  }
}

/** The "none" option of a rule (e.g. not electrified), saying what picking it means. */
function noneLabel(r: CompatRule, label: string): string {
  return `${label} (also runs where the track has ${r.missing_reason ? r.missing_reason.toLowerCase() : 'none'})`;
}

function termEditor(r: CompatRule, body: HTMLElement) {
  const p = active()!;
  const cur = (Array.isArray(p.values[r.key]) ? p.values[r.key] : []) as (string | boolean)[];
  const selected = new Set(cur.map(String));
  const known = ruleValues(r);
  let values: { value: string | boolean; label: string; count: number | null }[] = r.kind === 'boolean'
    ? [true, false].map((b) => ({ value: b, label: b ? 'Yes' : 'No', count: known.get(String(b))?.count ?? 0 }))
    : (r.values ?? []).map((v) => ({ value: v.value as string, count: v.count,
      label: String(v.value) === r.none_value ? noneLabel(r, valueLabel(v.value, v.label))
        : String(v.value) === r.without_value ? r.without_label ?? valueLabel(v.value, v.label) : valueLabel(v.value, v.label) }));
  for (const v of cur) if (!values.some((x) => String(x.value) === String(v))) values.unshift({ value: v, label: valueLabel(v), count: null });
  const needle = (needles.get(r.key) ?? '').toLowerCase();
  const shown = needle ? values.filter((v) => v.label.toLowerCase().includes(needle) || String(v.value).toLowerCase().includes(needle)) : values;
  const isExpanded = expandedRules.has(r.key);
  const list = isExpanded || needle ? shown : shown.slice(0, TOP_N);
  const toggle = (v: string | boolean) => {
    const now = (Array.isArray(active()!.values[r.key]) ? active()!.values[r.key] : []) as (string | boolean)[];
    updateValue(r.key, now.some((x) => String(x) === String(v)) ? now.filter((x) => String(x) !== String(v)) : [...now, v]);
  };
  const parts: Node[] = [];
  if (values.length > TOP_N) {
    const f = h('input', { type: 'search', class: 'facet-filter', placeholder: `Filter ${r.label.toLowerCase()}…`, 'aria-label': `Filter ${r.label}`, value: needles.get(r.key) ?? '' });
    f.addEventListener('input', () => {
      needles.set(r.key, f.value);
      const pos = f.selectionStart;
      termEditor(r, body);
      const again = body.querySelector<HTMLInputElement>('input[type=search]');
      again?.focus(); again?.setSelectionRange(pos, pos);
    });
    parts.push(f);
  }
  parts.push(h('ul', { class: 'terms' }, ...list.map((v) => h('li', {},
    h('label', { class: 'check' + (v.count === 0 ? ' zero' : ''), title: String(v.value) },
      h('input', { type: 'checkbox', checked: selected.has(String(v.value)), onchange: () => toggle(v.value) }),
      h('span', { class: 'lbl' }, v.label),
      h('span', { class: 'count', title: 'Tracks with this value' }, v.count == null ? 'not in data' : fmt.format(v.count)))))));
  if (!values.length) parts.push(h('p', { class: 'muted small' }, 'No values in the indexed data.'));
  if (!needle && shown.length > TOP_N) {
    parts.push(h('button', { class: 'link small', onclick: () => {
      isExpanded ? expandedRules.delete(r.key) : expandedRules.add(r.key);
      termEditor(r, body);
    } }, isExpanded ? 'Show less' : `Show ${shown.length - TOP_N} more`));
  }
  body.querySelector('.compat-values')?.replaceChildren(...parts);
}

/** One choice (an option, or Yes / No for a requirement), or not checked. */
function choiceEditor(r: CompatRule, body: HTMLElement) {
  const cur = (Array.isArray(active()!.values[r.key]) ? active()!.values[r.key] : []) as (string | boolean)[];
  const choices: { value: string | boolean; label: string; count?: number }[] = r.options?.length
    ? r.options.map((o) => ({ value: o.value, label: o.label, count: o.count }))
    : [{ value: true, label: 'Yes' }, { value: false, label: 'No' }];
  const name = `choice-${r.key}`;
  const radio = (value: string | boolean | null, label: string, count?: number) => h('li', {},
    h('label', { class: 'check' },
      h('input', { type: 'radio', name, checked: value === null ? !cur.length : cur.length === 1 && String(cur[0]) === String(value),
        onchange: () => updateValue(r.key, value === null ? undefined : [value]) }),
      h('span', { class: 'lbl' }, label),
      count != null ? h('span', { class: 'count', title: 'Tracks this choice is compatible with' }, fmt.format(count)) : ''));
  body.querySelector('.compat-values')?.replaceChildren(h('ul', { class: 'terms' },
    radio(null, 'Not checked'), ...choices.map((c) => radio(c.value, c.label, c.count))));
}

function numberEditor(r: CompatRule, body: HTMLElement) {
  const v = active()!.values[r.key];
  const input = h('input', { type: 'number', inputmode: 'decimal', step: 'any', class: 'compat-number', placeholder: 'not checked',
    'aria-label': r.label, value: typeof v === 'number' ? String(v) : '' });
  input.addEventListener('input', () => {
    const t = input.value.trim();
    const n = Number(t);
    updateValue(r.key, t === '' || !Number.isFinite(n) ? undefined : n);
  });
  const rg = r.range;
  const unit = r.unit ? unitLabel(r.unit) : '';
  body.querySelector('.compat-values')?.replaceChildren(
    h('div', { class: 'compat-number-row' }, input, unit ? h('span', { class: 'muted' }, unit) : null),
    rg && rg.min != null ? h('p', { class: 'muted small' }, `In the data: ${fmt.format(rg.min)}–${fmt.format(rg.max ?? rg.min)}${unit ? ` ${unit}` : ''}.`) : '');
}

function ruleBlock(r: CompatRule): HTMLElement {
  const isOpen = openRules.has(r.key);
  const state = h('span', { class: 'compat-filled' });
  headEls.set(r.key, state);
  const other = r.estimate_without ? rules?.rules.find((x) => x.key === r.estimate_without) : undefined;
  const warn = other ? h('p', { class: 'small compat-estimate', role: 'note', hidden: true },
    r.estimate_note || `Without ${other.label.toLowerCase()} this is only an estimate.`) : null;
  if (warn) estimateEls.set(r.key, warn);
  const body = h('div', { class: 'facet-body' },
    r.comment ? h('p', { class: 'muted small compat-comment' }, r.comment) : null,
    r.explanation ? explainButton(r, rules, 'link') : null,
    h('div', { class: 'compat-values' }), warn);
  const root = h('section', { class: 'facet' + (isOpen ? '' : ' collapsed'), 'data-rule': r.key },
    h('button', { class: 'facet-head', 'aria-expanded': String(isOpen), onclick: () => {
      openRules.has(r.key) ? openRules.delete(r.key) : openRules.add(r.key);
      const open = openRules.has(r.key);
      root.classList.toggle('collapsed', !open);
      root.querySelector('.facet-head')!.setAttribute('aria-expanded', String(open));
    } }, h('span', {}, r.label, ' ', state), h('span', { class: 'chev', 'aria-hidden': 'true' })),
    body);
  if (r.kind === 'number') numberEditor(r, body);
  else if (r.options?.length || r.constraint === 'requires') choiceEditor(r, body);
  else termEditor(r, body);
  return root;
}

function accept() {
  acceptDisclaimer();
  accepted = true;
  const was = pending;
  pending = null;
  if (was?.vehicle) adopt(was.vehicle);
  else if (was?.show) setShow(true);
  renderPane();
  pane.querySelector<HTMLElement>('.compat-show input')?.focus();
}

/** Before acceptance the panel holds only the disclaimer and its Accept button. */
function renderGate() {
  const box = h('input', { type: 'checkbox' });
  const ok = h('button', { class: 'btn btn-primary', type: 'button', disabled: true, onclick: accept }, 'Accept and continue');
  box.addEventListener('change', () => { ok.disabled = !box.checked; });
  pane.replaceChildren(
    h('p', { class: 'muted small compat-intro' }, 'A lightweight check of where a vehicle type can run, from the technical ',
      'characteristics you fill in and the RINF data of each section of line.'),
    h('div', { class: 'small compat-disclaimer', role: 'note' },
      h('p', {}, h('strong', {}, COMPAT_DISCLAIMER_TITLE)), h('p', {}, COMPAT_DISCLAIMER)),
    h('label', { class: 'toggle compat-accept' }, box,
      h('span', {}, 'I have read this disclaimer and accept that the result is an indication only.')),
    h('div', { class: 'compat-bar' }, ok),
    h('p', { class: 'muted small' }, 'Your acceptance is remembered in this browser.'));
}

function renderPane() {
  if (!accepted) { renderGate(); return; }
  const p = active();
  headEls = new Map();
  estimateEls = new Map();
  const show = h('label', { class: 'toggle compat-show' },
    h('input', { type: 'checkbox', checked: saved.show, onchange: (e: Event) => setShow((e.target as HTMLInputElement).checked) }),
    h('strong', {}, 'Show compatibility on the map'));
  statusEl = h('div', { class: 'compat-status' });

  const select = h('select', { class: 'compat-select', 'aria-label': 'Vehicle profile', onchange: (e: Event) => setActive((e.target as HTMLSelectElement).value) },
    ...(shared ? [h('option', { value: SHARED_ID, selected: p === shared }, `Shared: ${shared.name} (not saved)`)] : []),
    ...saved.profiles.map((x) => h('option', { value: x.id, selected: x.id === p?.id }, x.name)));
  const btn = (label: string, title: string, fn: () => void, disabled = false) =>
    h('button', { class: 'btn btn-small', type: 'button', title, disabled, onclick: fn }, label);
  const profileBar = h('div', { class: 'compat-bar' },
    btn('New', 'Start an empty vehicle profile', () => {
      const n: V.VehicleProfile = { id: V.newId(), name: 'New vehicle', values: {} };
      saved.profiles.push(n); setActive(n.id);
      pane.querySelector<HTMLInputElement>('.compat-name')?.select();
    }),
    btn('Duplicate', 'Copy this profile', () => {
      if (!p) return;
      const n: V.VehicleProfile = { id: V.newId(), name: `${p.name} (copy)`.replace(/^Example: /, ''), note: p.note, values: structuredClone(p.values) };
      saved.profiles.push(n); setActive(n.id);
    }, !p),
    btn('Delete', p === shared ? 'Discard the profile from the link' : 'Delete this profile from this browser', () => {
      if (p && p === shared) { shared = null; setActive(lastSavedActive ?? saved.profiles[0]?.id ?? ''); return; }
      if (!p || !confirm(`Delete the vehicle profile “${p.name}” from this browser?`)) return;
      saved.profiles = saved.profiles.filter((x) => x.id !== p.id);
      setActive(saved.profiles[0]?.id ?? '');
    }, !p));

  const editor: (Node | null)[] = [];
  if (p) {
    const name = h('input', { type: 'text', class: 'facet-filter compat-name', value: p.name, 'aria-label': 'Profile name', maxlength: 200 });
    name.addEventListener('input', () => {
      p.name = name.value || 'Unnamed vehicle'; persist(); publish();
      const opt = select.querySelector<HTMLOptionElement>(`option[value="${CSS.escape(p.id)}"]`);
      if (opt) opt.textContent = p.name;
      renderLegend();
    });
    const note = h('textarea', { class: 'compat-note', rows: 2, placeholder: 'Note (optional)', 'aria-label': 'Note', maxlength: 2000 });
    note.value = p.note ?? '';
    note.addEventListener('input', () => { p.note = note.value || undefined; persist(); });
    editor.push(h('label', { class: 'compat-field' }, h('span', { class: 'muted small' }, 'Name'), name), note);
    if (p === shared) editor.push(h('div', { class: 'compat-shared small' },
      h('p', {}, 'This profile came with a shared link. It is used for the check but is not saved in this browser.'),
      h('div', { class: 'compat-bar' }, h('button', { class: 'btn btn-small btn-primary', type: 'button', onclick: saveShared }, 'Save to my profiles'))));
    if (p.example) editor.push(h('p', { class: 'compat-example small' }, 'Example profile with illustrative values, not an authorised vehicle type. Duplicate it or edit it to match your vehicle.'));
    editor.push(h('h2', { class: 'section-title' }, 'Characteristics'),
      h('p', { class: 'muted small' }, 'Fill in only what you know: a characteristic left empty is not checked. ',
        'Values are compared with the running tracks of each section of line.'));
    if (rules) {
      let group: string | null | undefined;
      for (const r of TE.groupedRules(rules.rules)) {
        if (r.group && r.group !== group) editor.push(h('h3', { class: 'compat-sub compat-group' }, r.group));
        group = r.group;
        editor.push(ruleBlock(r));
      }
    }
    else editor.push(h('p', { class: rulesErr ? 'error small' : 'muted small loading-text' }, rulesErr ? `Could not load the compatibility rules: ${rulesErr}` : 'Loading the rules…'));
  } else {
    editor.push(h('p', { class: 'muted' }, 'No vehicle profiles. Create one or restore the examples.'));
  }

  const file = h('input', { type: 'file', accept: '.json,.ttl,application/json,text/turtle', hidden: true });
  file.addEventListener('change', () => { const f = file.files?.[0]; if (f) importFile(f); file.value = ''; });
  const scope = h('select', { class: 'compat-scope', 'aria-label': 'What to export', onchange: (e: Event) => { exportAll = (e.target as HTMLSelectElement).value === 'all'; } },
    h('option', { value: 'one', selected: !exportAll }, trainMode() ? 'This train' : 'This profile'),
    h('option', { value: 'all', selected: exportAll }, trainMode() ? 'All profiles and trains' : 'All profiles'));
  const io = h('div', { class: 'compat-io' },
    h('h2', { class: 'section-title' }, 'Share and back up'),
    h('p', { class: 'muted small' }, 'Profiles are kept in this browser only. Export them as JSON, or as Turtle using ',
      h('code', {}, 'era:VehicleType'), ' from the ERA ontology, and import them elsewhere.',
      trainMode() ? ' A train is exported as JSON with its vehicle profiles; a shared link carries only its combined values.' : ''),
    h('div', { class: 'compat-bar' }, scope,
      btn('JSON', 'Download as JSON', () => exportProfiles('json'), !p),
      btn('Turtle', trainMode() ? 'Download the train’s vehicle profiles as Turtle (era:VehicleType)' : 'Download as Turtle (era:VehicleType)',
        () => exportProfiles('ttl'), !p || !rules)),
    h('div', { class: 'compat-bar' },
      btn('Import…', 'Import profiles from a JSON or Turtle file', () => file.click(), !rules),
      btn('Restore examples', 'Add the example profiles again, with their original values', restoreExamples), file),
    message ? h('p', { class: `small ${message.error ? 'error' : 'muted'}` }, message.text) : null);
  const fromEratv = eratvSection({
    rules: rules?.rules ?? null,
    rerender: renderPane,
    add: (list, what) => {
      saved.profiles.push(...list);
      message = { text: `Added ${what}.` };
      if (trainMode()) { persist(); renderPane(); } else setActive(list[0].id);
    },
  });

  const modeSwitch = h('div', { class: 'compat-mode', role: 'radiogroup', 'aria-label': 'Check a single vehicle or a train' },
    ...([['vehicle', 'Single vehicle'], ['train', 'Train']] as const).map(([m, label]) => h('button', {
      type: 'button', role: 'radio', class: 'compat-mode-btn', 'aria-checked': String(saved.mode === m), onclick: () => setMode(m),
    }, label)));
  pane.replaceChildren(
    h('p', { class: 'muted small compat-intro' }, 'A lightweight check of where a vehicle type can run, from the technical ',
      'characteristics you fill in and the RINF data of each section of line.'),
    h('details', { class: 'small compat-disclaimer' }, h('summary', {}, h('strong', {}, COMPAT_DISCLAIMER_TITLE), ' (accepted)'),
      h('p', {}, COMPAT_DISCLAIMER)),
    show, statusEl,
    h('details', { class: 'compat-help' }, h('summary', { class: 'small' }, 'How sections are coloured'), h('p', { class: 'small' }, RULE_HELP),
      h('p', { class: 'small muted' }, 'Each characteristic is compared with an RINF track parameter using a SHACL constraint ',
        '(rules in shapes/compatibility.ttl, which whoever runs this site may have changed).')),
    modeSwitch,
    ...(trainMode() ? trainSection() : [
      h('h2', { class: 'section-title' }, 'Vehicle profile'),
      h('div', { class: 'compat-bar' }, select), profileBar,
      ...editor.filter((x): x is Node => x !== null)]),
    fromEratv, io);
  if (TE.isOpen()) { const c = editorCtx(); if (c) TE.openEditor(c); else TE.closeEditor(); }
  renderEditorHeads();
  renderStatus();
}

// ---------- train mode in the panel ----------
const ROLE_TEXT: Record<V.Role, string> = { leading: 'Leading cab', pantograph: 'Pantograph up' };
const shortName = (id: string) => (saved.profiles.find((p) => p.id === id)?.name ?? 'Missing vehicle profile').replace(/^Example: /, '');

function trainSection(): Node[] {
  const t = activeTrain();
  const btn = (label: string, title: string, fn: () => void, disabled = false, cls = '') =>
    h('button', { class: `btn btn-small ${cls}`, type: 'button', title, disabled, onclick: fn }, label);
  const select = h('select', { class: 'compat-select', 'aria-label': 'Train', onchange: (e: Event) => setActiveTrain((e.target as HTMLSelectElement).value) },
    ...saved.trains.map((x) => h('option', { value: x.id, selected: x.id === t?.id }, x.name)));
  const bar = h('div', { class: 'compat-bar' },
    btn('New', 'Start a train with the current vehicle profile', () => {
      const first = active() && active() !== shared ? active()!.id : saved.profiles[0]?.id;
      const n: V.TrainProfile = { id: V.newId(), name: 'New train', groups: first ? [{ profile: first, count: 1, roles: ['leading'] }] : [], values: {} };
      saved.trains.push(n); setActiveTrain(n.id);
      pane.querySelector<HTMLInputElement>('.compat-name')?.select();
    }),
    btn('Duplicate', 'Copy this train', () => {
      if (!t) return;
      const n: V.TrainProfile = { ...structuredClone(t), id: V.newId(), name: `${t.name} (copy)`.replace(/^Example: /, ''), example: undefined };
      saved.trains.push(n); setActiveTrain(n.id);
    }, !t),
    btn('Delete', 'Delete this train from this browser (its vehicle profiles stay)', () => {
      if (!t || !confirm(`Delete the train “${t.name}” from this browser? Its vehicle profiles stay.`)) return;
      saved.trains = saved.trains.filter((x) => x.id !== t.id);
      setActiveTrain(saved.trains[0]?.id ?? '');
    }, !t));
  const out: Node[] = [h('h2', { class: 'section-title' }, 'Train'), h('div', { class: 'compat-bar' }, select), bar];
  if (!t) {
    out.push(h('p', { class: 'muted' }, 'No trains. Create one or restore the examples.'));
    return out;
  }
  const name = h('input', { type: 'text', class: 'facet-filter compat-name', value: t.name, 'aria-label': 'Train name', maxlength: 200 });
  name.addEventListener('input', () => {
    t.name = name.value || 'Unnamed train'; persist(); publish();
    const opt = select.querySelector<HTMLOptionElement>(`option[value="${CSS.escape(t.id)}"]`);
    if (opt) opt.textContent = t.name;
    renderLegend();
  });
  out.push(h('label', { class: 'compat-field' }, h('span', { class: 'muted small' }, 'Name'), name));
  if (t.example) out.push(h('p', { class: 'compat-example small' }, 'Example train with illustrative vehicles, not an authorised train. Duplicate it or edit it.'));

  // the composition, front to back
  const move = (i: number, d: number) => {
    const [g] = t.groups.splice(i, 1);
    t.groups.splice(i + d, 0, g);
    trainChanged(); renderPane();
    pane.querySelectorAll<HTMLElement>('.train-list li')[i + d]?.querySelector<HTMLElement>(d < 0 ? '.up' : '.down')?.focus();
  };
  let first = 1;
  const items = t.groups.map((g, i) => {
    const label = `${first}${g.count > 1 ? `–${first + g.count - 1}` : ''}`;
    first += g.count;
    const roles = [...g.roles.map((r) => ROLE_TEXT[r]), ...(i === t.groups.length - 1 ? ['Tail'] : [])];
    return h('li', {},
      h('div', { class: 'train-item-head' },
        h('span', { class: 'train-item-name' }, `${label} · ${shortName(g.profile)}`, g.count > 1 ? h('span', { class: 'muted' }, ` ×${g.count}`) : ''),
        h('button', { class: 'icon-btn up', type: 'button', title: 'Move towards the front', 'aria-label': `Move ${shortName(g.profile)} towards the front`, disabled: i === 0, onclick: () => move(i, -1) }, '▲'),
        h('button', { class: 'icon-btn down', type: 'button', title: 'Move towards the tail', 'aria-label': `Move ${shortName(g.profile)} towards the tail`, disabled: i === t.groups.length - 1, onclick: () => move(i, 1) }, '▼'),
        h('button', { class: 'icon-btn', type: 'button', title: 'Remove from the train', 'aria-label': `Remove ${shortName(g.profile)} from the train`, onclick: () => {
          t.groups.splice(i, 1); trainChanged(); renderPane();
        } }, '×')),
      roles.length ? h('div', { class: 'train-roles' }, ...roles.map((r) => h('span', { class: 'chip' }, r))) : null);
  });
  const add = h('select', { class: 'compat-scope', 'aria-label': 'Vehicle profile to add' },
    ...saved.profiles.map((p) => h('option', { value: p.id }, p.name)));
  out.push(
    h('h3', { class: 'compat-sub' }, 'Composition · front to back'),
    items.length ? h('ol', { class: 'train-list' }, ...items) : h('p', { class: 'muted small' }, 'No vehicles yet.'),
    h('div', { class: 'compat-bar' }, add, btn('+ Add', 'Add this vehicle profile at the tail', () => {
      if (!add.value) return;
      t.groups.push({ profile: add.value, count: 1, roles: t.groups.length ? [] : ['leading'] });
      trainChanged(); renderPane();
    }, !saved.profiles.length)),
    h('div', { class: 'compat-bar' }, btn('Open the train editor', 'Compose the train full width: a drawing to scale and every vehicle’s values side by side',
      openTrainEditor, !rules, 'btn-primary train-open')));

  // values only the whole train has (e.g. its braking deceleration)
  const trainRules = (rules?.rules ?? []).filter((r) => r.combine_over === 'train');
  if (trainRules.length) {
    out.push(h('h3', { class: 'compat-sub' }, 'Entered for the whole train'));
    for (const r of trainRules) {
      const v = t.values[r.key];
      const input = h('input', { type: 'number', inputmode: 'decimal', step: 'any', class: 'compat-number', placeholder: 'not checked',
        'aria-label': r.label, value: typeof v === 'number' ? String(v) : '' });
      input.addEventListener('input', () => {
        const x = input.value.trim();
        const n = Number(x);
        setValue(t, r.key, x === '' || !Number.isFinite(n) ? undefined : n);
        trainChanged();
      });
      out.push(h('label', { class: 'compat-field' }, h('span', { class: 'small' }, r.label, r.explanation ? explainButton(r, rules, 'icon') : null),
        h('div', { class: 'compat-number-row' }, input, r.unit ? h('span', { class: 'muted' }, unitLabel(r.unit)) : null)));
    }
  }
  out.push(trainChecked(),
    h('details', { class: 'compat-help' }, h('summary', { class: 'small' }, 'How are vehicles combined?'),
      h('p', { class: 'small' }, 'Each characteristic says which vehicles count and how: the train length is the sum of all vehicles, ',
        'the axle load the heaviest, the energy supply what every unit with a pantograph raised accepts, the ETCS level that of the ',
        'leading cab, the tail lamps those of the last vehicle. A characteristic is not checked when a vehicle that counts has ',
        'no value for it. The values of a vehicle belong to its profile: edit them under Single vehicle or in the train editor.')));
  return out;
}

/** "What the train is checked with": the combined values and where they come from. */
function trainChecked(): HTMLElement {
  const t = activeTrain();
  const el = h('div', { class: 'train-checked' }, h('h3', { class: 'compat-sub' }, 'What the train is checked with'));
  if (!t || !rules) return el;
  if (combineErr) { el.append(h('p', { class: 'error small' }, combineErr)); return el; }
  if (!combined) { el.append(h('p', { class: 'muted small' }, t.groups.length ? 'Combining…' : 'Add vehicles to the train.')); return el; }
  const names = (ix: number[]) => [...new Set(ix.map((i) => shortName(t.groups[i]?.profile ?? '')))].join(', ');
  const rows = TE.groupedRules(rules.rules).flatMap((r) => {
    const src = combined!.sources[r.key];
    const v = combined!.profile[r.key];
    if (!src || (!V.isFilled(v) && !src.missing.length)) return [];
    const how = src.entered ? 'entered for the whole train'
      : src.missing.length ? `not checked: no value for ${names(src.missing)}`
      : `${r.combine_text ?? ''}${src.from.length && t.groups.length > 1 ? ` · set by ${names(src.from)}` : ''}`;
    return [h('tr', {}, h('th', {}, r.label),
      h('td', {}, V.isFilled(v) ? TE.formatValue(r, v, (rr, x) => valueLabel(x, labelOf(rr, x))) : h('span', { class: 'muted' }, 'unknown'),
        h('div', { class: `small ${src.missing.length ? 'warn-text' : 'muted'}` }, how)))];
  });
  el.append(rows.length ? h('table', { class: 'kv compat-table' }, h('tbody', {}, ...rows))
    : h('p', { class: 'muted small' }, 'None of the vehicles has a value filled in yet.'));
  return el;
}

/** After a new result (or none): counts, legend and open detail blocks; the editor stays. */
function renderResult() {
  renderStatus();
  for (const b of liveBlocks) refreshBlock(b);
}

// ---------- detail panel ----------
function checksTable(checks: CompatCheck[]): HTMLElement {
  const byKey = new Map((rules?.rules ?? []).map((r) => [r.key, r]));
  // grouped by what a failure means (rinf-atlas#163): technical, exceptional transport, operational
  const kinds = Object.keys(KIND_TEXT) as RuleKind[];
  const groups = kinds.map((k) => [k, checks.filter((c) => kindOf(c.category ? c : byKey.get(c.key)) === k)] as const).filter(([, cs]) => cs.length);
  return h('table', { class: 'kv compat-table' }, ...groups.map(([k, cs]) => h('tbody', {},
    groups.length > 1 ? h('tr', { class: 'compat-kind' }, h('th', { colspan: '2', scope: 'colgroup' }, KIND_TEXT[k])) : null,
    ...cs.map((c) => checkRow(c, byKey)))));
}

function checkRow(c: CompatCheck, byKey: Map<string, CompatRule>): HTMLElement {
  const r = byKey.get(c.key);
  const unit = r?.unit ? ` ${unitLabel(r.unit)}` : '';
  // a record row (e.g. raised pantographs per speed) comes labelled by the API
  const vals = c.values.map((v) => typeof v.value === 'number' ? `${fmt.format(v.value)}${unit}`
    : v.value !== null && typeof v.value === 'object' ? v.label : RETIRED.test(v.label ?? '') ? v.label : valueLabel(v.value, v.label));
  return h('tr', {},
    h('th', {}, r?.label ?? c.key, r?.explanation ? explainButton(r, rules, 'icon') : null),
    h('td', {}, h('span', { class: `compat-result ${c.result}` }, `${RESULT_ICON[c.result]} ${resultText(c)}`),
      c.condition ? h('div', { class: 'compat-condition small' }, c.condition) : null,
      c.note ? h('div', { class: 'compat-note-reason small' }, c.note) : null,
      vals.length ? h('div', { class: 'muted small' }, `Track: ${vals.join(', ')}`) : null,
      c.source && trainMode() ? h('div', { class: 'muted small compat-source' }, c.source.entered ? 'Train: entered for the whole train'
        : `Train: ${c.source.text}${c.source.from.length ? ` · set by ${[...new Set(c.source.from)].join(', ')}` : ''}`) : null));
}

function renderExplain(el: HTMLElement, x: CompatExplain) {
  const tracks = x.tracks.map((t, i) => h('details', { class: 'compat-track', open: i === 0 || x.tracks.length <= 2 },
    h('summary', {}, h('span', { class: 'compat-swatch', style: `background:${COLOUR[t.status]}` }), ' ',
      t.label ?? t.iri, t.direction ? h('small', {}, ` · direction ${t.direction}`) : null,
      h('small', { class: 'muted' }, ` · ${STATUS_TEXT[t.status]}`)),
    checksTable(t.results)));
  el.replaceChildren(
    h('div', { class: 'compat-detail-head' },
      h('span', { class: 'compat-swatch big', style: `background:${COLOUR[x.status]}` }),
      h('div', {}, h('strong', {}, STATUS_TEXT[x.status]), h('div', { class: 'muted small' }, `for ${trainMode() ? 'the train ' : ''}“${checkName()}”: ${STATUS_HELP[x.status]}`))),
    x.some_tracks ? h('p', { class: 'compat-some-note small' }, someSwatch(), ' ',
      h('strong', {}, `Only ${x.some_tracks.with_status} of ${x.some_tracks.tracks} running tracks`),
      ` ${x.some_tracks.with_status === 1 ? 'is' : 'are'} ${STATUS_TEXT[x.status].toLowerCase()}; the worst is ${STATUS_TEXT[x.some_tracks.worst].toLowerCase()}. A train in normal operation uses the track of its direction: check below which tracks pass.`) : '',
    x.section.length ? h('div', {}, h('h3', { class: 'compat-sub' }, 'Section of line'), checksTable(x.section)) : '',
    x.tracks.length ? h('h3', { class: 'compat-sub' }, `Running tracks (${x.tracks.length})`) : '',
    ...tracks,
    !x.tracks.length && rules?.rules.some((r) => r.applies_to === 'track' && x.checked.includes(r.key))
      ? h('p', { class: 'muted small' }, 'No running tracks of this section are indexed, so its track characteristics could not be checked.') : '');
}

function refreshBlock(b: { el: HTMLElement; feature: Feature }) {
  if (!b.el.isConnected) { liveBlocks.delete(b); return; }
  const env = store.get().env;
  b.el.hidden = !saved.show || !rules || !hasFilled();
  if (b.el.hidden) return;
  const body = b.el.querySelector<HTMLElement>('.compat-detail-body')!;
  body.replaceChildren(h('p', { class: 'muted small loading-text' }, 'Checking…'));
  api.compatExplain(env, checkInput(), b.feature.iri).then((x) => {
    if (b.el.isConnected) renderExplain(body, x);
  }).catch((e) => { if (b.el.isConnected) body.replaceChildren(h('p', { class: 'error small' }, (e as Error).message)); });
}

/** Block for the detail panel of a section of line, when the compatibility map is on. */
export function compatBlock(f: Feature): HTMLElement | null {
  if (!f.classes.includes(sectionClass())) return null;
  const el = h('section', { class: 'compat-detail', 'aria-label': 'Vehicle compatibility' },
    h('h3', { class: 'section-title' }, 'Vehicle compatibility'),
    h('div', { class: 'compat-detail-body' }),
    h('p', { class: 'muted small compat-detail-disclaimer' }, COMPAT_DISCLAIMER_SHORT));
  const b = { el, feature: f };
  liveBlocks.add(b);
  queueMicrotask(() => refreshBlock(b));
  return el;
}

/** `fromLink`: the page was opened with a state in its URL; its vehicle (or none) wins over this browser's. */
export function initCompat(fromLink = false) {
  document.querySelector('.map-wrap')?.append(legend);
  panelBtn.addEventListener('click', () => setPanelOpen(!store.get().vehicleOpen));
  document.getElementById('vehicle-close')!.addEventListener('click', () => setPanelOpen(false));
  panel.querySelector('.vehicle-handle')!.addEventListener('click', () => panel.classList.toggle('expanded'));
  panel.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !(e.target as HTMLElement).closest('select')) { e.stopPropagation(); setPanelOpen(false); }
  });
  setTipNote(tipNote);
  onMapReady((m) => {
    mapRef = m;
    ensureLayers(m);
    applyResult(result);
    m.on('idle', () => { if (result && saved.show && m.getZoom() >= OP_MINZOOM) loadPointsSoon(); });
  });
  store.subscribe((s, prev) => {
    if (changed(s, prev, 'env') && s.env) { result = null; applyResult(null); updateSource(); loadRules(s.env); }
    if (changed(s, prev, 'vehicle') && !sameVehicle(s.vehicle, current())) adopt(s.vehicle); // Back / Forward, edited link
    if (changed(s, prev, 'validity')) recomputeSoon();
    if (changed(s, prev, 'vehicleOpen')) applyPanel(true);
  });
  if (fromLink) adopt(store.get().vehicle); else publish();
  if (trainMode()) recombine();
  renderPane();
  applyPanel(false);
}
