// Typed client for the RINF Atlas HTTP API (docs/api.md).
import * as tt from './tt';

export interface Env {
  key: string; label: string; sparql: string; default: boolean;
  /** "Full describe" link template with {iri} and {env} placeholders; null = no link. */
  describe_url?: string | null;
  /** TripleTrail's map API for this environment (tt.ts: facets, search, tiles and the legend). */
  tripletrail: string;
  /** RINF Routing's base URL, for "Open in RINF Routing" from the vehicle check (#211); null = no link. */
  routing_url?: string | null;
}

export interface ClassMeta {
  class: string;
  class_iri: string;
  label: string;
  color: string;
  geometry: string;
  /** Below this map zoom the tiles leave the class out (the list and search still have it). */
  min_zoom: number;
  /** Draw order among the features drawn alike (points, lines, areas): higher on top (atlas:drawOrder). */
  draw_order?: number | null;
  /** null: not known yet, while TripleTrail makes its indexes after a start (`preparing`). */
  count: number | null;
}

export type FacetKind = 'terms' | 'range' | 'boolean';

export interface FacetMeta {
  key: string;
  class: string; // '*' = applies to every class
  label: string;
  kind: FacetKind;
  datatype: string;
  position: number;
  /** QUDT unit code for range facets, e.g. KiloM, MilliM, KiloM-PER-HR. */
  unit?: string | null;
  /** Suggested in the map's "Colour by" picker, lower first (atlas:colorBy in the shapes). */
  color_by?: number | null;
  /** A section of line takes the lowest value of its tracks; without it, the highest (atlas:rollUp). */
  roll_up?: 'lowest';
  /** Numbers that say nothing (atlas:unknownValue, a radius of 0): these elements count as without a value. */
  unknown_values?: number[];
  /** UI only: shown among the open view's parameters (open: unfolded at first). */
  view?: boolean;
  open?: boolean;
}

/** The SHACL shapes a validation used: ERA's mirrored shapes graph, or a pinned GitLab tag. */
export interface ShapesSource {
  kind: 'graph' | 'tag';
  graph: string;
  /** e.g. "era-ontology v3.3.4 (era-shacl/ERA-RINF-shapes.ttl)" or "ERA's shapes graph (version 3.3.4)". */
  label: string;
  url?: string;
  tag?: string;
  repo?: string;
  file?: string;
  /** owl:versionInfo found in the shapes. */
  version?: string;
  modified?: string;
}

/** Why a dataset was not validated. */
export type QualityReason = 'too_large' | 'no_shapes' | null;

export interface QualityMeta {
  /** The worker validates datasets against ERA's SHACL shapes (and the `quality` facet exists). */
  enabled: boolean;
  validated: number;
  violations: number;
  warnings: number;
  infos: number;
  checked_at: string | null;
  shapes_graph: string | null;
  shapes_loaded_at: string | null;
  /** The shapes the environment validates with now, and why they could not be loaded (if so). */
  shapes?: ShapesSource | null;
  shapes_error?: string | null;
  /** Datasets above this many triples are not validated. */
  max_triples?: number | null;
  /** Datasets skipped because they are above max_triples. */
  too_large?: number;
  /** Datasets whose report leaves results out; null = not known now. */
  incomplete?: string[] | null;
  /** A shacl-report instance to explore downloaded reports with (null = no link). */
  shacl_report_url: string | null;
  /** Versions of ERA's shapes the datasets are also checked against (rinf-atlas#262). */
  versions?: QualityVersion[];
}

/** One version of ERA's shapes the Datasets window can show the data quality under. */
export interface QualityVersion {
  /** The tag of ERA's ontology repository, e.g. v3.3.4. */
  tag: string;
  label: string | null;
  /** owl:versionInfo of its shapes. */
  version: string | null;
  /** Where its shapes file is. */
  url: string | null;
  /** The same shapes as the main check (the map's data quality filter): its results are the main ones. */
  current: boolean;
  /** Its shapes could not be loaded. */
  error: string | null;
  validated: number; violations: number; warnings: number; infos: number; too_large: number;
  checked_at: string | null;
}

/** One requirement of a view: the worker stores its result as facet `key` (see Meta.check_results). */
export interface ViewCheck {
  key: string;
  label: string;
  comment: string | null;
  /** When the requirement applies (display text, e.g. "core 2030, extended core 2040"). */
  deadline: string | null;
  constraint: 'hasValue' | 'in' | 'notIn' | 'minInclusive' | 'maxInclusive' | 'minExclusive' | 'maxExclusive';
  facets: string[];
  values: TermValue[];
  unit: string | null;
  applies_when: { facet: string; values: TermValue[] }[];
  when_missing: 'unknown' | 'fails';
}

/** A view (shapes/views/*.ttl): classes, filters, a group picker and the parameters that matter. */
export interface ViewMeta {
  key: string;
  label: string;
  comment: string | null;
  classes: string[];
  /** Terms facet whose values are the view's groups (e.g. corridors). */
  group_by: string | null;
  group_label: string | null;
  color_by: string | null;
  /** Filters set when the view opens. */
  filters: Record<string, FilterValue>;
  /** Facet keys of the view's parameters, in order. */
  params: string[];
  checks: ViewCheck[];
  check_classes: string[];
  section_class: string | null;
  /** Facet holding the worst result of every check (when there are several). */
  summary_key: string | null;
  summary_label: string | null;
  /** The shapes/ file it is defined in. */
  file: string | null;
}

