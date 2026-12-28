// Results list: POST /api/search, paged by 50.
import { api, isAbort, type SearchItem } from './api';
import { ZOOM_ICON, zoomToFeature } from './detail';
import { openExport, setResultTotal } from './export';
import { openGis } from './gis';
import { flyTo } from './map';
import { changed, debounce, fmt, h, PREPARING_TEXT, preparing, queryState, store, type AppState } from './state';

const PAGE = 50;
const list = document.getElementById('results') as HTMLOListElement;
const none = document.getElementById('results-none') as HTMLDivElement;
const said = document.getElementById('results-said') as HTMLParagraphElement;
const more = document.getElementById('results-more') as HTMLButtonElement;
const badge = document.getElementById('result-count') as HTMLSpanElement;
const unlocatedMsg = document.getElementById('results-unlocated') as HTMLParagraphElement;

const waitMsg = document.getElementById('results-wait') as HTMLParagraphElement;
const waitSaid = document.getElementById('results-wait-said') as HTMLParagraphElement;
const moreFailed = document.getElementById('results-more-failed') as HTMLParagraphElement;

let items: SearchItem[] = [];
let total = 0;
let unlocated = 0;
let ctl: AbortController | null = null;
/** The country and infrastructure manager by IRI, for the second line of a result. */
let places = new Map<string, string>();

/** A new search shows after this many ms that it is on its way, so a quick answer doesn't flicker. */
const PATIENCE = 300;
let waiting: ReturnType<typeof setTimeout> | undefined;
let overdue = false;

/** The list and its count belong to an earlier search from now on. A search that takes the place of
 *  another one keeps its time: the list is out of date since the first. */
function startWaiting() {
  if (overdue || waiting !== undefined) return;
  waiting = setTimeout(() => {
    overdue = true;
    waitMsg.textContent = waitSaid.textContent = preparing() ? PREPARING_TEXT : 'Searching…';
    waitMsg.hidden = false;
    more.disabled = true;
    setResultTotal(null);
    busy(true);
  }, PATIENCE);
}

/** `outcome`: for a screen reader that heard that it was searching, when `announce` has not said it. */
function stopWaiting(outcome: string) {
  clearTimeout(waiting);
  waiting = undefined;
  if (!overdue) return;
  overdue = false;
  waitMsg.hidden = true;
  waitSaid.textContent = outcome;
  busy(false);
}

function busy(on: boolean) {
  for (const el of [list, none, badge, unlocatedMsg]) el.setAttribute('aria-busy', String(on));
}

/** No answer to a new search: nothing of an earlier one stays. */
function failed(e: Error) {
  const wait = preparing();
  items = [];
  total = unlocated = 0;
  setResultTotal(null);
  badge.textContent = '';
  more.hidden = unlocatedMsg.hidden = true;
  none.replaceChildren();
  const text = wait ? PREPARING_TEXT : `Search failed: ${e.message}`;
  list.replaceChildren(h('li', { class: wait ? 'muted empty' : 'error' }, text));
  stopWaiting(text);
  waitSaid.textContent = text; // also when it failed before it said that it was searching
}

/** No answer for the next page: the list, its count and the button still belong to this search. */
function moreDidFail(e: Error) {
  const text = preparing() ? PREPARING_TEXT : `Loading more failed: ${e.message}`;
  moreFailed.textContent = waitSaid.textContent = text;
  moreFailed.hidden = false;
  more.disabled = false;
}

async function load(reset: boolean) {
  const s = store.get();
  if (!s.env || !s.meta) return;
  ctl?.abort();
  ctl = new AbortController();
  moreFailed.hidden = true;
  if (!overdue) waitSaid.textContent = ''; // so that the same failure is said again
  if (reset) startWaiting();
  else more.disabled = true;
  try {
    const r = await api.search(queryState(s), PAGE, reset ? 0 : items.length, ctl.signal);
    items = reset ? r.items : items.concat(r.items);
    total = r.total;
    setResultTotal(total);
    unlocated = r.unlocated ?? 0;
    if (reset) places = new Map();
    render(reset);
    more.disabled = false;
    const said = reset && announce(s.q.trim());
    stopWaiting(said ? '' : countText());
    void loadPlaces(s.env, r.items, ctl.signal);
  } catch (e) {
    if (!isAbort(e)) { console.error(e); (reset ? failed : moreDidFail)(e as Error); } // stopped: a newer search has the list now
  }
}

/** Comes after the names, which don't wait for it; without an answer a result just has its class. */
async function loadPlaces(env: string, page: SearchItem[], signal: AbortSignal) {
  if (!page.length) return;
  try {
    const { features } = await api.places(env, page.map((x) => x.iri), signal);
    for (const [iri, p] of Object.entries(features)) places.set(iri, [...p.country, ...p.infrastructureManager].join(' · '));
    for (const el of list.querySelectorAll<HTMLElement>('.result')) el.querySelector('small')!.textContent = secondLine(el.dataset.cls!, el.dataset.iri!);
  } catch (e) {
    if (!isAbort(e)) console.error(e);
  }
}
const secondLine = (cls: string, iri: string) =>
  [store.get().meta?.classes.find((c) => c.class === cls)?.label ?? cls, places.get(iri)].filter(Boolean).join(' · ');

