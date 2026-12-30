// "Datasets" dialog: every provider graph the backend knows for the current
// environment, whether it has been processed, and how much it contributed.
import { api, QUALITY_VALUES, type Dataset, type DatasetQuality, type DatasetStatus, type QualityRule, type QualityVersion, type ShapesSource } from './api';
import { fitBbox } from './map';
import { shortIri } from './rdf';
import { changed, fmt, h, queryState, store } from './state';

const STATUS_TEXT: Record<DatasetStatus, string> = {
  loaded: 'Processed', loading: 'Processing', pending: 'Waiting', failed: 'Failed', removed: 'Removed',
};
const STATUS_ORDER: DatasetStatus[] = ['failed', 'loading', 'pending', 'loaded', 'removed'];

let rows: Dataset[] = [];
let rowsEnv = '';
const labels = new Map<string, string>();

/** Short label for a provider graph, for chips (falls back to the IM code). */
export function datasetLabel(graph: string): string {
  return labels.get(graph) ?? imCode(graph);
}

const imCode = (graph: string) => graph.replace(/\/$/, '').split('/').pop() ?? graph;

const when = (iso: string | null, time = true) => iso
  ? new Date(iso).toLocaleString(undefined, time ? { dateStyle: 'medium', timeStyle: 'short' } : { dateStyle: 'medium' })
  : '–';

async function fetchRows(env: string): Promise<Dataset[]> {
  rows = await api.datasets(env);
  rowsEnv = env;
  for (const d of rows) labels.set(d.graph_iri, d.provider ?? datasetLabel(d.graph_iri));
  return rows;
}

let dlg: HTMLDialogElement | null = null;
let sortKey: 'provider' | 'country' | 'status' | 'features' | 'modified' | 'ingested_at' | 'quality' = 'provider';
/** Datasets whose most frequent data quality rules are unfolded, and those rules once loaded. */
const openRules = new Set<string>();
const rulesCache = new Map<string, QualityRule[] | 'loading' | string>();
let sortDesc = false;
let needle = '';
let showRemoved = false;
let aboutOpen = false;
/** The data quality shown: '' the main check, a tag of ERA's shapes (rinf-atlas#262), or 'compare'. */
let qaVersion = '';

/** The versions of ERA's shapes the datasets are also checked against (those whose shapes loaded). */
const versions = (): QualityVersion[] => (store.get().meta?.quality?.versions ?? []).filter((v) => !v.error);
/** The `version` to ask the api for: '' for the main check, also for a version that is the current one. */
const reqVersion = (tag = qaVersion) => (tag && tag !== 'compare' && versions().some((v) => v.tag === tag && !v.current) ? tag : '');
/** A dataset's data quality under a version; null: not checked against it yet. */
function qOf(d: Dataset, tag = qaVersion): DatasetQuality | null | undefined {
  const v = reqVersion(tag);
  return v ? d.quality_versions?.[v] ?? null : d.quality;
}
const checked = (q?: DatasetQuality | null) => !!q?.status && q.status !== 'skipped' && q.status !== 'failed';
const vName = (v: QualityVersion) => `ERA shapes ${v.tag}`;

/** Opens the dialog, at the most frequent problems of one dataset when it is given. */
export async function openDatasets(graph?: string) {
  const env = store.get().env;
  if (!dlg) {
    dlg = h('dialog', { class: 'datasets-dialog', 'aria-label': 'Datasets' });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg!.close(); }); // backdrop
    document.body.append(dlg);
  }
  dlg.replaceChildren(head(), h('p', { class: 'muted small pad' }, 'Loading datasets…'));
  dlg.showModal();
  try {
    await fetchRows(env);
    if (graph) {
      needle = ''; qaVersion = '';
      openRules.add(graph);
      loadRules(graph);
    }
    render();
    if (graph) {
      const btn = dlg.querySelector<HTMLElement>(`tr[data-graph="${CSS.escape(graph)}"] .qa-counts`);
      btn?.scrollIntoView({ block: 'center' });
      btn?.focus({ preventScroll: true });
    }
  } catch (e) {
    dlg.replaceChildren(head(), h('p', { class: 'error small pad' }, `Could not load datasets: ${(e as Error).message}`));
  }
}