export type CheckResult = 'meets' | 'no_data' | 'fails';

/** km: null when the API cannot measure lengths (2.0 until TripleTrail's facets carry them).
 *  Both are null for a check that could not be computed (`errors` of the row). */
export interface ScorecardCell { count: number | null; km: number | null }
export interface ScorecardRow {
  value: TermValue | null;
  label: string | null;
  count: number;
  km: number | null;
  checks: Record<string, Record<CheckResult | 'not_applicable', ScorecardCell>>;
  /** The checks that TripleTrail could not compute for this row, with why. */
  errors: Record<string, string>;
}
export interface Scorecard {
  view: string;
  group_by: string | null;
  classes: string[];
  keys: string[];
  groups: ScorecardRow[];
  total: Omit<ScorecardRow, 'value' | 'label'>;
}

export interface Meta {
  classes: ClassMeta[];
  facets: FacetMeta[];
  /** Views (shapes/views/*.ttl); absent from an API before 1.7. */
  views?: ViewMeta[];
  /** The facet values of a check's result. */
  check_results?: Record<CheckResult, string>;
  /** Their names; absent from an API before 2.5. */
  check_labels?: Record<CheckResult, string>;
  /** Full exports (jobs) are capped at this many elements on this instance; null = no cap. */
  limits?: { export_max: number | null };
  datasets: { total: number; loaded: number; failed?: number; pending?: number; last_ingest: string | null; last_check?: string | null };
  quality?: QualityMeta;
  /** The worker's last look at the validity periods (`date`: the day "today" stands for) and how many elements
   *  are outside it; null = not looked at yet, so nothing is left out. */
  validity?: { date: string; not_yet: number; no_longer: number } | null;
}

/** Which elements count by their validity period: valid today (or without a period), not valid yet,
 *  no longer valid, or every one. */
export type Validity = 'today' | 'not_yet' | 'no_longer' | 'all';

/** Worst SHACL severity found on a feature: 3 violation, 2 warning, 1 info, 0 none; null = not validated. */
export type QaLevel = 0 | 1 | 2 | 3 | null;
export type Severity = 'violation' | 'warning' | 'info';
export const SH = 'http://www.w3.org/ns/shacl#';
/** Values of the `quality` facet. */
export const QUALITY_VALUES: Record<Severity, string> = { violation: `${SH}Violation`, warning: `${SH}Warning`, info: `${SH}Info` };

export interface QualityResult {
  severity: Severity;
  message: string | null;
  path: string | null;
  /** N-Triples form of the offending value. */
  value: string | null;
  value_label?: string | null;
  shape: string;
  component: string;
}

export interface FeatureQuality extends DatasetFeatureQuality {
  /** The same for the other datasets that have the element, or a result on it. */
  others: (DatasetFeatureQuality & { graph_iri: string; provider: string | null; dataset: string | null })[];
}

export interface DatasetFeatureQuality {
  /** Whether its dataset was validated (`ok`), whatever was found; null = not yet. */
  status: 'ok' | 'skipped' | 'failed' | null;
  /** The dataset's report leaves results out, so this element can have more than `results`; null = not known now. */
  incomplete: boolean | null;
  /** The worst severity of all its results, also of the `left_out` ones that the report does not hold. */
  worst: 'violation' | 'warning' | 'info' | null;
  left_out: number;
  checked_at: string | null;
  note: string | null;
  reason?: QualityReason;
  shapes?: ShapesSource | null;
  results: QualityResult[];
  truncated: boolean;
  /** The dataset's report can be downloaded (Turtle) / opened in shacl-report's viewer. */
  report?: boolean;
  html?: boolean;
}

export interface DatasetQuality {
  /** The worst that the validation found; null = not validated yet. */
  status: 'conforms' | 'violations' | 'warnings' | 'info' | 'skipped' | 'failed' | null;
  violations: number | null; warnings: number | null; infos: number | null;
  focus_nodes: number | null;
  /** Results in the report: fewer than the counts when the report leaves some out. null = not known. */
  kept: number | null;
  checked_at: string | null; seconds: number | null; note: string | null;
  /** Why it was skipped; for too_large, `limit` is the size limit it exceeded. */
  reason?: QualityReason; limit?: number | null;
  /** The shapes it was validated with. */
  shapes?: ShapesSource | null;
  /** A Turtle sh:ValidationReport / shacl-report HTML viewer can be downloaded. */
  report: boolean; html: boolean;
}

export interface QualityRule { shape: string; component: string; severity: Severity; count: number; message: string | null }

export type TermValue = string | number | boolean;
export interface RangeFilter { min?: number | null; max?: number | null }
export type FilterValue = TermValue[] | RangeFilter;

export interface QueryState {
  env: string;
  classes: string[];
  filters: Record<string, FilterValue>;
  q?: string;
  graphs?: string[];
  /** Absent = everything on the map API (tt.ts), valid today on the Atlas API: always set it. */
  validity?: Validity;
  /** Only compute these facet keys (default: shared + selected classes' facets). */
  facets?: string[];
  bbox?: [number, number, number, number];
  /** Tiles only: classes drawn at every zoom, ignoring their min_zoom. */
  all_zoom?: string[];
}

