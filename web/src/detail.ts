// Detail panel: feature properties, live Describe (out/in) with navigation, and graph view.
import { api, ApiError, fullDescribeUrl, isAbort, type DescribeResponse, type Feature, type DatasetFeatureQuality, type FeatureQuality, type RdfTerm, type Triple } from './api';
import { checkColour, checkLabel, viewKeys, viewMeta } from './checks';
import { openDatasets } from './datasets';
import { openShapes } from './shapes';
import { compatBlock } from './compat';
import type { GraphHandle, GraphNote } from './graph';
import { fitGeometry, flyTo, setSelectionGeometry } from './map';
import { periodText } from './period';
import { showLineProfile } from './profile';
import { literalText, ntText, pathText, prefixed, shortIri } from './rdf';
import { changed, fmt, h, store, unitLabel, type DetailTab } from './state';
import { markTab, tabKeys } from './tabs';
import { describeOf } from './url';

const panel = document.getElementById('detail') as HTMLElement;

/** Reads out why there are no details. Outside the panel, which is made anew each time. */
const said = h('p', { class: 'sr-only', role: 'status', id: 'detail-said' });
panel.after(said);

let feature: Feature | null = null;
let featureErr: string | null = null;
let notFound = false;
// Describe navigation lives in the store (and so in the link): the selected feature, then
// the IRIs followed from it, and the direction.
const nav = () => describeOf(store.get());
const stackNow = () => { const s = store.get(); return s.selected ? [s.selected, ...nav().path] : []; };
const setNav = (path: string[], dir = nav().dir) => {
  const sel = store.get().selected;
  if (sel) store.set({ describe: path.length || dir !== 'out' ? { for: sel, path, dir } : null });
};
/** Describe steps undone by Back (or an earlier breadcrumb), newest last, for Forward. Not in the link. */
let ahead: string[] = [];
/** Describe navigation, browser style: following a link drops the forward steps. */
function describeGo(iri: string) { ahead = []; navStep([...nav().path, iri]); }
function describeBack() { const p = nav().path; if (p.length) { ahead.push(p.at(-1)!); navStep(p.slice(0, -1)); } }
function describeForward() { if (ahead.length) navStep([...nav().path, ahead.pop()!]); }
function describeTo(i: number) { const p = nav().path; ahead.push(...p.slice(i).reverse()); navStep(p.slice(0, i)); }
/** Moves along the path and keeps focus in the panel (the clicked button is replaced), so Alt+arrows keep working. */
function navStep(path: string[]) { setNav(path); panel.querySelector<HTMLElement>('.crumbs')?.focus({ preventScroll: true }); }
let graph: GraphHandle | null = null;
let ctl: AbortController | null = null;
/** Pending "zoom to" request: fit the map once this feature's geometry has loaded. */
let zoomWanted: { iri: string; fallback?: [number, number] } | null = null;

export const ZOOM_ICON = '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><circle cx="7" cy="7" r="4.75" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M10.5 10.5 14 14M7 4.8v4.4M4.8 7h4.4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>';

/** Selects a feature and fits the map to its geometry; `fallback` (lon, lat) is used when it has none. */
export function zoomToFeature(iri: string, fallback?: [number, number]) {
  if (store.get().selected === iri && feature) { zoomNow(feature.geometry, fallback); return; }
  zoomWanted = { iri, fallback };
  // Move at once to the position the results list knows: the feature (and its geometry) can take
  // seconds while TripleTrail is busy drawing tiles, and the button seemed to do nothing.
  if (fallback) flyTo(...fallback);
  store.set({ selected: iri }); // open() fits the map once the feature has loaded
}

function zoomNow(g: GeoJSON.Geometry | null, fallback?: [number, number]) {
  if (g) fitGeometry(g);
  else if (fallback) flyTo(...fallback);
}

const describeCache = new Map<string, Promise<DescribeResponse>>();
export function describe(iri: string, dir: 'out' | 'in' = 'out'): Promise<DescribeResponse> {
  const env = store.get().env;
  const k = `${env}|${dir}|${iri}`;
  let p = describeCache.get(k);
  if (!p) {
    p = api.describe(env, iri, dir);
    p.catch(() => describeCache.delete(k));
    describeCache.set(k, p);
  }
  return p;
}

