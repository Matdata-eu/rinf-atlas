// RINF Atlas 2.0: the map, facets, search and colour legend straight from TripleTrail's map API
// (docs/tripletrail-migration.md). /api/envs names the TripleTrail base of each environment
// (`tripletrail`), and the answers have the shapes of api.ts.
//
// Query state -> TripleTrail parameters:
//   classes            collection=…, repeated (every class when none is selected)
//   filter `key`       {key}=v (a facet of every class), `class/key` -> {class}.{key}=v
//   `__nodata__`       {key}.missing=true: the elements that RINF gives no value for, next to those
//                      with one of the filter's other values
//   range filter       {key}.min= / {key}.max=
//   validity           validity.missing=true (valid today: only the others have a value), validity=…
//   graphs, q, bbox    graph=… repeated, q=, bbox=w,s,e,n
//   all_zoom           allZoom=… repeated
//   colour by `key`    color.{collection}={key} per coloured collection (tile property `value`,
//                      `__mixed__` for several values), also for the line classes it rolls up
//                      to (sections of line from tracks)
//   data quality       prop.{collection}=quality per collection (tile property `quality`)
import type {
  Absent, FacetMeta, FacetResult, FacetsResponse, FilterValue, Meta, QueryState, RangeBin, SearchResponse, TermCount, TermValue, Theme,
} from './api';
import { isFilterEmpty, qualityName } from './state';

/** "Not given in RINF" as a value of a terms filter, and "No data" in the colour legend (link parameters `f`, `colh`). */
export const NODATA = '__nodata__';
const SH = 'http://www.w3.org/ns/shacl#';
/** The `quality` facet: TripleTrail names severities, the app uses the SHACL IRIs. */
const QA_IN: Record<string, string> = { violation: `${SH}Violation`, warning: `${SH}Warning`, info: `${SH}Info` };
const QA_OUT: Record<string, string> = Object.fromEntries(Object.entries(QA_IN).map(([k, v]) => [v, k]));
const QA_KEY = 'quality';
/** The `validity` facet (shapes/shared.ttl): only elements that are not valid today have a value. */
const VALIDITY_KEY = 'validity';
const VALIDITY_IRI = { not_yet: 'https://rinf-atlas.matdata.eu/ns#NotValidYet', no_longer: 'https://rinf-atlas.matdata.eu/ns#NoLongerValid' };

/** TripleTrail base per environment (absolute, e.g. https://atlas.example/tt/prod). */
const bases = new Map<string, string>();
const metas = new Map<string, Meta>();

export function setBase(env: string, base: string) {
  bases.set(env, new URL(base, location.href).href.replace(/\/$/, ''));
}
export function setMeta(env: string, m: Meta) { metas.set(env, m); }

class TTError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function get<T>(env: string, path: string, params: URLSearchParams, signal?: AbortSignal): Promise<T> {
  const res = await fetch(`${bases.get(env)}${path}?${params}`, { signal });
  if (!res.ok) throw new TTError(res.status, `TripleTrail: ${res.status} ${(await res.text().catch(() => '')).slice(0, 200) || res.statusText}`);
  return res.json() as Promise<T>;
}

// ---------- TripleTrail's answers ----------
interface TTValue { value: string; label: string | null; count: number }
interface TTColorClass { label: string | null; upTo: number | null; count?: number }
interface TTFacet {
  key: string; title: string; values?: TTValue[]; more?: boolean;
  range?: boolean; min?: number | null; max?: number | null; count?: number; unit?: string;
  text?: boolean; classes?: TTColorClass[]; collections?: string[];
  withValue?: number; missing?: { count: number; km?: number | null };
  /** Why a computed facet has no values: it could not be computed. */
  error?: string;
}
interface TTFacets {
  collections: { collection: string; facets: TTFacet[]; features: number; unlocated: number;
    /** false: it could not be counted, and both numbers are null. */
    counted?: boolean; error?: string }[];
  shared: TTFacet[]; features: number; unlocated: number;
}
interface TTFeatures {
  total: number; bbox: [number, number, number, number] | null; limit: number; offset: number;
  features: { iri: string; collection: string; class: string; label: string | null; lon: number | null; lat: number | null }[];
}