export interface TermCount { value: TermValue; label?: string; count: number }
export type FacetResult =
  | { kind: 'terms'; values: TermCount[]; more?: boolean }
  | { kind: 'range'; min: number | null; max: number | null }
  | { kind: 'boolean'; values: (TermCount | TermValue)[] }
  /** TripleTrail could not compute it, such as a check past its time limit: not the same as no values. */
  | { kind: 'failed'; error: string };

export interface FacetsResponse {
  /** Without the classes in `uncounted`. */
  total: number;
  /** The classes asked for, 0 included. */
  by_class: Record<string, number>;
  /** Classes asked for that TripleTrail could not count: their number is not known, which is not 0. */
  uncounted: string[];
  /** Per class, how many of by_class have no geometry (classes without any are left out). */
  unlocated_by_class: Record<string, number>;
  /** What the values of `quality` can leave out. */
  absent?: Absent;
  facets: Record<string, FacetResult>;
}

/** Data quality results that no element with a position has, so that TripleTrail's values leave them out:
 *  the classes of which elements without a position can have them (rinf-atlas#452). */
export interface Absent { classes: string[]; values: string[] }

/** The validity period of an element; null: RINF gives no such date. */
export interface Period { from: string | null; until: string | null }

/** lon/lat are null when the feature has no geometry. `v`: display value when the search asked for a `color` key. */
export interface SearchItem {
  id: string; iri: string; class: string; label: string; lon: number | null; lat: number | null;
  v?: string | number | null; qa?: QaLevel;
}

/** POST /api/theme: colouring the map by a facet. */
interface ThemeBase {
  key: string;
  label: string;
  unit: string | null;
  /** Classes coloured by their own values; empty = every class (shared facet). */
  classes: string[];
  /** Line classes coloured by the values of their parts (sections of line from their tracks). */
  rollup: string[];
  /** A terms facet's rolled-up colour when the parts differ: "mixed", or the least of their
   *  values (TripleTrail before 0.3.1). */
  rollupDiffer?: 'mixed' | 'least';
  /** A range facet: which value of the parts a rolled-up class has. */
  rollupEnd?: 'highest' | 'lowest';
  /** Coloured features matching the query state, and how many of them have no value. */
  total: number;
  /** null: not counted yet, or the count failed (`countThemeNoData`). */
  nodata: number | null;
  /** Of the elements without a value, those with a position. */
  nodataLocated: number;
  /** Matching elements without a position: the counts of the values and classes leave them out. */
  unlocated: number;
  /** How many of those have a value; undefined: not counted yet, null: the count failed. */
  leftOut?: number | null;
  /** Coloured by data quality: the values that TripleTrail's leave out, to be counted. */
  absent?: Absent;
  /** Those that some element has, with their number (null: still counted, or the count failed). They are
   *  not on the map. undefined: not known yet. */
  added?: { value: string; label: string; count: number | null }[];
}
export interface ThemeValue { value: string; label: string; count: number; slot: number | null }
export interface TermsTheme extends ThemeBase {
  kind: 'terms' | 'boolean';
  /** Values with a palette slot (stable for the environment) first, then the rest by count. */
  values: ThemeValue[];
  more: boolean;
  /** Features whose value has no slot colour, and features with several different values. */
  other: number;
  mixed: number;
  /** Features with several values may be drawn ("Mixed") but are not counted (TripleTrail). */
  mixedUncounted?: boolean;
}
/** min / max are null at the open ends of fixed classes (`upper`); label: the class name from the shapes. */
export interface RangeBin { min: number | null; max: number | null; count: number; label?: string | null }
export interface RangeTheme extends ThemeBase {
  kind: 'range';
  breaks: number[];
  bins: RangeBin[];
  min: number | null;
  max: number | null;
  /** One class per distinct value. */
  discrete: boolean;
  /** Fixed classes from the shapes (atlas:colorClasses): a class holds values > its min and <= its max. */
  upper?: boolean;
  datatype?: string | null;
}
export type Theme = TermsTheme | RangeTheme;
/** Tile / search value of a feature with several different values of a terms facet. */
export const MIXED = '__mixed__';
/** `unlocated`: how many of `total` have no geometry, so they are listed but not drawn on the map. */
export interface SearchResponse { total: number; unlocated: number; items: SearchItem[] }

export interface Feature {
  iri: string;
  label: string;
  classes: string[];
  graph_iri: string;
  /** The infrastructure manager and the title of that dataset. */
  provider: string | null;
  dataset: string | null;
  /** The codes that identify it in RINF (UOPID, track ID), in the order of the shapes; absent from an API before 2.6. */
  identifiers?: { key: string; label: string; values: TermValue[] }[];
  facets: Record<string, { value: TermValue; label?: string }[]>;
  /** Facet label per key, including keys that are not filters (link facets). */
  facet_labels?: Record<string, string>;
  /** terms | range | boolean | link (IRI of another indexed feature). */
  facet_kinds?: Record<string, string>;
  geometry: GeoJSON.Geometry | null;
  quality?: FeatureQuality;
  /** Its validity period(s) in RINF; a missing side is open. */
  validity?: { status: Exclude<Validity, 'all'>; periods: Period[];
    /** For an element that is no longer valid: the same one as it is valid today, under another address. */
    successor?: { iri: string; label: string; period: Period | null } | null };
  /** How the map position was found: `path` (the element's own coordinates in RINF), `from`
   *  (copied from the elements it belongs to), `line` (straight line between two elements), or null. */
  geometry_source?: GeometrySource | null;
  position?: FeaturePosition;
}