const featureCache = new Map<string, Promise<Feature | null>>();
function featureOrNull(iri: string): Promise<Feature | null> {
  const env = store.get().env;
  const k = `${env}|${iri}`;
  let p = featureCache.get(k);
  if (!p) {
    p = api.feature(env, iri).catch((e) => { if (e instanceof ApiError && e.status === 404) return null; throw e; });
    featureCache.set(k, p);
  }
  return p;
}

function close() { store.set({ selected: null }); }

async function open(iri: string) {
  ctl?.abort();
  ctl = new AbortController();
  feature = null; featureErr = null; notFound = false; said.textContent = ''; ahead = [];
  // Describe navigation started from another feature no longer applies.
  queueMicrotask(() => { const d = store.get().describe; if (d && d.for !== store.get().selected) store.set({ describe: null }); });
  setSelectionGeometry(null);
  panel.hidden = false;
  document.body.classList.add('detail-open');
  render();
  try {
    feature = await api.feature(store.get().env, iri, ctl.signal);
    setSelectionGeometry(feature.geometry);
  } catch (e) {
    if (isAbort(e)) return;
    if (zoomWanted?.iri === iri && zoomWanted.fallback) flyTo(...zoomWanted.fallback);
    notFound = e instanceof ApiError && e.status === 404;
    featureErr = notFound ? 'RINF Atlas has no element with this address. It may have been removed or renamed in RINF.' : (e as Error).message;
    said.textContent = featureErr;
  }
  render();
  if (zoomWanted?.iri === iri) {
    if (feature) zoomNow(feature.geometry, zoomWanted.fallback); // after render, so the map has its final size
    zoomWanted = null;
  }
}

function classInfo(c: string) {
  const meta = store.get().meta;
  return meta?.classes.find((m) => m.class === c || m.class_iri === c);
}

function kicker(): HTMLElement {
  const cls = feature?.classes.map(classInfo).find(Boolean);
  return h('div', { class: 'kicker' },
    h('span', { class: 'swatch', style: `background:${cls?.color ?? '#888'}` }),
    cls?.label ?? feature?.classes.map(shortIri).join(', ') ?? '');
}

const VALIDITY_WORDS = { today: '', not_yet: 'Not valid yet', no_longer: 'No longer valid' };

/** Offers today's element for one that is no longer valid (rinf-atlas#469). */
function successorLine(): HTMLElement | null {
  const next = feature?.validity?.successor;
  if (!next) return null;
  const period = next.period ? ` (${periodText(next.period).replace(/^[A-Z]/, (c) => c.toLowerCase())})` : '';
  return h('div', { class: 'successor' }, 'Valid today: ',
    h('button', { class: 'link', type: 'button', title: next.iri, onclick: () => store.set({ selected: next.iri }) }, next.label + period));
}

function render() {
  const s = store.get();
  if (!s.selected) return;
  const title = feature?.label || (s.selected ? shortIri(s.selected) : '');
  const tabs: [DetailTab, string][] = [['properties', 'Properties'], ['describe', 'Describe'], ['graph', 'Graph']];
  // The panel is made again when a tab opens or Describe changes direction: that button keeps the focus.
  const focused = panel.contains(document.activeElement) ? document.activeElement!.id : '';
  const body = h('div', { class: 'detail-body', id: 'detail-pane', role: 'tabpanel', 'aria-labelledby': `dtab-${s.detailTab}`, tabindex: '0' });
  const tablist = h('div', { class: 'tabs detail-tabs', role: 'tablist', 'aria-label': 'Feature details' }, ...tabs.map(([k, label]) => {
    const tab = h('button', { class: 'tab', role: 'tab', id: `dtab-${k}`, 'aria-controls': 'detail-pane', 'data-dtab': k,
      onclick: () => store.set({ detailTab: k }) }, label);
    markTab(tab, s.detailTab === k);
    return tab;
  }));
  tabKeys(tablist);

  panel.replaceChildren(
    h('div', { class: 'detail-head' },
      h('div', { class: 'detail-title' },
        kicker(),
        h('h2', {}, title),
        feature?.validity && feature.validity.status !== 'today'
          ? h('div', { class: 'validity-badge' }, VALIDITY_WORDS[feature.validity.status]) : null,
        successorLine(),
        h('div', { class: 'iri-line' },
          h('a', { class: 'iri', href: s.selected, target: '_blank', rel: 'noopener', title: 'Open IRI' }, s.selected),
          copyButton(s.selected, 'IRI'))),
      zoomButton(),
      h('button', { class: 'icon-btn', 'aria-label': 'Close details', onclick: close }, '×')),
    tablist,
    body,
  );
  graph?.destroy(); graph = null;
  if (s.detailTab === 'properties') renderProperties(body);
  else if (s.detailTab === 'describe') renderDescribe(body);
  else renderGraph(body);
  if (focused) document.getElementById(focused)?.focus();
}

