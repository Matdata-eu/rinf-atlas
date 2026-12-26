# RINF Atlas: design notes

> **2.0.** These notes were written while building 1.x, which indexed ERA's
> data into PostGIS from a local Oxigraph mirror. Since 2.0 the data lives in
> [TripleTrail](https://github.com/Matdata-eu/tripletrail) instead: see
> [architecture.md](architecture.md) for how 2.0 is built and
> [tripletrail-migration.md](tripletrail-migration.md) for the move and its
> measurements. "Architecture as built" and the storage details below describe
> 1.x (the [`1.x` branch](https://github.com/Matdata-eu/rinf-atlas/tree/1.x));
> the facets, the vehicle check rules, the views and the data quality checks
> carried over unchanged.

## Goals and constraints
1. Ingest per environment (UAT and PROD): only new or changed named graphs are
   downloaded, and every `era:InfrastructureElement` subclass is on the map
   (2.0: in TripleTrail; 1.x: indexed into PostGIS).
2. Facets come from user-editable SHACL in `shapes/` (starter shapes generated
   from the ontology and the real data). Changing a shape re-indexes
   automatically.
3. Facets, search and vector tiles come from TripleTrail's map API (1.x:
   FastAPI over PostGIS); a TypeScript and MapLibre frontend in `web/`.
4. One `docker-compose.yml` with a scheduled poll; no Kubernetes.

Search, facets and the map never query ERA's SPARQL endpoint live (speed).
In 1.x, describing an entity and the graph traversal built on it went live, in
the style of the yasgui graph and geo plugins; 2.0 reads them from TripleTrail
as well.

## ERA endpoints (verified 2026-10-14)
| | PROD | UAT |
|---|---|---|
| SPARQL (GraphDB repo) | `https://graph.data.era.europa.eu/repositories/rinf-plus` | `https://graph.uat.data.test-era.europa.eu/repositories/rinf-plus` |
| Dataset explorer API | `https://rinf.data.era.europa.eu/api/v1/dataset/published?latest=true&groupBy=im` | `https://rinf.uat.data.test-era.europa.eu/api/v1/...` (same path) |
| Ontology in the repo | v3.3.4 | v4.0.0 |

Found by reading the portal bundle (`/main.js`, lazy chunk `7235.js`). The
explorer API returns the latest dataset per IM: `id`, `fileName`,
`account.code/name/country`, `type` (RDF_FULL, XML_FULL, RDF_PARTIAL_MERGE),
`status`, `datePublished` (epoch ms), pipeline states.

Named graphs (RDF4J `GET {repo}/contexts`): provider data in
`http://data.europa.eu/949/graph/{IM code}` (e.g. `/graph/0088` Infrabel);
vocabularies in `/graph/rinf/ontology`, `/graph/rinf/skos`,
`/graph/rinf/countries`; also `/graph/nuts`, `/graph/borders`, `/graph/lex`,
`/graph/rinf/shacl`. PROD has ~61 graphs / 39 M triples, UAT ~58 / 27 M.
`GET {repo}/statements?context=<g>` with `Accept: application/n-triples`
streams one graph fast (100 MB in ~10 s); `GET {repo}/size?context=<g>` gives
its triple count.

## Architecture as built (1.x)
Services: `db` (postgis/postgis:16-3.4), `worker` (Python, `atlas` CLI),
`api` (FastAPI, MVT via `ST_AsMVT`, so no Martin container: tiles depend on
the full query state, which Martin's table sources can't express), `web`
(nginx serving the Vite build, proxying `/api/` to `api:8000`).

- Change detection: fingerprint = explorer dataset id | datePublished |
  triple count. Graphs without an explorer entry still sync by triple count;
  while the explorer is down the previous dataset id and date are kept.
  A loaded graph is reloaded only once its new fingerprint is the same at two
  polls in a row (ERA loads large datasets in chunks).
- Worker keeps a local Oxigraph mirror per env (`/data/mirror/{env}`, about
  270 bytes per triple on disk). Facet extraction runs SPARQL on the mirror
  with the provider graph as default graph. A shape change only re-extracts.
  Replacing a graph deletes the old one quad by quad (`mirror.clear_graph`),
  never with `Store.remove_graph()` alone: that is one transaction, held in
  memory and the RocksDB WAL, and a WAL too big to replay keeps the store
  from opening (#58).
- Oxigraph's parallel `bulk_load` loses blank-node identity across chunks,
  which broke `owl:unionOf` domains in the ontology; files with blank nodes
  are skolemized to `urn:atlas:bnode:...` IRIs before loading.
- One query per class per complex facet path; plain predicates are batched
  with `VALUES ?p`. Facet values in `feature.facets jsonb {key: [values]}`;
  IRI labels in `term` (skos:prefLabel / rdfs:label from the mirror; IM role
  IRIs get the explorer's organisation name since the data only has a
  generic role label).
- Instances are indexed under the most specific shaped class they are
  asserted with.
- Geometry in real data: OP and SoL via `era:netReference/gsp:hasGeometry/
  gsp:asWKT`; tracks, sidings and platforms have none and get it from
  `era:isPartOf | ^era:hasPart` (OP or SoL); HABDs from `^era:tracksideHabd`;
  PrimaryLocation partly direct, else from the OP. KPs mostly lack geometry
  (would need LRS interpolation; not done). No provider used a WKT CRS prefix;
  axis order is still checked against Europe's extent.
- "Part of" links: the `atlas:geometryFrom` paths (`era:isPartOf |
  ^era:hasPart` for tracks and most located elements) are written to
  `feature_link` (rule `from`) for **every** feature, not only for those
  without a geometry of their own, and indexed by target. This is the one
  record of what a feature belongs to: map colouring rolls track values up to
  their section of line, the vehicle compatibility check and the line profile
  find a section's tracks through it. `INDEX_VERSION` in `shapes.py` is part
  of the shapes digest; it is 2 since this change, so an upgrade re-extracts
  every graph from the mirror once (no download).
- Labels: some providers append "(from YYYY-MM-DD until YYYY-MM-DD)" to
  rdfs:label; it is stripped for display.
- A filter on a plain facet key constrains every class having that facet; a
  `class/key` filter (used by the per-class facets in the UI) only that class.
- Tiles below z8 carry only `id, class, qa` and dedupe identical pixels; classes
  have `atlas:minZoom` (tracks 10, sidings 11, KPs 12).
- Map colouring ("Colour by" a facet): the API writes one display value per
  feature into the unlogged `theme_value` cache the first time a facet is
  used (per environment and data version; the worker empties it after every
  update), so tiles at every zoom and the legend counts only join on the
  feature id. Sections of line are coloured from their running tracks through
  the "part of" links.
  Palette slots and range breaks are per environment, not per query, so a
  filter never repaints a value; colours are chosen in the browser from
  colour-blind-checked palettes with light and dark steps. Suggested facets
  come from `atlas:colorBy` in the shapes. A range facet gets five classes from
  its quantiles, unless the shapes fix the bands with `atlas:colorClasses`
  (inclusive upper bounds and names, up to eight, as for the maximum speed).
  The bands are part of the theme's version, not of the index digest: editing
  them needs no reindex.
- Line profile (`/api/profile`): `link` facets (`atlas:kind "link"`) keep the
  IRIs of a section's `opStart`/`opEnd`; a section's tracks come from the
  "part of" links. Link facets are stored in `feature.facets` like other
  values but never offered as filters nor counted in `facet_cache`. The API
  chains sections through them (longest path per connected group, remaining
  runs attached to the nearest end, gaps flagged) or routes with Dijkstra over
  all sections of the environment (cached until the data changes), and
  summarises track parameters per section (min/max for numbers, every value
  with its track count otherwise). Real gradient profiles are not in RINF
  (only "gradient for stabling tracks"), so there is no gradient row by
  default; any facet can be chosen as a row.
- The poll loop holds a Postgres advisory lock and owns the mirror; CLI
  `sync`/`reindex`/`generate-shapes` from another process are queued in the
  `job` table and run by the loop.

## Vehicle compatibility
A lightweight check of where a vehicle type can run, from a profile the user
fills in by hand (the "Vehicle check" map tool: a floating panel, a bottom
sheet on phones, and a legend on the map while the check is on). Only
PostGIS is read.

- Rules are declarative, in `shapes/compatibility.ttl`: one `sh:NodeShape`
  targeting `era:VehicleType` with `atlas:compatibility true`. Each
  `sh:property` is one vehicle characteristic: `sh:path` is its property in
  the ERA ontology (a sequence path for characteristics on
  `era:VehicleTypeConfigParameterSet`, e.g. the pantograph head),
  `atlas:compareTo` the indexed infrastructure facet(s), and
  `atlas:constraint` the SHACL constraint component the vehicle's value is
  plugged into and applied to the infrastructure values (`sh:hasValue`,
  `sh:in`, `sh:minInclusive`, `sh:maxInclusive`, `sh:minExclusive`,
  `sh:maxExclusive`). In effect a profile becomes a SHACL shape on the tracks:
  a 1435 mm vehicle is `sh:hasValue <.../nominal-track-gauges/30>` on
  `era:wheelSetGauge`, a 200 m train is `sh:minInclusive 200` on
  `era:maxPermittedTrainLength`.
- Shared with RINF Routing (#176): the rules live in `rules/rules.ttl` of the
  public repository Matdata-eu/rinf-routing-rules (compat: rules with rr:
  annotations, CC BY 4.0), vendored pinned to a release tag in
  `third_party/rinf-routing/`. `shapes/compatibility.ttl` is generated from
  it: `scripts/sync-rules.sh <tag>` updates `rules.ttl` and `VERSION` and
  runs `python -m atlas.shared_rules`, which writes the file. Do not edit it.
  `worker/atlas/shared_rules.py` turns each rule into an `sh:property` node:
  a rule's `compat:edgePath` becomes the facet with that `sh:path`, and `rr:`
  constructs map to their `atlas:` ones (`rr:capPath` to `atlas:speedFacet`,
  `rr:checkPath` to `atlas:checkFacet`, `rr:technicalUnless`,
  `rr:gradientPath`, `rr:notApplicableWhen` and so on). Atlas's own part is
  `third_party/rinf-routing/compatibility-overlay.ttl`: the shape's head
  (track classes), per-characteristic predicates that replace generated
  ones (record field keys, units, aliases for values saved profiles hold),
  and `atlas:sameIri` for the rr: vehicle paths and option values Atlas
  stores under atlas: IRIs. It also documents the annotations.
  `worker/tests/test_shared_rules.py` fails when the generated file is out
  of date or when rules.ttl uses an rr: term Atlas does not read
  (`shared_rules.gaps()`) and `shared_rules.NOT_TAKEN` does not name with
  a reason. A term may only be left out when the result without it is the
  same or stricter, never "compatible"; otherwise the whole rule is left
  out (#278).
- The worker validates the rules against the facet shapes (`atlas
  check-shapes` lists them) and publishes them as JSON in `compat_def`; rule
  changes need no reindex. The API compiles a profile to SQL over
  `feature.facets` (`?|`, `<@`, jsonpath comparisons), not pyshacl over the
  graph, so a Europe-wide check is one query (cached per profile and data
  version).
- Per track and characteristic: compatible, not compatible, or unknown when
  the track has no value for the facet. A track is red if any characteristic
  fails, else yellow if any is unknown, else green. A section of line takes
  the best of its tracks (every track class: `running-track`, `track`,
  `siding`, found through the "part of" links):
  green if one track is fully compatible, yellow if no track fails but some
  characteristics are unknown (or no track is indexed), red if every track
  fails. Rules with `atlas:appliesTo "section"` check the section itself and
  can only make it worse. Empty characteristics are not checked.
- What a failure means (rinf-atlas#163, as RINF Routing's `rr:category` and
  `rr:derogable`). A rule is technical (default: the vehicle cannot run
  there) or `atlas:category atlas:Operational` (it can, under a condition the
  railway undertaking handles in its planning or safety management system:
  a lower speed, a brake switched off, fewer pantographs, a shorter train;
  TSI OPE Appendix D1 says the same for brakes, train length and gradients).
  A technical rule with `atlas:derogable true` can be accepted by the
  infrastructure manager on request (an exceptional transport: out of
  gauge, above the line category). A failed operational or derogable rule
  gives a fourth result, **compatible with conditions** (orange), between
  unknown and not compatible: a track is red only when a technical rule that
  is not derogable fails, orange when only conditional ones fail, and a
  section still takes its best track. The explanation groups the rules by
  these kinds and says, per conditional failure, what it asks for.
- Only some tracks (rinf-atlas#165, part 1). A section keeps its best
  track's colour, but where its worst track has another status (one
  electrified track and one not, one cleared for the gauge and one not) the
  map stripes it in the worst track's colour, the legend counts these
  sections and the detail says how many of its tracks have the section's
  status. A train in normal operation uses the track of its direction (TSI
  OPE asks for compatibility with the routes the train is planned on), so a
  green section with red stripes is not a route a train can count on. The
  detail names each track's `era:trackDirection` where RINF gives it; the
  map does not colour per direction (architect, 2026-12-05: two colours per
  section would mostly repeat the same status).
- Operational points (rinf-atlas#165). The index also reads the tracks and
  sidings that are part of an operational point; a point takes the best of
  them (track checks only), with its worst where it differs
  (`/api/compatibility/points`). The line profile shows them, with the
  sections, in a "Vehicle check" row while the check is on, and lists the
  points without a compatible track. The map colours them too (#202): from
  zoom 8, a dot in the best track's colour, ringed in the worst one's where
  only some fit, by feature state on TripleTrail's operational point tiles;
  points without indexed tracks get no dot. The map asks
  `/api/compatibility/points` for the points in view only, so the section
  response does not grow with every point of the network.
- Parameters are looked up wherever RINF puts them. The facets a rule
  compares are indexed on every track class, also where that class's own
  facet shape does not list them (a track typed `era:Track` gets the
  parameters of `running-track.ttl`), and a track without a value takes the
  value of its section of line when the section class indexes the same facet.
- No contact line. RINF models a non-electrified track as a contact line
  system of type "Not electrified" (`.../contact-line-systems/40`) without an
  energy supply system, pantograph heads or wire heights, or as a track
  without any contact line system. Treating that as unknown made such
  sections yellow ("no data") for every electric vehicle. Rules now say what
  a missing value means: `atlas:whenMissing atlas:Incompatible` on the energy
  supply rule makes a track without an energy supply system red ("No contact
  line" in the explanation). The contact-line-dependent rules (pantograph
  head, contact wire heights, maximum train current) name it with
  `atlas:noneFrom`: they fail only where the energy supply is missing too,
  and stay unknown on an electrified track that lacks the parameter. The
  energy supply rule's `atlas:noneValue` ("Not electrified") is offered in
  the profile: a bi-mode vehicle that has it can run on any track without
  using the contact line, so the energy supply rule and every rule naming it
  in `atlas:noneFrom` never fail for it, on tracks without a contact line and
  on electrified tracks whose supply, pantograph heads, wire heights or
  current it does not match (or that lack them). The comparison is still made
  for the per-track explanation, which says "Compatible in “Not electrified”
  mode" where that is what makes the track pass. This follows from the
  annotations alone (no per-characteristic code).
- A vehicle can also lack a system altogether: the ETCS level rule's
  `atlas:withoutValue` ("No ETCS installed", the RINF code N) stands, in the
  comparison, for its `atlas:withoutMatches` values (N, level 0, NTC). A track
  that only lists level 1, 2 or 3 requires ETCS and is red for such a vehicle;
  a track without an ETCS level stays unknown. A track that declares ETCS
  not applicable (`era:notApplicable era:etcs`, indexed as the
  "notApplicable" facet) counts as level N through `atlas:impliedValue`.
- Train protection is ETCS or a class B system: the two rules share
  `atlas:anyOf "trainProtection"`, so a track passes them when it passes
  either one the vehicle has filled in (the best result of the two counts).
  "No ETCS installed" is no alternative: such a vehicle is still checked on
  both rules on their own (a track that requires ETCS stays red).
  A vehicle with ETCS level 2 and, say, PZB is compatible with a PZB-only
  track and with an ETCS level 2 track without PZB. The per-track
  explanation then shows the other rule as "Not needed: compatible through
  …", with its own result in `own_result`.
- A track that says "None" for class B has no class B system, which is not
  the same as asking the vehicle for a system called "None" (#278, decision
  0002). `atlas:trackNoneValue` names those values (`rr:trackNoneReason` with
  `compat:noneValue` in rules.ttl). Next to a real system they do not count.
  A track with only "None" and only ETCS level N, 0 or NTC asks for no train
  protection: compatible with every vehicle. With another ETCS level, or
  none stated, the ETCS rules decide, and the track is unknown when the
  vehicle's ETCS level is not filled in. A track that says nothing about
  class B stays unknown. "None" on a vehicle is no system.
- An alternative can be several rules that must all pass (`atlas:allOf`):
  ETCS counts only when the track's ETCS level **and** its ETCS system
  compatibility (ESC) are among the vehicle's, as TSI OPE Appendix D1 asks;
  class B stays the other alternative. Radio works the same way: GSM-R
  (voice and data radio system compatibility, RSC) or a class B radio
  (`atlas:anyOf "radio"`). Track values that say nothing, such as ESC or RSC
  "Not Defined", are listed as `atlas:unknownValue`: they count as no value
  (unknown), and a vehicle cannot pick them.
- RINF has no numeric axle load or mass per metre for a track, only its
  EN 15528 line categories. The axle load (t) and mass per metre (t/m) rules
  compare numbers with that facet through `atlas:termValue`, the limit each
  category stands for (A 16 t / 5.0 t/m … E5 25 t / 8.8 t/m). A track is
  green when one of its categories allows both values, red when only listed
  categories that do not, and unknown when it has none of them (UK RA, HS17).
  With a maximum speed filled in, only the categories whose load capability
  speed is at least that speed count (`atlas:recordFilter`).
- Track values that are not a concept of any ERA code list (2,357 tracks with
  `train-detection/N`, `load-capability-line-categories/C3` where the list's C3
  is `/50`) are fixed while the vehicle check index is read: one with the
  `skos:notation` of a concept of the same list counts as that concept, any
  other counts as no value (unknown, not a value no vehicle has). Lists whose
  vocabulary is not loaded are left alone, and so are the values a rule names
  itself (`etcs-levels/10`, "no ETCS", is in no code list). A vehicle value can stand for
  another with `atlas:valueAlias` (ERATV's "axle counters" is RINF's "wheel
  detector"); the picker offers neither the odd track values nor the aliases.
  A vehicle value also fits other track values with `atlas:alsoFits`,
  transitively (gauging G1 ⊂ GA ⊂ GB ⊂ GC, as RINF Routing's `rr:alsoFits`):
  the vehicle's values are widened before the train combines them and before
  the check, so a GA vehicle passes on a GC line. The adapter also writes it for
  the EN 15528 line categories, from their axle load and mass per metre: a C2
  wagon passes on a D4 line, a C4 wagon not on a D2 line (less mass per metre).
- What the shared rules call compatible or "maybe" is not "not compatible" in
  Atlas (#363). `atlas:mayMatch` names track values that a vehicle value may
  work with (PZB of a version not said on PZB 90, plain carbon strips where
  only another TSI material is listed): unknown, with the rule's message.
  `atlas:fitsInCountry` lets a value fit in some countries only (PZB 90 on
  INDUSI I60 in Croatia, Romania and Slovenia), by the track's own country.
  `atlas:noLimitFor` leaves out the limits for two raised pantographs for a
  train with one. `atlas:notApplicableWhen [ atlas:rule ]` leaves out the axle
  load on a track where the line category gives a result.
- RINF has a speed of 0 where a row gives none (`atlas:unknownValue` in
  `atlas:selectBy`). When only such a row allows the vehicle, the track is
  unknown. Atlas is stricter than the shared rules in one case: they call a
  track compatible when none of its rows gives a speed.
- Rows picked by speed (load capability, raised pantographs: `atlas:selectBy`)
  are picked at the lower of the vehicle's maximum speed and the track's
  highest maximum permitted speed (`atlas:speedFacet`; a track without one
  takes its section's): a train never runs faster than the line allows. When
  no row reaches that speed but a slower row allows the vehicle, the track is
  unknown and the detail says "Compatible up to …" (an operational condition);
  when no slower row allows it either, it is not compatible, as requirements
  are no looser at a higher speed.
- Every characteristic explains itself ("How is this checked?" in the profile
  editor and next to each line of the per-track detail). The API writes the
  text from the rule's annotations (constraint, unit, whenMissing, noneValue,
  noneFrom, missingReason, withoutValue, the section fallback, the compared facets and their
  RINF paths); the worker publishes the rule's Turtle with it. A new rule in
  `shapes/compatibility.ttl` is explained without any code change.
- The value pickers offer the whole ERA code list of the compared facets (the
  `era:inSkosConceptScheme` of the facet's property, from the vocabularies in
  the mirror; table `compat_value`), not only the values the tracks have: a
  vehicle's characteristics do not depend on the network data. The values in
  the data come first, with their counts.
- Not every vehicle parameter is a compatibility constraint: maximum speed
  only limits the speed, so it is an input (`atlas:input true`) that other
  rules read, not checked on its own. ETCS levels are compared by set
  membership: the user picks every value the vehicle is compatible with.
- The map draws a separate vector source (sections of line only, independent
  of the current filters) and colours it with MapLibre feature-state from the
  `{green|yellow|red: [feature id]}` response, so recolouring never refetches
  tiles; clicking a section shows the per-track explanation. This relies on
  feature ids being stable: re-extraction upserts features (and deletes only
  those gone from the graph) so a feature keeps its id across syncs, and the
  tile URL carries the result's data `version` so tiles from an older index
  are never mixed with a newer result. Kept apart from
  generic thematic colouring on purpose, so the two can be merged later.
- Profiles live in `localStorage` (with nine illustrative examples) and are
  exported / imported as JSON or as Turtle with `era:VehicleType` instances.
  What ERA has no property for is written beside its properties: how a brake is
  used (`atlas:magneticBrake atlas:BrakeService` next to `era:hasMagneticBrake
  true`) and the ERATV type (`atlas:eratvType`). Without it the import assumes
  the least demanding use and says so.
  When ERATV (the register of authorised vehicle types) is published as linked
  data, profiles could be imported from it instead of typed by hand.

### Complete trains (issue #57)

- Some requirements apply to a whole train, not a vehicle: its length, the
  number of raised pantographs and their spacing, the current all units draw,
  the leading cab's signalling, the tail lamps, braking. The check takes a
  train: vehicle profiles front to back, identical ones grouped with a count,
  with the roles "leading cab" and "pantograph raised"; the last vehicle is
  the tail.
- The API combines the vehicles into one profile and checks that, so the SQL
  is the same as for one vehicle. How is declared per rule in the shapes:
  `atlas:combineOver` (which vehicles count) and `atlas:combineBy` (sum, max,
  min, intersection, union, all, pantograph spacing). The default is the most
  demanding vehicle (the highest axle load, the lowest wheel diameter, the
  values all vehicles have). A characteristic is not checked when a vehicle
  that counts has no value: the train's value is unknown, not guessed. The
  combined values say which vehicles set them, shown as "sets it" in the
  editor and "set by" in the detail.
- Train-level rules added with it: maximum speed (input), raised pantographs
  and their spacing against the record of the track for the train's speed
  (`atlas:record`), braking distance from a mean deceleration the user enters
  for the train (`atlas:brakingDistance`; no UIC 544-1 brake percentage
  model), maximum deceleration, train integrity, safe consist length, current
  limitation, red tail lamps, quiet route (`atlas:requires`), the fire
  category the tunnels of the track require (`atlas:linkedClass`) and the
  magnetic, eddy current and regenerative brakes (`atlas:option`: the vehicle
  picks how it uses them; "allowed under conditions" gives unknown).
- Record facets (`atlas:kind "record"`) keep RINF's rows of several fields
  together (raised pantographs: speed, number, distance; load capability:
  category, speed), so the row that applies at a speed can be picked.
- A train's values are those of its vehicle profiles: editing a vehicle in
  the train editor changes every train that uses it. A link carries only the
  combined values (the recipient sees one shared vehicle); a train is shared
  with its vehicles as a JSON export.
- The train editor takes the full width of the map: a drawing to scale
  (direction of travel, leading cab, raised pantographs, axles, tail lamps;
  runs of identical vehicles folded; drag to reorder, reverse) and a table
  with one column per vehicle group, the train's value and how it is found.
## Views and requirement checks (issue #56)

- A view (`shapes/views/*.ttl`) bundles what used to be a hand-made link:
  classes, filters, colouring and the parameters listed first. It is generic,
  so the corridors view is one file among others (rail freight corridors,
  ERTMS, electrification).
- Corridor membership comes from RINF only (`era:europeanTransportCorridor`,
  directly or under `era:partOfTENT`, and `era:railFreightCorridor`): no
  curated list. Where an IM does not declare it, the view says so ("No
  corridor declared") instead of guessing. On PROD (2026-10-24) about 138k
  tracks have a TEN-T level, but only about 2.7k from 6 datasets declare a
  corridor; corridors 01 and 03 have no data.
- Views select sections of line only. Their track parameters still filter:
  a plain filter on a track facet narrows a section of line to those with a
  matching track (`api/app/query.py` `ROLLUP`), and facet counts count each
  section once per value of its tracks (also in the worker's `facet_cache`).
  This holds outside views too.
- Leaving a view (back to the default view) clears its classes, filters and
  colours.
- Checks compare facets that are already indexed, so they run in SQL after
  every index update (`worker/atlas/views.py`) and a changed check needs no
  reindex (`index_state.views_hash`). Results are stored as facet values, so
  filters, colouring, exports and the detail panel need nothing new.
- Three results, not two: a parameter RINF does not declare is "Data missing",
  not a failure. A track counts as not electrified when RINF says so (contact line
  type "Not electrified", or the contact line or its energy supply system declared
  not applicable), as in the vehicle check; a contact line without a voltage counts
  as electrified. A section of line meets a requirement
  when one of its tracks does, as in the vehicle check; the summary is the
  worst result of the checks that apply.
- The TEN-T requirements follow Regulation (EU) 2024/1679 (electrification,
  ERTMS, 22.5 t, 740 m, 100 km/h for freight, 160 km/h for passengers, P400),
  each limited to the network levels and traffic types the article names.
  Exemptions and the one-route-per-corridor rule for P400 are not modelled:
  the table shows the state of the data, not legal compliance.

## Data quality

ERA publishes the SHACL shapes RINF data must conform to in the repository
itself (`http://data.europa.eu/949/graph/rinf/shacl`: PROD about 7 600
triples, 76 node shapes, 211 `sh:sparql` constraints, 7 SPARQL-based targets,
GeoSPARQL `geof:distance` in some of them). The worker validates every
provider graph against them and stores the results in PostGIS, so the UI and
API read them like any other index data.

**Where it runs.** In the worker, on the local Oxigraph mirror, after a graph
is (re)indexed. The shapes graph is mirrored with the vocabularies on every
sync; a graph is validated again when its data changed or when the shapes'
fingerprint (sha256 of the sorted triples) differs from the one it was last
validated with, so a new shapes release re-validates everything once, smallest
graph first. `atlas validate [--env E] [--graph G] [--force]` runs it by hand.

**Engine options considered.**

| Option | Verdict |
|---|---|
| pySHACL (rdflib) | Correct and complete, but rdflib holds the graph in Python objects: roughly 1 KB+ per triple and hours for the 12M-triple 0080 graph. Not feasible in the worker's memory. |
| [shacl-report](https://github.com/Matdata-eu/shacl-report)'s built-in engine (Rust, SHACL Core + SPARQL, passes the W3C suite) | Fast, but fails on ERA's shapes (`custom function geof:distance not supported`), has no SPARQL targets, and is in-memory (~400 MB per 100k triples here). Used for what it is best at instead: the report viewer (below). |
| A SHACL engine on a triple store (Jena, TopBraid, RDF4J) | Another JVM service and a second copy of the data. |
| **Own validator on the mirror** (`worker/atlas/shacl.py`) | **Chosen** (2026-10). Targets and value lists come from SPARQL on the mirror; Core constraints are evaluated in Python; `sh:sparql` constraints and SPARQL targets run as SPARQL on Oxigraph (which supports `geof:distance`). No new service, the data is already there. |
| [TripleTrail](https://github.com/Matdata-eu/tripletrail)'s `tripletrail validate` (Rust, on Oxigraph's crates, complete SHACL Core and SHACL-SPARQL, `geof:` functions) | **Used when installed, and the worker image ships it** (2026-11, `quality.engine`, `worker/atlas/tt_shacl.py`). Measured on PROD 2026-11-21: Infrabel (0088, 676k triples, shapes v3.3.4) 17 s against 368 s for `atlas.shacl`, the same counts for every shape and constraint after the duplicate rows of SPARQL constraints are counted once; the two `exclude_shapes` rules add 2 s; DB InfraGO (0080, 12M triples) 7 minutes. The graph and the vocabularies are written to N-Triples, the shapes with the mirror's skolem IRIs back to blank nodes except the shapes themselves (so results name a property shape as before), and the report is read back into the same `shacl.Run`. Only results on focus nodes of the provider graph are kept. Since TripleTrail 0.1.0 it fills in message templates itself (the worker still fills `{$this}` and `{?value}` where one is left). |

**How the validator stays fast enough.**

- One SPARQL query per node shape fetches every (focus node, path, value)
  of its property shapes; Core constraints (`sh:class`, `sh:datatype`,
  `sh:min/maxCount`, `sh:in`, `sh:pattern`, ranges, `sh:node`, `sh:or`/
  `sh:and`/`sh:not`/`sh:xone`, `sh:closed`, …) are then checked in Python.
  `sh:class` looks types up in the whole mirror with the subclass closure of
  the ontology, so values that are concepts or countries resolve.
- The provider graph and the vocabularies are copied into one default graph
  of a scratch Oxigraph store on disk: queries over a union default graph were
  5 to 20 times slower.
- SPARQL constraints of class-targeted shapes get a seed pattern
  (`?this rdf:type ?t` for the target classes) injected at the start: many of
  ERA's constraints begin with `OPTIONAL { $this rdfs:label ?l }`, which made
  Oxigraph enumerate every labelled resource first. Constraints that only use
  `$this` inside `FILTER NOT EXISTS` are pre-bound with `VALUES` in batches.
- Scratch queries run in a child process (`python -m atlas.shacl`) so a
  runaway query can be killed (`query_timeout`, 15 min) without losing the
  rest; that constraint is reported in the run's note.
- A per-graph time budget (`quality.time_budget_minutes`, 60) and result caps
  (`max_results_per_constraint` 10 000, `max_results_per_graph` 200 000) make
  a run `partial` instead of endless; counts per shape/constraint stay exact
  even when results are capped. Graphs above `quality.max_triples` (15M) are
  `skipped`.

Measured on this container (PROD shapes): the LU sample in 5 s, 0082 (115k
triples) in 27 s / 190 MB, 0088 (676k triples) in 13 min / 630 MB with every
rule. Two `sh:sparql` warnings on `era:RunningTrack` took 290 s each of those
13 minutes: `LinesideDistanceIndicationRequiredForSoL` (tracks of a section of
line must give `era:linesideDistanceIndication`) and
`MaxPermittedTrainLengthApplicability` (tracks on freight corridors must give
`era:maxPermittedTrainLength`). Both walk from every track to its section of
line and on to other resources, which Oxigraph evaluates as a large join, so
their cost grows faster than the graph.

**Default: those two rules are left out** (`quality.exclude_shapes` in
`config/environments.yaml`; the same list is the built-in default when the key
is absent). With them out, 0088 validates in about 3 minutes (187 s, 630 MB) instead of 13; the 19 violations are unchanged. A dataset left
with fewer checks says so in its note ("2 rule(s) left out by
configuration: …"), as does the report's `rdfs:comment`. To check them, set
`exclude_shapes: []` (or list only what should stay out); the exclusion list
is part of the fingerprint a graph was validated with, so changing it
re-validates every graph once. `exclude_shapes` matches node shapes, property
shapes and named `sh:sparql` constraints by IRI or regex.

The largest graphs (0080: 12M, 0087: 6.6M triples) may still end `partial`
at the 60-minute budget; raise `time_budget_minutes` for complete runs.

**Shapes source and versions.** The default source is the shapes graph in
ERA's repository, which follows ERA's updates but has no stable version name
(its `owl:versionInfo`, when present, is shown). A deployer can pin a tag of
ERA's ontology repository on GitLab instead (`quality.shapes_tag`, per
environment). `era-shacl/ERA-RINF-shapes.ttl` at v3.3.4 holds exactly the
node shapes and SPARQL constraints of PROD's shapes graph (76 and 211), so the
two sources agree for a matching release. The tag's file is downloaded through
GitLab's raw-file URL (the files API returned 404 behind some proxies), checked
to be Turtle, cached on disk per tag, and loaded into its own mirror graph
(`urn:atlas:shapes:{tag}`). Tags are meant to be immutable, so neither the
cached file nor that graph is ever refreshed. The validation fingerprint is
the shapes' content hash plus the rules left out, so switching tags (or back to
the graph) re-validates every dataset from the mirror without touching the
data. The source (label, URL, tag, file, `owl:versionInfo`, `dct:modified`) is
stored per dataset (`dataset.qa_source`), written as triples on each report and
as comments at the top of the shapes download.

Why the deployer picks the tag rather than the visitor: validation runs once
per dataset at ingest (minutes per large dataset) and its results drive the
facet, tiles and search. Letting a visitor choose among a few tags the deployer
enables would mean validating every dataset once per tag and keying
`violation`, `quality_count`, the reports and the `quality` facet by tag, about
doubling storage and worker time per extra tag. That is feasible but not built.

**Size limit.** `quality.max_triples` (default 15M, per environment,
`ATLAS_QUALITY_MAX_TRIPLES`) bounds the time and memory of one run. A dataset
above it is `skipped` with `qa_reason = 'too_large'` and the limit it exceeded:
its results and report are removed and its features get no `quality` value, so
it can never read as "no issues". A dataset is re-checked when it moves across
the limit (the limit is not part of the fingerprint, so changing it does not
re-validate datasets that were and stay below it).

**Storage.** `violation` (one row per kept result: focus, severity, shape,
component, path, value, message; indexed on `(env, focus)`),
`quality_count` (exact counts per shape/constraint/severity), the report
(gzipped Turtle, plus the shacl-report HTML) in `quality_report`, the shapes
Turtle in `quality_shapes`, and totals/status on `dataset`. Each feature gets
a builtin `quality` facet with the severities found on it (or `NoIssues`), so
filtering, counts, exports and the map need nothing new; tiles and search add
`qa`, the worst severity, computed from that facet. Only results whose focus
node is an indexed feature reach the map; the others (tracks without
geometry, contact line systems, …) are in the dataset counts and the report.

**shacl-report integration.** Every report is a standard
`sh:ValidationReport` (Turtle) and the shapes are downloadable, so both open
in shacl-report (or any SHACL tool). When the `shacl-report` binary is in the
worker image (copied from `ghcr.io/matdata-eu/shacl-report`), the worker also
renders its self-contained HTML viewer for reports up to
`quality.html_max_results` results, with the environment's SPARQL endpoint
preset; the API serves it inline in a CSP sandbox. shacl-report has no way to
open a remote report by URL (its public mode refuses URL loading), so the UI
links to a configurable instance (`ATLAS_SHACL_REPORT_URL`) with "drop both
files" instructions rather than deep links.

**Trade-offs and limits.** The validator implements the SHACL Core and SPARQL
features ERA's shapes use, not the whole spec: no
`sh:qualifiedValueShapesDisjoint`, no SHACL-AF, and `sh:or`/`sh:and`/`sh:not`/
`sh:xone`/`sh:node` only when the shapes they combine constrain the value
itself (true for ERA's). Anything else is counted in the run note as
unsupported rather than guessed. Results on blank-node focus nodes keep the
mirror's skolem IRIs (`urn:atlas:bnode:…`). A large provider takes minutes of worker
CPU per sync, after indexing, so a new dataset appears on the map before its
quality data. The results are as fresh as the mirror, not live.

## Open points
- KilometricPost geometry via LRS (`era:hasLRS` + `era:measuredDistance`).
- UAT v4.0.0 adds TAF/TAP message classes as InfrastructureElement
  subclasses; they have shapes (0 instances) and the UI hides empty classes.
- Shapes are generated from the union of both ontologies; v4 renames would
  need a shape per version if they diverge.
