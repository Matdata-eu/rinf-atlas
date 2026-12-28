// "Open in GIS": copies the URL of TripleTrail's OGC API - Features, and shows the other URLs
// a desktop GIS (QGIS, ArcGIS Pro) can use for the current classes and filters.
import { api, type QueryState } from './api';
import { h, isFilterEmpty, queryState, store } from './state';

let dlg: HTMLDialogElement | null = null;
let body: HTMLDivElement | null = null;

function copy(text: string, btn: HTMLButtonElement) {
  const done = () => { btn.textContent = 'Copied'; setTimeout(() => { btn.textContent = 'Copy'; }, 1500); };
  navigator.clipboard?.writeText(text).then(done, () => { /* the URL is selectable in the dialog */ });
}

function urlRow(label: string, url: string, hint: string, autoCopy = false) {
  const input = h('input', { type: 'text', readonly: true, value: url, class: 'gis-url', 'aria-label': label,
    onfocus: (e: Event) => (e.target as HTMLInputElement).select() });
  const btn = h('button', { class: 'btn btn-small', type: 'button' }, 'Copy');
  btn.addEventListener('click', () => copy(url, btn));
  if (autoCopy) copy(url, btn);
  return h('div', { class: 'gis-row' },
    h('label', {}, label), h('div', { class: 'gis-input' }, input, btn), h('p', { class: 'muted small' }, hint));
}

export function openGis() {
  const s = store.get();
  if (!s.env) return;
  const st = queryState(s);
  st.filters = Object.fromEntries(Object.entries(st.filters).filter(([, v]) => !isFilterEmpty(v)));
  if (!dlg) {
    dlg = h('dialog', { class: 'datasets-dialog about-dialog gis-dialog', 'aria-label': 'Open in GIS' });
    body = h('div', { class: 'about-body' });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg!.close(); });
    dlg.append(
      h('div', { class: 'dlg-head' },
        h('h2', {}, 'Open in GIS'),
        h('button', { class: 'icon-btn', 'aria-label': 'Close', onclick: () => dlg?.close() }, '×')),
      body);
    document.body.append(dlg);
  }
  body!.replaceChildren(h('p', { class: 'muted' }, 'Preparing the links…'));
  dlg.showModal();
  void api.ttGis(st).then((g) => fillTT(st, g)).catch(() => body!.replaceChildren(h('p', {}, 'The links could not be made.')));
}

/** 2.0: TripleTrail's OGC API and style (tt.ts gisUrls). */
function fillTT(st: QueryState, g: Awaited<ReturnType<typeof api.ttGis>>) {
  const filtered = Object.keys(st.filters).length > 0 || !!st.q || !!st.graphs?.length
    || (st.validity !== 'all' && !!store.get().meta?.validity);
  const kept = [filtered && (g.items ? 'its filters' : 'the filters'), st.bbox && 'the map view'].filter(Boolean).join(' and ');
  const rows: HTMLElement[] = [
    h('p', {}, 'Load Atlas layers straight into QGIS, ArcGIS Pro or GDAL. ',
      !kept ? 'Nothing is filtered, so this is the whole index.'
        : `${g.items ? `The GeoJSON link of the class keeps ${kept}` : `Select one class to get its GeoJSON with ${kept}`}; `
          + `the OGC API connection has every class unfiltered.${st.bbox ? ' The vector tiles do not keep the map view.' : ''}`),
    urlRow('OGC API – Features', g.ogc,
      'QGIS: Layer › Add Layer › Add WFS / OGC API – Features Layer › New, paste as URL, Connect. '
      + 'ArcGIS Pro: Insert › Connections › Server › New OGC API Server. One layer per class.', !g.items),
  ];
  if (g.items) {
    rows.push(urlRow('GeoJSON of this class', g.items,
      `Paged GeoJSON (add ${g.items.includes('?') ? '&' : '?'}limit=1000; follow the "next" links).${/[?&]filter=/.test(g.items) ? ' The filters are a CQL2 filter.' : ''} Opens in any tool that reads GeoJSON.`, true));
  }
  if (g.dropped.length) {
    rows.push(h('p', { class: 'muted small' }, `Not in the OGC API links: ${g.dropped.join(', ')}. The vector tiles below keep them.`));
  }
  rows.push(
    urlRow('Vector tiles', api.tilesUrl(st),
      'QGIS: Layer › Add Layer › Add Vector Tile Layer › New Generic Connection, paste as URL, max zoom 16. Keeps the classes, filters, search and datasets.'),
    urlRow('Vector tile style', g.style,
      'Optional Style URL for that connection: every class in TripleTrail\'s colours.'),
  );
  body!.replaceChildren(...rows);
}