function head(): HTMLElement {
  const env = store.get().env.toUpperCase();
  return h('div', { class: 'dlg-head' },
    h('h2', {}, `Datasets · ${env}`),
    h('button', { class: 'icon-btn', 'aria-label': 'Close', onclick: () => dlg?.close() }, '×'));
}

function summary(list: Dataset[]): HTMLElement {
  const by = (st: DatasetStatus) => list.filter((d) => d.status === st).length;
  const live = list.filter((d) => d.status !== 'removed');
  const feats = live.reduce((n, d) => n + (d.features ?? 0), 0);
  const busy = by('loading') + by('pending');
  const m = store.get().meta?.datasets;
  const stat = (label: string, ...value: (string | HTMLElement | null)[]) => h('div', {}, h('dt', {}, label), h('dd', {}, ...value));
  return h('div', { class: 'ds-overview' },
    h('dl', { class: 'ds-stats' },
      stat('Datasets processed', h('strong', {}, `${by('loaded')} of ${live.length}`),
        by('failed') ? h('span', { class: 'pill failed' }, `${by('failed')} failed`) : null,
        busy ? h('span', { class: 'pill pending' }, `${busy} in progress`) : null),
      stat('Features indexed', h('strong', {}, fmt.format(feats)), h('span', {}, 'all datasets added up')),
      stat('Last processed', when(m?.last_ingest ?? null)),
      stat('Last checked', when(m?.last_check ?? null))),
    h('p', { class: 'muted small ds-counts', id: 'ds-counts' }, 'The features are counted per dataset, whether or not they are valid today. '
      + 'An element in two datasets counts twice here and once in the results, so the results can show fewer.'),
    qualitySummary(list),
    about());
}

const issueCount = (q?: DatasetQuality) => (q?.violations ?? 0) + (q?.warnings ?? 0) + (q?.infos ?? 0);
const qualityOn = () => !!store.get().meta?.quality?.enabled;

function qualitySummary(list: Dataset[]): HTMLElement | null {
  const qm = store.get().meta?.quality;
  if (!qm?.enabled) return null;
  const env = store.get().env;
  const live = list.filter((d) => d.status !== 'removed');
  const ver = versions().find((v) => v.tag === reqVersion());
  const sum = (k: 'violations' | 'warnings' | 'infos') => live.reduce((n, d) => n + (qOf(d)?.[k] ?? 0), 0);
  const validated = live.filter((d) => checked(qOf(d))).length;
  const nLarge = ver ? ver.too_large : qm.too_large;
  const tooLarge = nLarge
    ? h('span', { title: qm.max_triples ? `Limit ${fmt.format(qm.max_triples)} triples` : '' }, ` · ${nLarge} too large to validate`) : null;
  const counts = qaVersion === 'compare' ? compareTable(live) : h('div', { class: 'ds-quality-counts' },
    h('strong', {}, 'Data quality'),
    h('span', { class: 'pill sev-violation' }, `${fmt.format(sum('violations'))} violations`),
    h('span', { class: 'pill sev-warning' }, `${fmt.format(sum('warnings'))} warnings`),
    sum('infos') ? h('span', { class: 'pill sev-info' }, `${fmt.format(sum('infos'))} info`) : null,
    h('span', { class: 'muted' }, `in ${validated} of ${live.length} datasets`, tooLarge));
  const shapes = ver
    ? [ver.url?.startsWith('http') ? h('a', { href: ver.url, target: '_blank', rel: 'noopener', title: ver.label ?? '' }, `ERA ontology ${ver.tag}`) : h('span', {}, ver.tag)]
    : [qm.shapes ? shapesLink(qm.shapes, qm.shapes_loaded_at) : h('span', {}, 'ERA SHACL shapes'),
      qm.shapes_graph ? h('a', { href: api.qualityShapesUrl(env), download: '', title: 'Download the shapes as Turtle' }, 'Download') : null];
  return h('div', { class: 'ds-quality small' },
    counts,
    h('div', { class: 'ds-quality-links' },
      versionPicker(),
      qaVersion === 'compare' ? null : h('span', { class: 'muted' }, 'Shapes: '),
      ...(qaVersion === 'compare' ? [] : shapes),
      qm.shacl_report_url ? h('a', { href: qm.shacl_report_url, target: '_blank', rel: 'noopener', title: 'Explore a report together with the shapes' }, 'shacl-report ↗') : null),
    ver || qaVersion === 'compare' ? h('p', { class: 'muted ds-version-note' },
      'The map’s data quality filter and the feature details always use the current shapes.') : null,
    qm.shapes_error ? h('p', { class: 'error' }, `The configured shapes could not be loaded: ${qm.shapes_error}`) : null);
}

