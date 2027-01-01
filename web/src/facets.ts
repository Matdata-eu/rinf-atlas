// Left panel: class list, facets, active filter chips.
import { api, isAbort, type Absent, type FacetMeta, type FacetResult, type FacetsResponse, type FilterValue, type RangeFilter, type TermCount, type TermValue, type Validity } from './api';
import { datasetLabel } from './datasets';
import { setResultClasses } from './export';
import { changed, debounce, fmt, h, isFilterEmpty, isQualityKey, leftOutNote, NOT_LISTED, preparing, PREPARING_TEXT, qualityName, queryState, store, toggleAllZoom, unitLabel, type AppState } from './state';
import { NODATA, qualityTerm, rollupOf } from './tt';
import { onColoursBack, PALETTE_ICON, setColorBy } from './thematic';
import { CHECK_COLOURS, checkLabel, checkResult, viewFacets } from './checks';

const TOP_N = 10;
/** Filters that offer the elements without a value as a value: most managers do not name themselves on their
 *  operational points, so a filter on a manager leaves these out (#352). In a link it works on every terms facet. */
const MANAGER = 'infrastructureManager';
const OFFERS_NODATA = new Set([MANAGER]);
const QUALITY = 'quality';
const NODATA_LABEL = 'Not given in RINF';
const classList = document.getElementById('class-list') as HTMLUListElement;
const sharedNote = document.getElementById('facets-no-position') as HTMLParagraphElement;
const viewNote = document.getElementById('view-no-position') as HTMLParagraphElement;
const facetsEl = document.getElementById('facets') as HTMLDivElement;
const viewFacetsEl = document.getElementById('view-facets') as HTMLDivElement;
const chipsEl = document.getElementById('chips') as HTMLDivElement;
const chipNotesEl = document.getElementById('chip-notes') as HTMLDivElement;
const limitView = document.getElementById('limit-view') as HTMLInputElement;
const validityRow = document.getElementById('validity-row') as HTMLLabelElement;
const validitySel = document.getElementById('validity') as HTMLSelectElement;

/** By validity period: what the map, counts, results, routes, exports and vehicle check use. */
const VALIDITY: Record<Validity, string> = {
  today: 'Valid today', not_yet: 'Not valid yet', no_longer: 'No longer valid', all: 'Everything',
};

let data: FacetsResponse | null = null;
/** What the class list says: the elements that match, per class, also of classes that are not ticked. They
 *  hold for one selection (`of`), whichever classes are ticked. A class that is not there has no number (yet). */
let counts: { of: string; meta: AppState['meta']; by: Map<string, { n: number; unlocated: number }> } | null = null;
/** The facets that `data` was asked for: another one has no values *yet*. */
let answered = new Set<string>();
/** Filter key -> elements of this selection without a value, for the filters that offer or have that value. */
const noData = new Map<string, number>();
/** The data quality results that only elements without a position have, as filter values (rinf-atlas#452):
 *  their number, NaN when it is not known (yet). Without those that no element has. */
let absent = new Map<string, number>();
/** What the filter on a manager leaves out: the elements without one in the datasets of that manager. */
let gap: { of: string; graphs: string[]; classes: [string, number][] } | null = null;
/** facet key -> value -> label, so chips can show labels for values not in the current response. */
const labelCache = new Map<string, Map<string, string>>();
/** Names of chosen values, asked for by address: a value that nothing in the selection has is not counted, so it
 *  comes without one. `undefined` while the request runs, null when there is no name or it could not be read. */
const names = new Map<string, string | null | undefined>();
/** Block ids (`class|key`) whose term list is fully expanded. */
const expanded = new Set<string>();
/** Block id -> open, once the user has opened or folded it. */
const openState = new Map<string, boolean>();
/** Classes whose own facets are open under them in the class list. */
const openClasses = new Set<string>();

interface Block { root: HTMLElement; body: HTMLElement; reach: HTMLElement; filter?: HTMLInputElement; min?: HTMLInputElement; max?: HTMLInputElement;
  /** What is wrong with the range as typed, and the filter there was then: it is not applied. */
  problem?: HTMLElement; refused?: { filter: FilterValue | undefined };
  /** "Not given in RINF" below a range that has unknown values. */
  none?: { root: HTMLElement; box: HTMLInputElement; count: HTMLElement } }
const blocks = new Map<string, Block>();

const key = (v: TermValue) => String(v);