export type GeometrySource = 'path' | 'from' | 'line';
/** The class's position rules from its facet shape (compact SPARQL paths, tried in this order). */
export interface PositionRules { geometry_path: string[]; line_between: [string, string] | null; geometry_from: string[] }
export interface FeaturePosition {
  source: GeometrySource | null;
  rules: PositionRules | null;
  /** shapes/ file the class is defined in. */
  shape_file: string | null;
  /** The indexed elements a `from` or `line` position came from (`rule`: from | lineA | lineB). */
  links: { rule: string; iri: string; label: string | null; class: string }[];
  more_links: boolean;
}
/** A file in the instance's shapes/ folder and the classes it defines. */
export interface ShapeFile { name: string; size: number; classes: { class: string; label: string }[] }

// ---------- line profile ----------
/** What the profile shows: a national line, sections picked on the map, or a route between operational points. */
export type ProfileSpec =
  | { mode: 'line'; line: string; graph?: string; reverse?: boolean }
  | { mode: 'sections'; sections: string[]; reverse?: boolean }
  | { mode: 'route'; from: string; to: string; reverse?: boolean };

/** An operational point of a route by its UOPID and dataset, for when its address is no longer in RINF. */
export interface PointCode { iri: string; uopid: string; graph: string | null }

export interface LineHit { line: string; graph_iri: string; provider: string | null; sections: number; length_km: number | null }

export interface ProfileParam { key: string; label: string; kind: 'terms' | 'range' | 'boolean'; unit: string | null }
export interface ProfileValue { value: TermValue; label: string }
/** A strip cell: min/max over the section and its tracks (range) or every value with the number of tracks having it. */
export type ProfileCell = { min?: number; max?: number; values?: (ProfileValue & { n: number })[] };
export interface ProfileTrack { iri: string; label: string; direction: string | null; values: Record<string, ProfileValue[]> }
export interface ProfileSection {
  id: string | number; iri: string; label: string; period?: Period | null; graph_iri: string;
  from: string | null; to: string | null; reversed: boolean;
  start_km: number; end_km: number; length_km: number; length_estimated: boolean;
  gap_before: boolean; gap_km: number | null;
  geometry: GeoJSON.Geometry | null;
  cells: Record<string, ProfileCell>;
  tracks: ProfileTrack[];
}
export interface ProfilePoint { iri: string | null; id: string | number | null; label: string | null; period?: Period | null; km: number; lon: number | null; lat: number | null;
  /** At a border: the other country's border point, which is the same place. */
  same_as?: { iri: string; label: string | null; period?: Period | null } }
export interface ProfileResponse {
  env: string; mode: 'line' | 'sections' | 'route';
  line: { id: string; graph_iri: string | null; provider: string | null; alternatives: { graph_iri: string; provider: string | null; sections: number }[] } | null;
  params: ProfileParam[]; length_km: number; gaps: number;
  sections: ProfileSection[]; points: ProfilePoint[]; missing: string[]; truncated: boolean;
  /** Points of a route that are outside `validity`, or no longer in the data (`gone`), and the same station in it,
   *  which the route uses instead. */
  replaced?: { iri: string; label: string; period: Period | null; status: 'today' | 'not_yet' | 'no_longer' | 'gone';
    by: { iri: string; label: string; period: Period | null } }[];
  /** Of a route: the codes of its points as they were asked for, for the link. */
  codes?: PointCode[];
}

export interface RdfTerm { type: 'uri' | 'literal' | 'bnode'; value: string; datatype?: string; lang?: string }
export interface Triple { s: string; p: string; o: RdfTerm }
/** `truncated`: there are more triples than the api returns. */
export interface DescribeResponse { iri: string; triples: Triple[]; labels: Record<string, string>; truncated: boolean }

export type DatasetStatus = 'pending' | 'loading' | 'loaded' | 'failed' | 'removed';
export interface Dataset {
  graph_iri: string; title: string | null; provider: string | null; country: string | null;
  modified: string | null; status: DatasetStatus; triples: number | null; ingested_at: string | null;
  error: string | null; dataset_id: string | null; file_name: string | null; features: number;
  /** ERA's copy has far fewer triples and is not loaded: since when, and its triples. */
  held_since: string | null; held_triples: number | null;
  quality?: DatasetQuality;
  /** Its data quality under each compared version of ERA's shapes (by tag); null: not checked yet. */
  quality_versions?: Record<string, DatasetQuality | null>;
}