/** The columns of the comparison: each version, and the current shapes first when no version is them. */
function compareColumns(): { tag: string; name: string; title: string }[] {
  const vs = versions();
  const cols = vs.map((v) => ({ tag: v.current ? '' : v.tag, name: v.tag, title: `${v.label ?? vName(v)}${v.current ? ' (the current shapes)' : ''}` }));
  return vs.some((v) => v.current) ? cols : [{ tag: '', name: 'Current', title: 'The shapes the map’s data quality filter uses' }, ...cols];
}

/** "Shapes version" picker: the current shapes, one of the compared versions, or all side by side. */
function versionPicker(): HTMLElement | null {
  const vs = versions();
  if (!vs.length) return null;
  if (qaVersion !== 'compare' && !reqVersion()) qaVersion = ''; // a version no longer compared
  const sel = h('select', { class: 'ds-version', 'aria-label': 'Shapes version' },
    vs.some((v) => v.current) ? null : h('option', { value: '' }, 'Current shapes'),
    ...vs.map((v) => h('option', { value: v.current ? '' : v.tag }, `${vName(v)}${v.current ? ' (current)' : ''}`)),
    h('option', { value: 'compare' }, 'Compare versions'));
  sel.value = qaVersion;
  sel.addEventListener('change', () => { qaVersion = sel.value; render(); });
  return h('label', { class: 'ds-version-pick' }, h('span', { class: 'muted' }, 'Show: '), sel);
}

/** Totals per version, side by side. */
function compareTable(live: Dataset[]): HTMLElement {
  const cols = compareColumns();
  const tot = (tag: string, k: 'violations' | 'warnings' | 'infos') => live.reduce((n, d) => n + (qOf(d, tag)?.[k] ?? 0), 0);
  const done = (tag: string) => live.filter((d) => checked(qOf(d, tag))).length;
  return h('div', { class: 'ds-quality-counts' },
    h('strong', {}, 'Data quality by shapes version'),
    h('table', { class: 'qa-compare-totals' },
      h('thead', {}, h('tr', {}, h('th', {}), ...cols.map((c) => h('th', { title: c.title }, c.name)))),
      h('tbody', {},
        h('tr', {}, h('th', {}, 'Violations'), ...cols.map((c) => h('td', { class: 'num' }, fmt.format(tot(c.tag, 'violations'))))),
        h('tr', {}, h('th', {}, 'Warnings'), ...cols.map((c) => h('td', { class: 'num' }, fmt.format(tot(c.tag, 'warnings'))))),
        h('tr', {}, h('th', {}, 'Datasets checked'), ...cols.map((c) => h('td', { class: 'num' }, `${done(c.tag)} of ${live.length}`))))));
}