const COPY_ICON = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><rect x="5.25" y="5.25" width="8" height="8" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M10.75 3.5V3.25a1.5 1.5 0 0 0-1.5-1.5h-5a1.5 1.5 0 0 0-1.5 1.5v5a1.5 1.5 0 0 0 1.5 1.5h.25" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
const COPIED_ICON = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3 8.5 6.5 12 13 4.5" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>';

/** Copies `text` to the clipboard; a tick confirms it for a moment. `what` names it ("IRI", "UOPID"). */
function copyButton(text: string, what: string): HTMLElement {
  const label = `Copy ${what}`;
  const b = h('button', { class: 'icon-btn copy-iri', title: label, 'aria-label': label });
  b.innerHTML = COPY_ICON;
  let timer: ReturnType<typeof setTimeout> | undefined;
  b.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(text); } catch { window.prompt(`Copy this ${what}:`, text); return; }
    b.innerHTML = COPIED_ICON;
    b.classList.add('copied');
    b.setAttribute('aria-label', `${what} copied`);
    clearTimeout(timer);
    timer = setTimeout(() => { b.innerHTML = COPY_ICON; b.classList.remove('copied'); b.setAttribute('aria-label', label); }, 1500);
  });
  return b;
}

function zoomButton(): HTMLElement {
  const g = feature?.geometry;
  const title = g ? 'Zoom to this feature' : feature ? 'This feature has no geometry' : notFound ? 'RINF Atlas has no element with this address' : featureErr ? 'The details could not be loaded' : 'Loading…';
  const b = h('button', { class: 'icon-btn zoom-btn', title, 'aria-label': title, disabled: !g, onclick: () => g && fitGeometry(g) });
  b.innerHTML = ZOOM_ICON;
  return b;
}