// ---------- vehicle compatibility (shapes/compatibility.ttl) ----------
export type CompatKind = 'terms' | 'number' | 'boolean';
export interface CompatRule {
  key: string;
  label: string;
  /** What a failure means (rinf-atlas#163): only a technical rule that is not derogable makes a track not compatible. */
  category?: CompatCategory; derogable?: boolean;
  /** Another rule's key: without the vehicle's value for it, this rule's result is only an estimate (rinf-atlas#166). */
  estimate_without?: string | null;
  /** What to tell the user while that value is missing. */
  estimate_note?: string | null;
  comment: string | null;
  /** ERA ontology path from era:VehicleType to the characteristic (predicate IRIs). */
  path: string[];
  /** SHACL constraint component applied to the infrastructure values: hasValue, in, minInclusive...;
   * or input (not compared, read by other rules, e.g. the maximum speed), requires (a track whose
   * value is true requires what the vehicle may lack), record, brakingDistance. */
  constraint: string;
  kind: CompatKind;
  datatype: string | null;
  unit: string | null;
  facets: string[];
  applies_to: 'track' | 'section';
  /** What a track without a value means: unknown (yellow, default) or incompatible (red). */
  when_missing?: 'unknown' | 'incompatible';
  /** A value meaning "also runs where the system is absent" (e.g. not electrified); listed in values with none: true. */
  none_value?: string | null;
  /** The rule whose none_value also covers this one (e.g. the energy supply for the pantograph). */
  none_from?: string | null;
  /** Shown for a track where the system is absent, e.g. "No contact line". */
  missing_reason?: string | null;
  /** A value meaning "the vehicle does not have the system" (e.g. no ETCS); listed first in values with without: true. */
  without_value?: string | null;
  /** Rules with the same key are alternatives (e.g. ETCS or class B train protection): the best counts. */
  any_of?: string | null;
  /** Within an any_of group, rules with the same key make one alternative together (e.g. ETCS level and ESC). */
  all_of?: string | null;
  /** Track values that say nothing (e.g. "Not Defined"): they count as no value. */
  unknown_values?: string[];
  without_label?: string | null;
  /** The track values a vehicle without the system runs on (e.g. no ETCS, level 0, NTC). */
  without_matches?: string[];
  /** Track values that say the track has no such system (e.g. class B "None"): it does not ask for it. */
  track_none_values?: string[];
  track_none_reason?: string | null;
  /** A track whose facet has the value `when` counts as having `value` (e.g. ETCS not applicable: level N). */
  implied?: { facet: string; when: string; value: string }[];
  /** A numeric rule on a facet of concepts: the number each concept stands for (e.g. axle load per line category). */
  term_values?: Record<string, number>;
  /** The ERA property along path holds the value times this factor (e.g. 1000: t in the profile, kg in ERA). */
  path_factor?: number | null;
  /** Facets a track without a value takes from its section of line. */
  section_facets?: string[];
  /** What the rule compares: each facet, the RINF property path it is read from, the classes indexing it. */
  infra?: CompatInfra[];
  /** The rule as Turtle (from shapes/compatibility.ttl); null before the worker republished its defs. */
  source?: string | null;
  /** How the rule is checked, in words generated by the API from the rule's annotations. */
  explanation?: { vehicle_path: string; steps: { topic: string; text: string }[] };
  values?: TermCount[];
  range?: { min: number | null; max: number | null; count: number };
  /** A choice per vehicle, each standing for the track values it suits (e.g. how it uses a magnetic brake). */
  options?: CompatOption[];
  /** Heading the characteristic is listed under. */
  group?: string | null;
  /** Which vehicles of a train count: all, the units with a raised pantograph, the leading cab,
   * the last vehicle, or a value entered for the whole train. */
  combine_over?: CompatOver;
  /** How their values make the train's. */
  combine_by?: string;
  /** The two above in words, e.g. "the sum over all vehicles". */
  combine_text?: string;
  /** A unit in scope with no value counts as this (e.g. one raised pantograph). */
  vehicle_default?: number | null;
  /** The tunnels of the track are compared, not the track. */
  linked_class?: string | null;
}
export type CompatOver = 'all' | 'pantograph' | 'leading' | 'tail' | 'train';
export interface CompatOption {
  value: string; label: string; order: number;
  /** Suits any track value (e.g. not fitted). */
  any: boolean;
  /** Track values that suit it, and those it suits only under conditions: IRIs, or yes and no. */
  matches: (string | boolean)[]; maybe: (string | boolean)[];
  /** The rule's specific check (a value of another facet) does not concern it. */
  no_check?: boolean;
  /** The boolean the rule's ERA property has for this option (Turtle export / import). */
  path_value?: boolean | null;
  /** Tracks whose values make this option compatible. */
  count?: number;
}
/** A train for the check: its vehicles front to back, identical ones grouped with a count. */
export interface TrainVehicle { name: string; count: number; roles: ('leading' | 'pantograph')[]; values: VehicleValues }
export interface Train { name: string; vehicles: TrainVehicle[]; values: VehicleValues }
/** Where a train's value of a characteristic comes from (indexes of Train.vehicles). */
export interface CompatSource { by: string; over: CompatOver; from: number[]; missing: number[]; entered?: boolean }
export interface CompatCombined { profile: VehicleValues; sources: Record<string, CompatSource> }
/** What is checked: one vehicle's values, or a train the API combines. */
export type CompatInput = { profile: VehicleValues } | { train: Train };
export interface CompatInfra { key: string; label: string; path: string | null; classes: string[]; unit?: string | null }
export interface CompatRules {
  track_classes: string[]; section_class: string; rules: CompatRule[];
  /** class key -> label, for the track and section classes. */
  class_labels?: Record<string, string>;
}
/** characteristic key -> IRIs / booleans (terms, boolean) or a number. */
export type VehicleValues = Record<string, (string | boolean)[] | number>;
/** orange: compatible with conditions (rinf-atlas#163), between yellow (unknown) and red. */
export type CompatColour = 'green' | 'yellow' | 'orange' | 'red';
export interface CompatResponse {
  env: string;
  /** The indexed data the ids refer to: put in the tile URL of the coloured layer. */
  version?: string;
  checked: string[]; ignored: string[];
  counts: Record<CompatColour, number>;
  green: (number | string)[]; yellow: (number | string)[]; orange: (number | string)[]; red: (number | string)[];
  /** Sections where only some tracks have the section's status (rinf-atlas#165), by the colour of their worst track. */
  some_tracks?: Partial<Record<CompatColour, (number | string)[]>>; some_tracks_count?: number;
  /** For a train: its values as combined, and where they come from. */
  profile?: VehicleValues; sources?: Record<string, CompatSource>;
}
export interface CompatPoint { status: CompatColour; worst?: CompatColour; tracks: number }
export type CompatResult = 'ok' | 'unknown' | 'conditions' | 'fail';
/** What a failure of a rule means (rinf-atlas#163): technical fails, unless derogable; operational leaves conditions. */
export type CompatCategory = 'technical' | 'operational';
export interface CompatCheck {
  key: string; result: CompatResult; values: { value: TermValue; label: string }[]; note?: string; bypass?: string;
  /** set when another system of the vehicle (atlas:anyOf, e.g. class B for ETCS) gave the result: its key, and this check's own result */
  alternative?: string; own_result?: CompatResult;
  /** For a train: how its value was found and the vehicles that set it. */
  source?: { entered: boolean; text: string; from: string[] };
  category?: CompatCategory; derogable?: boolean;
  /** result "conditions": what it asks for, in words */
  condition?: string;
}
export interface CompatExplain {
  iri: string; id: number | string; status: CompatColour; checked: string[]; ignored: string[];
  section: CompatCheck[];
  /** `direction`: the track's normal running direction where RINF gives it (rinf-atlas#165). */
  tracks: { id: number | string; iri: string; label: string | null; class: string; status: CompatColour; direction?: string | null; results: CompatCheck[] }[];
  /** Only some tracks have the status (rinf-atlas#165): how many do, of how many, and the worst track's colour. */
  some_tracks?: { worst: CompatColour; tracks: number; with_status: number };
}

