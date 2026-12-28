import './style.css';
import { api, type Env } from './api';
import { openAbout } from './about';
import { openHelp } from './help';
import { initWhatsNew } from './whats-new';
import { initCompat } from './compat';
import { initDatasets, openDatasets } from './datasets';
import { initDetail } from './detail';
import { initExtraLayers } from './extra-layers';
import { initProfile } from './profile';
import { initFacets } from './facets';
import { fitBbox, initMap, jumpToView, resizeMap } from './map';
import { initResults } from './results';
import { initThematic } from './thematic';
import { initViews } from './views';
import { maybeOpenTour } from './tour';
import { setTheme, themePref, type ThemePref } from './theme';
import { changed, debounce, h, isFilterEmpty, preparing, PREPARING_TEXT, queryState, store, type AppState, type SideTab } from './state';
import { markTab, tabKeys } from './tabs';
import { buildHash, currentLink, dropUnknown, fromUrl, parseHash, URL_DEFAULTS, writeUrl } from './url';

/** Facet key of the data quality layer's findings (worker/atlas/quality.py FACET). */
const QA_FACET = 'quality';

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const envSelect = $<HTMLSelectElement>('env-select');
const qInput = $<HTMLInputElement>('q');
const statusEl = $<HTMLDivElement>('status');
const side = $<HTMLElement>('side');
const mapMsg = $<HTMLDivElement>('map-msg');

function showMsg(text: string, ms = 3500) {
  mapMsg.textContent = text;
  mapMsg.hidden = false;
  clearTimeout(msgTimer);
  msgTimer = setTimeout(restMsg, ms);
}
let msgTimer: ReturnType<typeof setTimeout> | undefined;
/** What the map says without a passing message: nothing, or that the data is not there yet. */
function restMsg() {
  mapMsg.textContent = preparing() ? PREPARING_TEXT : '';
  mapMsg.hidden = !preparing();
}

// ---------- share: copy the link to this view (or the native share sheet on phones) ----------
const toastEl = $<HTMLDivElement>('toast');
let toastTimer: ReturnType<typeof setTimeout> | undefined;
function toast(text: string, ms = 3200) {
  toastEl.textContent = text;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (toastEl.hidden = true), ms);
}

/** What the link carries besides the map and filters, for the confirmation. */
function linkExtras(s: AppState): string[] {
  const x: string[] = [];
  if (s.lens) x.push(`view “${s.meta?.views?.find((v) => v.key === s.lens)?.label ?? s.lens}”`);
  if (s.selected) x.push('the selected feature');
  if (s.colorBy) x.push('map colours');
  if (s.profileOpen && s.profile) x.push('the line profile');
  if (s.vehicle) x.push(`vehicle “${s.vehicle.name}”`);
  if (s.qa) x.push('data issues');
  return x;
}

async function share() {
  const s = store.get();
  const url = currentLink(s);
  const extras = linkExtras(s);
  // Phones and tablets: the system share sheet (mail, chat apps...); elsewhere the clipboard.
  if (navigator.share && matchMedia('(pointer: coarse)').matches) {
    try { await navigator.share({ title: document.title, url }); return; } catch (e) {
      if ((e as DOMException).name === 'AbortError') return;
    }
  }
  try {
    await navigator.clipboard.writeText(url);
    toast(`Link copied${extras.length ? `, with ${extras.join(', ')}` : ''}. It opens this view.`);
  } catch {
    window.prompt('Copy this link to share the view:', url);
  }
}

// ---------- top bar ----------
function initTopBar(envs: Env[]) {
  envSelect.replaceChildren(...envs.map((e) => h('option', { value: e.key, title: e.sparql }, e.label)));
  envSelect.value = store.get().env;
  envSelect.addEventListener('change', () => store.set({ env: envSelect.value, selected: null, meta: null, graphs: [], profile: null }));

  // Long enough for a typed word to settle: each change asks TripleTrail for the results and facets.
  // reads the field when it is due: a link opened in the meantime has put its own text there (onUrl)
  const setQ = debounce(() => store.set({ q: qInput.value }), 350);
  qInput.value = store.get().q;
  qInput.addEventListener('input', () => setQ());
  qInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') store.set({ q: qInput.value }); });

  statusEl.addEventListener('click', () => openDatasets());
  $('share-btn').addEventListener('click', share);
}

/** One button for every state, so that it keeps the focus and gets it back from the dialog. */
const statusBtn = h('button', { class: 'status-btn' });
function showStatus(title: string, ...content: Node[]) {
  statusBtn.title = title;
  statusBtn.replaceChildren(...content);
  if (!statusBtn.isConnected) statusEl.replaceChildren(statusBtn);
}

