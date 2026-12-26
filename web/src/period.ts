// The validity period of an element, in words. RINF puts it at the end of the element's label;
// the app shows the name and the period apart (rinf-atlas#272, #297).
import type { Period } from './api';

/** RINF has no way to leave the end open, so data has 2078-12-31, 2099-12-31 or 2382-01-01. */
const NO_END_YEARS = 40;
const isOpen = (until: string) => Number(until.slice(0, 4)) >= new Date().getFullYear() + NO_END_YEARS;

/** "From 2027-01-01", "Until 2025-06-30", "2020-01-01 to 2025-06-30", "From 2020-01-01, no end date". */
export function periodText(p: Period): string {
  if (p.until && isOpen(p.until)) return p.from ? `From ${p.from}, no end date` : 'No end date';
  return p.from && p.until ? `${p.from} to ${p.until}` : p.from ? `From ${p.from}` : `Until ${p.until}`;
}

/** The names of elements that are shown together: a name that several of them have gets the period too. */
export function namesApart(all: { iri: string | null; label: string | null; period?: Period | null }[]): Map<string, string> {
  const iris = new Map<string, Set<string>>();
  for (const x of all) if (x.iri && x.label) iris.set(x.label, (iris.get(x.label) ?? new Set()).add(x.iri));
  return new Map(all.flatMap((x) => (x.iri && x.label
    ? [[x.iri, iris.get(x.label)!.size > 1 && x.period ? `${x.label} (${periodText(x.period)})` : x.label] as [string, string]] : [])));
}