/** One dataset under every version: a line per version. */
function compareCell(d: Dataset): HTMLElement {
  const td = h('td', { class: 'qa-cell c-quality' });
  if (d.status === 'removed' || !d.quality) return td;
  td.append(h('table', { class: 'qa-compare' }, h('tbody', {}, ...compareColumns().map((c) => {
    const q = qOf(d, c.tag);
    const val = !q || q.status === null ? h('span', { class: 'muted' }, d.status === 'loaded' ? 'Waiting' : '–')
      : q.status === 'skipped' || q.status === 'failed'
        ? h('span', { class: `pill ${q.status === 'failed' ? 'failed' : ''}`, title: q.note ?? '' }, q.status === 'failed' ? 'Check failed' : 'Not validated')
        : !issueCount(q) ? h('span', { class: 'pill sev-ok' }, 'No issues found')
          : h('span', {},
            q.violations ? h('span', { class: 'pill sev-violation', title: 'violations' }, `${fmt.format(q.violations)} V`) : null,
            q.warnings ? h('span', { class: 'pill sev-warning', title: 'warnings' }, `${fmt.format(q.warnings)} W`) : null,
            q.infos ? h('span', { class: 'pill sev-info', title: 'info' }, `${fmt.format(q.infos)} I`) : null);
    const link = q?.html ? h('a', { href: api.qualityReportUrl(store.get().env, d.graph_iri, 'html', false, c.tag), target: '_blank', rel: 'noopener', title: `Open the report against ${c.name}` }, 'Report') : null;
    return h('tr', {}, h('th', { title: c.title }, c.name), h('td', {}, val, link ? ' ' : null, link));
  }))));
  return td;
}

/** The background that used to sit above the table, folded away until asked for. */
function about(): HTMLElement {
  const qm = store.get().meta?.quality;
  const el = h('details', { class: 'ds-about small', open: aboutOpen },
    h('summary', {}, 'How this works'),
    h('p', {}, 'The backend checks ERA’s dataset explorer regularly and processes new or changed datasets automatically.'),
    qm?.enabled ? h('p', {},
      'Each dataset is checked against the SHACL shapes ERA publishes. Every report is a standard SHACL validation report: ',
      'open it in the built-in viewer with “Report”, or download it (“.ttl”) together with the shapes',
      qm.shacl_report_url ? ' and drop both files on shacl-report.' : '.',
      qm.too_large && qm.max_triples ? ` Datasets above ${fmt.format(qm.max_triples)} triples are not validated.` : '') : null,
    qm?.enabled && versions().length ? h('p', {},
      'ERA changes its shapes between versions, and a dataset is often published under the rules of an earlier one. ',
      `Every dataset is therefore also checked against ${versions().map((v) => v.tag).join(', ')}: `,
      'choose a version under “Show”, or “Compare versions” to see them side by side.') : null);
  el.addEventListener('toggle', () => { aboutOpen = el.open; }); // survives re-renders while filtering
  return el;
}

/** The shapes a validation used, linked to their source (GitLab file at a tag, or the shapes graph). */
function shapesLink(s: ShapesSource, loadedAt?: string | null): HTMLElement {
  const text = s.kind === 'tag' ? `ERA ontology ${s.tag}` : `ERA's shapes graph${s.version ? ` v${s.version}` : ''}`;
  const title = [s.label, s.url ?? s.graph, s.version ? `owl:versionInfo ${s.version}` : '', s.modified ? `modified ${s.modified}` : '',
    loadedAt ? `loaded ${when(loadedAt)}` : ''].filter(Boolean).join('\n');
  return s.url?.startsWith('http')
    ? h('a', { href: s.url, target: '_blank', rel: 'noopener', title }, text)
    : h('span', { title }, text);
}

const shapesKey = (s?: ShapesSource | null) => (s ? `${s.kind}|${s.tag ?? ''}|${s.version ?? ''}|${s.graph}` : '');