function renderStatus() {
  const m = store.get().meta;
  if (!m) {
    showStatus('Click to see every dataset and its status.',
      h('span', { class: 'dot' }), h('span', {}, store.get().env ? 'Datasets…' : 'Datasets (API not ready)'));
    return;
  }
  const d = m.datasets;
  const when = d.last_ingest ? new Date(d.last_ingest).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : 'never';
  const ok = d.loaded >= d.total;
  const failed = d.failed ? ` · ${d.failed} failed` : '';
  showStatus(`Last dataset processed ${when}. Click to see every dataset and its status.`,
    h('span', { class: `dot ${d.failed ? 'bad' : ok ? 'ok' : 'warn'}` }),
    h('span', {}, `${d.loaded}/${d.total} datasets processed${failed}`),
    h('span', { class: 'status-when' }, ` · ${when}`));
}

// ---------- theme switch: auto (follow the OS) -> light -> dark ----------
const THEME_ICONS: Record<ThemePref, string> = {
  auto: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M8 2a6 6 0 0 0 0 12z" fill="currentColor"/></svg>',
  light: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><circle cx="8" cy="8" r="3" fill="currentColor"/><path d="M8 1v2M8 13v2M1 8h2M13 8h2M3 3l1.4 1.4M11.6 11.6 13 13M3 13l1.4-1.4M11.6 4.4 13 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>',
  dark: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M13.5 10A6 6 0 0 1 6 2.5a6 6 0 1 0 7.5 7.5z" fill="currentColor"/></svg>',
};
const THEME_NEXT: Record<ThemePref, ThemePref> = { auto: 'light', light: 'dark', dark: 'auto' };
const THEME_TEXT: Record<ThemePref, string> = { auto: 'Theme: follows your system', light: 'Theme: light', dark: 'Theme: dark' };

function initTheme() {
  const btn = $<HTMLButtonElement>('theme-btn');
  const show = () => {
    const p = themePref();
    btn.innerHTML = THEME_ICONS[p];
    btn.title = `${THEME_TEXT[p]} (click for ${THEME_NEXT[p] === 'auto' ? 'system' : THEME_NEXT[p]})`;
    btn.setAttribute('aria-label', btn.title);
  };
  btn.addEventListener('click', () => { setTheme(THEME_NEXT[themePref()]); show(); });
  $('about-btn').addEventListener('click', openAbout);
  $('help-btn').addEventListener('click', openHelp);
  initWhatsNew();
  show();
}

// ---------- side panel tabs + mobile sheet ----------
function initSide() {
  const tabs = side.querySelectorAll<HTMLButtonElement>('.side-head .tab');
  const apply = () => {
    const t = store.get().sideTab;
    tabs.forEach((b) => markTab(b, b.dataset.tab === t));
    $('pane-filters').hidden = t !== 'filters';
    $('pane-results').hidden = t !== 'results';
  };
  tabs.forEach((b) => b.addEventListener('click', () => {
    store.set({ sideTab: b.dataset.tab as SideTab });
    side.classList.add('expanded');
  }));
  tabKeys(side.querySelector<HTMLElement>('.side-head .tabs')!);
  $('sheet-toggle').addEventListener('click', () => side.classList.toggle('expanded'));
  store.subscribe((s, prev) => { if (changed(s, prev, 'sideTab')) apply(); });
  apply();
  initSideResize();
}

// ---------- side panel width (desktop): drag its edge, arrow keys, double click resets ----------
const SIDE_W_KEY = 'rinf-atlas.side-w';
const SIDE_W_MIN = 260;