/** An extra map layer configured by whoever deploys this instance (config/layers.yaml, docs/layers.md). */
export interface MapLayer {
  id: string; label: string; description: string;
  type: 'raster' | 'vector' | 'wms';
  /** Tile URL templates; a proxied layer's point at /api/layers/{id}/... so its key stays on the server. */
  tiles: string[]; proxied: boolean;
  tile_size: number; min_zoom: number; max_zoom: number; opacity: number;
  attribution: string;
  /** Under the RINF data or above it. */
  position: 'below' | 'above';
  /** Vector layers: MapLibre style layers (no id or source). */
  style?: Record<string, unknown>[];
}

/** Export jobs (docs/export.md): profiles, formats and a job's state. */
export interface ExportColumn { key: string; label: string; path: string[]; rinf?: string; datatype?: string; named?: boolean; children?: ExportColumn[] }
export interface ExportFormat { key: string; label: string; kind: 'rdf' | 'table' | 'gis'; ext: string; description: string }
export interface ExportProfiles {
  profiles: { key: string; label: string; comment: string | null; classes: Record<string, { label: string; columns: ExportColumn[] }> }[];
  formats: ExportFormat[];
  limits: { max_entities: number | null; queue: number };
}
export interface ExportCreate {
  state: QueryState; format: string; profile: string | null; include: string[] | null;
  values: 'label' | 'iri' | 'both'; headers: 'label' | 'rinf' | 'path'; shape: 'wide' | 'long'; parts: boolean; gzip: boolean;
  /** The link to this selection, for the citation in the recipe. */
  link: string;
}
export interface ExportJob {
  id: string; env: string; status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'expired';
  format: string; profile: string | null; shape: string; values: string; headers: string; parts: boolean; gzip: boolean;
  total: number | null; done: number; bytes: number | null; filename: string | null; warning: string | null; error: string | null;
  created_at: string; started_at: string | null; finished_at: string | null; expires_at: string | null;
  download: string | null; recipe: string;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

const BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? '/api';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(BASE + path, init);
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* ignore */ }
    throw new ApiError(res.status, msg);
  }
  return res.json() as Promise<T>;
}

const post = <T>(path: string, body: unknown, signal?: AbortSignal) =>
  request<T>(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body), signal });

const qs = (o: Record<string, string>) => new URLSearchParams(o).toString();

/** The environments, as the last `api.envs()` answered them. */
let envList: Env[] = [];

/** The "Full describe" link of a resource in an environment, or null when the deployment sets none. */
export function fullDescribeUrl(env: string, iri: string): string | null {
  const t = envList.find((e) => e.key === env)?.describe_url;
  if (!t || !iri) return null;
  return t.replaceAll('{iri}', encodeURIComponent(iri)).replaceAll('{env}', encodeURIComponent(env));
}