// ---------- query state ----------
function classesOf(st: QueryState): string[] {
  if (st.classes.length) return st.classes;
  return (metas.get(st.env)?.classes ?? []).map((c) => c.class);
}

/** `class/key` -> [class, key]; a plain key is a facet of every class. */
function splitKey(k: string): [string | null, string] {
  const i = k.indexOf('/');
  return i < 0 ? [null, k] : [k.slice(0, i), k.slice(i + 1)];
}
const ttKey = (k: string) => { const [c, key] = splitKey(k); return c ? `${c}.${key}` : key; };

function termOut(key: string, v: TermValue): string {
  if (splitKey(key)[1] === QA_KEY && typeof v === 'string' && QA_OUT[v]) return QA_OUT[v];
  return String(v);
}

export function params(st: QueryState, opts: { bbox?: boolean; tiles?: boolean } = {}): URLSearchParams {
  const p = new URLSearchParams();
  for (const c of classesOf(st)) p.append('collection', c);
  for (const [k, f] of Object.entries(st.filters) as [string, FilterValue][]) {
    // A shared facet (country, infrastructureManager) keeps its plain key: TripleTrail's tiles
    // apply it to each collection that has it since 0.3.4 (tripletrail#733), as its lists do.
    const tk = ttKey(k);
    if (Array.isArray(f)) for (const v of f) v === NODATA ? p.set(`${tk}.missing`, 'true') : p.append(tk, termOut(k, v));
    else {
      if (f.min != null) p.set(`${tk}.min`, String(f.min));
      if (f.max != null) p.set(`${tk}.max`, String(f.max));
    }
  }
  if (st.validity && st.validity !== 'all' && metas.get(st.env)?.validity) {
    if (st.validity === 'today') p.set(`${VALIDITY_KEY}.missing`, 'true');
    else p.set(VALIDITY_KEY, VALIDITY_IRI[st.validity]);
  }
  for (const g of st.graphs ?? []) p.append('graph', g);
  if (st.q) p.set('q', st.q);
  if (opts.bbox !== false && st.bbox) p.set('bbox', st.bbox.join(','));
  // Only the classes asked for: TripleTrail refuses every tile (400) with a class at every zoom
  // that is not one of the collections, and the map then stays empty.
  if (opts.tiles) {
    const asked = new Set(p.getAll('collection'));
    for (const c of st.all_zoom ?? []) if (!asked.size || asked.has(c)) p.append('allZoom', c);
  }
  return p;
}

// ---------- facets ----------
function facetMeta(env: string, key: string): FacetMeta | undefined {
  const [c, k] = splitKey(key);
  return metas.get(env)?.facets.find((f) => f.key === k && f.class === (c ?? '*'));
}

function convert(key: string, f: TTFacet, kind: FacetMeta['kind'] | undefined): FacetResult {
  if (f.range || kind === 'range') return { kind: 'range', min: f.min ?? null, max: f.max ?? null };
  const qa = splitKey(key)[1] === QA_KEY;
  const values: TermCount[] = (f.values ?? []).map((v) => ({
    value: kind === 'boolean' ? v.value === 'true' : qa ? (QA_IN[v.value] ?? v.value) : v.value,
    ...(v.label ? { label: v.label } : qa ? { label: qualityName(v.value) ?? v.value } : {}),
    count: v.count,
  }));
  if (kind === 'boolean') return { kind: 'boolean', values };
  return { kind: 'terms', values, more: !!f.more };
}

function find(r: TTFacets, key: string): TTFacet | undefined {
  const [c, k] = splitKey(key);
  if (c) return r.collections.find((x) => x.collection === c)?.facets.find((f) => f.key === k);
  // A facet of every class: TripleTrail's shared facet, or the one collection's own when only one is asked.
  return r.shared.find((f) => f.key === k) ?? (r.collections.length === 1 ? r.collections[0].facets.find((f) => f.key === k) : undefined);
}

/** Why TripleTrail could not compute a facet, or could not count a class at all. A facet that several
 *  classes share has the error in the answer of the class. */