function initSideResize() {
  const root = document.documentElement;
  const max = () => Math.max(SIDE_W_MIN, Math.min(720, Math.round(window.innerWidth * 0.6)));
  const handle = h('div', { class: 'side-resize', role: 'separator', tabindex: '0', 'aria-orientation': 'vertical',
    'aria-label': 'Resize the side panel', title: 'Drag to resize the panel; double click for the default width' });
  side.append(handle);
  const width = () => side.getBoundingClientRect().width;
  const setWidth = (w: number | null, save = false) => {
    if (w == null) root.style.removeProperty('--side-w');
    else root.style.setProperty('--side-w', `${Math.round(Math.min(max(), Math.max(SIDE_W_MIN, w)))}px`);
    handle.setAttribute('aria-valuenow', String(Math.round(width())));
    requestAnimationFrame(resizeMap);
    if (!save) return;
    try {
      if (w == null) localStorage.removeItem(SIDE_W_KEY);
      else localStorage.setItem(SIDE_W_KEY, String(Math.round(width())));
    } catch { /* private mode: kept for this visit */ }
  };
  try {
    const saved = Number(localStorage.getItem(SIDE_W_KEY));
    if (saved) setWidth(saved);
  } catch { /* private mode */ }
  const values = () => {
    handle.setAttribute('aria-valuemin', String(SIDE_W_MIN));
    handle.setAttribute('aria-valuemax', String(max()));
    handle.setAttribute('aria-valuenow', String(Math.round(width())));
  };
  values();
  window.addEventListener('resize', values);
  handle.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    handle.setPointerCapture(e.pointerId);
    const left = side.getBoundingClientRect().left;
    document.body.classList.add('side-resizing');
    const move = (ev: PointerEvent) => setWidth(ev.clientX - left);
    const up = () => {
      handle.removeEventListener('pointermove', move);
      document.body.classList.remove('side-resizing');
      setWidth(width(), true);
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', up, { once: true });
    handle.addEventListener('pointercancel', up, { once: true });
  });
  handle.addEventListener('dblclick', () => setWidth(null, true));
  handle.addEventListener('keydown', (e) => {
    const step = e.shiftKey ? 64 : 16;
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      setWidth(width() + (e.key === 'ArrowRight' ? step : -step), true);
    } else if (e.key === 'Home' || e.key === 'Enter') { e.preventDefault(); setWidth(null, true); }
  });
}

// ---------- map tools ----------
function initMapTools() {
  // Panels under the map buttons start below them, also when the buttons wrap to a second row.
  const tools = document.querySelector<HTMLElement>('.map-tools');
  const wrap = document.querySelector<HTMLElement>('.map-wrap');
  if (tools && wrap && 'ResizeObserver' in window) {
    new ResizeObserver(() => wrap.style.setProperty('--map-tools-bottom', `${tools.offsetTop + tools.offsetHeight}px`)).observe(tools);
  }
  const orm = $<HTMLInputElement>('orm-toggle');
  orm.checked = store.get().orm;
  orm.addEventListener('change', () => store.set({ orm: orm.checked }));
  store.subscribe((s, prev) => { if (changed(s, prev, 'orm')) orm.checked = s.orm; });
  // Data quality highlight, offered once the backend reports that it validates datasets.
  const qa = $<HTMLInputElement>('qa-toggle');
  const qaTool = $('qa-tool'), qaLegend = $('qa-legend');
  const showQa = () => {
    const s = store.get();
    qaTool.hidden = !s.meta?.quality?.enabled;
    qa.checked = s.qa;
    qaLegend.hidden = qaTool.hidden || !s.qa;
  };
  qa.addEventListener('change', () => store.set({ qa: qa.checked }));
  store.subscribe((s, prev) => { if (changed(s, prev, 'qa', 'meta')) showQa(); });
  showQa();
  // Picking a data quality value in the filters also rings those features on the map
  // (only when the selection starts, so the layer can still be switched off).
  const qaFiltered = (s: AppState) => Object.entries(s.filters)
    .some(([k, v]) => (k === QA_FACET || k.endsWith(`/${QA_FACET}`)) && !isFilterEmpty(v));
  store.subscribe((s, prev) => {
    if (changed(s, prev, 'filters') && !s.qa && s.meta?.quality?.enabled && qaFiltered(s) && !qaFiltered(prev)) {
      queueMicrotask(() => store.set({ qa: true }));
    }
  });
  // Layers menu: a popover beside the layers button; closes on Escape or a click elsewhere.
  const layersBtn = $<HTMLButtonElement>('layers-btn'), layersMenu = $('layers-menu');
  const setLayersOpen = (open: boolean) => {
    layersMenu.hidden = !open;
    layersBtn.setAttribute('aria-expanded', String(open));
  };
  layersBtn.addEventListener('click', () => setLayersOpen(layersBtn.getAttribute('aria-expanded') !== 'true'));
  document.addEventListener('pointerdown', (e) => {
    if (!layersMenu.hidden && !$('map-ctrl-layers').contains(e.target as Node)) setLayersOpen(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !layersMenu.hidden) { setLayersOpen(false); layersBtn.focus(); }
  });
  // A dot on the button while an overlay is on, so it is not forgotten with the menu closed.
  const layersOn = () => layersBtn.classList.toggle('has-on', Boolean(store.get().orm || store.get().layers.length || (store.get().qa && !qaTool.hidden)));
  store.subscribe((s, prev) => { if (changed(s, prev, 'orm', 'layers', 'qa', 'meta')) layersOn(); });
  layersOn();
  // The deployer's own layers (config/layers.yaml), between OpenRailwayMap and Data issues.
  void initExtraLayers(qaTool);
  $('zoom-results').addEventListener('click', async () => {
    try {
      const { bbox } = await api.extent(queryState(store.get(), false));
      if (bbox) fitBbox(bbox); else showMsg('No results to zoom to.');
    } catch (e) { showMsg(`Extent failed: ${(e as Error).message}`); }
  });
}