function qualityCell(d: Dataset): HTMLElement {
  if (qaVersion === 'compare') return compareCell(d);
  const version = reqVersion();
  const q = qOf(d);
  const td = h('td', { class: 'qa-cell c-quality' });
  if (d.status === 'removed' || !d.quality) return td;
  if (!q) { td.append(h('span', { class: 'muted small', title: 'Not checked against this version yet' }, d.status === 'loaded' ? 'Waiting' : '–')); return td; }
  if (q.status === null) { td.append(h('span', { class: 'muted small' }, d.status === 'loaded' ? 'Waiting' : '–')); return td; }
  if (q.reason === 'too_large') {
    // Not "no issues": a dataset above the size limit has no counts, and its elements are "Not checked".
    const size = d.triples && q.limit ? `${fmt.format(d.triples)} triples > limit ${fmt.format(q.limit)}` : (q.note ?? '');
    td.append(h('span', { class: 'pill', title: q.note ?? '' }, 'Not validated: too large'),
      h('small', { class: 'muted' }, `(${size})`));
    return td;
  }
  if (q.status === 'skipped' || q.status === 'failed') {
    td.append(h('span', { class: `pill ${q.status === 'failed' ? 'failed' : ''}`, title: q.note ?? '' }, q.status === 'failed' ? 'Check failed' : 'Not validated'),
      q.note ? h('small', { class: 'muted err', title: q.note }, q.note) : '');
    return td;
  }
  if (!issueCount(q)) td.append(h('span', { class: 'pill sev-ok' }, 'No issues found'));
  else {
    const open = openRules.has(d.graph_iri);
    td.append(h('button', { class: 'link qa-counts', 'aria-expanded': String(open), title: 'Show the most frequent problems',
      onclick: () => { open ? openRules.delete(d.graph_iri) : openRules.add(d.graph_iri); loadRules(d.graph_iri, version); render(); } },
    q.violations ? h('span', { class: 'pill sev-violation' }, `${fmt.format(q.violations)} violation${q.violations === 1 ? '' : 's'}`) : null,
    q.warnings ? h('span', { class: 'pill sev-warning' }, `${fmt.format(q.warnings)} warning${q.warnings === 1 ? '' : 's'}`) : null,
    q.infos ? h('span', { class: 'pill sev-info' }, `${fmt.format(q.infos)} info`) : null,
    h('span', { class: 'chev', 'aria-hidden': 'true' })));
  }
  // Shapes other than the environment's current ones (e.g. checked before the tag was changed).
  const current = store.get().meta?.quality?.shapes;
  const older = !version && q.shapes && current && shapesKey(q.shapes) !== shapesKey(current)
    ? `with ${q.shapes.tag ?? (q.shapes.version ? `v${q.shapes.version}` : 'other shapes')}` : '';
  const notes = [q.kept != null && q.kept < issueCount(q) ? `The report keeps ${fmt.format(q.kept)} of ${fmt.format(issueCount(q))} results` : '', q.focus_nodes ? `${fmt.format(q.focus_nodes)} resources affected` : '', older].filter(Boolean);
  if (notes.length) td.append(h('small', { class: 'muted', title: [q.note, q.shapes?.label].filter(Boolean).join('\n') }, notes.join(' · ')));
  const links = h('div', { class: 'qa-links' });
  if (q.html) links.append(h('a', { href: api.qualityReportUrl(store.get().env, d.graph_iri, 'html', false, version), target: '_blank', rel: 'noopener', title: 'Open the report in shacl-report’s viewer' }, 'Report'));
  if (q.report) links.append(h('a', { href: api.qualityReportUrl(store.get().env, d.graph_iri, 'ttl', false, version), download: '', title: 'sh:ValidationReport as Turtle' }, '.ttl'));
  // The map's quality filter is the main check's: no "Issues on map" for another version.
  if (!version && issueCount(q) && d.features) links.append(h('button', { class: 'link', onclick: () => showIssues(d.graph_iri), title: 'Show this dataset’s features with violations or warnings on the map' }, 'Issues on map'));
  if (links.childElementCount) td.append(links);
  return td;
}

function loadRules(graph: string, version = reqVersion()) {
  const key = `${version}|${graph}`;
  if (rulesCache.has(key) && rulesCache.get(key) !== 'loading' && typeof rulesCache.get(key) !== 'string') return;
  rulesCache.set(key, 'loading');
  api.qualitySummary(store.get().env, graph, version)
    .then((r) => rulesCache.set(key, r))
    .catch((e) => rulesCache.set(key, `Could not load: ${(e as Error).message}`))
    .finally(() => render());
}