function renderProperties(body: HTMLElement) {
  if (featureErr) { body.append(h('p', { class: 'muted' }, featureErr)); return; }
  if (!feature) { body.append(h('p', { class: 'muted loading-text' }, 'Loading…')); return; }
  const f = feature;
  const facetMeta = new Map((store.get().meta?.facets ?? []).map((m) => [m.key, m]));
  // With a view open, its parameters and checks come first, in the view's order.
  const view = viewMeta();
  const inView = view ? viewKeys(view) : [];
  const toRow = ([k, vals]: [string, typeof f.facets[string]]) => h('tr', {},
      h('th', {}, facetMeta.get(k)?.label ?? f.facet_labels?.[k] ?? k),
      h('td', {}, ...vals.map((v) => {
        const unit = facetMeta.get(k)?.unit;
        const name = checkLabel(v.value) ?? v.label ?? (typeof v.value === 'boolean' ? (v.value ? 'Yes' : 'No') : String(v.value));
        // a number's label is the number itself; the space keeps the unit on its line
        const text = typeof v.value === 'number' && unit ? `${name}\u00a0${unitLabel(unit)}` : name;
        const colour = checkColour(v.value);
        if (colour) return h('div', {}, h('span', { class: 'swatch', style: `background:${colour}`, 'aria-hidden': 'true' }), text);
        // link facets point at other indexed features: open them here
        if (f.facet_kinds?.[k] === 'link' && typeof v.value === 'string') {
          const iri = v.value;
          return h('div', {}, h('button', { class: 'link', title: iri, onclick: () => store.set({ selected: iri, detailTab: 'properties' }) }, text));
        }
        return typeof v.value === 'string' && /^https?:\/\//.test(v.value)
          ? h('div', {}, h('a', { href: v.value, target: '_blank', rel: 'noopener', title: v.value }, text))
          : h('div', {}, text);
      })));
  const rows = Object.entries(f.facets).filter(([k]) => !inView.includes(k))
    .sort(([a], [b]) => (facetMeta.get(a)?.position ?? 999) - (facetMeta.get(b)?.position ?? 999))
    .map(toRow);
  const viewRows = inView.filter((k) => f.facets[k]).map((k) => toRow([k, f.facets[k]]));
  // The codes that identify the element come before everything else, also when one repeats the title.
  const idRows = (f.identifiers ?? []).map((i) => h('tr', { class: 'id-row' }, h('th', {}, i.label),
    h('td', {}, ...i.values.map((v) => h('div', { class: 'id-value' }, h('span', {}, String(v)), copyButton(String(v), i.label))))));
  body.append(
    view && viewRows.length && idRows.length ? h('table', { class: 'kv' }, h('tbody', {}, ...idRows)) : '',
    compatBlock(f) ?? '',
    view && viewRows.length ? h('section', { class: 'view-props', 'aria-label': `In the view ${view.label}` },
      h('h3', {}, view.label), h('table', { class: 'kv' }, h('tbody', {}, ...viewRows)),
      h('h3', {}, 'Every property')) : '',
    h('table', { class: 'kv' }, h('tbody', {},
      ...(view && viewRows.length ? [] : idRows),
      ...rows,
      f.validity?.periods.length
        ? h('tr', {}, h('th', {}, 'Valid'), h('td', {}, ...f.validity.periods.map((p) => h('div', { title: p.from && p.until ? `${p.from} to ${p.until}` : '' }, periodText(p))))) : null,
      h('tr', {}, h('th', {}, 'Graph'), h('td', {}, h('code', { class: 'small' }, f.graph_iri))))),
    h('div', { class: 'row-actions' },
      f.geometry ? h('button', { class: 'btn', onclick: () => fitGeometry(f.geometry!) }, 'Zoom to feature') : null,
      ...(f.classes.includes('section-of-line') ? (f.facets['nationalLine.lineId'] ?? []).map((v) => h('button', {
        class: 'btn', title: 'Parameters along this national line', onclick: () => showLineProfile(String(v.value), f.graph_iri),
      }, `Line profile ${v.label ?? v.value}`)) : []),
      h('button', { class: 'btn', onclick: () => store.set({ detailTab: 'describe' }) }, 'Describe'),
      fullDescribeLink(f.iri, 'btn')),
  );
  if (f.position) body.append(positionSection(f));
  if (f.quality && store.get().meta?.quality?.enabled) body.append(qualitySection(f, f.quality));
}

/** A link to the deployment's page-style description of the resource (ATLAS_DESCRIBE_URL), if it has one. */
function fullDescribeLink(iri: string, cls: string): HTMLElement | null {
  const href = fullDescribeUrl(store.get().env, iri);
  return href ? h('a', { class: `${cls} full-describe`, href, target: '_blank', rel: 'noopener', title: `Full description of ${iri}` }, 'Full describe ↗') : null;
}

/** Where the map position comes from: the element's own coordinates, or inferred from related
 *  elements by the rules in the class's facet shape. */
