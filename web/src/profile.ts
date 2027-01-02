// Line profile: the sections of a national line, of sections picked on the map, or of
// a route between two operational points, laid out along cumulative distance with one
// row per parameter (taken from the tracks of each section). POST /api/profile.
import {
  api, isAbort, type CompatPoint, type FacetMeta, type LineHit, type Period, type ProfileCell, type ProfileParam, type ProfilePoint, type ProfileResponse,
  type ProfileSection, type ProfileSpec, type SearchItem, type Validity,
} from './api';
import { compatView, onCompatResult } from './compat';
import { fitBbox, onProfileHover, resizeMap, setClickHook, setProfileData, setProfileHover, type ClickedFeature } from './map';
import { namesApart, periodText } from './period';
import { changed, debounce, fmt, h, store, unitLabel } from './state';
import { isApplyingUrl } from './url';

type Mode = ProfileSpec['mode'];
interface Pick { iri: string; label: string }

const SECTION_CLASS = 'section-of-line';
const OP_CLASS = 'operational-point';
/** Classes whose facets can be strip rows (a section's own facets and its tracks'). */
const ROW_CLASSES = new Set(['section-of-line', 'running-track', 'track']);
const PARAMS_KEY = 'atlas-profile-rows';
const MODES: [Mode, string, string][] = [
  ['line', 'National line', 'Every section of a national line'],
  ['sections', 'Sections', 'Sections of line you click on the map'],
  ['route', 'From → to', 'The shortest chain of sections between two operational points'],
];
// Categorical colours for terms rows; a sequential ramp (low = light) for numbers.
const PALETTE = ['#4e79a7', '#f28e2b', '#59a14f', '#e15759', '#76b7b2', '#edc948', '#b07aa1', '#ff9da7', '#9c755f', '#bab0ac'];
const RAMP = ['#f7fcb9', '#addd8e', '#41ab5d', '#1d6f8f', '#253494'];
const GAP_W = 26;
const MIN_W = 14;
const MIN_W_PHONE = 44; // readable, tappable cells; the strip scrolls sideways
const PAD_L = 10, PAD_R = 120; // room for the first and last (rotated) operational point label
const km1 = new Intl.NumberFormat('en', { maximumFractionDigits: 1 });

const panel = document.getElementById('profile') as HTMLElement;
const toggleBtn = document.getElementById('profile-btn') as HTMLButtonElement;

let mode: Mode = 'line';
const lastSpec: Partial<Record<Mode, ProfileSpec>> = {};
let data: ProfileResponse | null = null;
let error: string | null = null;
let loading = false;
let ctl: AbortController | null = null;
let zoom = 1;
let hovered: number | null = null;
let lastPointer = 'mouse';
let fittedFor = '';
let routeDraft: { from?: Pick; to?: Pick } = {};
let lineHits: LineHit[] = [];
let opHits: SearchItem[] = [];
/** Elements of each strip column (section i), for highlighting. */
let columns: HTMLElement[][] = [];
let maximized = false;
/** The vehicle check's status of the profile's operational points (rinf-atlas#165), by IRI. */
let checkPts: Record<string, CompatPoint | null> = {};
let ptsKey = '';
let ptsCtl: AbortController | null = null;

// ---------- row choice: store.profileRows (in the link), remembered per viewer ----------
function readParams(): string[] | null {
  try {
    const v = JSON.parse(localStorage.getItem(PARAMS_KEY) ?? 'null');
    return Array.isArray(v) && v.every((x) => typeof x === 'string') ? v : null;
  } catch { return null; }
}
function writeParams(v: string[] | null) {
  try { if (v) localStorage.setItem(PARAMS_KEY, JSON.stringify(v)); else localStorage.removeItem(PARAMS_KEY); } catch { /* private mode */ }
}

// ---------- panel skeleton ----------
const lineList = h('datalist', { id: 'profile-lines' });
const opList = h('datalist', { id: 'profile-ops' });
const lineInput = h('input', { type: 'search', list: 'profile-lines', class: 'profile-input', placeholder: 'National line, e.g. 0500',
  'aria-label': 'National line identifier', autocomplete: 'off' });
const graphSelect = h('select', { class: 'profile-input', 'aria-label': 'Dataset of the line', hidden: true });
const fromInput = h('input', { type: 'search', list: 'profile-ops', class: 'profile-input', placeholder: 'From operational point',
  'aria-label': 'From operational point', autocomplete: 'off' });
const toInput = h('input', { type: 'search', list: 'profile-ops', class: 'profile-input', placeholder: 'To operational point',
  'aria-label': 'To operational point', autocomplete: 'off' });
const form = h('div', { class: 'profile-form' });
const summary = h('div', { class: 'profile-summary', 'aria-live': 'polite' });
const body = h('div', { class: 'profile-body', role: 'group', 'aria-label': 'Line profile strip', tabindex: '0' });
const tip = h('div', { class: 'profile-tip', role: 'tooltip', hidden: true });
const modeSeg = h('div', { class: 'seg', role: 'group', 'aria-label': 'Profile of' });

function iconBtn(title: string, svg: string, onclick: () => void, extra = '') {
  const b = h('button', { class: `icon-btn profile-act ${extra}`, type: 'button', title, 'aria-label': title, onclick });
  b.innerHTML = svg;
  return b;
}
const ICON = {
  rows: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M2 4h12M2 8h12M2 12h12" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/><circle cx="5" cy="4" r="1.6" fill="currentColor"/><circle cx="10" cy="8" r="1.6" fill="currentColor"/><circle cx="6.5" cy="12" r="1.6" fill="currentColor"/></svg>',
  reverse: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M2 5h11l-3-3M14 11H3l3 3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  csv: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M8 2v8m-3.5-3.5L8 10l3.5-3.5M3 13.5h10" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  map: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M2 3.5 6 2l4 1.5L14 2v10.5L10 14l-4-1.5L2 14z M6 2v10.5M10 3.5V14" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/></svg>',
  minus: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M3.5 8h9" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
  maximize: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  restore: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M6 2.5V6H2.5M13.5 6H10V2.5M10 13.5V10h3.5M2.5 10H6v3.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  plus: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M3.5 8h9M8 3.5v9" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
};
const maxBtn = iconBtn('Full screen', ICON.maximize, () => setMaximized(!maximized), 'profile-max-btn');
const actions = h('div', { class: 'profile-actions' },
  iconBtn('Narrower strip', ICON.minus, () => setZoom(zoom / 1.5)),
  iconBtn('Wider strip', ICON.plus, () => setZoom(zoom * 1.5)),
  iconBtn('Zoom the map to the profile', ICON.map, () => { setMaximized(false); fitMap(); }),
  iconBtn('Reverse the direction', ICON.reverse, () => {
    const p = store.get().profile;
    if (p) store.set({ profile: { ...p, reverse: !p.reverse } });
  }),
  iconBtn('Choose the rows (parameters)', ICON.rows, () => openRows()),
  iconBtn('Download the strip as CSV', ICON.csv, () => downloadCsv()),
  maxBtn,
  h('button', { class: 'icon-btn profile-close', type: 'button', 'aria-label': 'Close the line profile', title: 'Close',
    onclick: () => store.set({ profileOpen: false }) }, '×'));