function rulesRow(d: Dataset, cols: number): HTMLElement {
  if (!rulesCache.has(`${reqVersion()}|${d.graph_iri}`)) loadRules(d.graph_iri);
  const r = rulesCache.get(`${reqVersion()}|${d.graph_iri}`);
  const body = r === undefined || r === 'loading' ? h('p', { class: 'muted small' }, 'Loading…')
    : typeof r === 'string' ? h('p', { class: 'error small' }, r)
      : h('table', { class: 'qa-rules' }, h('tbody', {}, ...r.map((x) => h('tr', {},
        h('td', { class: 'num' }, fmt.format(x.count)),
        h('td', {}, h('span', { class: `pill sev-${x.severity}` }, x.severity)),
        h('td', {}, h('div', {}, x.message ?? shortIri(x.component)),
          h('small', { class: 'muted' }, h('a', { href: x.shape.startsWith('http') ? x.shape : undefined, target: '_blank', rel: 'noopener', title: x.shape }, shortIri(x.shape)),
            ` · ${shortIri(x.component).replace('ConstraintComponent', '')}`))))));
  return h('tr', { class: 'qa-rules-row' }, h('td', { colspan: cols }, body));
}

async function showIssues(graph: string) {
  const filters = { ...store.get().filters, quality: [QUALITY_VALUES.violation, QUALITY_VALUES.warning] };
  store.set({ filters, qa: true });
  await showOnMap(graph);
}

function sorted(list: Dataset[]): Dataset[] {
  const v = (d: Dataset): string | number => {
    switch (sortKey) {
      case 'features': return d.features ?? 0;
      case 'status': return STATUS_ORDER.indexOf(d.status);
      case 'modified': return d.modified ?? '';
      case 'ingested_at': return d.ingested_at ?? '';
      case 'country': return d.country ?? '';
      case 'quality': { const q = qOf(d) ?? undefined; return issueCount(q) * 1e3 + (q?.status ? 1 : 0); }
      default: return (d.provider ?? d.graph_iri).toLowerCase();
    }
  };
  const out = [...list].sort((a, b) => (v(a) < v(b) ? -1 : v(a) > v(b) ? 1 : 0));
  return sortDesc ? out.reverse() : out;
}

