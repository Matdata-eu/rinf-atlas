// "Open in RINF Routing" (rinf-atlas#211): the checked vehicle, or train, as a link to RINF
// Routing's network view. The train is written as RINF Routing reads it (its docs/urls.md, "The
// train"): compact JSON, raw deflate, a version byte, base64url, in the fragment, so it never
// reaches a server. Values keep their rule keys (both apps read the same rules.ttl); the option
// IRIs Atlas holds under its own namespace go back to the rules' IRIs.
import type { VehicleValues } from './api';
import type { TrainProfile, VehicleProfile } from './vehicles';

const ATLAS = 'https://rinf-atlas.matdata.eu/ns#';
const RR = 'http://w3id.org/rinf-routing/ns#';
const SCL = 'http://data.europa.eu/949/concepts/safe-consist-length/';
/** Atlas values of before the shared rules that the rules spell otherwise (compatibility-overlay.ttl). */
const ALIAS: Record<string, string> = {
  [`${ATLAS}SafeConsistLengthNone`]: `${SCL}00`,
  [`${ATLAS}SafeConsistLengthSil2`]: `${SCL}02`,
  [`${ATLAS}SafeConsistLengthSil4`]: `${SCL}04`,
};

/** RINF Routing's version byte of a one-train link value, and the longest value it reads. */
export const TRAIN_LINK_VERSION = 1;
export const MAX_TRAIN_CHARS = 6000;

type Value = string | number | boolean | string[] | number[];
export interface Packed {
  v: { l: string; e?: string; x?: Record<string, Value> }[];
  g: { v: number; n?: number; r?: string[] }[];
}

const ROLES: Record<string, string> = { leading: 'leading_cab', pantograph: 'pantograph_raised' };

/** An Atlas option IRI as the rules write it. */
const rulesIri = (x: string) => ALIAS[x] ?? (x.startsWith(ATLAS) ? RR + x.slice(ATLAS.length) : x);

/** A profile's values as RINF Routing's Vehicle.values: one true/false as a boolean, lists of IRIs
 *  or strings as lists; a list mixing true and false says nothing and is left out. */
export function routingValues(values: VehicleValues): Record<string, Value> {
  const out: Record<string, Value> = {};
  for (const [k, v] of Object.entries(values)) {
    if (typeof v === 'number') { if (Number.isFinite(v)) out[k] = v; continue; }
    if (!Array.isArray(v) || !v.length) continue;
    if (v.every((x) => typeof x === 'boolean')) {
      if (new Set(v).size === 1) out[k] = v[0] as boolean;
      continue;
    }
    const xs = v.filter((x): x is string => typeof x === 'string').map(rulesIri);
    if (xs.length) out[k] = [...new Set(xs)];
  }
  return out;
}

/** The ERATV type id of a profile loaded from ERATV: its own, else the first line of its note
 *  ("ERATV 11-123-…, configuration …"), as profiles saved before the field have it. */
export function eratvId(p: VehicleProfile): string | undefined {
  if (p.eratv) return p.eratv;
  return /^ERATV ([0-9A-Za-z][0-9A-Za-z-]{2,38})(?=[,\s]|$)/.exec(p.note ?? '')?.[1];
}

/** A vehicle, or a train of vehicle profiles, in RINF Routing's packed form. */
export function packTrain(what: { profile: VehicleProfile } | { train: TrainProfile; profiles: VehicleProfile[] }, eratv = true): Packed | null {
  const vehicle = (p: VehicleProfile) => {
    const x = routingValues(p.values);
    const e = eratv ? eratvId(p) : undefined;
    return { l: p.name || 'Vehicle', ...(e ? { e } : {}), ...(Object.keys(x).length ? { x } : {}) };
  };
  if ('profile' in what) return { v: [vehicle(what.profile)], g: [{ v: 0 }] };
  const used = [...new Set(what.train.groups.map((g) => g.profile))].filter((id) => what.profiles.some((p) => p.id === id));
  if (!used.length) return null;
  const v = used.map((id) => vehicle(what.profiles.find((p) => p.id === id)!));
  const g = what.train.groups.filter((gr) => used.includes(gr.profile)).map((gr) => {
    const r = gr.roles.map((x) => ROLES[x]).filter(Boolean);
    return { v: used.indexOf(gr.profile), ...(gr.count && gr.count !== 1 ? { n: gr.count } : {}), ...(r.length ? { r } : {}) };
  });
  // RINF Routing keeps whole-train values on the train; Atlas enters them on the train too
  const x = routingValues(what.train.values ?? {});
  if (Object.keys(x).length) for (const veh of v) veh.x = { ...(veh.x ?? {}), ...x };
  return { v, g };
}

const b64url = (bytes: Uint8Array) => {
  let s = '';
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
};

async function deflate(text: string): Promise<Uint8Array> {
  const stream = new Blob([new TextEncoder().encode(text)]).stream().pipeThrough(new CompressionStream('deflate-raw'));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

/** The `train` link value of a packed train; empty when it is longer than RINF Routing reads. */
export async function encodePacked(p: Packed): Promise<string> {
  const z = await deflate(JSON.stringify(p));
  const out = new Uint8Array(z.length + 1);
  out[0] = TRAIN_LINK_VERSION;
  out.set(z, 1);
  const s = b64url(out);
  return s.length <= MAX_TRAIN_CHARS ? s : '';
}

/** A value in RINF Routing's fragment: percent-encoded except `/ : , ; @ ! ( )`, a space as `+`. */
const enc = (s: string) => encodeURIComponent(s).replace(/%2F/gi, '/').replace(/%3A/gi, ':').replace(/%2C/gi, ',')
  .replace(/%3B/gi, ';').replace(/%40/gi, '@').replace(/%21/gi, '!').replace(/%28/gi, '(').replace(/%29/gi, ')').replace(/%20/g, '+');

/**
 * The link to RINF Routing's network view with this vehicle or train, on the same environment;
 * null without a base URL. Too long with ERATV ids, they are left out; still too long, the link
 * names the train only (RINF Routing then uses a train of that name, as it does for its own links).
 */
export async function routingLink(base: string | null | undefined, env: string, label: string,
  what: Parameters<typeof packTrain>[0]): Promise<string | null> {
  if (!base || !/^https?:\/\//i.test(base)) return null;
  let train = '';
  for (const eratv of [true, false]) {
    const p = packTrain(what, eratv);
    if (!p) break;
    train = await encodePacked(p);
    if (train) break;
  }
  const keys = [`screen=network`, `env=${enc(env)}`, `trn=${enc(label)}`, ...(train ? [`train=${train}`] : [])];
  return `${base.replace(/[#?].*$/, '').replace(/\/*$/, '/')}#${keys.join('&')}`;
}