function skeleton() {
  modeSeg.replaceChildren(...MODES.map(([m, label, title]) => h('button', {
    class: 'seg-btn', type: 'button', 'data-mode': m, title, 'aria-pressed': String(mode === m), onclick: () => setMode(m),
  }, label)));
  panel.replaceChildren(
    h('button', { class: 'sheet-handle', type: 'button', 'aria-label': 'Resize the line profile',
      onclick: () => { panel.classList.toggle('expanded'); afterLayout(); } }, h('span')),
    h('div', { class: 'profile-head' }, h('h2', {}, 'Line profile'), modeSeg, h('span', { class: 'spacer' }), actions),
    form, summary, body, tip, lineList, opList);
}

// ---------- mode + spec ----------
function setMode(m: Mode) {
  if (m === mode) return;
  const cur = store.get().profile;
  if (cur) lastSpec[cur.mode] = cur;
  mode = m;
  for (const b of modeSeg.querySelectorAll<HTMLButtonElement>('.seg-btn')) b.setAttribute('aria-pressed', String(b.dataset.mode === m));
  data = null; error = null;
  store.set({ profile: lastSpec[m] ?? null });
  renderAll();
  syncClickHook();
}

const setSpec = (spec: ProfileSpec | null) => store.set({ profile: spec });

/** Fill the form, keeping the focus and caret in an input that is moved: a re-render while
 *  someone types (the panel's first load lands ~120 ms after it opens) would otherwise drop the keys. */
function setForm(...kids: HTMLElement[]) {
  const el = document.activeElement;
  const keep = el instanceof HTMLInputElement && form.contains(el) ? { el, start: el.selectionStart, end: el.selectionEnd } : null;
  form.replaceChildren(...kids);
  if (keep && form.contains(keep.el) && document.activeElement !== keep.el) {
    keep.el.focus();
    keep.el.setSelectionRange(keep.start, keep.end);
  }
}

function renderForm() {
  const spec = store.get().profile;
  if (mode === 'line') {
    if (spec?.mode === 'line' && document.activeElement !== lineInput) lineInput.value = spec.line;
    const alts = data?.line?.alternatives ?? [];
    graphSelect.hidden = alts.length < 2;
    graphSelect.replaceChildren(...alts.map((a) => h('option', { value: a.graph_iri, selected: a.graph_iri === data?.line?.graph_iri },
      `${a.provider ?? a.graph_iri.split('/').pop()} (${a.sections} sections)`)));
    setForm(lineInput, graphSelect,
      h('span', { class: 'muted small profile-hint' }, 'Or open a section of line on the map and choose “Line profile”.'));
  } else if (mode === 'sections') {
    const n = spec?.mode === 'sections' ? spec.sections.length : 0;
    setForm(...[
      h('span', { class: 'profile-hint' }, h('strong', {}, n ? `${n} section${n === 1 ? '' : 's'} selected. ` : ''),
        'Click sections of line on the map to add or remove them; they are put in order and gaps are flagged.'),
      n ? h('button', { class: 'btn btn-small', type: 'button', onclick: () => {
        if (spec?.mode === 'sections') setSpec(spec.sections.length > 1 ? { ...spec, sections: spec.sections.slice(0, -1) } : null);
      } }, 'Undo') : null,
      n ? h('button', { class: 'btn btn-small', type: 'button', onclick: () => setSpec(null) }, 'Clear') : null,
    ].filter((x): x is HTMLElement => x !== null));
  } else {
    if (document.activeElement !== fromInput) fromInput.value = routeDraft.from?.label ?? '';
    if (document.activeElement !== toInput) toInput.value = routeDraft.to?.label ?? '';
    setForm(fromInput, h('span', { class: 'muted', 'aria-hidden': 'true' }, '→'), toInput,
      h('span', { class: 'muted small profile-hint' }, 'Type a name, or click two operational points on the map.'));
  }
}

const fetchLines = debounce(async () => {
  const { env, validity } = store.get();
  try {
    lineHits = await api.lines(env, lineInput.value.trim(), validity);
    lineList.replaceChildren(...lineHits.map((l) => h('option', { value: l.line },
      `${l.provider ?? ''} · ${l.sections} section${l.sections === 1 ? '' : 's'}${l.length_km ? ` · ${km1.format(l.length_km)} km` : ''}`)));
  } catch (e) { console.warn('lines', e); }
}, 200);

function commitLine() {
  const v = lineInput.value.trim();
  if (!v) return;
  const hit = lineHits.find((l) => l.line === v);
  setSpec({ mode: 'line', line: v, ...(hit ? { graph: hit.graph_iri } : {}) });
}

const opKey = (it: SearchItem, dup: boolean) => (dup ? `${it.label} (${it.id})` : it.label);
const fetchOps = debounce(async (q: string) => {
  const s = store.get();
  try {
    const r = await api.search({ env: s.env, classes: [OP_CLASS], filters: {}, q, validity: s.validity }, 12, 0);
    opHits = r.items;
    const counts = new Map<string, number>();
    for (const it of opHits) counts.set(it.label, (counts.get(it.label) ?? 0) + 1);
    opList.replaceChildren(...opHits.map((it) => h('option', { value: opKey(it, (counts.get(it.label) ?? 0) > 1) })));
  } catch (e) { console.warn('ops', e); }
}, 200);