const reload = debounce(() => load(true), 50);

function render(reset: boolean) {
  const s = store.get();
  const colors = new Map((s.meta?.classes ?? []).map((c) => [c.class, c]));
  badge.textContent = fmt.format(total);
  unlocatedMsg.hidden = !unlocated;
  unlocatedMsg.textContent = total === 1 && unlocated === 1
    ? 'This feature has no location in RINF, so it is listed here but not drawn on the map.'
    : unlocated === total
    ? `None of these ${fmt.format(total)} features has a location in RINF, so they are listed here but not drawn on the map.`
    : `${fmt.format(unlocated)} of these ${fmt.format(total)} features have no location in RINF and are not drawn on the map.`;
  const rows = items.map((it) => {
    const c = colors.get(it.class);
    const located = it.lon != null && it.lat != null;
    const zoomTitle = located ? 'Zoom to this feature' : 'This feature has no location on the map';
    const zoom = h('button', {
      class: 'icon-btn zoom-btn', title: zoomTitle, 'aria-label': located ? `Zoom to ${it.label || it.id}` : zoomTitle,
      disabled: !located, onclick: () => zoomToFeature(it.iri, [it.lon!, it.lat!]),
    });
    zoom.innerHTML = ZOOM_ICON;
    return h('li', { class: 'result-row' },
      h('button', {
        class: 'result' + (it.iri === s.selected ? ' selected' : ''), 'data-iri': it.iri, 'data-cls': it.class, title: it.iri,
        onclick: (ev: Event) => {
          const describe = (ev as MouseEvent).ctrlKey || (ev as MouseEvent).metaKey;
          store.set({ selected: it.iri, detailTab: describe ? 'describe' : 'properties' });
          if (located) flyTo(it.lon!, it.lat!); // after the detail panel opened, so the map has its final size
        },
      },
      h('span', { class: 'swatch', style: `background:${c?.color ?? '#888'}` }),
      h('span', { class: 'result-text' }, h('span', { class: 'lbl' }, it.label || it.id), h('small', {}, secondLine(it.class, it.iri)))),
      zoom);
  });
  none.replaceChildren(...(items.length ? [] : nothingFound(s)));
  list.replaceChildren(...rows);
  if (reset) list.parentElement!.scrollTop = 0;
  more.hidden = items.length >= total;
  more.textContent = `Load more (${fmt.format(total - items.length)} left)`;
}

/** Tells screen readers what a search found, once: the results can be in the tab that is not open. */
let saidFor = '';
let saidNone = false;
const countText = () => `${fmt.format(total)} result${total === 1 ? '' : 's'}`;
function announce(q: string): boolean {
  const news = q !== saidFor || (!total && !saidNone); // not on every move of the map
  saidNone = !total;
  if (!news) return false;
  saidFor = q;
  said.textContent = total ? `${countText()}${q ? ` for “${q}”` : ''}`
    : [...none.querySelectorAll('p')].map((p) => p.textContent).join(' ');
  return true;
}

/** What to try next when nothing matches: the search as RINF has the names, and what narrows it. */
function nothingFound(s: AppState): Node[] {
  const q = s.q.trim();
  const narrowed = s.classes.length || Object.keys(s.filters).length || s.graphs.length || s.limitToView;
  // A future or closed element is left out by default: one click looks for it there too.
  const hidden = s.validity !== 'all' && s.meta?.validity;
  const link = (text: string, patch: Partial<AppState>) =>
    h('p', {}, h('button', { class: 'link', type: 'button', onclick: () => store.set(patch) }, text));
  return [
    h('p', {}, q ? `Nothing matches “${q}”.` : 'No matching features.'),
    ...(q ? [h('p', {}, 'The search covers names as the infrastructure managers wrote them, in the local language, such as “Bruxelles-Midi”. It also covers line numbers and codes.')] : []),
    ...(narrowed ? [link(q ? 'Remove the filters and keep the search' : 'Remove the filters', { classes: [], filters: {}, graphs: [], limitToView: false })] : []),
    ...(hidden ? [link('Also look at what is not valid today', { validity: 'all' })] : []),
  ];
}

export function initResults() {
  more.addEventListener('click', () => { if (!overdue && waiting === undefined) void load(false); }); // not the next page of an old list
  document.getElementById('export-open')!.addEventListener('click', () => void openExport());
  document.getElementById('export-gis')!.addEventListener('click', openGis);
  store.subscribe((s, prev) => {
    if (changed(s, prev, 'meta', 'classes', 'filters', 'validity', 'graphs', 'q', 'limitToView') || (s.limitToView && changed(s, prev, 'bbox'))) {
      reload();
    }
    else if (changed(s, prev, 'selected')) {
      for (const b of list.querySelectorAll<HTMLButtonElement>('.result')) b.classList.toggle('selected', b.dataset.iri === s.selected);
    }
  });
}