const ADDRESS = /^https?:\/\/[^\s<>"{}|\\^`]+$/;
/** For a tooltip: a name can be cut off, and the address tells values with the same name apart. */
const withAddress = (text: string, v: TermValue) => (ADDRESS.test(key(v)) && text !== key(v) ? `${text}\n${key(v)}` : text);

const LOADING_NAME = 'Loading…';
/** A chosen value's name; undefined when it has none, LOADING_NAME while that is not known. */
function nameOf(fk: string, v: TermValue): string | undefined {
  const found = checkLabel(v) ?? (isQualityKey(fk) ? qualityName(key(v)) : undefined) ?? labelCache.get(fk)?.get(key(v)) ?? names.get(key(v));
  return found ?? (names.has(key(v)) && names.get(key(v)) === undefined ? LOADING_NAME : undefined);
}

const byPosition = (a: FacetMeta, b: FacetMeta) => a.position - b.position || a.label.localeCompare(b.label);
const blockId = (f: FacetMeta) => `${f.class}|${f.key}${f.view ? '|view' : ''}`;
/** Filter/facet key sent to the API: a class's own facets are scoped to that class ("class/key"). */
export const filterKey = (f: FacetMeta) => (f.class === '*' ? f.key : `${f.class}/${f.key}`);

/** Facets every infrastructure element has (country, IM...): shown under the class list. */
export function sharedFacets(s: AppState): FacetMeta[] {
  return (s.meta?.facets ?? []).filter((f) => f.class === '*').sort(byPosition);
}

/** One class's own facets: shown behind the filter icon next to that class. */
export function classFacets(s: AppState, c: string): FacetMeta[] {
  return (s.meta?.facets ?? []).filter((f) => f.class === c).sort(byPosition);
}

/** Facet keys to ask the API for: shared ones, the view's, open classes' ones and any with a filter. */
function wantedFacetKeys(s: AppState): string[] {
  const keys = new Set(sharedFacets(s).map((f) => f.key));
  for (const f of viewFacets(s)) keys.add(f.key);
  for (const c of openClasses) for (const f of classFacets(s, c)) keys.add(filterKey(f));
  for (const [k, v] of Object.entries(s.filters)) if (!isFilterEmpty(v)) keys.add(k);
  return [...keys];
}

/** Number of active filters on a class's own facets (badge on its filter icon). */
function activeOn(s: AppState, c: string): number {
  return classFacets(s, c).filter((f) => !isFilterEmpty(s.filters[filterKey(f)])).length;
}

function toggleOpen(c: string) {
  openClasses.has(c) ? openClasses.delete(c) : openClasses.add(c);
  render();
  loadSoon();
}

function setFilter(k: string, v: FilterValue | undefined) {
  const filters = { ...store.get().filters };
  if (v === undefined || isFilterEmpty(v)) delete filters[k];
  else filters[k] = v;
  store.set({ filters });
}

function toggleTerm(k: string, v: TermValue) {
  const cur = (store.get().filters[k] as TermValue[] | undefined) ?? [];
  const exists = cur.some((x) => key(x) === key(v));
  setFilter(k, exists ? cur.filter((x) => key(x) !== key(v)) : [...cur, v]);
}

// ---------- filters of a class that isn't ticked (#293) ----------
/** `env|class/key` -> the classes TripleTrail rolls that facet up to (sections of line from their tracks). */
const rollups = new Map<string, string[]>();

/** A class filter whose class isn't among the ticked ones: what it is about, and the ticked classes
 *  that the same filter without its class (`key` instead of `class/key`) does narrow. */
function outOfReach(s: AppState, k: string): { f: FacetMeta; owner: string; takers: { class: string; label: string }[] } | null {
  if (!k.includes('/') || isFilterEmpty(s.filters[k])) return null;
  const f = s.meta?.facets.find((x) => x.class !== '*' && filterKey(x) === k);
  if (!f || s.classes.includes(f.class)) return null;
  const id = `${s.env}|${k}`;
  const up = rollups.get(id);
  if (!up && s.classes.length) {
    rollups.set(id, []);
    rollupOf(s.env, k).then((cs) => { rollups.set(id, cs); renderFacets(); renderChips(); }, () => rollups.delete(id));
  }
  const same = (c: string) => s.meta!.facets.some((x) => x.class === c && x.key === f.key && x.kind === f.kind && x.label === f.label);
  const label = (c: string) => s.meta!.classes.find((x) => x.class === c)?.label ?? c;
  return { f, owner: label(f.class), takers: s.classes.filter((c) => up?.includes(c) || same(c)).map((c) => ({ class: c, label: label(c) })) };
}

/** Says that the filter leaves the ticked classes as they are, with what does narrow them. */
function reachNote(s: AppState, k: string): HTMLElement | null {
  const o = outOfReach(s, k);
  if (!o) return null;
  const action = (text: string, onclick: () => void) => h('button', { type: 'button', class: 'link', onclick }, text);
  const none = !s.classes.length;
  const name = `${o.owner} · ${o.f.label}`;
  return h('p', { class: 'reach-note small', 'data-filter': k },
    none ? `${name} narrows ${o.owner} only. No class is ticked, so the other classes are shown without it. `
      : `${name} does not apply to the ticked classes. `,
    o.takers.length ? action(`Apply to ${o.takers.map((c) => c.label).join(', ')}`, () => {
      const { [k]: v, ...filters } = store.get().filters;
      store.set({ filters: { ...filters, [o.f.key]: v } });
    }) : null,
    o.takers.length ? ' ' : null,
    action(none ? `Show ${o.owner} only` : `Tick ${o.owner}`, () => toggleClass(o.f.class)));
}

function toggleClass(c: string) {
  const s = store.get();
  // A class's facet filters only ever constrain that class, so they can stay.
  store.set({ classes: s.classes.includes(c) ? s.classes.filter((x) => x !== c) : [...s.classes, c] });
}

// ---------- fetching ----------
let ctl: AbortController | null = null;
async function load() {
  const s = store.get();
  if (!s.env || !s.meta) return;
  ctl?.abort();
  ctl = new AbortController();
  document.getElementById('side')!.classList.add('loading');
  try {
    const facets = wantedFacetKeys(s);
    data = await api.facets({ ...queryState(s), facets }, ctl.signal);
    answered = new Set(facets);
    // What the filter already offers stays, without a number until it is counted again.
    const may = new Set(data.absent?.values.map(qualityTerm));
    absent = new Map([...absent.keys()].filter((v) => may.has(v)).map((v) => [v, NaN]));
    setResultClasses(data.by_class);
    addCounts(s, data);
    for (const [k, r] of Object.entries(data.facets)) {
      if (r.kind === 'range' || r.kind === 'failed') continue;
      const m = labelCache.get(k) ?? new Map<string, string>();
      for (const v of normaliseValues(r)) if (v.label) m.set(key(v.value), v.label);
      labelCache.set(k, m);
    }
    render();
    void loadNoData(s, ctl.signal);
    void loadCounts(s, data.uncounted, ctl.signal);
    if (data.absent) void loadAbsent(s, data.absent, ctl.signal);
  } catch (e) {
    if (!isAbort(e)) { console.error(e); facetsEl.replaceChildren(preparing() ? h('p', { class: 'muted small' }, PREPARING_TEXT) : h('p', { class: 'error' }, `Could not load facets: ${(e as Error).message}`)); }
  } finally {
    document.getElementById('side')!.classList.remove('loading');
  }
}
const loadSoon = debounce(load, 50);

function addCounts(s: AppState, r: FacetsResponse) {
  const of = JSON.stringify({ ...queryState(s), classes: [] });
  if (counts?.of !== of || counts.meta !== s.meta) counts = { of, meta: s.meta, by: new Map() };
  for (const [c, n] of Object.entries(r.by_class)) counts.by.set(c, { n, unlocated: r.unlocated_by_class[c] ?? 0 });
}

/** Counts the classes that are not ticked, for what ticking them would add (#461). Those that TripleTrail
 *  could not count (`failed`) are asked for again a few times: after a load it needs some minutes (#460). */
async function loadCounts(s: AppState, failed: string[], signal: AbortSignal) {
  const missing = () => (s.meta?.classes ?? []).filter((c) => c.count !== 0 && !counts?.by.has(c.class)).map((c) => c.class);
  let ask = missing().filter((c) => !failed.includes(c));
  for (let wait = 10_000; ; wait *= 2) {
    if (ask.length) {
      try {
        addCounts(s, await api.facets({ ...queryState(s), classes: ask, facets: [] }, signal));
      } catch (e) {
        if (isAbort(e)) return;
        console.error(e);
      }
      if (signal.aborted) return;
      renderClasses();
      // The filters can have the values of these classes now too.
      if (failed.length && failed.every((c) => counts?.by.has(c))) { loadSoon(); return; }
    }
    if (!missing().length || wait > 320_000) return; // after about 10 minutes
    await new Promise((r) => { setTimeout(r, wait); });
    if (signal.aborted) return;
    ask = missing();
  }
}


/** Asks for the names of the chosen values that have none yet, as in a link. The filters do not wait for it. */
async function loadNames(s: AppState) {
  if (!s.env || !s.meta) return;
  const iris = [...new Set(Object.entries(s.filters).flatMap(([k, f]) => (Array.isArray(f)
    ? f.filter((v) => v !== NODATA && !checkLabel(v) && !labelCache.get(k)?.has(key(v))).map(key) : [])))]
    .filter((v) => ADDRESS.test(v) && !names.has(v)).slice(0, 500);
  if (!iris.length) return;
  for (const i of iris) names.set(i, undefined);
  const { labels } = await api.labels(s.env, iris).catch((e) => { console.warn('Names of filter values', e); return { labels: {} as Record<string, string> }; });
  if (store.get().env !== s.env) return;
  for (const i of iris) names.set(i, labels[i] ?? null);
  render();
}

async function loadAbsent(s: AppState, a: Absent, signal: AbortSignal) {
  const counts = await api.countAbsent(queryState(s), a);
  if (signal.aborted) return;
  absent = new Map(counts.filter((v) => v.count !== 0).map((v) => [qualityTerm(v.value), v.count ?? NaN]));
  if (data?.absent === a) data.absent = undefined; // no value is waiting for its number any more
  renderFacet(QUALITY);
}

const hasNoData = (v: FilterValue | undefined) => Array.isArray(v) && v.includes(NODATA);

const hasUnknown = (f: FacetMeta) => f.kind === 'range' && f.class !== '*' && !!f.unknown_values?.length;

/** A request of its own per filter: with these counts, the one for all facets takes many times as long. */
async function loadNoData(s: AppState, signal: AbortSignal) {
  const keys = new Set([...sharedFacets(s).map((f) => f.key).filter((k) => OFFERS_NODATA.has(k)),
    ...[...openClasses].flatMap((c) => classFacets(s, c)).filter(hasUnknown).map(filterKey),
    ...Object.keys(s.filters).filter((k) => hasNoData(s.filters[k]))]);
  await Promise.all([loadGap(s, signal), ...[...keys].map(async (k) => {
    const before = noData.get(k);
    try { noData.set(k, await api.countNoData(queryState(s), k, signal)); } catch (e) {
      if (isAbort(e)) return;
      noData.delete(k); // the count of another selection would be wrong
      console.error(e);
    }
    if (noData.get(k) !== before) renderFacet(k);
  })]);
}

// ---------- what a filter on a manager leaves out (#352) ----------
const onManager = (v: FilterValue | undefined): v is TermValue[] => Array.isArray(v) && v.length > 0 && !hasNoData(v);

/** The datasets of each manager, asked for when one is chosen, again after the data changed. */
let managers: { meta: AppState['meta']; datasets: Record<string, string[]> } | null = null;

/** The managers filtered on, when the elements without a manager are not included yet, and their
 *  datasets (of those shown, when only some are). */
function managersWithoutGap(s: AppState): { of: string; graphs: string[] } | null {
  const v = s.filters[MANAGER];
  if (!onManager(v) || managers?.meta !== s.meta) return null;
  const { datasets } = managers;
  const theirs = new Set(v.flatMap((im) => datasets[key(im)] ?? []));
  const graphs = s.graphs.length ? s.graphs.filter((g) => theirs.has(g)) : [...theirs];
  return graphs.length ? { of: JSON.stringify([v, s.graphs]), graphs } : null;
}

/** Asks for the datasets of the managers until they are there: TripleTrail can still be making its indexes. */
async function loadManagers(s: AppState, signal: AbortSignal) {
  for (let wait = 5000; !signal.aborted && onManager(s.filters[MANAGER]) && managers?.meta !== s.meta; wait = Math.min(wait * 1.5, 30000)) {
    try {
      managers = { meta: s.meta, datasets: await api.managerDatasets(s.env, signal) };
    } catch (e) {
      if (isAbort(e)) return;
      await new Promise((r) => { setTimeout(r, wait); });
    }
  }
}

async function loadGap(s: AppState, signal: AbortSignal) {
  await loadManagers(s, signal);
  if (signal.aborted) return;
  const m = managersWithoutGap(s);
  const before = JSON.stringify(gap);
  try {
    const r = m && await api.facets({ ...queryState(s), filters: { ...s.filters, [MANAGER]: [NODATA] }, graphs: m.graphs, facets: [] }, signal);
    const classes = (s.meta?.classes ?? []).map((c): [string, number] => [c.label, r?.by_class[c.class] ?? 0]).filter(([, n]) => n > 0);
    gap = m && classes.length ? { ...m, classes } : null;
  } catch (e) {
    if (isAbort(e)) return;
    gap = null;
    console.error(e);
  }
  if (JSON.stringify(gap) === before) return;
  renderFacet(MANAGER);
  renderChipNotes();
}

const NAMED_CLASSES = 4;
/** "Signal: 24, Switch: 3 and 2 more classes" */
function listClasses(classes: [string, number][]): string {
  const more = classes.length - NAMED_CLASSES;
  return classes.slice(0, NAMED_CLASSES).map(([label, n]) => `${label}: ${fmt.format(n)}`).join(', ')
    + (more > 0 ? ` and ${more} more ${more > 1 ? 'classes' : 'class'}` : '');
}

/** Says that the filter on a manager leaves elements out because RINF names no manager for them. It speaks of
 *  the dataset: nothing in RINF says whose they are, and a dataset can be of several managers. */
function gapNote(s: AppState, k: string): HTMLElement | null {
  const m = k === MANAGER ? managersWithoutGap(s) : null;
  if (!m || gap?.of !== m.of) return null;
  const { graphs, classes } = gap;
  const several = (s.filters[MANAGER] as TermValue[]).length > 1;
  return h('p', { class: 'reach-note small', 'data-gap': k },
    `Left out: elements in ${several ? 'these managers’' : 'this manager’s'} dataset${graphs.length > 1 ? 's' : ''} for which RINF gives no infrastructure manager. `
      + `${listClasses(classes)}. `,
    h('button', { type: 'button', class: 'link', onclick: () => {
      const { filters } = store.get();
      store.set({ filters: { ...filters, [MANAGER]: [...filters[MANAGER] as TermValue[], NODATA] }, graphs });
    } }, 'Include them'));
}

function normaliseValues(r: Extract<FacetResult, { values: unknown }>): TermCount[] {
  return (r.values as (TermCount | TermValue)[]).map((v) =>
    v !== null && typeof v === 'object' ? v : { value: v, count: NaN });
}

// ---------- rendering ----------
function renderValidity() {
  const { meta, validity } = store.get();
  const v = meta?.validity;
  validityRow.hidden = !v; // nothing to choose before the worker has looked at the periods
  if (!v) return;
  validitySel.replaceChildren(...(Object.keys(VALIDITY) as Validity[]).map((k) =>
    h('option', { value: k }, VALIDITY[k] + (k === 'not_yet' || k === 'no_longer' ? ` (${fmt.format(v[k])})` : ''))));
  validitySel.value = validity;
  validityRow.title = `By the validity period in RINF, on ${v.date}. Elements without one count as valid.`;
}

function render() {
  renderValidity();
  renderClasses();
  renderFacets();
  renderChips();
}

interface ClassRow { li: HTMLLIElement; label: HTMLLabelElement; box: HTMLInputElement; hint: HTMLElement; nomap: HTMLElement; count: HTMLElement;
  btn: HTMLButtonElement | null; badge: HTMLElement; panel: HTMLElement; note: HTMLElement }
const rows = new Map<string, ClassRow>();
/** Share of a class without geometry from which its row says so. */
const NOMAP_SHARE = 0.05;

// Eye with a stroke: drawn only from the class's own min zoom. Plain eye: drawn at every zoom.
const EYE_PATH = '<path d="M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8 12.1 12.5 8 12.5 1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><circle cx="8" cy="8" r="2" fill="none" stroke="currentColor" stroke-width="1.4"/>';
const EYE_ICON = `<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">${EYE_PATH}</svg>`;
const EYE_OFF_ICON = `<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">${EYE_PATH}<path d="M2.5 2.5l11 11" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>`;
const FILTER_ICON = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M2 3h12l-4.6 5.6V13l-2.8 1.4V8.6z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg>';

function rowFor(c: NonNullable<AppState['meta']>['classes'][number]): ClassRow {
  let r = rows.get(c.class);
  if (r) return r;
  const box = h('input', { type: 'checkbox', 'data-class': c.class, onchange: () => toggleClass(c.class) });
  // Eye next to the filter button: the class is not drawn at this zoom; click to draw it at every zoom.
  const hint = h('button', { type: 'button', class: 'icon-btn zoom-hint', 'aria-pressed': 'false',
    onclick: () => toggleAllZoom(c.class) });
  // Features without coordinates: an exclamation mark by the count, explained on hover or focus.
  // Inside the label: a click on it must not tick the class.
  const nomap = h('span', { class: 'nomap-hint', role: 'img', tabindex: '0', hidden: true,
    onclick: (e: Event) => { e.preventDefault(); e.stopPropagation(); } }, '!');
  const count = h('span', { class: 'count' });
  // The name gives way (ellipsis) when the panel is narrow; the full name is in its title.
  const label = h('label', { class: 'check' }, box, h('span', { class: 'swatch', style: `background:${c.color}` }),
    h('span', { class: 'lbl class-lbl' }, h('span', { class: 'class-name', title: c.label }, c.label)),
    h('span', { class: 'count-cell' }, nomap, count));
  const badge = h('span', { class: 'filter-badge' });
  const hasFacets = classFacets(store.get(), c.class).length > 0;
  const btn = hasFacets ? h('button', {
    class: 'icon-btn filter-btn', 'data-filter-class': c.class, 'aria-expanded': 'false',
    title: `Filter ${c.label.toLowerCase()} by its own properties`, 'aria-label': `Filters for ${c.label}`,
    onclick: () => toggleOpen(c.class),
  }) : null;
  if (btn) { btn.innerHTML = FILTER_ICON; btn.append(badge); }
  const panel = h('div', { class: 'class-facets', hidden: true });
  const li = h('li', { class: 'class-row' }, h('div', { class: 'class-line' }, label, hint, btn ?? h('span', { class: 'filter-btn-spacer' })), panel);
  r = { li, label, box, hint, nomap, count, btn, badge, panel, note: h('p', { class: 'no-position muted small' }) };
  rows.set(c.class, r);
  return r;
}

function renderClasses() {
  const s = store.get();
  // Classes with nothing indexed in this environment are hidden; ones the current
  // filters empty stay (greyed) so the list does not jump around.
  const shown = (s.meta?.classes ?? []).filter((c) => c.count !== 0 || s.classes.includes(c.class));
  const els = shown.map((c) => {
    const r = rowFor(c);
    const known = counts?.by.get(c.class);
    // null: not known (yet), which is not 0.
    const n = counts ? known?.n ?? null : c.count;
    r.label.classList.toggle('zero', n === 0);
    r.box.checked = s.classes.includes(c.class);
    r.count.textContent = n === null ? '' : fmt.format(n);
    // Features without geometry are counted but never drawn; say so when they are a noticeable share.
    const u = known?.unlocated ?? 0;
    // An idle eye keeps its slot (invisible, inert), so counts and filter buttons line up on every row.
    const idle = s.view.zoom >= (c.min_zoom ?? 0) || (!!n && u === n);
    r.hint.classList.toggle('idle', idle);
    r.hint.inert = idle;
    const forced = s.allZoom.includes(c.class);
    if (r.hint.dataset.forced !== String(forced)) {
      r.hint.dataset.forced = String(forced);
      r.hint.innerHTML = forced ? EYE_ICON : EYE_OFF_ICON;
    }
    r.hint.setAttribute('aria-pressed', String(forced));
    r.hint.title = forced ? `Drawn at every zoom; click to draw it from zoom ${c.min_zoom} only again`
      : `Zoom in to see: drawn on the map from zoom ${c.min_zoom}; click to draw it at every zoom`;
    r.hint.setAttribute('aria-label', forced ? `${c.label}: drawn at every zoom, click to draw from zoom ${c.min_zoom} only`
      : `${c.label}: zoom in to see, or click to draw at every zoom`);
    r.nomap.hidden = !(u > 0 && u >= (n ?? 0) * NOMAP_SHARE);
    const tip = (u === n ? 'No location in RINF, not on the map' : `${fmt.format(u)} without location, not on the map`)
      + '. Listed in the results, but the infrastructure manager published no coordinates for them.';
    r.nomap.dataset.tip = tip;
    r.nomap.setAttribute('aria-label', tip);
    const open = openClasses.has(c.class);
    const active = activeOn(s, c.class);
    r.li.classList.toggle('open', open);
    r.panel.hidden = !open;
    if (r.btn) {
      r.btn.setAttribute('aria-expanded', String(open));
      r.btn.classList.toggle('active', active > 0);
      r.badge.textContent = active ? String(active) : '';
      r.btn.setAttribute('aria-label', `Filters for ${c.label}${active ? `, ${active} active` : ''}`);
    }
    return r.li;
  });
  const current = [...classList.children];
  if (current.length !== els.length || current.some((c, i) => c !== els[i])) classList.replaceChildren(...els);
}

function blockFor(f: FacetMeta): Block {
  const id = blockId(f);
  let b = blocks.get(id);
  if (b) return b;
  const body = h('div', { class: 'facet-body' });
  const head = h('button', { class: 'facet-head', 'aria-expanded': 'true', onclick: () => {
    openState.set(id, b!.root.classList.contains('collapsed'));
    renderFacets();
  } }, h('span', {}, f.label, f.unit ? h('small', { class: 'muted' }, ` (${unitLabel(f.unit)})`) : null),
    h('span', { class: 'chev', 'aria-hidden': 'true' }));
  // Shortcut: colour the map by this facet (or back to class colours when it already is).
  const paint = h('button', {
    type: 'button', class: 'icon-btn facet-paint', 'aria-pressed': 'false',
    onclick: () => setColorBy(store.get().colorBy === filterKey(f) ? null : filterKey(f)),
  });
  paint.innerHTML = PALETTE_ICON;
  const reach = h('div', { class: 'facet-reach' });
  const root = h('section', { class: `facet facet-${f.kind}`, 'data-facet': filterKey(f) },
    h('div', { class: 'facet-head-row' }, head, paint), body, reach);
  b = { root, body, reach };
  if (f.kind === 'terms') {
    b.filter = h('input', { type: 'search', class: 'facet-filter', placeholder: `Filter ${f.label.toLowerCase()}…`, 'aria-label': `Filter ${f.label}` });
    b.filter.addEventListener('input', () => renderFacets());
  }
  if (f.kind === 'range') {
    const commit = () => {
      const num = (i: HTMLInputElement) => (i.value.trim() === '' ? null : Number(i.value));
      const r: RangeFilter = { min: num(b!.min!), max: num(b!.max!) };
      const k = filterKey(f);
      const wrong = r.min != null && r.max != null && r.min > r.max;
      b!.refused = wrong ? { filter: store.get().filters[k] } : undefined;
      if (wrong) renderFacets();
      else if (r.min == null && r.max == null && hasNoData(store.get().filters[k])) return; // no range, and none asked for
      else setFilter(k, r.min == null && r.max == null ? undefined : r);
    };
    const problem = `range-${blockId(f).replace(/\W/g, '-')}`;
    b.problem = h('p', { class: 'range-problem small', id: problem, role: 'alert', hidden: true });
    b.min = h('input', { type: 'number', inputmode: 'decimal', 'aria-label': `${f.label} minimum`, onchange: commit, 'aria-describedby': problem });
    b.max = h('input', { type: 'number', inputmode: 'decimal', 'aria-label': `${f.label} maximum`, onchange: commit, 'aria-describedby': problem });
    if (hasUnknown(f)) {
      const unit = f.unit ? ` ${unitLabel(f.unit)}` : '';
      const values = f.unknown_values!.map((v) => `${fmt.format(v)}${unit}`);
      const note = h('p', { class: 'muted small', id: `${problem}-unknown` },
        `${values.join(' and ')} mean${values.length > 1 ? '' : 's'} unknown in RINF, and count${values.length > 1 ? '' : 's'} as not given.`);
      // Either a range or this: ticking it empties the fields, and a number in a field unticks it.
      const box = h('input', { type: 'checkbox', 'data-value': NODATA, 'aria-describedby': note.id,
        onchange: () => { b!.refused = undefined; setFilter(filterKey(f), box.checked ? [NODATA] : undefined); } });
      const count = h('span', { class: 'count' });
      b.none = { box, count, root: h('div', { class: 'range-none' },
        h('label', { class: 'check', title: `Elements for which RINF gives no ${f.label.toLowerCase()}` }, box, h('span', { class: 'lbl' }, NODATA_LABEL), count), note) };
    }
  }
  blocks.set(id, b);
  return b;
}

function renderBlock(s: AppState, f: FacetMeta): HTMLElement {
  const b = blockFor(f);
  const active = !isFilterEmpty(s.filters[filterKey(f)]);
  // Shared facets start open; a class's own facets start folded (there can be many) unless filtered.
  // A view's parameters start folded too, except its requirement checks.
  const isCollapsed = !(openState.get(blockId(f)) ?? (f.view ? active || !!f.open : f.class === '*' || active));
  b.root.classList.toggle('collapsed', isCollapsed);
  b.root.querySelector('.facet-head')!.setAttribute('aria-expanded', String(!isCollapsed));
  b.root.classList.toggle('active', active);
  const painted = s.colorBy === filterKey(f);
  const paint = b.root.querySelector<HTMLButtonElement>('.facet-paint')!;
  paint.setAttribute('aria-pressed', String(painted));
  paint.title = painted ? 'The map is coloured by this; click for class colours' : `Colour the map by ${f.label.toLowerCase()}`;
  paint.setAttribute('aria-label', painted ? `Stop colouring the map by ${f.label}` : `Colour the map by ${f.label}`);
  const r = data?.facets[filterKey(f)];
  const notes = [...notesOn(s, filterKey(f)), absentNote(filterKey(f))].filter((n) => n !== null);
  if (b.reach.textContent !== notes.map((n) => n.textContent).join('')) b.reach.replaceChildren(...notes);
  if (f.kind === 'range') renderRange(f, b, r);
  else renderTerms(f, b, r);
  return b.root;
}

/** Says which classes have elements without a position: TripleTrail leaves these out of the numbers of the values. */
function noPositionText(s: AppState, classes: string[] | null, where: string): string {
  const of = (s.meta?.classes ?? []).filter((c) => !classes || classes.includes(c.class))
    .map((c): [string, number] => [c.label, data?.unlocated_by_class[c.class] ?? 0]).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
  if (!of.length) return '';
  const except = !classes && where === 'filter values below' && s.meta?.quality?.enabled ? ', except in the data quality filter' : '';
  return `The numbers of the ${where} leave out elements without a position in RINF. ${listClasses(of)}. ${NOT_LISTED}${except}.`;
}
/** The same element each time: the filters around it keep the focus. */
function setNote(el: HTMLElement, text: string) {
  if (el.textContent !== text) el.textContent = text;
  el.hidden = !text;
}

const notesOn = (s: AppState, k: string) => [reachNote(s, k), gapNote(s, k), okNote(s, k)].filter((n) => n !== null);

/** Says why the map has nothing for a value that is offered. */
function absentNote(k: string): HTMLElement | null {
  if (k !== QUALITY || !absent.size) return null;
  const names = [...absent.keys()].map((v) => `“${nameOf(k, v) ?? v}”`);
  const several = names.length > 1;
  return h('p', { class: 'muted small', 'data-note': 'absent' },
    `No element with ${several ? `${names.slice(0, -1).join(', ')} or ${names.at(-1)}` : names[0]} has a position in RINF: they are in the results, not on the map.`);
}

function okNote(s: AppState, k: string): HTMLElement | null {
  const text = isQualityKey(k) ? leftOutNote(s) : null;
  return text ? h('p', { class: 'reach-note small' }, text) : null;
}

/** Draws one filter again, wherever it is shown. */
function renderFacet(k: string) {
  const s = store.get();
  const all = [...viewFacets(s).map((f) => ({ ...f, view: true })), ...sharedFacets(s), ...[...openClasses].flatMap((c) => classFacets(s, c))];
  for (const f of all) if (filterKey(f) === k) renderBlock(s, f);
}

/** Put els into container in order; existing nodes are moved, which keeps focus inside inputs. */
function place(container: HTMLElement, els: HTMLElement[]) {
  const current = [...container.children];
  if (current.length !== els.length || current.some((c, i) => c !== els[i])) container.replaceChildren(...els);
}

function renderFacets() {
  const s = store.get();
  // The open view's parameters first: unscoped, so a filter applies to every class having it.
  place(viewFacetsEl, viewFacets(s).map((f) => renderBlock(s, { ...f, view: true })));
  setNote(viewNote, viewFacets(s).length ? noPositionText(s, null, 'parameters below') : '');
  setNote(sharedNote, noPositionText(s, null, 'filter values below'));
  const shared = sharedFacets(s);
  place(facetsEl, shared.map((f) => renderBlock(s, f)));
  if (!shared.length) facetsEl.replaceChildren(h('p', { class: 'muted' }, 'No shared facets.'));
  for (const c of openClasses) {
    const r = rows.get(c);
    if (!r) continue;
    setNote(r.note, noPositionText(s, [c], 'filter values below'));
    place(r.panel, [r.note, ...classFacets(s, c).map((f) => renderBlock(s, f))]);
  }
}

function renderRange(f: FacetMeta, b: Block, r: FacetResult | undefined) {
  const cur = (store.get().filters[filterKey(f)] as RangeFilter | undefined) ?? {};
  const dom = r?.kind === 'range' ? r : null;
  // A refused range stays in the fields until it is corrected or the filter is changed elsewhere.
  if (b.refused && b.refused.filter !== store.get().filters[filterKey(f)]) b.refused = undefined;
  if (!b.refused && document.activeElement !== b.min) b.min!.value = cur.min != null ? String(cur.min) : '';
  if (!b.refused && document.activeElement !== b.max) b.max!.value = cur.max != null ? String(cur.max) : '';
  const fromLink = cur.min != null && cur.max != null && cur.min > cur.max;
  const text = b.refused ? 'The minimum is above the maximum, so this range is not applied.'
    : fromLink ? 'The minimum is above the maximum, so nothing matches.' : '';
  if (b.problem!.textContent !== text) b.problem!.textContent = text;
  b.problem!.hidden = !text;
  for (const i of [b.min!, b.max!]) i.setAttribute('aria-invalid', String(!!text));
  b.min!.placeholder = dom?.min != null ? `min ${fmt.format(dom.min)}` : 'min';
  b.max!.placeholder = dom?.max != null ? `max ${fmt.format(dom.max)}` : 'max';
  if (b.none) {
    b.none.box.checked = hasNoData(store.get().filters[filterKey(f)]);
    const n = noData.get(filterKey(f));
    b.none.count.textContent = n === undefined ? '' : fmt.format(n);
  }
  if (!b.body.childElementCount) {
    b.body.append(h('div', { class: 'range' }, b.min!, h('span', { 'aria-hidden': 'true' }, '–'), b.max!), b.problem!);
    if (b.none) b.body.append(b.none.root);
  }
}

/** A requirement check's result (meets, no data, does not meet) in its map colour. */
function checkSwatch(v: TermValue): HTMLElement | null {
  const r = checkResult(v);
  return r ? h('span', { class: 'swatch', style: `background:${CHECK_COLOURS[r]}`, 'aria-hidden': 'true' }) : null;
}

function renderTerms(f: FacetMeta, b: Block, r: FacetResult | undefined) {
  const fk = filterKey(f);
  const filt = store.get().filters[fk];
  const selected = new Set(Array.isArray(filt) ? filt.map(key) : []);
  const noValue = selected.delete(NODATA);
  let values: TermCount[] = r && r.kind !== 'range' && r.kind !== 'failed' ? normaliseValues(r) : [];
  const waiting = !answered.has(fk);
  const failed = !waiting && r?.kind === 'failed';
  if (f.kind === 'boolean' && !waiting && !failed) {
    // Always offer yes/no; fill counts from the response when present.
    const by = new Map(values.map((v) => [key(v.value), v]));
    values = [true, false].map((v) => ({ value: v, label: v ? 'Yes' : 'No', count: by.get(String(v))?.count ?? 0 }));
  }
  if (fk === QUALITY && !waiting && !failed) {
    values = [...values, ...[...absent].map(([v, count]) => ({ value: v, label: nameOf(fk, v), count }))];
  }
  const pending = new Set(fk === QUALITY ? data?.absent?.values.map(qualityTerm) : []);
  // Selected values that the server no longer returns stay visible (with 0).
  for (const sv of selected) if (!values.some((v) => key(v.value) === sv)) {
    const orig = (filt as TermValue[]).find((x) => key(x) === sv)!;
    values.unshift({ value: orig, label: nameOf(fk, orig), count: waiting || failed || pending.has(sv) ? NaN : 0 });
  }
  values = values.map((v) => ({ ...v, label: checkLabel(v.value) ?? v.label }));
  const needle = b.filter?.value.trim().toLowerCase() ?? '';
  const shown = needle ? values.filter((v) => (v.label ?? key(v.value)).toLowerCase().includes(needle)) : values;
  const isExpanded = expanded.has(blockId(f));
  const list = isExpanded || needle ? shown : shown.slice(0, TOP_N);

  const item = (v: TermCount, on: boolean, title: string, cls = '') => h('li', { class: cls },
    h('label', { class: 'check' + (v.count === 0 && !on ? ' zero' : ''), title },
      h('input', { type: 'checkbox', checked: on, 'data-value': key(v.value), onchange: () => toggleTerm(fk, v.value) }),
      h('span', { class: 'lbl' }, checkSwatch(v.value), v.label ?? key(v.value)),
      h('span', { class: 'count' }, Number.isNaN(v.count) ? '' : fmt.format(v.count))));
  const ul = h('ul', { class: 'terms' }, ...list.map((v) => item(v, selected.has(key(v.value)), withAddress(v.label ?? key(v.value), v.value))));
  // Always below the values, however few of them are listed: it is a gap in the data, not a value.
  const without = noData.get(fk);
  if (noValue || (OFFERS_NODATA.has(fk) && without)) {
    ul.append(item({ value: NODATA, label: NODATA_LABEL, count: without ?? NaN }, noValue,
      `Elements for which RINF gives no ${f.label.toLowerCase()}`, 'term-nodata'));
  }
  const parts: Node[] = [];
  if (b.filter && values.length > TOP_N) parts.push(b.filter);
  parts.push(ul);
  if (waiting) parts.push(h('p', { class: 'muted small' }, preparing() ? PREPARING_TEXT : 'Loading…'));
  else if (failed) parts.push(h('p', { class: 'muted small' }, 'Could not be computed for this selection.'));
  else if (!values.length) parts.push(h('p', { class: 'muted small' }, 'No values'));
  if (r?.kind === 'terms' && r.more && (isExpanded || needle || shown.length <= TOP_N)) {
    parts.push(h('p', { class: 'muted small' }, 'Only the most frequent values are listed; type to narrow down.'));
  }
  if (!needle && shown.length > TOP_N) {
    parts.push(h('button', { class: 'link small', onclick: () => {
      isExpanded ? expanded.delete(blockId(f)) : expanded.add(blockId(f));
      renderFacets();
    } }, isExpanded ? 'Show less' : `Show ${shown.length - TOP_N} more`));
  }
  // The list is made again: the focus goes back to the same value.
  const focused = b.body.contains(document.activeElement) ? (document.activeElement as HTMLElement).dataset.value : undefined;
  // Detaching the filter input would blur it after every keystroke, so keep it and swap only what follows.
  if (parts[0] === b.filter && b.body.firstChild === b.filter) {
    while (b.filter.nextSibling) b.filter.nextSibling.remove();
    b.body.append(...parts.slice(1));
  } else b.body.replaceChildren(...parts);
  if (focused != null) ul.querySelector<HTMLElement>(`input[data-value="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

function renderChips() {
  const s = store.get();
  const meta = new Map((s.meta?.facets ?? []).flatMap((f) => [[f.key, f], [filterKey(f), f]] as [string, FacetMeta][]));
  const classLabel = new Map((s.meta?.classes ?? []).map((c) => [c.class, c.label]));
  const chip = (text: string, title: string, onRemove: () => void, tag?: string | null, removes = title) =>
    h('span', { class: `chip${tag ? ' chip-idle' : ''}`, title }, h('span', {}, text), tag ? h('small', { class: 'chip-tag' }, tag) : null,
      h('button', { class: 'chip-x', 'aria-label': `Remove ${removes}`, onclick: onRemove }, '×'));
  const chips: HTMLElement[] = [];
  if (s.q) chips.push(chip(`“${s.q}”`, 'search text', () => store.set({ q: '' })));
  for (const g of s.graphs) {
    chips.push(chip(`Dataset: ${datasetLabel(g)}`, g, () => store.set({ graphs: store.get().graphs.filter((x) => x !== g) })));
  }
  if (s.validity !== 'today' && s.meta?.validity) {
    chips.push(chip(VALIDITY[s.validity], 'validity', () => store.set({ validity: 'today' })));
  }
  // What a link names has no label before the metadata is in, and may not exist (dropUnknown in url.ts).
  for (const c of s.meta ? s.classes : []) {
    const cm = s.meta?.classes.find((x) => x.class === c);
    chips.push(chip(cm?.label ?? c, 'class', () => toggleClass(c)));
  }
  for (const [k, v] of Object.entries(s.meta ? s.filters : {})) {
    if (isFilterEmpty(v)) continue;
    const fm = meta.get(k);
    const owner = fm && fm.class !== '*' && k.includes('/') ? classLabel.get(fm.class) : undefined;
    const label = owner ? `${owner} · ${fm!.label}` : fm?.label ?? k;
    const note = reachNote(s, k);
    const tag = note && (s.classes.length ? 'not applied' : 'this class only');
    if (Array.isArray(v)) {
      for (const x of v) {
        const vl = typeof x === 'boolean' ? (x ? 'Yes' : 'No') : x === NODATA ? NODATA_LABEL : nameOf(k, x) ?? key(x);
        const text = `${label}: ${vl}`;
        chips.push(chip(text, vl === key(x) ? text : withAddress(text, x), () => toggleTerm(k, x), tag, text));
      }
    } else {
      const lo = v.min != null ? fmt.format(v.min) : '…', hi = v.max != null ? fmt.format(v.max) : '…';
      const unit = meta.get(k)?.unit;
      chips.push(chip(`${label}: ${lo}–${hi}${unit ? ` ${unitLabel(unit)}` : ''}`, label, () => setFilter(k, undefined), tag));
    }
  }
  if (chips.length > 1) {
    chips.push(h('button', { class: 'link small clear-all', onclick: () => store.set({ classes: [], filters: {}, graphs: [], q: '', validity: 'today' }) }, 'Clear all'));
  }
  chipsEl.replaceChildren(...chips);
  chipsEl.hidden = chips.length === 0;
  renderChipNotes();
}

function renderChipNotes() {
  const s = store.get();
  const notes = Object.keys(s.filters).flatMap((k) => notesOn(s, k));
  // only when they change: a screen reader reads them out
  if (chipNotesEl.textContent !== notes.map((n) => n.textContent).join('')) chipNotesEl.replaceChildren(...notes);
}

export function initFacets() {
  onColoursBack((k) => {
    if (data?.facets[k]?.kind !== 'failed') return;
    // Drawing the filters again must not take the focus from someone who is in them.
    const side = document.getElementById('side')!;
    if (!side.contains(document.activeElement)) { loadSoon(); return; }
    const left = (e: FocusEvent) => {
      // null when the window loses the focus: then it comes back to the same control
      if (side.contains(e.relatedTarget as Node | null) || side.contains(document.activeElement)) return;
      side.removeEventListener('focusout', left);
      loadSoon();
    };
    side.addEventListener('focusout', left);
  });
  validitySel.addEventListener('change', () => store.set({ validity: validitySel.value as Validity }));
  limitView.addEventListener('change', () => store.set({ limitToView: limitView.checked }));
  store.subscribe((s, prev) => {
    limitView.checked = s.limitToView;
    if (changed(s, prev, 'env')) { data = null; counts = null; noData.clear(); absent.clear(); gap = null; answered.clear(); blocks.clear(); rows.clear(); labelCache.clear(); names.clear(); openClasses.clear(); }
    if (changed(s, prev, 'meta')) {
      rows.clear(); // class colours, labels and facet lists may differ
      for (const [i, name] of names) if (name === null) names.delete(i); // TripleTrail may not have answered yet
    }
    if (changed(s, prev, 'meta', 'filters')) void loadNames(s); // before render, which shows that they are loading
    if (changed(s, prev, 'meta', 'classes', 'filters', 'validity', 'graphs', 'q', 'colorBy', 'lens')) render(); // instant feedback, counts follow
    else if (s.view.zoom !== prev.view.zoom || changed(s, prev, 'allZoom')) renderClasses(); // min_zoom hints
    if (changed(s, prev, 'meta', 'classes', 'filters', 'validity', 'graphs', 'q', 'limitToView', 'lens') || (s.limitToView && changed(s, prev, 'bbox'))) loadSoon();
  });
  limitView.checked = store.get().limitToView;
}

export function totalCount(): number | null { return data?.total ?? null; }