function commitOp(which: 'from' | 'to', input: HTMLInputElement) {
  const v = input.value.trim();
  const counts = new Map<string, number>();
  for (const it of opHits) counts.set(it.label, (counts.get(it.label) ?? 0) + 1);
  const it = opHits.find((x) => opKey(x, (counts.get(x.label) ?? 0) > 1) === v) ?? opHits.find((x) => x.label.toLowerCase() === v.toLowerCase());
  if (!it) return;
  routeDraft[which] = { iri: it.iri, label: it.label };
  input.value = it.label;
  commitRoute();
}

function commitRoute() {
  const { from, to } = routeDraft;
  if (from && to) setSpec({ mode: 'route', from: from.iri, to: to.iri });
  else renderStatus();
}

// ---------- map clicks ----------
async function resolve(f: ClickedFeature): Promise<{ iri: string; label: string } | null> {
  try {
    if (f.iri && f.class !== OP_CLASS) return { iri: f.iri, label: '' };
    const ft = f.iri ? await api.feature(store.get().env, f.iri) : f.id != null ? await api.featureById(store.get().env, f.id, undefined, f.class) : null;
    return ft ? { iri: ft.iri, label: ft.label } : null;
  } catch { return null; }
}

function onMapClick(f: ClickedFeature): boolean {
  if (mode === 'sections' && f.class === SECTION_CLASS) {
    resolve(f).then((r) => {
      if (!r) return;
      const cur = store.get().profile;
      const list = cur?.mode === 'sections' ? cur.sections : [];
      const next = list.includes(r.iri) ? list.filter((x) => x !== r.iri) : [...list, r.iri];
      setSpec(next.length ? { mode: 'sections', sections: next, ...(cur?.reverse ? { reverse: true } : {}) } : null);
    });
    return true;
  }
  if (mode === 'route' && f.class === OP_CLASS) {
    resolve(f).then((r) => {
      if (!r) return;
      if (!routeDraft.from || routeDraft.to) routeDraft = { from: r };
      else routeDraft.to = r;
      renderForm();
      commitRoute();
    });
    return true;
  }
  return false;
}

function syncClickHook() {
  setClickHook(store.get().profileOpen && mode !== 'line' ? onMapClick : null, mode === 'sections' ? SECTION_CLASS : OP_CLASS);
}

/** Opens the profile of a national line (from the detail panel of a section). */
export function showLineProfile(line: string, graph?: string) {
  mode = 'line';
  store.set({ profileOpen: true, profile: { mode: 'line', line, ...(graph ? { graph } : {}) } });
  renderForm();
  for (const b of modeSeg.querySelectorAll<HTMLButtonElement>('.seg-btn')) b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
}

// ---------- loading ----------
async function load() {
  const s = store.get();
  const spec = s.profile;
  ctl?.abort();
  if (!s.profileOpen || !spec || !s.env) {
    data = null; error = null; loading = false;
    renderAll();
    return;
  }
  ctl = new AbortController();
  loading = true;
  renderStatus();
  try {
    const ends = spec.mode === 'route' ? [spec.from, spec.to] : [];
    data = await api.profile(s.env, spec, s.profileRows, s.validity, (s.profileCodes ?? []).filter((c) => ends.includes(c.iri)), ctl.signal);
    error = null;
    // The link gets the codes of its ends, for when their addresses are no longer in RINF (rinf-atlas#468).
    if (spec.mode === 'route' && data.codes) store.set({ profileCodes: data.codes });
  } catch (e) {
    if (isAbort(e)) return;
    data = null;
    // The metadata came in meanwhile: this may have failed because the data was still being prepared.
    if (!s.meta && store.get().meta) { loadSoon(); return; }
    error = (e as Error).message;
  }
  loading = false;
  if (spec.mode === 'route' && (routeDraft.from?.iri !== spec.from || routeDraft.to?.iri !== spec.to)) {
    // Opened from a link or with Back: the fields get their names from the route, or one by one when there is none.
    const at = data?.points.flatMap((p) => (p.same_as ? [p, p.same_as] : [p]));
    // A point without a name stays empty: the message names its address, which the field would cut off.
    // A point that the route uses another edition of keeps its own address, as the link does.
    const end = async (iri: string) => ({ iri, label: data?.replaced?.find((p) => p.iri === iri)?.by.label
      ?? at?.find((p) => p.iri === iri)?.label
      ?? (await api.feature(s.env, iri).catch(() => null))?.label ?? '' });
    const [from, to] = await Promise.all([end(spec.from), end(spec.to)]);
    if (store.get().profile !== spec) return; // another one was asked for in the meantime
    routeDraft = { from, to };
  }
  renderAll();
  void loadPoints();
  // Zoom the map to a newly chosen line or route (not on every section click).
  const key = fitKey(spec);
  if (data && key && key !== fittedFor) { fittedFor = key; fitMap(); }
}
const loadSoon = debounce(load, 120);

/** The operational points' status for the vehicle check, when it is on (rinf-atlas#165). */
async function loadPoints() {
  const v = compatView();
  const env = store.get().env;
  const iris = [...new Set((data?.points ?? []).flatMap((p) => (p.iri ? [p.iri] : [])))];
  const key = v && data && env && store.get().profileOpen ? JSON.stringify([env, v.input, iris]) : '';
  if (key === ptsKey) { if (data) renderStrip(); return; }
  ptsKey = key;
  ptsCtl?.abort();
  checkPts = {};
  if (data) renderStrip();
  if (!key || !iris.length) return;
  ptsCtl = new AbortController();
  try {
    checkPts = (await api.compatPoints(env!, v!.input, iris, ptsCtl.signal)).points;
  } catch (e) {
    if (isAbort(e)) return;
    checkPts = {};
  }
  renderStrip();
}
const fitKey = (spec: ProfileSpec | null) => !spec || spec.mode === 'sections' ? '' : JSON.stringify({ ...spec, reverse: false });

function fitMap() {
  const xs: number[] = [], ys: number[] = [];
  const walk = (c: unknown): void => {
    if (Array.isArray(c) && typeof c[0] === 'number') { xs.push(c[0] as number); ys.push(c[1] as number); } else if (Array.isArray(c)) c.forEach(walk);
  };
  for (const s of data?.sections ?? []) if (s.geometry && 'coordinates' in s.geometry) walk(s.geometry.coordinates);
  if (xs.length) fitBbox([Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], 13);
}