function failure(r: TTFacets, key: string): string | undefined {
  const [c, k] = splitKey(key);
  for (const x of r.collections) {
    if (c && x.collection !== c) continue;
    const e = x.counted === false ? x.error ?? 'not counted' : x.facets.find((f) => f.key === k)?.error;
    if (e) return e;
  }
  return r.shared.find((f) => f.key === k)?.error;
}

async function rawFacets(st: QueryState, signal?: AbortSignal): Promise<TTFacets> {
  return get<TTFacets>(st.env, '/tiles/facets', params(st), signal);
}

export async function facets(st: QueryState, signal?: AbortSignal): Promise<FacetsResponse> {
  const r = await rawFacets(st, signal);
  const m = metas.get(st.env);
  const want = st.facets ?? (m?.facets ?? []).map((f) => (f.class === '*' ? f.key : `${f.class}/${f.key}`));
  const out: Record<string, FacetResult> = {};
  for (const key of want) {
    const f = find(r, key);
    const error = failure(r, key);
    // The values of the classes that did answer are still there to filter on.
    const some = !!f && (!!f.values?.length || f.min != null || f.max != null);
    if (error && !some) out[key] = { kind: 'failed', error };
    else if (f && !f.text) out[key] = convert(key, f, facetMeta(st.env, key)?.kind);
  }
  // A class without a match can be left out of the answer.
  const by: Record<string, number> = Object.fromEntries(classesOf(st).map((c) => [c, 0]));
  const unl: Record<string, number> = {};
  const uncounted: string[] = [];
  for (const c of r.collections) {
    if (c.counted === false || c.features == null) {
      delete by[c.collection];
      uncounted.push(c.collection);
      continue;
    }
    by[c.collection] = c.features + c.unlocated;
    if (c.unlocated) unl[c.collection] = c.unlocated;
  }
  return { total: Object.values(by).reduce((a, b) => a + b, 0), by_class: by, uncounted, unlocated_by_class: unl, facets: out, absent: absentQuality(st, r) };
}

// ---------- data quality of elements without a position (#452) ----------
/** The results of the check, in the order in which those that TripleTrail leaves out are listed. */
const QA_VALUES = ['violation', 'warning', 'info', 'unchecked', 'ok'];
/** `env|class` of the classes seen with an element without a position. A filter on data quality can hide
 *  them all, and its own values must still be offered. */
const seenUnlocated = new Set<string>();

function absentQuality(st: QueryState, r: TTFacets): Absent | undefined {
  for (const c of r.collections) if (c.unlocated) seenUnlocated.add(`${st.env}|${c.collection}`);
  // In a part of the map there are only elements with a position.
  const m = metas.get(st.env);
  if (!m?.quality?.enabled || st.bbox || failure(r, QA_KEY)) return undefined;
  const own = !isFilterEmpty(st.filters[QA_KEY]);
  const classes = r.collections.filter((c) => c.unlocated || (own && seenUnlocated.has(`${st.env}|${c.collection}`))).map((c) => c.collection);
  const listed = new Set(find(r, QA_KEY)?.values?.map((v) => v.value));
  // What no dataset has needs no request: mostly "Info", and "Not checked" when every dataset was checked.
  const { violations, warnings, infos, validated } = m.quality;
  const some: Record<string, number> = { violation: violations, warning: warnings, info: infos, unchecked: m.datasets.total - validated };
  const values = QA_VALUES.filter((v) => !listed.has(v) && some[v] !== 0);
  return classes.length && values.length ? { classes, values } : undefined;
}

export type AbsentCounts = { value: string; count: number | null }[];
/** The filter and the legend ask for the same numbers at the same time. */
let lastAbsent: { key: string; meta: Meta | undefined; counts: Promise<AbsentCounts> } | null = null;

/** How many elements have each of these values, whatever the filter on data quality itself (null: the count
 *  failed). No element with a position has them, so only the other classes are asked. */