function positionSection(f: Feature): HTMLElement {
  const pos = f.position!;
  const open = (iri: string) => store.set({ selected: iri, detailTab: 'properties' });
  const linkList = (rules: string[]) => h('ul', {}, ...pos.links.filter((l) => rules.includes(l.rule)).map((l) =>
    h('li', {}, h('button', { class: 'link', title: l.iri, onclick: () => open(l.iri) }, l.label || shortIri(l.iri)),
      h('span', { class: 'muted' }, ` (${classInfo(l.class)?.label ?? l.class})`))));
  const r = pos.rules;
  const text = pos.source === 'path' || (!pos.source && f.geometry)
    ? [h('p', {}, 'Drawn at its own coordinates in RINF.')]
    : pos.source === 'from'
      ? [h('p', {}, 'RINF gives no coordinates for this element, so it is drawn at the position of what it belongs to:'),
        linkList(['from']), pos.more_links ? h('p', { class: 'muted small' }, 'And more.') : null]
      : pos.source === 'line'
        ? [h('p', {}, 'RINF gives no geometry for this element, so it is drawn as a straight line between:'), linkList(['lineA', 'lineB'])]
        : [h('p', {}, 'RINF gives no coordinates for this element and none could be inferred from related elements, so it is not on the map.')];
  const rule = pos.source === 'from' && r?.geometry_from.length ? ['atlas:geometryFrom', r.geometry_from.join(' , ')]
    : pos.source === 'line' && r?.line_between ? ['atlas:lineBetween', `( ${r.line_between.join(' ')} )`] : null;
  return h('section', { class: 'pos-section', 'aria-label': 'Position' },
    h('h3', {}, 'Position'),
    ...text,
    rule ? h('p', { class: 'muted small' }, 'Rule: ', h('code', {}, `${rule[0]} ${rule[1]}`)) : null,
    pos.shape_file ? h('p', { class: 'muted small' }, 'Set by this site’s facet shape ',
      h('button', { class: 'link', onclick: () => openShapes(pos.shape_file!) }, pos.shape_file), '.') : null);
}

const SEV_TEXT = { violation: 'Violation', warning: 'Warning', info: 'Info' } as const;