function updateMap() {
  const secs = data?.sections ?? [];
  setProfileData(
    { type: 'FeatureCollection', features: secs.flatMap((s, i) => s.geometry ? [{ type: 'Feature' as const, geometry: s.geometry, properties: { i } }] : []) },
    { type: 'FeatureCollection', features: (data?.points ?? []).flatMap((p) => p.lon != null && p.lat != null
      ? [{ type: 'Feature' as const, geometry: { type: 'Point' as const, coordinates: [p.lon, p.lat] }, properties: { label: p.label } }] : []) });
}

// ---------- rendering ----------
function renderAll() {
  renderForm();
  renderStatus();
  renderStrip();
  updateMap();
}

/** Operational points by their name, with the period where two of the profile have the same name. */
const opNames = new WeakMap<ProfileResponse, Map<string, string>>();
function opName(d: ProfileResponse, iri: string | null): string | undefined {
  if (!opNames.has(d)) opNames.set(d, namesApart(d.points.flatMap((p) => (p.same_as ? [p, p.same_as] : [p]))));
  return iri ? opNames.get(d)!.get(iri) : undefined;
}

/** The names of a point of the profile: at a border the one that each country gives it. */
function pointNames(d: ProfileResponse, p: ProfilePoint): string[] {
  const names = [opName(d, p.iri) ?? p.label ?? '?', ...(p.same_as ? [opName(d, p.same_as.iri) ?? p.same_as.label ?? '?'] : [])];
  return [...new Set(names)];
}

function pointName(d: ProfileResponse, p: ProfilePoint): string {
  return pointNames(d, p).join(' / ');
}

function title(d: ProfileResponse): string {
  if (d.mode === 'line' && d.line) return `Line ${d.line.id}${d.line.provider ? ` · ${d.line.provider}` : ''}`;
  const ends = [d.points[0], d.points[d.points.length - 1]];
  if (d.mode === 'route' && ends[0]) return ends.map((p) => pointName(d, p)).join(' → ');
  return `${d.sections.length} selected section${d.sections.length === 1 ? '' : 's'}`;
}

const AS_THEY_ARE: Record<Validity, string> = {
  today: 'are valid today', not_yet: 'will be later', no_longer: 'were before', all: 'are',
};
/** Says that the route uses the same stations of another edition (planning/decisions/0013). */
function replacedNote(all: NonNullable<ProfileResponse['replaced']>): HTMLElement {
  const names = all.map((r) => r.by.label);
  const one = all.length === 1;
  const what = all.length > 2 ? `${all.length} operational points` : names.join(' and ');
  const as = AS_THEY_ARE[store.get().validity];
  const period = (p: { period: Period | null }) => (p.period ? periodText(p.period) : 'no period');
  const old = (r: (typeof all)[number]) => (r.status === 'gone' ? 'an address that is no longer in RINF' : period(r));
  return h('div', { class: 'muted small profile-replaced', title: all.map((r) => `${r.by.label}: ${period(r.by)}, instead of ${old(r)}`).join('\n') },
    `Uses ${what} as ${one ? `it ${as.replace(/^are/, 'is').replace(/^were/, 'was')}` : `they ${as}`}.`);
}

function renderStatus() {
  const parts: (Node | string)[] = [];
  if (loading) parts.push(h('span', { class: 'loading-text muted' }, 'Loading…'));
  else if (error) parts.push(h('span', { class: 'error' }, error));
  else if (data) {
    parts.push(h('strong', {}, title(data)),
      ` · ${km1.format(data.length_km)} km · ${data.sections.length} section${data.sections.length === 1 ? '' : 's'}`);
    if (data.gaps) parts.push(' · ', h('span', { class: 'gap-note' }, `${data.gaps} gap${data.gaps === 1 ? '' : 's'}`));
    if (data.missing.length) parts.push(' · ', h('span', { class: 'error' }, `${data.missing.length} not found`));
    if (data.truncated) parts.push(' · ', h('span', { class: 'error' }, 'cut off (too many sections)'));
    if (data.replaced?.length) parts.push(replacedNote(data.replaced));
  } else if (mode === 'route' && routeDraft.from && !routeDraft.to) parts.push(h('span', { class: 'muted' }, `From ${routeDraft.from.label}: now pick where to go.`));
  summary.replaceChildren(...parts);
}

function emptyText(): string {
  if (mode === 'line') return 'Choose a national line to see its sections and parameters along the line.';
  if (mode === 'sections') return 'No sections yet: click sections of line on the map.';
  return 'Choose where to start and where to go.';
}