export function countAbsent(st: QueryState, a: Absent): Promise<AbsentCounts> {
  const { [QA_KEY]: _own, ...filters } = st.filters;
  const q: QueryState = { ...st, classes: a.classes, filters };
  const key = `${st.env}?${params(q)}#${a.values}`;
  const meta = metas.get(st.env);
  if (lastAbsent?.key === key && lastAbsent.meta === meta) return lastAbsent.counts;
  const counts = Promise.all(a.values.map(async (value) => {
    try {
      return { value, count: await countWith(q, { [QA_KEY]: value }) };
    } catch (e) {
      if (lastAbsent?.counts === counts) lastAbsent = null; // asked again next time
      console.error(e);
      return { value, count: null };
    }
  }));
  lastAbsent = { key, meta, counts };
  return counts;
}
/** A value as the filters have it. */
export const qualityTerm = (v: string): string => QA_IN[v] ?? v;

// ---------- search, extent ----------
/** RINF's labels end with the validity period (" (from 2027-01-01)"). Left out, as it is a property of
 *  the element, except next to elements of another period: there it tells the editions apart. */
const PERIOD = /\s*\((?:from \d{4}-\d\d-\d\d)?\s*(?:until \d{4}-\d\d-\d\d)?\)\s*$/;
const shownLabel = (label: string, validity: QueryState['validity']) => (validity === 'all' ? label : label.replace(PERIOD, '') || label);