/** RINF Routing's base URL for an environment, or null when the deployment sets none (#211). */
export function routingBase(env: string): string | null {
  return envList.find((e) => e.key === env)?.routing_url || null;
}

export const api = {
  envs: () => request<Env[]>('/envs').then((r) => { for (const e of r) tt.setBase(e.key, e.tripletrail); return (envList = r); }),
  layers: () => request<MapLayer[]>('/layers'),
  /** Absolute tile URL of a proxied layer (MapLibre needs absolute URLs in workers). */
  layerTilesUrl: (id: string) => `${new URL(BASE, location.href).href.replace(/\/$/, '')}/layers/${encodeURIComponent(id)}/{z}/{x}/{y}`,
  meta: (env: string) => request<Meta>(`/meta?${qs({ env })}`).then((m) => { tt.setMeta(env, m); return m; }),
  /** The datasets of each infrastructure manager (IRI): those with at least a tenth of the elements naming it. */
  managerDatasets: (env: string, signal?: AbortSignal) => request<Record<string, string[]>>(`/manager-datasets?${qs({ env })}`, { signal }),
  facets: (st: QueryState, signal?: AbortSignal) => tt.facets(st, signal),
  scorecard: (st: QueryState, view: string, signal?: AbortSignal) => {
    const { facets: _facets, bbox: _bbox, ...rest } = st;
    return post<Scorecard>('/scorecard', { ...rest, view }, signal);
  },
  countNoData: (st: QueryState, key: string, signal?: AbortSignal) => tt.countNoData(st, key, signal),
  search: (st: QueryState, limit: number, offset: number, signal?: AbortSignal) => tt.search(st, limit, offset, signal),
  /** Legend of the map coloured by facet `key` (palette slots or classes, counts for the state). */
  theme: (st: QueryState, key: string, signal?: AbortSignal) => tt.theme(st, key, signal),
  countAbsent: (st: QueryState, a: Absent) => tt.countAbsent(st, a),
  countThemeNoData: (st: QueryState, t: Theme, signal?: AbortSignal) => tt.countThemeNoData(st, t, signal),
  extent: (st: QueryState, signal?: AbortSignal) => tt.extent(st, signal),
  feature: (env: string, iri: string, signal?: AbortSignal) => request<Feature>(`/feature?${qs({ env, iri })}`, { signal }),
  /** Low-zoom tiles carry only a numeric id (per class on TripleTrail); this resolves it. */
  featureById: (env: string, id: number | string, signal?: AbortSignal, cls?: string) =>
    request<Feature>(`/feature?${qs({ env, id: String(id), ...(cls ? { class: cls } : {}) })}`, { signal }),
  describe: (env: string, iri: string, direction: 'out' | 'in', signal?: AbortSignal) =>
    request<DescribeResponse>(`/describe?${qs({ env, iri, direction })}`, { signal }),
  datasets: (env: string) => request<Dataset[]>(`/datasets?${qs({ env })}`),
  compatRules: (env: string, signal?: AbortSignal) => request<CompatRules>(`/compatibility/rules?${qs({ env })}`, { signal }),
  /** Status of every section of line for a vehicle profile (ids per colour). */
  compat: (env: string, input: CompatInput, validity: Validity, signal?: AbortSignal) =>
    post<CompatResponse>('/compatibility', { env, ...input, validity }, signal),
  compatExplain: (env: string, input: CompatInput, iri: string, signal?: AbortSignal) =>
    post<CompatExplain>('/compatibility/explain', { env, ...input, iri }, signal),
  /** Operational points' status from their tracks and sidings (rinf-atlas#165); null without indexed tracks. */
  compatPoints: (env: string, input: CompatInput, iris: string[], signal?: AbortSignal) =>
    post<{ env: string; points: Record<string, CompatPoint | null> }>('/compatibility/points', { env, ...input, iris }, signal),
  /** A train's vehicles combined into the values the check uses, and where each comes from. */
  compatCombine: (train: Train, signal?: AbortSignal) => post<CompatCombined>('/compatibility/combine', { train }, signal),
  /** The country and the infrastructure manager of features, by IRI. */
  places: (env: string, iris: string[], signal?: AbortSignal) =>
    post<{ features: Record<string, { country: string[]; infrastructureManager: string[] }> }>('/places', { env, iris }, signal),
  /** The names of IRIs, for those that have one. */
  labels: (env: string, iris: string[], signal?: AbortSignal) =>
    post<{ labels: Record<string, string> }>('/labels', { env, iris }, signal),
  lines: (env: string, q: string, validity: Validity, signal?: AbortSignal) => request<LineHit[]>(`/lines?${qs({ env, q, validity })}`, { signal }),
  profile: (env: string, spec: ProfileSpec, params: string[] | null, validity: Validity, codes: PointCode[], signal?: AbortSignal) => {
    const { mode: _mode, ...rest } = spec;
    return post<ProfileResponse>('/profile', { env, validity, ...rest, ...(codes.length ? { codes } : {}), ...(params ? { params } : {}) }, signal);
  },
  /** Its most frequent rules; with `version`, under that compared version of ERA's shapes. */
  qualitySummary: (env: string, graph: string, version = '') =>
    request<QualityRule[]>(`/quality/summary?${qs({ env, graph, ...(version ? { version } : {}) })}`),
  /** The dataset's SHACL validation report: Turtle download, or shacl-report's HTML viewer. */
  qualityReportUrl: (env: string, graph: string, format: 'ttl' | 'html', download = false, version = '') =>
    `${BASE}/quality/report?${qs({ env, graph, format, ...(download ? { download: 'true' } : {}), ...(version ? { version } : {}) })}`,
  qualityShapesUrl: (env: string) => `${BASE}/quality/shapes?${qs({ env })}`,
  /** The facet shapes this instance runs with (shapes/). */
  shapes: () => request<ShapeFile[]>('/shapes'),
  shapeFileUrl: (name: string, download = false) =>
    `${BASE}/shapes/file?${qs({ name, ...(download ? { download: 'true' } : {}) })}`,
  /** Download URL for every feature matching the state, as CSV or XLSX (one sheet per class). */
  exportUrl: (st: QueryState, format: 'csv' | 'xlsx', view?: string | null) => {
    const { facets: _facets, ...rest } = st;
    return `${BASE}/export?${qs({ state: base64url(JSON.stringify(rest)), format, ...(view ? { view } : {}) })}`;
  },
  exportProfiles: (env: string) => request<ExportProfiles>(`/exports/profiles?${qs({ env })}`),
  createExport: (req: ExportCreate) => {
    const { facets: _facets, ...state } = req.state;
    return post<ExportJob>('/exports', { ...req, state });
  },
  exportStatus: (id: string) => request<ExportJob>(`/exports/${encodeURIComponent(id)}`),
  cancelExport: (id: string) => fetch(`${BASE}/exports/${encodeURIComponent(id)}`, { method: 'DELETE' }).then((r) => { if (!r.ok) throw new ApiError(r.status, r.statusText); }),
  /** 2.0: labels of the features in a small box, by IRI (TripleTrail's tiles carry none). */
  labelsIn: (env: string, collections: string[], bbox: [number, number, number, number], validity: Validity, signal?: AbortSignal) =>
    tt.labelsIn(env, collections, bbox, validity, signal),
  /** 2.0: the features of these classes in a small box, as the query state filters them. */
  featuresIn: (st: QueryState, collections: string[], bbox: [number, number, number, number], limit: number, signal?: AbortSignal) =>
    tt.featuresIn(st, collections, bbox, limit, signal),
  /** 2.0: TripleTrail's OGC API, items of the one selected class (filters as CQL2) and style. */
  ttGis: async (st: QueryState) => tt.gisUrls(st, st.classes.length === 1 ? await tt.queryablesOf(st.env, st.classes[0]) : null),
  /** TripleTrail's tile URL template for a state; `color` adds that facet's value. */
  tilesUrl: (st: QueryState, color?: string | null) => tt.tilesUrl(st, color),
};

