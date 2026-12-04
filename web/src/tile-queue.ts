// The map's data tiles go through this queue (a MapLibre protocol) instead of straight to
// TripleTrail, so that one search or filter cannot start a burst of expensive tiles (#150):
//
// - At most a few tiles are in flight at once, fewer while a search text filters them
//   (TripleTrail runs the text search once per tile).
// - When the tile URL changes (a new search, filter or colour), the tiles of the old URL that are
//   still queued or loading are dropped: an empty answer at once, their fetch aborted. MapLibre on
//   its own lets a loading tile finish with the old URL and only then asks the new one
//   (VectorTileSource.loadTile's reloadPromise), so every state the user passed through ran in full.
//
// The requests that leave the browser are the same URLs as before; only the map's source says
// `atlas-tiles://` in front of them.
import * as maplibregl from 'maplibre-gl';

const PROTOCOL = 'atlas-tiles';
const PREFIX = `${PROTOCOL}://`;
/** Tiles in flight at once: as many as a browser opens to one host over HTTP/1.1. */
const MAX_PARALLEL = 6;
/** ... and while a search text filters the tiles, each of which runs the search again. */
const MAX_PARALLEL_SEARCH = 3;

interface Job {
  url: string;
  template: string;
  headers?: Record<string, string>;
  ctl: AbortController; // our fetch: aborted when MapLibre drops the tile or the URL changes
  resolve: (r: maplibregl.GetResourceResponse<ArrayBuffer>) => void;
  reject: (e: unknown) => void;
  done: boolean;
}

let current = '';
const queued: Job[] = [];
const running = new Set<Job>();

/** `…/tiles/all/3/4/2.mvt?…` -> `…/tiles/all/{z}/{x}/{y}.mvt?…`: what tells tiles of one URL apart from another's. */
const templateOf = (url: string) => url.replace(/\/\d+\/\d+\/\d+(\.mvt)?(?=\?|$)/, '/{z}/{x}/{y}$1');
const limit = () => (/[?&]q=/.test(current) ? MAX_PARALLEL_SEARCH : MAX_PARALLEL);
const empty = (): maplibregl.GetResourceResponse<ArrayBuffer> => ({ data: new ArrayBuffer(0) });

function finish(job: Job, fn: () => void) {
  if (job.done) return;
  job.done = true;
  running.delete(job);
  const i = queued.indexOf(job);
  if (i >= 0) queued.splice(i, 1);
  fn();
  pump();
}

/** Answers a tile of an old URL with an empty tile: MapLibre then asks the tile again with the
 *  current URL (rejecting it instead would leave a tile that was reloading stuck). */
function drop(job: Job) {
  job.ctl.abort();
  finish(job, () => job.resolve(empty()));
}

function pump() {
  while (queued.length && running.size < limit()) {
    const job = queued.shift()!;
    running.add(job);
    void run(job);
  }
}

async function run(job: Job) {
  try {
    const res = await fetch(job.url, { headers: job.headers, signal: job.ctl.signal });
    if (!res.ok) {
      const err = Object.assign(new Error(`${res.status} ${res.statusText}`), { status: res.status, url: job.url });
      finish(job, () => job.reject(err));
      return;
    }
    const data = await res.arrayBuffer();
    finish(job, () => job.resolve({
      data,
      cacheControl: res.headers.get('cache-control'),
      expires: res.headers.get('expires'),
      etag: res.headers.get('etag') ?? undefined,
    }));
  } catch (e) {
    // Aborted here because the URL changed: drop() has already answered.
    finish(job, () => job.reject(e));
  }
}

let registered = false;

/** The URL to give the map's source for `url` (a TripleTrail tile URL with {z}/{x}/{y}); the
 *  tiles of every URL handed out before are dropped. */
export function queuedTiles(url: string): string {
  if (!registered) {
    registered = true;
    maplibregl.addProtocol(PROTOCOL, (params, abort) => new Promise((resolve, reject) => {
      const url = params.url.slice(PREFIX.length);
      const template = templateOf(url);
      if (template !== current) { resolve(empty()); return; }
      const job: Job = { url, template, headers: params.headers as Record<string, string> | undefined,
        ctl: new AbortController(), resolve, reject, done: false };
      abort.signal.addEventListener('abort', () => {
        job.ctl.abort();
        finish(job, () => reject(new DOMException('Tile no longer needed', 'AbortError')));
      }, { once: true });
      queued.push(job);
      pump();
    }));
  }
  current = templateOf(url);
  for (const job of [...queued, ...running]) if (job.template !== current) drop(job);
  pump(); // the limit may have gone up (search text cleared)
  return PREFIX + url;
}