export async function search(st: QueryState, limit: number, offset: number, signal?: AbortSignal): Promise<SearchResponse> {
  const p = params(st);
  p.set('limit', String(Math.min(Math.max(limit, 0), 500)));
  p.set('offset', String(offset));
  const r = await get<TTFeatures>(st.env, '/tiles/features', p, signal);
  return {
    total: r.total, unlocated: 0,
    items: r.features.map((f) => ({ id: f.iri, iri: f.iri, class: f.collection, label: shownLabel(f.label ?? f.iri.replace(/^.*[/#]/, ''), st.validity), lon: f.lon, lat: f.lat })),
  };
}

/** RINF's record of where an operational point is. An infrastructure manager can have written many of
 *  them latitude first, which puts French stations off Somalia (#285). */
const PRIMARY_LOCATION = 'primary-location';

/** Where the map goes for the query state. Primary locations count only when nothing else has a
 *  position: the operational point that they belong to is among the matches by itself. */
export async function extent(st: QueryState, signal?: AbortSignal): Promise<{ bbox: [number, number, number, number] | null }> {
  const box = async (classes: string[]) => {
    const p = params({ ...st, classes });
    p.set('limit', '0');
    return (await get<TTFeatures>(st.env, '/tiles/features', p, signal)).bbox;
  };
  const all = classesOf(st);
  const others = all.filter((c) => c !== PRIMARY_LOCATION);
  return { bbox: (others.length && others.length < all.length ? await box(others) : null) ?? await box(all) };
}

/** How many elements of the query state, without its own filter on `key`, RINF gives no value of it for.
 *  For the property of one class (`class/key`): of that class. */
export async function countNoData(st: QueryState, key: string, signal?: AbortSignal): Promise<number> {
  const [cls] = splitKey(key);
  return countWith({ ...st, classes: cls ? [cls] : st.classes, filters: { ...st.filters, [key]: [NODATA] } }, {}, signal);
}

/** Low-zoom tiles number their features; this gives the IRI back. */
export async function iriOfId(env: string, cls: string, id: number | string): Promise<string | null> {
  const r = await get<Record<string, string[]>>(env, `/tiles/iris/${encodeURIComponent(cls)}`, new URLSearchParams({ id: String(id) }));
  return r[String(id)]?.[0] ?? null;
}

// ---------- tiles ----------
/** Collections coloured by `key`: the facet's own class, or every class that has a facet of every class. */
function colouredClasses(st: QueryState, key: string): string[] {
  const [c] = splitKey(key);
  return c ? [c] : classesOf(st);
}

/** The classes whose values the sections of line take (`SECTION_PARTS` in worker/atlas/shapes.py). */
const SECTION_PARTS = ['running-track', 'track'];
/** A section has the value of its running tracks, so it gets no colour when the map is coloured by the same
 *  property of sidings (#467). */
const givesColour = (key: string) => SECTION_PARTS.includes(splitKey(key)[0] ?? '');

/** Line classes that may be coloured by `key` of their parts: TripleTrail rolls a part's facets
 *  up to its parent (`tts:rollsUpTo`, sections of line from their tracks) when the parent has no
 *  facet of that key. Candidates only: TripleTrail ignores a colour key a collection lacks. */
function rollupCandidates(env: string, key: string): string[] {
  const [c, k] = splitKey(key);
  const m = metas.get(env);
  if (!c || !m) return [];
  const line = (x: string) => m.classes.find((y) => y.class === x)?.geometry === 'line';
  if (!line(c)) return [];
  const owns = (x: string) => m.facets.some((f) => f.key === k && (f.class === x || f.class === '*'));
  return m.classes.map((x) => x.class).filter((x) => x !== c && line(x) && !owns(x));
}

/** The candidates with a value of the facet in TripleTrail (one facets request per environment and key). */
const rollupCache = new Map<string, Promise<string[]>>();
export function rollupOf(env: string, key: string): Promise<string[]> {
  const cand = rollupCandidates(env, key);
  if (!cand.length) return Promise.resolve([]);
  const ck = `${env}|${key}`;
  let p = rollupCache.get(ck);
  if (!p) {
    const k = splitKey(key)[1];
    // without the caller's abort signal: the answer is shared with the callers that follow
    p = rawFacets({ env, classes: cand, filters: {} }).then((r) => {
      if (r.collections.some((x) => x.counted === false)) rollupCache.delete(ck); // asked again next time
      // TripleTrail can list a facet without any value, as for tunnels and bridges (#457).
      return cand.filter((c) => r.collections.find((x) => x.collection === c)?.facets
        .some((f) => f.key === k && (!!f.values?.length || !!f.withValue || f.min != null)));
    });
    p.catch(() => rollupCache.delete(ck));
    rollupCache.set(ck, p);
  }
  return p;
}

export function tilesUrl(st: QueryState, color?: string | null): string {
  const p = params(st, { bbox: false, tiles: true });
  if (color) {
    const k = splitKey(color)[1];
    for (const c of [...colouredClasses(st, color), ...(givesColour(color) ? rollupCandidates(st.env, color) : [])]) p.set(`color.${c}`, k);
  }
  // Each feature's data quality (`quality`) for the halo, whatever the map is coloured by.
  if (metas.get(st.env)?.quality?.enabled) for (const c of p.getAll('collection')) p.set(`prop.${c}`, QA_KEY);
  return `${bases.get(st.env)}/tiles/all/{z}/{x}/{y}.mvt?${p}`;
}

// ---------- colour legend ----------
/** Palette slots per environment and facet: the order of the values over the whole environment,
 *  so filtering never repaints a value. */
const slotCache = new Map<string, Promise<Map<string, number>>>();

function slotsFor(st: QueryState, key: string, signal?: AbortSignal): Promise<Map<string, number>> {
  const ck = `${st.env}|${key}`;
  let p = slotCache.get(ck);
  if (!p) {
    p = rawFacets({ env: st.env, classes: colouredClasses(st, key), filters: {} }, signal).then((r) => {
      const f = find(r, key);
      const vals = [...(f?.values ?? [])].sort((a, b) => b.count - a.count).slice(0, 8);
      return new Map(vals.map((v, i) => [v.value, i]));
    });
    p.catch(() => slotCache.delete(ck));
    slotCache.set(ck, p);
  }
  return p;
}

async function countWith(st: QueryState, extra: Record<string, string>, signal?: AbortSignal): Promise<number> {
  const p = params(st);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  p.set('limit', '0');
  return (await get<TTFeatures>(st.env, '/tiles/features', p, signal)).total;
}

/** The facets of a query state with extra parameters (`missing`, `bins`). */
function facetsWith(st: QueryState, extra: Record<string, string>, signal?: AbortSignal): Promise<TTFacets> {
  const p = params(st);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return get<TTFacets>(st.env, '/tiles/facets', p, signal);
}

/** TripleTrail could not compute the facet that the map is coloured by. */
export class NotComputed extends Error {}

export async function theme(st: QueryState, key: string, signal?: AbortSignal): Promise<Theme> {
  const fm = facetMeta(st.env, key);
  const [cls] = splitKey(key);
  const q: QueryState = { ...st, classes: colouredClasses(st, key) };
  // One facets request gives the legend's counts: each colour class of a range facet
  // (tripletrail#590) and the features without a value (`missing`, #591).
  const [r, rollup] = await Promise.all([facetsWith(q, { missing: 'true' }, signal), givesColour(key) ? rollupOf(st.env, key) : []]);
  let f = find(r, key);
  // Without an answer there are no colours: 0 for every value would read as "no data" (#350).
  if (failure(r, key)) throw new NotComputed();
  const total = r.features + r.unlocated;
  const base = {
    key, label: fm?.label ?? f?.title ?? key, unit: fm?.unit ?? f?.unit ?? null, classes: cls ? [cls] : [], rollup,
    rollupDiffer: 'mixed' as const, rollupEnd: fm?.roll_up ?? ('highest' as const), total, unlocated: r.unlocated, ...(key === QA_KEY ? { absent: absentQuality(q, r) } : {}),
  };
  // The elements without a value, as `missing` counts them: those with a position, and as if there
  // were no filter on this property. Else `countThemeNoData` asks for all of them.
  const nodataOf = (located: number) => (r.unlocated || !isFilterEmpty(st.filters[key])
    ? { nodata: null, nodataLocated: located } : { nodata: located, nodataLocated: located, leftOut: 0 });
  if (f?.range || fm?.kind === 'range') {
    // Features with a number (TripleTrail's `count` counts values, a feature can have several).
    const withValue = f?.withValue ?? 0;
    const fixed = (f?.classes ?? []).length > 0;
    const spread = f?.min != null && f?.max != null && f.min !== f.max;
    // Without colour classes from the shapes: five even classes, counted by TripleTrail.
    if (!fixed && spread && !f?.collections) f = find(await facetsWith(q, { missing: 'true', bins: '5' }, signal), key) ?? f;
    const cs = f?.classes ?? [];
    let uppers: (number | null)[] = cs.length ? cs.map((c) => c.upTo) : [null];
    let counts = cs.length ? cs.map((c) => c.count ?? 0) : [withValue];
    if (f?.collections && (fixed ? cs.some((c) => c.count == null) : spread)) {
      // A facet shared by several collections has no class counts: its colour classes from the
      // shapes, or else five even classes, each counted with a request (features up to each
      // break, minus those of the classes below).
      if (!fixed) {
        const step = (f.max! - f.min!) / 5;
        uppers = [...Array.from({ length: 4 }, (_, i) => +(f!.min! + step * (i + 1)).toPrecision(6)), null];
      }
      const ck = ttKey(key);
      const upto = await Promise.all(uppers.map((u) => (u == null ? Promise.resolve(withValue)
        : countWith(q, { [`${ck}.max`]: String(u) }, signal))));
      counts = upto.map((n, i) => Math.max(0, n - (i ? upto[i - 1] : 0)));
    }
    const bins: RangeBin[] = uppers.map((u, i) => ({
      min: i === 0 ? (fixed ? null : f?.min ?? null) : uppers[i - 1], max: u ?? (fixed ? null : f?.max ?? null),
      count: counts[i], label: fixed ? cs[i].label : null,
    }));
    const breaks = uppers.slice(0, -1).filter((u): u is number => u != null);
    return {
      ...base, kind: 'range', breaks, bins, min: f?.min ?? null, max: f?.max ?? null, discrete: uppers.length === 1,
      upper: fixed, datatype: fm?.datatype ?? null, ...nodataOf(f?.missing?.count ?? Math.max(0, r.features - withValue)),
    };
  }
  const slots = await slotsFor(st, key, signal);
  const kind = fm?.kind === 'boolean' ? 'boolean' : 'terms';
  const qa = splitKey(key)[1] === QA_KEY;
  const vals = (f?.values ?? []).map((v) => ({
    value: v.value, label: v.label ?? (qa ? qualityName(v.value) : undefined) ?? (kind === 'boolean' ? (v.value === 'true' ? 'Yes' : 'No') : v.value.replace(/^.*[/#]/, '')),
    count: v.count, slot: slots.get(v.value) ?? null,
  }));
  vals.sort((a, b) => (a.slot ?? 99) - (b.slot ?? 99) || b.count - a.count);
  const counted = vals.reduce((n, v) => n + v.count, 0);
  const nodata = f?.missing?.count ?? Math.max(0, r.features - counted);
  // TripleTrail counts a feature with several values (`__mixed__` on the map) under each of them,
  // and gives no count of those features: the legend lists "Mixed" without one.
  // An element has one data quality, and a filter on it can hide those that are counted.
  const several = !qa && !f?.more && counted > r.features - nodata;
  return {
    ...base, kind, values: vals, more: !!f?.more,
    other: vals.filter((v) => v.slot == null).reduce((n, v) => n + v.count, 0), mixed: 0,
    mixedUncounted: several || rollup.length > 0, ...nodataOf(nodata),
  };
}

/** For a theme without `nodata`: how many elements have no value, with those that have no position, and
 *  how many have a value but no position. TripleTrail's counts of the values leave the latter out. */
export async function countThemeNoData(st: QueryState, t: Theme, signal?: AbortSignal): Promise<{ nodata: number; leftOut: number }> {
  const nodata = await countNoData({ ...st, classes: colouredClasses(st, t.key) }, t.key, signal);
  const own = st.filters[t.key];
  // A filter on the property itself, without "Not given in RINF", matches elements with a value only.
  const valueless = isFilterEmpty(own) || (Array.isArray(own) && own.includes(NODATA)) ? nodata - t.nodataLocated : 0;
  return { nodata, leftOut: Math.max(0, t.unlocated - valueless) };
}

// ---------- GIS (the "Open in GIS" dialog) ----------
export interface TTGis {
  /** TripleTrail's OGC API – Features and MapLibre style of the environment. */
  ogc: string; style: string;
  /** The one selected class's GeoJSON items, with the filters TripleTrail's OGC API can take
   *  as CQL2; null when no single class is selected. */
  items: string | null;
  /** What the OGC API URLs leave out (a search, datasets, filters on another class's values). */
  dropped: string[];
}

const cqlString = (v: string) => `'${v.replace(/'/g, "''")}'`;
const cqlIdent = (k: string) => (/^[A-Za-z_][A-Za-z0-9_]*$/.test(k) ? k : `"${k.replace(/"/g, '""')}"`);

/** The query state as TripleTrail OGC API URLs. `queryables`: the selected class's properties
 *  (its `/queryables`), to keep only the filters its items can take. */
export function gisUrls(st: QueryState, queryables: Set<string> | null): TTGis {
  const base = bases.get(st.env)!;
  const out: TTGis = { ogc: `${base}/ogc`, style: `${base}/tiles/style.json`, items: null, dropped: [] };
  if (st.q) out.dropped.push('the search');
  if (st.graphs?.length) out.dropped.push('the datasets shown');
  const one = st.classes.length === 1 ? st.classes[0] : null;
  const parts: string[] = [];
  for (const [k, f] of Object.entries(st.filters) as [string, FilterValue][]) {
    const [c, key] = splitKey(k);
    const label = facetMeta(st.env, k)?.label ?? key;
    if (!one || (c && c !== one) || !queryables?.has(key)) { out.dropped.push(label); continue; }
    const id = cqlIdent(key);
    // The OGC API has the published values, also those that the map takes as none.
    const unknown = facetMeta(st.env, `${one}/${key}`)?.unknown_values ?? [];
    if (Array.isArray(f)) {
      if (!f.length) continue;
      const none = f.includes(NODATA) ? (unknown.length ? `(${[`${id} IS NULL`, ...unknown.map((v) => `${id} = ${v}`)].join(' OR ')})` : `${id} IS NULL`) : null;
      const vals = f.filter((v) => v !== NODATA).map((v) => (typeof v === 'boolean' ? String(v) : typeof v === 'number' ? String(v) : cqlString(termOut(k, v))));
      const given = !vals.length ? null : vals.length === 1 ? `${id} = ${vals[0]}` : `${id} IN (${vals.join(', ')})`;
      parts.push(none && given ? `(${given} OR ${none})` : (given ?? none)!);
    } else {
      if (f.min != null) parts.push(`${id} >= ${f.min}`);
      if (f.max != null) parts.push(`${id} <= ${f.max}`);
      for (const v of unknown) if ((f.min == null || f.min <= v) && (f.max == null || f.max >= v)) parts.push(`${id} <> ${v}`);
    }
  }
  if (st.validity && st.validity !== 'all' && metas.get(st.env)?.validity) {
    if (!one || !queryables?.has(VALIDITY_KEY)) out.dropped.push('what is valid today');
    else parts.push(st.validity === 'today' ? `${VALIDITY_KEY} IS NULL` : `${VALIDITY_KEY} = ${cqlString(VALIDITY_IRI[st.validity])}`);
  }
  if (one) {
    const items = `${base}/ogc/collections/${encodeURIComponent(one)}/items`;
    const p = new URLSearchParams();
    if (st.bbox) p.set('bbox', st.bbox.join(','));
    if (parts.length) p.set('filter', parts.join(' AND '));
    out.items = String(p) ? `${items}?${p}` : items;
  }
  return out;
}

/** The properties of a collection that its OGC API items can filter on. */
export async function queryablesOf(env: string, collection: string): Promise<Set<string> | null> {
  try {
    const res = await fetch(`${bases.get(env)}/ogc/collections/${encodeURIComponent(collection)}/queryables`);
    if (!res.ok) return null;
    return new Set(Object.keys(((await res.json()) as { properties?: Record<string, unknown> }).properties ?? {}));
  } catch { return null; }
}

/** Labels of the features in a small box (the map's vector tiles carry no labels):
 *  for the hover tooltip and the menu of overlapping features. */
export async function labelsIn(env: string, collections: string[], bbox: [number, number, number, number],
  validity: QueryState['validity'], signal?: AbortSignal): Promise<Map<string, string>> {
  const p = new URLSearchParams();
  for (const c of collections) p.append('collection', c);
  // Rounded outwards with a margin: tile coordinates are rounded, and a point on the edge counts.
  const [w, so, e, n] = bbox;
  p.set('bbox', [Math.floor(w * 1e5) / 1e5, Math.floor(so * 1e5) / 1e5, Math.ceil(e * 1e5) / 1e5, Math.ceil(n * 1e5) / 1e5].join(','));
  p.set('limit', '500');
  const r = await get<TTFeatures>(env, '/tiles/features', p, signal);
  return new Map(r.features.filter((f) => f.label).map((f) => [f.iri, shownLabel(f.label!, validity)]));
}

/** The features of these classes that the query state lets through, in a small box: the points
 *  that low-zoom tiles thin to one dot per spot (numbered, without IRI) listed one by one. */
export async function featuresIn(st: QueryState, collections: string[], bbox: [number, number, number, number],
  limit: number, signal?: AbortSignal): Promise<{ total: number; features: { iri: string; collection: string; label: string; lon: number | null; lat: number | null }[] }> {
  const p = params(st, { bbox: false });
  const asked = p.getAll('collection').filter((c) => collections.includes(c));
  if (!asked.length) return { total: 0, features: [] };
  p.delete('collection');
  for (const c of asked) p.append('collection', c);
  const [w, so, e, n] = bbox;
  p.set('bbox', [Math.floor(w * 1e5) / 1e5, Math.floor(so * 1e5) / 1e5, Math.ceil(e * 1e5) / 1e5, Math.ceil(n * 1e5) / 1e5].join(','));
  p.set('limit', String(limit));
  const r = await get<TTFeatures>(st.env, '/tiles/features', p, signal);
  return {
    total: r.total,
    features: r.features.map((f) => ({ iri: f.iri, collection: f.collection, label: shownLabel(f.label ?? f.iri.replace(/^.*[/#]/, ''), st.validity), lon: f.lon, lat: f.lat })),
  };
}