// ---------- ERATV vehicle types (api/app/eratv.py; 2.0: api/app2/eratv2.py) ----------
export interface EratvInfo { lookup: boolean; stored: number; ready: boolean; source: string }
export interface EratvListItem { typeId: string; name: string | null; category: string | null; manufacturer: string | null; fetchedAt: string }
export interface EratvAuthorisation {
  title: string; areaOfUse: string[]; memberState: string | null; status: string | null; validUntil: string | null;
  restrictions: { code: string; label: string; value: string | null; config: string | null }[]; nonCoded: string[]; holder: string | null; ein: string | null; issued: string | null;
}
export interface EratvSummary {
  typeId: string; typeNumber: string; name: string | null; altName: string | null; category: string | null;
  subcategory: string | null; manufacturer: string | null; platform: string | null; configurations: string[];
  authorisations: EratvAuthorisation[]; maxDesignSpeed: number | null; minHorizontalRadius: number | null;
  coverage: number; unmapped: number; url: string;
}
export interface EratvType {
  typeId: string; summary: EratvSummary; unmapped: { code: string; name: string; config: string | null; value: string; why: string }[];
  coverage: number | null; ttl: string; fetchedAt: string; url: string; source?: 'eratv' | 'import' | 'upload';
}
export interface EratvRequest {
  id: number | string | null; typeId: string | null; status: 'queued' | 'running' | 'done' | 'failed';
  reason: string | null; message: string | null;
}

export const eratvApi = {
  info: () => request<EratvInfo>('/eratv'),
  list: (q = '') => request<EratvListItem[]>(`/eratv/types?${qs({ q, limit: '20' })}`),
  type: (typeId: string) => request<EratvType>(`/eratv/types/${encodeURIComponent(typeId)}`),
  fetch: (typeId: string, refresh = false) =>
    request<EratvRequest>(`/eratv/types/${encodeURIComponent(typeId)}/fetch${refresh ? '?refresh=true' : ''}`, { method: 'POST' }),
  upload: (file: File) =>
    request<EratvRequest>(`/eratv/upload?${qs({ filename: file.name })}`, { method: 'POST', headers: { 'content-type': 'application/xml' }, body: file }),
  request: (id: number | string) => request<EratvRequest>(`/eratv/requests/${encodeURIComponent(String(id))}`),
};

export function base64url(s: string): string {
  const bytes = new TextEncoder().encode(s);
  let bin = '';
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export const isAbort = (e: unknown) => e instanceof DOMException && e.name === 'AbortError';