async function loadMeta(env: string) {
  try {
    const meta = await api.meta(env);
    if (store.get().env !== env) return;
    const fix = dropUnknown(store.get(), meta);
    // Cleaning a link is no navigation: it must not leave the broken link behind as a history entry.
    if (Object.keys(fix).length) fromUrl(() => store.set({ meta, ...fix }), store.get.bind(store));
    else store.set({ meta });
    restMsg();
    if (preparing()) awaitCounts(env);
  } catch (e) {
    showStatus((e as Error).message, h('span', { class: 'dot bad' }), h('span', {}, 'Datasets (API unavailable)'));
    showMsg(`Could not load metadata: ${(e as Error).message}`, 8000);
  }
}

/** Asks for the meta again until it has the class counts. Setting it then reloads the map, the
 *  results and the filters, which can have failed until now. */
function awaitCounts(env: string, wait = 5000) {
  clearTimeout(countsTimer);
  countsTimer = setTimeout(async () => {
    if (store.get().env !== env) return;
    const meta = await api.meta(env).catch(() => null);
    if (store.get().env !== env) return;
    if (!meta || meta.classes.some((c) => c.count === null)) { awaitCounts(env, Math.min(wait * 1.5, 30000)); return; }
    store.set({ meta });
    restMsg();
  }, wait);
}
let countsTimer: ReturnType<typeof setTimeout> | undefined;

async function main() {
  // A link (any state in the hash) is self-contained: it also decides the vehicle check and the
  // line profile rows, which otherwise come from this browser's own settings.
  const fromLink = location.hash.length > 1;
  const startHash = location.hash;
  const fromHash = parseHash(startHash);
  store.set({ ...fromHash, env: '' });
  initMap($('map'));
  initFacets();
  initViews();
  initThematic(document.querySelector('.map-wrap') as HTMLElement);
  initResults();
  initDetail();
  initCompat(fromLink);
  initProfile(fromLink);
  initDatasets();
  initSide();
  initMapTools();
  initTheme();

  let envs: Env[] = [];
  try {
    envs = await api.envs();
    if (!envs.length) showMsg('The API lists no environments: check ATLAS_ENVS in .env (prod, uat).', 15000);
    // An api of another version than the web app: nothing on the page can work.
    const bare = envs.find((e) => !e.tripletrail);
    if (bare) {
      envs = [];
      showMsg(`The API names no TripleTrail address for ${bare.label}: run the web app and the API in the same version.`, 15000);
    }
  } catch (e) { showMsg(`API unavailable: ${(e as Error).message}`, 10000); }
  const env = envs.find((e) => e.key === fromHash.env) ?? envs.find((e) => e.default) ?? envs[0];
  initTopBar(envs);
  renderStatus();

  const persist = debounce(() => writeUrl(store.get()), 150);
  store.subscribe((s, prev) => {
    persist();
    if (changed(s, prev, 'env') && s.env) { envSelect.value = s.env; renderStatus(); loadMeta(s.env); }
    if (changed(s, prev, 'meta')) renderStatus();
    if (changed(s, prev, 'q') && document.activeElement !== qInput) qInput.value = s.q;
  });
  if (env) store.set({ env: env.key, selected: fromHash.selected ?? null });

  // Back / Forward between entries, or a link pasted over the current one: show that state.
  const onUrl = () => {
    if (location.hash === buildHash(store.get())) return; // already showing it (popstate and hashchange both fire)
    const cur = store.get();
    const link = parseHash(location.hash);
    const next = { ...cur, ...URL_DEFAULTS, ...link };
    if (!envs.some((e) => e.key === next.env)) next.env = cur.env;
    if (next.env !== cur.env) next.meta = null; // loadMeta drops what is unknown then
    else if (next.meta) Object.assign(next, dropUnknown(next, next.meta));
    qInput.value = next.q; // also while the user types there: a link wins from text still waiting (setQ)
    fromUrl(() => store.set(next), store.get.bind(store));
    persist(); // also when nothing changed: the address bar may still name what was dropped
    if (link.view) jumpToView(link.view);
  };
  window.addEventListener('popstate', onUrl);
  window.addEventListener('hashchange', onUrl);
  if (location.hash !== startHash) onUrl(); // a link opened while the environments were loading
  maybeOpenTour();
}

main();