const lum = (hex: string) => {
  const n = parseInt(hex.slice(1), 16);
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((v) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
/** Black or white, whichever is easier to read on the colour. */
const textOn = (hex: string) => ((lum(hex) + 0.05) / 0.056 > 1.05 / (lum(hex) + 0.05) ? '#111' : '#fff');

function ramp(t: number): string {
  const x = Math.max(0, Math.min(1, t)) * (RAMP.length - 1);
  const i = Math.min(RAMP.length - 2, Math.floor(x));
  const f = x - i;
  const a = parseInt(RAMP[i].slice(1), 16), b = parseInt(RAMP[i + 1].slice(1), 16);
  const mix = (sh: number) => Math.round(((a >> sh) & 255) * (1 - f) + ((b >> sh) & 255) * f);
  return '#' + [16, 8, 0].map((sh) => mix(sh).toString(16).padStart(2, '0')).join('');
}

interface RowScale { min: number; max: number; colors: Map<string, string>; order: { value: string; label: string }[] }

function scaleFor(p: ProfileParam, secs: ProfileSection[]): RowScale {
  let min = Infinity, max = -Infinity;
  const km = new Map<string, { label: string; km: number }>();
  for (const s of secs) {
    const c = s.cells[p.key];
    if (!c) continue;
    if (c.min != null) min = Math.min(min, c.min);
    if (c.max != null) max = Math.max(max, c.max);
    for (const v of c.values ?? []) {
      const k = String(v.value);
      const cur = km.get(k) ?? { label: v.label, km: 0 };
      cur.km += s.length_km || 0.001;
      km.set(k, cur);
    }
  }
  const order = [...km.entries()].sort((a, b) => b[1].km - a[1].km).map(([value, x]) => ({ value, label: x.label }));
  const colors = new Map<string, string>();
  order.forEach((o, i) => colors.set(o.value, p.kind === 'boolean' ? (o.value === 'true' ? '#59a14f' : '#c9ced6') : PALETTE[i % PALETTE.length]));
  return { min, max, colors, order };
}

const num = (v: number, p: ProfileParam) => fmt.format(v) + (p.unit ? ` ${unitLabel(p.unit)}` : '');

/** Cell text for the strip and the CSV. */
function cellText(p: ProfileParam, c: ProfileCell | undefined, withUnit = false): string {
  if (!c) return '';
  if (c.min != null && c.max != null) {
    const f = (v: number) => (withUnit ? num(v, p) : fmt.format(v));
    return c.min === c.max ? f(c.min) : `${fmt.format(c.min)}–${f(c.max)}`;
  }
  return (c.values ?? []).map((v) => v.label).join('; ');
}

function cellStyle(p: ProfileParam, c: ProfileCell | undefined, sc: RowScale): { bg: string; fg: string; text: string } | null {
  if (!c) return null;
  if (c.min != null && c.max != null) {
    const t = (v: number) => (sc.max > sc.min ? (v - sc.min) / (sc.max - sc.min) : 0.6);
    const lo = ramp(t(c.min)), hi = ramp(t(c.max));
    return { bg: c.min === c.max ? lo : `linear-gradient(to bottom, ${hi} 0 50%, ${lo} 50% 100%)`, fg: textOn(lo), text: cellText(p, c) };
  }
  const vals = c.values ?? [];
  if (!vals.length) return null;
  const cols = vals.map((v) => sc.colors.get(String(v.value)) ?? '#999');
  const step = 100 / cols.length;
  const bg = cols.length === 1 ? cols[0] : `linear-gradient(to bottom, ${cols.map((col, i) => `${col} ${i * step}% ${(i + 1) * step}%`).join(', ')})`;
  return { bg, fg: textOn(cols[0]), text: vals[0].label + (vals.length > 1 ? ` +${vals.length - 1}` : '') };
}

function renderStrip() {
  columns = [];
  hideTip();
  if (!data || !data.sections.length) {
    const msg = error ? '' : data ? (store.get().validity === 'today' ? 'No sections found that are valid today.' : 'No sections found.') : emptyText();
    body.setAttribute('aria-label', 'Line profile strip');
    body.replaceChildren(h('p', { class: 'muted profile-empty' }, msg));
    return;
  }
  const d = data;
  const phone = window.matchMedia('(max-width: 760px)').matches;
  const labelW = phone ? 96 : 176;
  const avail = Math.max(240, body.clientWidth - labelW - PAD_L - 24);
  const total = d.sections.reduce((t, s) => t + (s.length_km || 0), 0) || d.sections.length;
  const per = Math.max(0.02, (avail - d.gaps * GAP_W) / total) * zoom;
  const xs: { x: number; w: number; gap: number | null }[] = [];
  let x = PAD_L;
  d.sections.forEach((s, i) => {
    let gap: number | null = null;
    if (i && s.gap_before) { gap = x; x += GAP_W; }
    const w = Math.max(phone ? MIN_W_PHONE : MIN_W, (s.length_km || 0) * per);
    xs.push({ x, w, gap });
    x += w;
  });
  const width = x + PAD_R;
  columns = d.sections.map(() => []);

  const row = (cls: string, label: string | Node, children: Node[], titleText?: string) =>
    h('div', { class: `strip-row ${cls}` },
      h('div', { class: 'strip-label', style: `width:${labelW}px`, title: titleText ?? (typeof label === 'string' ? label : '') }, label),
      h('div', { class: 'strip-lane', style: `width:${width}px` }, ...children));
  const gaps = (withText = false) => xs.filter((p) => p.gap != null).map((p) => h('div', {
    class: 'strip-gap', style: `left:${p.gap}px;width:${GAP_W}px`, title: 'Gap: these sections are not connected',
  }, withText ? '⋯' : ''));

  // operational points and kilometres, at section boundaries
  const marks: { x: number; label: string; names: string[]; tip: string; km: number; iri: string | null }[] = [];
  const mark = (p: ProfilePoint | undefined, x: number) => {
    if (!p) return;
    const label = pointName(d, p);
    marks.push({ x, label, names: pointNames(d, p), km: p.km, iri: p.iri,
      tip: [p.same_as ? label : p.label ?? '?', `km ${fmt.format(p.km)}`, ...(p.same_as ? ['border point of both countries'] : p.period ? [periodText(p.period)] : [])].join(' · ') });
  };
  let pi = 0;
  d.sections.forEach((s, i) => {
    if (i === 0 || s.gap_before) mark(d.points[pi++], xs[i].x);
    mark(d.points[pi++], xs[i].x + xs[i].w);
  });
  let lastLabel = -1e9, lastKm = -1e9;
  const opEls: Node[] = [], kmEls: Node[] = [];
  for (const m of marks) {
    const showLabel = m.x - lastLabel >= 15;
    // the two names of a border point go below each other where there is room for both
    const two = m.names.length > 1 && m.x - lastLabel >= 34;
    if (showLabel) lastLabel = m.x;
    opEls.push(h('div', { class: 'op-tick', style: `left:${m.x}px`, title: m.tip }));
    if (showLabel) opEls.push(h('div', { class: 'op-label', style: `left:${m.x}px`, title: m.tip }, ...(two ? m.names.flatMap((n, i) => [...(i ? [h('span', { class: 'sr-only' }, ' / ')] : []), h('span', { class: 'op-name' }, n)]) : [m.label])));
    if (m.x - lastKm >= 46) { lastKm = m.x; kmEls.push(h('div', { class: 'km-label', style: `left:${m.x}px` }, km1.format(m.km))); }
  }

  const sectionCells = d.sections.map((s, i) => {
    const el = h('div', {
      class: 'cell cell-section' + (s.length_estimated ? ' estimated' : ''), 'data-i': String(i),
      style: `left:${xs[i].x}px;width:${xs[i].w}px`,
    }, xs[i].w > 34 ? km1.format(s.length_km) : '');
    columns[i].push(el);
    return el;
  });

  const rows: HTMLElement[] = [
    row(`strip-ops${marks.some((m) => m.names.length > 1) ? ' with-border' : ''}`, 'Operational points', opEls),
    row('strip-km', 'km', kmEls, 'Cumulative distance along the profile (km)'),
    row('strip-sections', 'Sections (km)', [...gaps(true), ...sectionCells], 'Sections of line; width follows length (short ones get a minimum width)'),
  ];
  const legends: HTMLElement[] = [];
  // The vehicle check, when it is on (rinf-atlas#165): each section's colour (striped where only
  // some tracks have it) and a dot per operational point from its own tracks and sidings.
  const cv = compatView();
  if (cv) {
    const cells = d.sections.map((s, i) => {
      const st = cv.status(s.iri), w = cv.worst(s.iri);
      const bg = !st ? '' : w ? `repeating-linear-gradient(135deg, ${cv.colour[st]} 0 5px, ${cv.colour[w]} 5px 9px)` : cv.colour[st];
      const el = h('div', {
        class: 'cell cell-check' + (st ? '' : ' empty'), 'data-i': String(i),
        style: `left:${xs[i].x}px;width:${xs[i].w}px;` + (bg ? `background:${bg}` : ''),
      });
      columns[i].push(el);
      return el;
    });
    const seen = new Set<string>();
    const dots = marks.flatMap((m) => {
      if (!m.iri || seen.has(m.iri) || !(m.iri in checkPts)) return [];
      seen.add(m.iri);
      const pt = checkPts[m.iri];
      const text = pt ? `${cv.text[pt.status]}${pt.worst ? ` (some tracks only; worst: ${cv.text[pt.worst].toLowerCase()})` : ''} · ${pt.tracks} track${pt.tracks === 1 ? '' : 's'}`
        : 'no tracks or sidings indexed';
      return [h('div', {
        class: 'op-check' + (pt ? '' : ' none'), role: 'img', 'aria-label': `${m.label}: ${text}`, title: `${m.label}: ${text}`,
        style: `left:${m.x}px;` + (pt ? `background:${pt.worst ? `linear-gradient(135deg, ${cv.colour[pt.status]} 50%, ${cv.colour[pt.worst]} 50%)` : cv.colour[pt.status]}` : ''),
      })];
    });
    rows.push(row('strip-check', h('span', {}, 'Vehicle check', h('small', { class: 'muted' }, ` (${cv.name})`)),
      [...gaps(), ...cells, ...dots], `Vehicle check: ${cv.name}. Sections of line, and a dot per operational point from its own tracks`));
    const failing = marks.filter((m, i, a) => m.iri && checkPts[m.iri]?.status === 'red' && a.findIndex((x) => x.iri === m.iri) === i);
    legends.push(h('div', { class: 'legend-row' }, h('span', { class: 'legend-name' }, 'Vehicle check'),
      ...(['green', 'yellow', 'orange', 'red'] as const).map((c) => h('span', { class: 'legend-item' },
        h('span', { class: 'swatch', style: `background:${cv.colour[c]}` }), cv.text[c])),
      h('span', { class: 'muted small' }, ' · striped = only some tracks · dot = operational point')));
    if (failing.length) legends.push(h('div', { class: 'legend-row check-failing' },
      ...failing.map((m) => h('span', { class: 'error small' }, `At ${m.label}: no compatible track`))));
  }
  for (const p of d.params) {
    const sc = scaleFor(p, d.sections);
    const cells = d.sections.map((s, i) => {
      const st = cellStyle(p, s.cells[p.key], sc);
      const el = h('div', {
        class: 'cell' + (st ? '' : ' empty'), 'data-i': String(i),
        style: `left:${xs[i].x}px;width:${xs[i].w}px;` + (st ? `background:${st.bg};color:${st.fg}` : ''),
      }, st && xs[i].w > 30 ? h('span', {}, st.text) : '');
      columns[i].push(el);
      return el;
    });
    const label = h('span', {}, p.label, p.unit ? h('small', { class: 'muted' }, ` (${unitLabel(p.unit)})`) : null);
    rows.push(row('strip-param', label, [...gaps(), ...cells], p.label));
    // legend
    if (p.kind === 'range' && Number.isFinite(sc.min)) {
      legends.push(h('div', { class: 'legend-row' }, h('span', { class: 'legend-name' }, p.label),
        h('span', { class: 'legend-item' }, num(sc.min, p)),
        h('span', { class: 'legend-ramp', style: `background:linear-gradient(to right, ${RAMP.join(', ')})` }),
        h('span', { class: 'legend-item' }, num(sc.max, p)),
        h('span', { class: 'muted small' }, ' · two colours = tracks differ (top: highest)')));
    } else if (sc.order.length) {
      legends.push(h('div', { class: 'legend-row' }, h('span', { class: 'legend-name' }, p.label),
        ...sc.order.slice(0, 12).map((o) => h('span', { class: 'legend-item' },
          h('span', { class: 'swatch', style: `background:${sc.colors.get(o.value)}` }), o.label)),
        sc.order.length > 12 ? h('span', { class: 'muted small' }, `+${sc.order.length - 12} more`) : null));
    }
  }
  if (!d.params.length) rows.push(h('p', { class: 'muted small profile-empty' }, 'No parameter rows: choose some with the rows button.'));
  body.setAttribute('aria-label', `Strip of ${title(d)}: ${d.sections.length} section${d.sections.length === 1 ? '' : 's'} over ${km1.format(d.length_km)} km, with a row for each of ${d.params.length} parameters. “Download the strip as CSV” gives every value as a table.`);
  const strip = h('div', { class: 'strip', style: `width:${labelW + width + 8}px` }, ...rows);
  strip.addEventListener('pointerdown', (e) => { lastPointer = e.pointerType; });
  strip.addEventListener('pointermove', (e) => {
    if (e.pointerType !== 'mouse') return;
    const i = cellIndex(e.target);
    if (i !== hovered) setHover(i, e);
    else if (i != null) placeTip(e.clientX, e.clientY);
  });
  strip.addEventListener('pointerleave', (e) => { if (e.pointerType === 'mouse') setHover(null); });
  strip.addEventListener('click', (e) => {
    const i = cellIndex(e.target);
    if (i == null) return;
    // touch: the first tap shows the values, the second opens the section
    if (lastPointer !== 'mouse' && hovered !== i) { setHover(i, e as MouseEvent); return; }
    store.set({ selected: d.sections[i].iri, detailTab: 'properties' });
  });
  body.replaceChildren(strip, h('div', { class: 'strip-legend', style: `max-width:${body.clientWidth - 8}px` }, ...legends));
}

function cellIndex(t: EventTarget | null): number | null {
  const el = (t as HTMLElement | null)?.closest?.('[data-i]') as HTMLElement | null;
  return el ? Number(el.dataset.i) : null;
}

function setHover(i: number | null, ev?: MouseEvent | null) {
  if (hovered != null) for (const el of columns[hovered] ?? []) el.classList.remove('hot');
  hovered = i;
  setProfileHover(i);
  if (i == null || !data?.sections[i]) { hideTip(); return; }
  for (const el of columns[i] ?? []) el.classList.add('hot');
  fillTip(data.sections[i]);
  if (ev) placeTip(ev.clientX, ev.clientY);
  else {
    const el = columns[i]?.[0];
    if (!el) return;
    // from the map: bring the column into view and put the tip above it
    const b = body.getBoundingClientRect(), r = el.getBoundingClientRect();
    if (r.left < b.left + 100 || r.right > b.right) body.scrollLeft += r.left - b.left - b.width / 2 + r.width / 2;
    const r2 = el.getBoundingClientRect();
    placeTip(r2.left + r2.width / 2, r2.top);
  }
}

function fillTip(s: ProfileSection) {
  const d = data!;
  const opLabel = (iri: string | null) => opName(d, iri) ?? '?';
  const lines: Node[] = [
    h('strong', {}, s.label),
    ...(s.period ? [h('div', { class: 'muted' }, periodText(s.period))] : []),
    h('div', { class: 'muted' }, `km ${km1.format(s.start_km)}–${km1.format(s.end_km)} · ${km1.format(s.length_km)} km${s.length_estimated ? ' (from the geometry)' : ''}`),
    h('div', { class: 'muted' }, `${opLabel(s.from)} → ${opLabel(s.to)}${s.reversed ? ' (recorded the other way)' : ''}`),
  ];
  const cv = compatView();
  const st = cv?.status(s.iri);
  if (cv && st) {
    const w = cv.worst(s.iri);
    lines.push(h('div', {}, h('span', { class: 'muted' }, 'Vehicle check: '), cv.text[st], w ? ` (some tracks only; worst: ${cv.text[w].toLowerCase()})` : ''));
  }
  if (s.gap_before) lines.push(h('div', { class: 'gap-note' }, `Not connected to the previous section${s.gap_km != null ? ` (${km1.format(s.gap_km)} km apart)` : ''}`));
  const tbl = h('table', {});
  for (const p of d.params) {
    const c = s.cells[p.key];
    const perTrack = s.tracks.filter((t) => t.values[p.key]?.length);
    const differ = new Set(perTrack.map((t) => t.values[p.key].map((v) => v.label).join('; '))).size > 1;
    tbl.append(h('tr', {}, h('th', {}, p.label),
      h('td', {}, differ
        ? h('span', {}, ...perTrack.map((t) => h('div', {}, h('span', { class: 'muted' }, `${t.direction ?? t.label}: `), t.values[p.key].map((v) => v.label).join('; '))))
        : cellText(p, c, true) || '–')));
  }
  lines.push(tbl, h('div', { class: 'muted small' }, `${s.tracks.length} track${s.tracks.length === 1 ? '' : 's'}` +
    (s.tracks.length ? `: ${s.tracks.map((t) => t.direction ?? t.label).join(', ')}` : '') +
    (lastPointer === 'mouse' ? ' · click for details' : ' · tap again for details')));
  tip.replaceChildren(...lines);
  tip.hidden = false;
}

function placeTip(cx: number, cy: number) {
  const w = tip.offsetWidth, ht = tip.offsetHeight;
  const x = Math.min(window.innerWidth - w - 8, Math.max(8, cx + 14));
  const y = cy - ht - 12 >= 8 ? cy - ht - 12 : Math.min(window.innerHeight - ht - 8, cy + 16);
  tip.style.transform = `translate(${x}px, ${y}px)`;
}
function hideTip() { tip.hidden = true; }

function setZoom(z: number) {
  const centre = body.scrollLeft + body.clientWidth / 2;
  const ratio = Math.max(0.5, Math.min(40, z)) / zoom;
  zoom = Math.max(0.5, Math.min(40, z));
  renderStrip();
  body.scrollLeft = centre * ratio - body.clientWidth / 2;
}

// ---------- rows dialog ----------
let rowsDlg: HTMLDialogElement | null = null;

function candidates(): FacetMeta[] {
  const seen = new Set<string>();
  return (store.get().meta?.facets ?? []).filter((f) => ROW_CLASSES.has(f.class) && ['terms', 'range', 'boolean'].includes(f.kind)
    && !seen.has(f.key) && seen.add(f.key));
}

function openRows() {
  if (!rowsDlg) {
    rowsDlg = h('dialog', { class: 'datasets-dialog rows-dialog', 'aria-label': 'Rows of the line profile' });
    rowsDlg.addEventListener('click', (e) => { if (e.target === rowsDlg) rowsDlg!.close(); });
    document.body.append(rowsDlg);
  }
  const current = new Set(data?.params.map((p) => p.key) ?? store.get().profileRows ?? []);
  const cands = candidates();
  const filter = h('input', { type: 'search', class: 'facet-filter', placeholder: 'Filter parameters…', 'aria-label': 'Filter parameters' });
  const boxes = cands.map((f) => {
    const box = h('input', { type: 'checkbox', value: f.key, checked: current.has(f.key) });
    return { f, li: h('li', {}, h('label', { class: 'check' }, box, h('span', { class: 'lbl', title: f.label }, f.label),
      h('span', { class: 'count' }, f.class === SECTION_CLASS ? 'section' : 'track'))), box };
  });
  filter.addEventListener('input', () => {
    const q = filter.value.trim().toLowerCase();
    for (const b of boxes) b.li.hidden = !!q && !b.f.label.toLowerCase().includes(q);
  });
  const apply = (v: string[] | null) => { writeParams(v); rowsDlg!.close(); store.set({ profileRows: v }); };
  rowsDlg.replaceChildren(
    h('div', { class: 'dlg-head' }, h('h2', {}, 'Rows of the line profile'),
      h('button', { class: 'icon-btn', 'aria-label': 'Close', onclick: () => rowsDlg!.close() }, '×')),
    h('p', { class: 'muted small pad' }, 'Each row is a facet of the sections or of their tracks. Several tracks per section: numbers show the lowest–highest value, other values all appear (stacked colours). Your choice is remembered in this browser.'),
    h('div', { class: 'pad' }, filter),
    h('ul', { class: 'terms dlg-scroll rows-list' }, ...boxes.map((b) => b.li)),
    h('div', { class: 'dlg-tools rows-actions' },
      h('button', { class: 'btn', type: 'button', onclick: () => apply(null) }, 'Defaults'),
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn', type: 'button', onclick: () => rowsDlg!.close() }, 'Cancel'),
      h('button', { class: 'btn btn-primary', type: 'button', onclick: () => {
        // keep the current order; newly ticked rows go at the end
        const ticked = new Set(boxes.filter((b) => b.box.checked).map((b) => b.f.key));
        apply([...[...current].filter((k) => ticked.has(k)), ...[...ticked].filter((k) => !current.has(k))]);
      } }, 'Apply')),
  );
  rowsDlg.showModal();
}

// ---------- CSV ----------
function csvCell(v: unknown): string {
  const s = v == null ? '' : String(v);
  return /[",;\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function downloadCsv() {
  const d = data;
  if (!d) return;
  const opLabel = (iri: string | null) => opName(d, iri) ?? '';
  const head = ['#', 'Section', 'Section IRI', 'From', 'To', 'Start km', 'End km', 'Length km', 'Gap before (km)', 'Tracks',
    ...d.params.flatMap((p) => p.kind === 'range'
      ? [`${p.label} min${p.unit ? ` [${unitLabel(p.unit)}]` : ''}`, `${p.label} max${p.unit ? ` [${unitLabel(p.unit)}]` : ''}`]
      : [p.label])];
  const rows = d.sections.map((s, i) => [i + 1, s.label, s.iri, opLabel(s.from), opLabel(s.to), s.start_km, s.end_km, s.length_km,
    s.gap_before ? (s.gap_km ?? 'yes') : '', s.tracks.length,
    ...d.params.flatMap((p) => p.kind === 'range' ? [s.cells[p.key]?.min ?? '', s.cells[p.key]?.max ?? ''] : [cellText(p, s.cells[p.key])])]);
  const text = '﻿' + [head, ...rows].map((r) => r.map(csvCell).join(',')).join('\r\n') + '\r\n';
  const name = title(d).replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '').toLowerCase().slice(0, 60) || 'profile';
  const a = h('a', { href: URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8' })), download: `rinf-atlas-profile-${name}.csv` });
  document.body.append(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}

// ---------- open / close ----------
/** Full screen: the panel covers the whole window (the detail panel still opens over it). */
function setMaximized(on: boolean) {
  if (on === maximized) return;
  maximized = on;
  panel.classList.toggle('maximized', on);
  document.body.classList.toggle('profile-max', on);
  const title = on ? 'Exit full screen' : 'Full screen';
  maxBtn.title = title;
  maxBtn.setAttribute('aria-label', title);
  maxBtn.setAttribute('aria-pressed', String(on));
  maxBtn.innerHTML = on ? ICON.restore : ICON.maximize;
  afterLayout();
}

function afterLayout() {
  requestAnimationFrame(() => { resizeMap(); if (store.get().profileOpen) renderStrip(); });
}

function applyOpen() {
  const open = store.get().profileOpen;
  panel.hidden = !open;
  document.body.classList.toggle('profile-open', open);
  toggleBtn.setAttribute('aria-pressed', String(open));
  if (!open) setMaximized(false);
  if (!open) { setProfileData({ type: 'FeatureCollection', features: [] }, { type: 'FeatureCollection', features: [] }); setHover(null); }
  syncClickHook();
  afterLayout();
}

/** `fromLink`: the page was opened with a state in its URL (its rows and map view win over this browser's). */
export function initProfile(fromLink = false) {
  const spec = store.get().profile;
  if (spec) mode = spec.mode;
  if (fromLink) fittedFor = fitKey(spec);
  else store.set({ profileRows: readParams() });
  skeleton();
  lineInput.addEventListener('input', () => fetchLines());
  lineInput.addEventListener('focus', () => { if (!lineHits.length) fetchLines(); });
  lineInput.addEventListener('change', commitLine);
  lineInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') commitLine(); });
  graphSelect.addEventListener('change', () => {
    const p = store.get().profile;
    if (p?.mode === 'line') setSpec({ ...p, graph: graphSelect.value });
  });
  for (const [which, input] of [['from', fromInput], ['to', toInput]] as const) {
    input.addEventListener('input', () => fetchOps(input.value.trim()));
    input.addEventListener('change', () => commitOp(which, input));
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') commitOp(which, input); });
  }
  toggleBtn.addEventListener('click', () => store.set({ profileOpen: !store.get().profileOpen }));
  maxBtn.setAttribute('aria-pressed', 'false');
  panel.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && maximized && !(e.target as HTMLElement).closest('input, select, dialog')) { e.stopPropagation(); setMaximized(false); }
  });
  onProfileHover((i) => setHover(i, null));
  onCompatResult(() => { if (store.get().profileOpen && data) void loadPoints(); });
  window.addEventListener('resize', debounce(() => { if (store.get().profileOpen) renderStrip(); }, 150));
  store.subscribe((s, prev) => {
    if (changed(s, prev, 'env')) { lineHits = []; opHits = []; routeDraft = {}; if (prev.env) fittedFor = ''; }
    if (changed(s, prev, 'profileOpen')) applyOpen();
    if (changed(s, prev, 'profile') && s.profile && s.profile.mode !== mode) {
      mode = s.profile.mode;
      for (const b of modeSeg.querySelectorAll<HTMLButtonElement>('.seg-btn')) b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
      syncClickHook();
    }
    if (changed(s, prev, 'profile') && s.profile?.mode === 'route' && prev.profile?.mode === 'route'
      && (s.profile.from !== prev.profile.from || s.profile.to !== prev.profile.to) && routeDraft.from?.iri !== s.profile.from) routeDraft = {};
    // A line or route opened from a link keeps the link's map view (no zoom to it).
    if (changed(s, prev, 'profile') && isApplyingUrl()) fittedFor = fitKey(s.profile);
    if (changed(s, prev, 'profile', 'profileOpen', 'env')) { renderForm(); loadSoon(); }
    else if (changed(s, prev, 'profileRows', 'validity') && s.profileOpen) loadSoon();
    else if (changed(s, prev, 'meta') && s.profileOpen && !data && !loading) loadSoon();
  });
  applyOpen();
  renderAll();
  if (store.get().profileOpen) loadSoon();
}
