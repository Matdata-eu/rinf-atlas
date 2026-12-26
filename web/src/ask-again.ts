// Asks again by itself for a requirement check that TripleTrail could not compute (docs decision 0004): after new
// data it makes its indexes first, and has the answer some minutes later.
const EVERY = 30_000;
const TRIES = 30; // about 15 minutes, not counting the time in which the tab is hidden

interface Job { again: () => Promise<void>; left: number }
const jobs = new Map<string, Job>();
let timer: ReturnType<typeof setTimeout> | undefined;
let asking = false;

/** To call when the answer is missing: `again` asks once more in half a minute, and calls this again when it is
 *  still missing. False when it was asked often enough. */
export function askAgain(what: string, again: () => Promise<void>): boolean {
  const left = jobs.get(what)?.left ?? TRIES;
  jobs.set(what, { again, left });
  schedule();
  return left > 0;
}

/** The answer is there, or nobody waits for it any more. */
export function stopAsking(what: string) {
  jobs.delete(what);
  if (!waiting()) { clearTimeout(timer); timer = undefined; }
}

const waiting = () => [...jobs.values()].some((j) => j.left > 0);

function schedule() {
  if (timer === undefined && !asking && waiting()) timer = setTimeout(tick, EVERY);
}

/** One request at a time, also when the map and the table both wait for an answer. */
async function tick() {
  timer = undefined;
  if (document.hidden) return; // goes on when the tab is shown again
  asking = true;
  for (const [what, job] of [...jobs]) {
    if (jobs.get(what) !== job || job.left <= 0) continue;
    job.left--;
    await job.again();
  }
  asking = false;
  schedule();
}

document.addEventListener('visibilitychange', () => {
  if (!document.hidden && timer === undefined && !asking && waiting()) void tick();
});