function render() {
  if (!dlg || rowsEnv !== store.get().env) return;
  const removed = rows.filter((d) => d.status === 'removed').length;
  const n = needle.toLowerCase();
  const list = sorted(rows.filter((d) => (showRemoved || d.status !== 'removed') &&
    (!n || [d.provider, d.country, d.file_name, d.title, d.graph_iri].some((x) => x?.toLowerCase().includes(n)))));

  const th = (k: typeof sortKey, label: string, cls = '') => h('th', {
    class: cls, 'aria-sort': sortKey === k ? (sortDesc ? 'descending' : 'ascending') : 'none',
  }, h('button', { class: 'sort', 'aria-describedby': k === 'features' ? 'ds-counts' : undefined, onclick: () => { sortDesc = sortKey === k ? !sortDesc : k === 'features' || k === 'ingested_at' || k === 'modified'; sortKey = k; render(); } },
    label, sortKey === k ? (sortDesc ? ' ↓' : ' ↑') : ''));

  const active = new Set(store.get().graphs);
  const qa = qualityOn();
  const cols = qa ? 8 : 7;
  const body = list.flatMap((d) => [h('tr', { class: d.status === 'removed' ? 'removed' : '', 'data-graph': d.graph_iri },
    h('td', { class: 'c-im' }, h('div', {}, d.provider ?? '–'), h('small', { class: 'muted mono', title: d.graph_iri }, imCode(d.graph_iri))),
    h('td', { class: 'c-country' }, d.country ?? '–'),
    h('td', { class: 'file c-file' },
      h('div', { title: d.file_name ?? d.title ?? '' }, d.file_name ?? d.title ?? '–'),
      h('small', { class: 'muted' }, `Published ${when(d.modified, false)}`)),
    h('td', { class: 'c-status' },
      h('span', { class: `pill ${d.status}` }, STATUS_TEXT[d.status] ?? d.status),
      d.error ? h('div', { class: 'error small err', title: d.error }, d.error.split('\n')[0]) : null,
      d.held_since ? h('div', { class: 'small held', title: `ERA’s copy lost much of its triples, so it may be incomplete. The copy loaded before is shown. Held back since ${when(d.held_since)}.` },
        `Held back since ${when(d.held_since, false)}: ERA has ${fmt.format(d.held_triples ?? 0)} of ${fmt.format(d.triples ?? 0)} triples`) : null),
    h('td', { class: 'num c-features' }, fmt.format(d.features ?? 0), h('span', { class: 'c-label' }, ' features'),
      d.triples ? h('small', { class: 'muted' }, `${fmt.format(d.triples)} triples`) : null),
    qa ? qualityCell(d) : null,
    h('td', { class: 'c-processed' }, h('span', { class: 'c-label' }, 'Processed '), when(d.ingested_at)),
    h('td', { class: 'c-action' }, d.status === 'loaded' && d.features
      ? h('button', { class: 'btn small', onclick: () => showOnMap(d.graph_iri) }, active.has(d.graph_iri) ? 'Shown' : 'Show on map')
      : null)),
  qa && qaVersion !== 'compare' && openRules.has(d.graph_iri) ? rulesRow(d, cols) : null].filter((x): x is HTMLTableRowElement => x !== null));

  const filter = h('input', { type: 'search', class: 'facet-filter', placeholder: 'Filter by manager, country or file…', value: needle, 'aria-label': 'Filter datasets' });
  filter.addEventListener('input', () => { needle = filter.value; const pos = filter.selectionStart; render(); const f = dlg!.querySelector<HTMLInputElement>('.dlg-tools input'); f?.focus(); f?.setSelectionRange(pos, pos); });
  const rem = h('label', { class: 'toggle small' }, h('input', { type: 'checkbox', checked: showRemoved, onchange: () => { showRemoved = !showRemoved; render(); } }), ` Show removed (${removed})`);

  // Everything is made again: the focus goes back to the control that had it, or to Close.
  const controls = () => [...dlg!.querySelectorAll<HTMLElement>('button, a[href], input, select, summary')];
  const at = controls().indexOf(document.activeElement as HTMLElement);
  dlg.replaceChildren(head(), summary(rows),
    h('div', { class: 'dlg-tools' }, filter, removed ? rem : null),
    h('div', { class: 'dlg-scroll' }, h('table', { class: 'ds-table ds-list' },
      h('thead', {}, h('tr', {}, th('provider', 'Infrastructure manager'), th('country', 'Country'),
        h('th', {}, 'File'), th('status', 'Status'), th('features', 'Features', 'num'),
        qa ? th('quality', 'Data quality') : null, th('ingested_at', 'Processed'), h('th', {}, h('span', { class: 'sr-only' }, 'Map')))),
      h('tbody', {}, ...body))));
  if (!list.length) dlg.append(h('p', { class: 'muted small pad' }, 'No datasets match.'));
  if (dlg.open) (controls()[at] ?? controls()[0]).focus();
}

async function showOnMap(graph: string) {
  store.set({ graphs: [graph], sideTab: 'filters' });
  dlg?.close();
  try {
    const { bbox } = await api.extent(queryState(store.get(), false));
    if (bbox) fitBbox(bbox, 12);
  } catch { /* the filter still applies */ }
}

export function initDatasets() {
  store.subscribe((s, prev) => {
    if (changed(s, prev, 'env') && s.env) { openRules.clear(); rulesCache.clear(); qaVersion = ''; fetchRows(s.env).catch(() => undefined); } // labels for chips
    if (dlg?.open && changed(s, prev, 'meta')) render();
  });
}