/** Results of the validation against ERA's SHACL shapes whose focus node is this feature, of every dataset with it. */
function qualitySection(f: Feature, q: FeatureQuality): HTMLElement {
  const sec = h('section', { class: 'qa-section', 'aria-label': 'Data quality' },
    h('h3', {}, 'Data quality ', h('small', { class: 'muted', title: q.shapes ? `${q.shapes.label}\n${q.shapes.url ?? q.shapes.graph}` : '' },
      q.shapes?.kind === 'tag' ? `ERA SHACL shapes ${q.shapes.tag}` : `ERA SHACL shapes${q.shapes?.version ? ` v${q.shapes.version}` : ''}`)));
  const others = q.others ?? [];
  if (others.length) {
    const all = [{ ...q, graph_iri: f.graph_iri, provider: f.provider, dataset: f.dataset }, ...others];
    const worst = (['violation', 'warning', 'info'] as const).find((s) => all.some((x) => x.worst === s));
    sec.append(h('p', { class: 'small' }, `${all.length} datasets have data about this ${f.label ? 'feature' : 'resource'}.`,
      ...(worst ? [' Worst severity: ', h('span', { class: `pill sev-${worst}` }, SEV_TEXT[worst].toLowerCase())] : [])));
    for (const x of all) {
      sec.append(h('section', { class: 'qa-dataset' }, h('h4', {}, x.provider ?? x.dataset ?? x.graph_iri, ' ',
        h('small', { class: 'muted mono', title: x.graph_iri }, x.graph_iri.replace(/^.*\//, ''))), ...datasetQuality(f, x.graph_iri, x)));
    }
    sec.append(h('div', { class: 'row-actions' }));
  } else sec.append(...datasetQuality(f, f.graph_iri, q));
  sec.querySelector(':scope > .row-actions')?.append(
    h('button', { class: 'btn btn-small', onclick: () => store.set({ qa: true }), title: 'Ring features with issues on the map' }, 'Show issues on map'));
  return sec;
}

/** What the check of one dataset says about this feature. */
function datasetQuality(f: Feature, graph: string, q: DatasetFeatureQuality): HTMLElement[] {
  const env = store.get().env;
  const sec: HTMLElement[] = [];
  if (q.status === null || q.status === 'skipped' || q.status === 'failed') {
    sec.push(h('p', { class: 'muted small' }, q.status === null ? 'This dataset has not been validated yet.'
      : q.reason === 'too_large' ? `Its dataset was not validated: it is too large${q.note ? ` ${q.note.replace(/^not validated: too large /, '')}` : ''}.`
        : `This dataset was not validated${q.note ? `: ${q.note}` : '.'}`));
    return sec;
  }
  // null: the api could not count the results in the report just now.
  const thing = f.label ? 'feature' : 'resource';
  const problems = () => h('button', { type: 'button', class: 'link', onclick: () => void openDatasets(graph) }, 'Problems of the dataset');
  const found = `The check of this dataset ${q.incomplete ? 'found' : 'may have found'} more results than its report keeps`;
  const more = q.incomplete === false ? null : h('p', { class: 'small qa-more' },
    q.results.length ? `This list may be incomplete. ${found}. `
      : `Not known. ${found}, so this ${thing} may have issues that are not listed here. `, problems());
  const pill = (s: keyof typeof SEV_TEXT, text: string) => h('span', { class: `pill sev-${s}` }, text);
  // Counted, but not in the report (planning/decisions/0009). While the count is not up to date, `more` says so instead.
  const rank = ['info', 'warning', 'violation'];
  const listed = Math.max(-1, ...q.results.map((r) => rank.indexOf(r.severity)));
  const missing = !q.left_out || more ? null : h('p', { class: 'small qa-more' },
    !q.results.length ? `Its ${q.left_out === 1 ? 'result is' : `${fmt.format(q.left_out)} results are`} not in the report, which keeps a limited number per dataset. `
      : q.truncated ? `${fmt.format(q.left_out)} more ${q.left_out === 1 ? 'result is' : 'results are'} not in the report. `
        : `${fmt.format(q.results.length)} of ${fmt.format(q.results.length + q.left_out)} results ${q.results.length === 1 ? 'is' : 'are'} in the report. `,
    q.results.length && q.worst && rank.indexOf(q.worst) > listed ? `The worst of the others is a ${q.worst}. ` : null,
    problems());
  if (!q.results.length && more) sec.push(more);
  else if (missing && !q.results.length) sec.push(...(q.worst ? [h('p', { class: 'small' }, 'Worst severity: ', pill(q.worst, SEV_TEXT[q.worst].toLowerCase()))] : []), missing);
  else if (!q.results.length) {
    sec.push(h('p', { class: 'qa-ok small' }, `No issues found on this ${thing}.`));
  } else {
    const counts = (['violation', 'warning', 'info'] as const).map((s) => [s, q.results.filter((r) => r.severity === s).length] as const).filter(([, n]) => n);
    sec.push(h('p', { class: 'small' }, ...counts.flatMap(([s, n]) => [pill(s, `${n} ${SEV_TEXT[s].toLowerCase()}${n === 1 ? '' : 's'}`), ' '])));
    if (more ?? missing) sec.push((more ?? missing)!);
    sec.push(h('ul', { class: 'qa-results' }, ...q.results.map((r) => h('li', { class: `sev-${r.severity}` },
      h('div', { class: 'qa-msg' }, h('span', { class: `pill sev-${r.severity}` }, SEV_TEXT[r.severity]), ' ', r.message ?? shortIri(r.component)),
      h('div', { class: 'qa-meta muted small' },
        r.path ? h('span', {}, 'Path ', h('code', { title: r.path }, pathText(r.path))) : null,
        r.value ? h('span', {}, 'Value ', h('code', { title: r.value }, r.value_label ?? ntText(r.value))) : null,
        h('span', {}, 'Rule ', h('a', { href: r.shape.startsWith('http') ? r.shape : undefined, target: '_blank', rel: 'noopener', title: `${r.shape}\n${r.component}` }, shortIri(r.shape))))))));
    if (q.truncated) sec.push(h('p', { class: 'muted small' }, `Showing the first ${q.results.length} results; the dataset report has ${more || missing ? 'more' : 'them all'}.`));
  }
  const links = h('div', { class: 'row-actions' });
  if (q.html) links.append(h('a', { class: 'btn btn-small', href: api.qualityReportUrl(env, graph, 'html'), target: '_blank', rel: 'noopener', title: 'The whole dataset report in shacl-report' }, 'Dataset report'));
  if (q.report) links.append(h('a', { class: 'btn btn-small', href: api.qualityReportUrl(env, graph, 'ttl'), download: '', title: 'sh:ValidationReport (Turtle) of the whole dataset' }, 'Report .ttl'));
  sec.push(links);
  return sec;
}

function termCell(t: RdfTerm, labels: Record<string, string>): HTMLElement {
  if (t.type === 'uri') {
    const lbl = labels[t.value];
    return h('td', {},
      h('button', { class: 'link iri-btn', title: t.value, onclick: () => describeGo(t.value) },
        lbl ? h('span', {}, lbl) : null, h('code', {}, prefixed(t.value))));
  }
  if (t.type === 'bnode') return h('td', {}, h('code', { class: 'muted' }, `_:${t.value}`));
  return h('td', { class: 'literal' }, t.value,
    t.lang ? h('span', { class: 'dt' }, ` @${t.lang}`) : t.datatype && !t.datatype.endsWith('#string') ? h('span', { class: 'dt' }, ` ${prefixed(t.datatype)}`) : null);
}

function renderDescribe(body: HTMLElement) {
  const stack = stackNow();
  const direction = nav().dir;
  const iri = stack[stack.length - 1];
  const crumbs = h('nav', { class: 'crumbs', 'aria-label': 'Describe history', tabindex: -1 },
    stack.length > 1 || ahead.length ? h('div', { class: 'hist-nav', role: 'group', 'aria-label': 'Back and forward' },
      h('button', { class: 'btn btn-small', title: 'Back (Alt+←)', disabled: stack.length < 2, onclick: describeBack }, '← Back'),
      h('button', { class: 'btn btn-small', title: 'Forward (Alt+→)', disabled: !ahead.length, onclick: describeForward }, 'Forward →')) : null,
    ...stack.map((x, i) => i === stack.length - 1
      ? h('span', { class: 'crumb current', title: x }, shortIri(x))
      : h('button', { class: 'link crumb', title: x, onclick: () => describeTo(i) }, shortIri(x))));
  const dirToggle = h('div', { class: 'seg', role: 'group', 'aria-label': 'Direction' },
    ...(['out', 'in'] as const).map((d) => h('button', { class: 'seg-btn', id: `describe-${d}`, 'aria-pressed': String(direction === d),
      onclick: () => setNav(nav().path, d) }, d === 'out' ? 'Outgoing' : 'Incoming')));
  const tools = h('div', { class: 'describe-tools' }, dirToggle, h('span', { class: 'spacer' }), fullDescribeLink(iri, 'btn btn-small'));
  const table = h('div', { class: 'describe-table' }, h('p', { class: 'muted loading-text' }, 'Loading…'));
  body.append(crumbs, tools, table);

  if (stack.length > 1) {
    featureOrNull(iri).then((f) => {
      if (f && stackNow().at(-1) === iri) {
        tools.append(h('button', { class: 'btn btn-small', onclick: () => {
          store.set({ selected: f.iri, detailTab: 'properties' });
          if (f.geometry) fitGeometry(f.geometry);
        } }, 'Show on map'));
      }
    }).catch(() => { /* not a feature */ });
  }

  const dir = direction;
  describe(iri, dir).then((r) => {
    if (stackNow().at(-1) !== iri || nav().dir !== dir || !table.isConnected) return;
    if (!r.triples.length) { table.replaceChildren(h('p', { class: 'muted' }, dir === 'out' ? 'No outgoing triples.' : 'No incoming triples.')); return; }
    const sorted = [...r.triples].sort((a, b) => rank(a) - rank(b) || prefixed(a.p).localeCompare(prefixed(b.p)));
    const head = dir === 'out' ? ['Predicate', 'Object'] : ['Subject', 'Predicate'];
    table.replaceChildren(
      h('p', { class: 'muted small', id: 'describe-count' }, r.truncated
        ? `First ${fmt.format(r.triples.length)} triples; there are more`
        : `${fmt.format(r.triples.length)} triple${r.triples.length === 1 ? '' : 's'}`),
      h('table', { class: 'triples', 'aria-describedby': 'describe-count' },
        h('thead', {}, h('tr', {}, ...head.map((x) => h('th', {}, x)))),
        h('tbody', {}, ...sorted.map((t) => {
          const pred = h('td', { class: 'pred' }, h('code', { title: t.p }, prefixed(t.p)));
          return dir === 'out'
            ? h('tr', {}, pred, termCell(t.o, r.labels))
            : h('tr', {}, termCell({ type: 'uri', value: t.s }, r.labels), pred);
        }))));
  }).catch((e) => {
    if (table.isConnected) table.replaceChildren(h('p', { class: 'error' }, `Describe failed: ${(e as Error).message}`));
  });
}

const rank = (t: Triple) => (t.p.endsWith('#type') ? 0 : t.p.endsWith('#label') || t.p.endsWith('#prefLabel') ? 1 : 2);

function renderGraph(body: HTMLElement) {
  const iri = stackNow().at(-1)!;
  const holder = h('div', { class: 'graph', role: 'group', 'aria-label': 'Graph', 'aria-describedby': 'graph-same' });
  const touch = window.matchMedia('(pointer: coarse)').matches;
  body.classList.add('graph-body');
  const toolBtn = (label: string, title: string, go: (g: GraphHandle) => void, disabled = false) =>
    h('button', { class: 'btn btn-small', type: 'button', title, 'aria-label': title, disabled, onclick: () => graph && go(graph) }, label);
  const note = h('p', { class: 'small', role: 'status' });
  const retryBtn = h('button', { class: 'btn btn-small', type: 'button', hidden: true }, 'Try again');
  const onNote = (n: GraphNote | null) => {
    note.textContent = n?.text ?? '';
    note.classList.toggle('error', Boolean(n?.retry));
    retryBtn.hidden = !n?.retry;
    // The button goes away as soon as it is used: the graph gets the focus.
    retryBtn.onclick = () => { holder.focus({ preventScroll: true }); n?.retry?.(); };
  };
  const backBtn = toolBtn('← Back', 'Undo the last expansion (Alt+←)', (g) => g.back(), true);
  const fwdBtn = toolBtn('Forward →', 'Redo the expansion (Alt+→)', (g) => g.forward(), true);
  body.append(
    h('div', { class: 'graph-tools' },
      h('div', { class: 'hist-nav', role: 'group', 'aria-label': 'Graph history' }, backBtn, fwdBtn),
      h('div', { class: 'hist-nav', role: 'group', 'aria-label': 'Zoom of the graph' },
        toolBtn('+', 'Zoom in on the graph', (g) => g.zoom(1.4)), toolBtn('−', 'Zoom out of the graph', (g) => g.zoom(1 / 1.4)),
        toolBtn('Show all', 'Show all of the graph', (g) => g.showAll())),
      h('p', { class: 'muted small graph-help' }, touch
        ? 'Double-tap a blue node to expand it. Drag to rearrange, pinch to zoom.'
        : 'Double-click a blue node to expand it. Drag to rearrange, scroll to zoom.'),
      h('p', { class: 'sr-only', id: 'graph-same' }, 'The same links are listed under Describe.')),
    h('div', { class: 'graph-note' }, note, retryBtn),
    holder);
  const onHistory = (canBack: boolean, canForward: boolean) => {
    backBtn.disabled = !canBack;
    fwdBtn.disabled = !canForward;
  };
  // vis-network is large: load it only when the Graph tab is opened.
  import('./graph').then(({ mountGraph }) => {
    if (holder.isConnected) graph = mountGraph(holder, iri, describe, literalText, onHistory, onNote);
  }).catch((e) => holder.replaceChildren(h('p', { class: 'error' }, `Graph failed to load: ${(e as Error).message}`)));
}

export function initDetail() {
  store.subscribe((s, prev) => {
    if (changed(s, prev, 'env')) { describeCache.clear(); featureCache.clear(); }
    if (changed(s, prev, 'selected', 'env')) {
      if (s.selected) open(s.selected);
      else {
        ctl?.abort(); graph?.destroy(); graph = null;
        panel.hidden = true; said.textContent = ''; panel.replaceChildren();
        document.body.classList.remove('detail-open');
        setSelectionGeometry(null);
      }
    } else if (changed(s, prev, 'detailTab', 'describe') && s.selected) render();
    else if (changed(s, prev, 'meta', 'lens') && s.selected) {
      panel.querySelector('.kicker')?.replaceWith(kicker()); // class label/colour arrive with meta
      if (s.detailTab === 'properties') render();
    }
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && store.get().selected) close(); });
  // Alt+Left / Alt+Right step through the Describe history while focus is in the panel.
  panel.addEventListener('keydown', (e) => {
    if (!e.altKey || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') || store.get().detailTab !== 'describe') return;
    e.preventDefault();
    if (e.key === 'ArrowLeft') describeBack(); else describeForward();
  });
}
