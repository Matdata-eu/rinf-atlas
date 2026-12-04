// The map's data tiles go through this queue (a MapLibre protocol) instead of straight to
// TripleTrail, so that one search or filter cannot start a burst of expensive tiles (#150):
//
// - At most a few tiles are in flight at once, fewer while a search text filters them
//   (TripleTrail runs the text search once per tile).
// - One fetch per tile URL: a request for a URL that is already queued or loading waits for that
//   fetch instead of starting a second one.
// - When the tile URL changes (a new search, filter or colour), the tiles of the old URL that are
//   still queued or loading are redirected: their fetch is aborted, the same tile is asked with
//   the current URL, and that answer goes to whoever waited for the old one. MapLibre on its own
//   may let a loading tile finish with the old URL and then only re-parse that data (its
//   reloadPromise, then reloadTile in the worker, which does not fetch), and in other cases asks
//   the tile again with the new URL at once: both end up with one fetch of the new URL.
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

type ZXY = [string, string, string];
type Answer = maplibregl.GetResourceResponse<ArrayBuffer>;

interface Waiter { resolve: (r: Answer) => void; reject: (e: unknown) => void }

interface Job {
  zxy: ZXY;
  url: string;
  template: string;
  headers?: Record<string, string>;
  ctl: AbortController; // the current fetch: replaced when the job is redirected
  waiters: Set<Waiter>;
}

/** The current tile URL with {z}/{x}/{y}, as the map's source has it. */
let current = '';
/** Queued or loading jobs by the URL they fetch. */
const jobs = new Map<string, Job>();
const queued: Job[] = [];
const running = new Set<Job>();

const TILE = /\/(\d+)\/(\d+)\/(\d+)(\.mvt)?(?=\?|$)/;
/** `…/tiles/all/3/4/2.mvt?…` -> `…/tiles/all/{z}/{x}/{y}.mvt?…`: what tells tiles of one URL apart from another's. */
const templateOf = (url: string) => url.replace(TILE, '/{z}/{x}/{y}$4');
const fill = (template: string, [z, x, y]: ZXY) => template.replace('{z}', z).replace('{x}', x).replace('{y}', y);
const limit = () => (/[?&]q=/.test(current) ? MAX_PARALLEL_SEARCH : MAX_PARALLEL);

/** Take a job out of the queue (its fetch aborted); its waiters are the caller's. */
function remove(job: Job) {
  job.ctl.abort();
  running.delete(job);
  const i = queued.indexOf(job);
  if (i >= 0) queued.splice(i, 1);
  if (jobs.get(job.url) === job) jobs.delete(job.url);
}

function settle(job: Job, fn: (w: Waiter, first: boolean) => void) {
  remove(job);
  let first = true;
  for (const w of job.waiters) { fn(w, first); first = false; }
  job.waiters.clear();
  pump();
}

/** Ask a tile of an old URL with the current one instead: a running one goes first in the queue,
 *  and when the current URL is already asked, its waiters join that job. */
function redirect(job: Job) {
  const url = fill(current, job.zxy);
  const other = jobs.get(url);
  if (other) {
    for (const w of job.waiters) other.waiters.add(w);
    job.waiters.clear();
    remove(job);
    return;
  }
  const wasRunning = running.has(job);
  remove(job);
  job.ctl = new AbortController();
  job.template = current;
  job.url = url;
  jobs.set(url, job);
  if (wasRunning) queued.unshift(job);
  else queued.push(job);
}

function pump() {
  while (queued.length && running.size < limit()) {
    const job = queued.shift()!;
    running.add(job);
    void run(job, job.ctl);
  }
}

async function run(job: Job, ctl: AbortController) {
  // an attempt the job has moved on from (redirected, or no one waits any more) settles nothing
  const stale = () => job.ctl !== ctl || ctl.signal.aborted;
  try {
    const res = await fetch(job.url, { headers: job.headers, signal: ctl.signal });
    if (stale()) return;
    if (!res.ok) {
      const err = Object.assign(new Error(`${res.status} ${res.statusText}`), { status: res.status, url: job.url });
      settle(job, (w) => w.reject(err));
      return;
    }
    const data = await res.arrayBuffer();
    if (stale()) return;
    const meta = {
      cacheControl: res.headers.get('cache-control'),
      expires: res.headers.get('expires'),
      etag: res.headers.get('etag') ?? undefined,
    };
    // each waiter gets its own copy: MapLibre hands the buffer over to a worker
    settle(job, (w, first) => w.resolve({ ...meta, data: first ? data : data.slice(0) }));
  } catch (e) {
    if (stale()) return;
    settle(job, (w) => w.reject(e));
  }
}

let registered = false;

/** The URL to give the map's source for `url` (a TripleTrail tile URL with {z}/{x}/{y}); the
 *  tiles still queued or loading for an earlier URL are asked with this one instead. */
export function queuedTiles(url: string): string {
  if (!registered) {
    registered = true;
    maplibregl.addProtocol(PROTOCOL, (params, abort) => new Promise((resolve, reject) => {
      const asked = params.url.slice(PREFIX.length);
      const m = asked.match(TILE);
      if (!m) { reject(new Error(`not a tile URL: ${asked}`)); return; }
      const zxy: ZXY = [m[1], m[2], m[3]];
      // always the current URL: MapLibre works the URL out before it asks, so it can be an old one
      const u = fill(current, zxy);
      const waiter: Waiter = { resolve, reject };
      let job = jobs.get(u);
      if (!job) {
        job = { zxy, url: u, template: current, headers: params.headers as Record<string, string> | undefined,
          ctl: new AbortController(), waiters: new Set() };
        jobs.set(u, job);
        queued.push(job);
      }
      job.waiters.add(waiter);
      abort.signal.addEventListener('abort', () => {
        // the job may have been redirected or merged since: find the one this waiter is in
        const j = [...jobs.values()].find((x) => x.waiters.has(waiter));
        if (!j) return;
        j.waiters.delete(waiter);
        if (!j.waiters.size) { remove(j); pump(); }
        reject(new DOMException('Tile no longer needed', 'AbortError'));
      }, { once: true });
      pump();
    }));
  }
  current = templateOf(url);
  for (const job of [...running, ...queued]) if (job.template !== current) redirect(job);
  pump();
  return PREFIX + url;
}
