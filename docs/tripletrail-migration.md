# Moving RINF Atlas to TripleTrail

Status (2026-12-02): done. RINF Atlas 2.0.0 runs on TripleTrail 0.3.2 alone (0.3.4 after 2.0.1); the PostGIS
and Oxigraph code was removed before the release and lives on in the `1.x` branch. This
document is kept as the record of the move: what was planned, what was built in each step and
what was measured. Names below are those of the time: `docker-compose.2.yml` is now
`docker-compose.yml` (with `ATLAS_PORT`, not `ATLAS2_PORT`), `tests/smoke2.sh` is
`tests/smoke.sh`, the browser tests of `web/e2e2` are in `web/e2e`, and the `atlas2` command is
`atlas` (`atlas2` still works). The early figures come from TripleTrail 0.3.0 and 1.x's `main`,
on the same 8 PROD infrastructure managers (DE, FR, AT, CH, BE, NL, LU, NO: 616,026 elements),
4 cores.

## Goal

In 1.x the atlas kept the data twice and served it with its own code:
- the worker mirrors every ERA graph in an embedded Oxigraph store;
- it extracts every element into PostGIS;
- FastAPI answers facets, search, tiles, colouring, extent, feature details and OGC API Features
  from PostGIS.

[TripleTrail](https://github.com/Matdata-eu/tripletrail) 0.3.0 does all of that from the RDF
itself, from the same SHACL facet shapes (`tripletrail shapes import-atlas shapes/`). The target:

```mermaid
flowchart LR
  subgraph ERA
    EXP[Dataset explorer API]
    GDB[(GraphDB rinf-plus)]
  end
  subgraph RINF Atlas
    W[worker<br/>poll, download, validate, exports, ERATV]
    TT[(tripletrail<br/>one dataset per environment,<br/>a named graph per ERA graph)]
    API[api<br/>vehicle check, line profile, scorecard,<br/>exports, datasets, quality, ERATV, layers]
    ST[(tripletrail dataset atlas<br/>jobs, exports, dataset status, ERATV)]
    WEB[web<br/>nginx + MapLibre UI]
  end
  EXP --> W
  GDB -- graph downloads --> W
  W -- GSP PUT/DELETE, shapes, reports --> TT
  W -- SPARQL updates --> ST
  API -- SPARQL --> TT
  API -- SPARQL --> ST
  WEB -- /api --> API
  WEB -- /tt: tiles, facets, search, OGC, describe --> TT
```

What goes away: the Oxigraph mirror (`worker/atlas/mirror.py`) and PostGIS's feature index, along
with the code that fills them and reads them:
- `extract.py`, `resolve.py`, the facet SQL of `views.py`;
- the theme cache;
- in `api/`: `facets`, `search`, `theme`, `extent`, `tiles`, `feature`, `gis.py` (OGC API),
  `query.py`.

That is about 2,500 lines of Python and SQL and 10 GB of disk on PROD (6.9 GB mirror plus
3.1 GB PostGIS for 8 IMs, against 2.6 GB in TripleTrail).

## Where TripleTrail stands (0.3.0, 8 PROD IMs)

| Atlas feature | TripleTrail 0.3.0 | Status |
|---|---|---|
| Ingest a graph | GSP `PUT /{env}/data?graph=G`: all 8 IMs in 5.6 min, one IM 2 to 156 s | ready |
| Facet shapes | `shapes import-atlas` + `PUT /$/datasets/{env}/shapes/files` | ready: 31 layers, each instance in its most specific class; counts per class equal PostGIS's |
| Facet counts, filters, multi-class, shared facets | `/tiles/facets?collection=…` | ready, faster than PostGIS |
| Roll-up of track facets to sections | `tts:rollsUpTo` | ready, faster (first filter 0.7 s, PostGIS 4.6 s) |
| Search box | `/tiles/search` | ready, faster |
| Vector tiles, low-zoom generalisation, colouring | `/tiles/all`, `color.{c}=` | ready; **uncached tiles 2 to 10 times slower from z9 (#555)**, cached ones 11 to 30 ms |
| Legend counts, colour classes | `color=` on facets, `tts:colorClasses` | ready |
| Views and requirement checks | `tts:MapView`, `tts:select` computed facets | ready (import-atlas) |
| Data quality facet | `tts:qualityReport <graph>` | ready |
| OGC API Features | `/{env}/ogc` | ready, as fast |
| "Limit to view" (bbox) | `bbox=` | ready: 26 to 49 ms per new box (PostGIS 9 to 39 ms) |
| One dataset on the map (graphs) | `graph=` | ready: 10 to 17 ms (PostGIS 26 to 130 ms) |
| Updates while serving | stale counts until warmed again | ready: 12 to 23 ms right after a write, fresh about 100 s later; new filters meanwhile slow (#555) |
| Class selection on tiles, show at every zoom | `collection=`, `allZoom=` on `/tiles/all` | ready |
| Results list (paged, every match, lon/lat) | `/tiles/features` | ready, faster (first 100 of everything 0.6 s, PostGIS 1.3 s) |
| Unlocated counts, extent of a state | `unlocated` on facets, `bbox` of `/tiles/features` | ready |
| Record facets (track load, raised pantographs) | not carried over by import-atlas, by design | the vehicle check reads them over SPARQL (step 4) |
| SHACL validation | `tripletrail validate`, messages filled | ready (already used since #103) |
| Describe and graph view | local SPARQL, or describe pages from rinf-describe's shapes | ready, about 100 times faster than ERA (below) |

## No migration: a new version next to the old one

The TripleTrail atlas is a new major version (2.0), not an upgrade of a running instance:
- it has its own compose project (`name: rinf-atlas-2`), volumes and port;
- it fills itself from ERA, which takes a few minutes per environment;
- an operator runs both versions side by side and points the public name at 2.0 once it is
  ready, then removes the 1.x stack with its volumes;
- there is no upgrade path, no data migration and no compatibility layer: no redirect of
  `/api/ogc`, no copy of export jobs or ERATV harvests.

Links into the app (the `#…` state in [urls.md](urls.md)) keep working, because the web app
reads the same state. 1.x keeps getting fixes on a branch until 2.0 replaces it.

The copy to TripleTrail that 1.x's worker can make (`ATLAS_TRIPLETRAIL_URL`, `atlas
tripletrail-sync`, merged in #110) stays as it is. It is useful for comparing the two on the same
data while 2.0 is built, and 2.0's worker reuses its `tt_store.TripleTrail` client.

To turn that copy on in 1.x:
- set `ATLAS_TRIPLETRAIL_URL=http://tripletrail:7878` and a token in `ATLAS_TRIPLETRAIL_TOKEN`
  (`.env`), then start the service with `docker compose --profile tripletrail up -d`. TripleTrail's
  own map, OGC API and SPARQL are on `127.0.0.1:${ATLAS_TRIPLETRAIL_PORT:-7878}`;
- the worker writes each graph of the mirror after every sync and reindex (a GSP `PUT`, a `DELETE`
  for a removed graph) and installs the facet shapes after they change. A failure is logged and
  retried on the next cycle. It never fails the sync;
- `atlas tripletrail-sync [--env E]` does it now. The worker remembers what it wrote
  (`{env}.tripletrail.json` next to the mirror) and starts over when the URL changes. It cannot
  see that a server lost its data (a removed `tripletrail` volume): run
  `atlas tripletrail-sync --force` then.

## What 2.0 is made of

| Service | Role |
|---|---|
| `tripletrail` | `ghcr.io/matdata-eu/tripletrail`, pinned (0.3.0 or later: it refuses to listen beyond loopback without `--update-token` and `--admin-token`). One dataset per environment (`prod`, `uat`), union default graph, a named graph per ERA graph, the facet shapes as its shape set, a named graph per validation report. Plus the dataset `atlas` for the app's own state (below). Writes and admin requests need a token. |
| `worker` | Python. It polls the ERA explorer and downloads each changed graph, then writes it with a GSP `PUT` (a `DELETE` when it goes). It validates with `tripletrail validate` and stores the report. It runs export jobs from SPARQL and harvests ERATV. No Oxigraph, no psycopg. |
| `api` | FastAPI, only what TripleTrail doesn't do: the vehicle check, line profile, scorecard, exports queue and files, datasets and data quality, ERATV, extra layers, `envs`/`meta`. It reads over SPARQL. |
| `web` | The same MapLibre app. `api.ts` sends facets, search, tiles, colouring, extent and the feature panel to TripleTrail through nginx (`/tt/`, read-only paths only), the rest to `/api`. |

The atlas query state maps onto TripleTrail's parameters in one module (`web/src/tt.ts`):
- `classes` becomes `collection=`;
- a plain filter key becomes `{key}=`, and a `class/key` filter becomes `{class}.{key}=`;
- range `min`/`max` becomes `.min`/`.max`;
- `graphs` becomes `graph=`, `bbox` becomes `bbox=` and `q` becomes `q=`;
- `all_zoom` becomes `allZoom=`;
- the results list reads `/tiles/features` and "zoom to results" its `bbox`.

The vehicle check colours sections by their IRI: the API answers the IRIs per colour, and the
map sets a feature state on the sections that do not have the most common colour (which is the
layer's default). Tiles carry a section's IRI in their `iri` property, which one source promotes
to the feature id; generalised tiles (low zoom, dense areas) carry only a number as the feature
id, the low 40 bits of the IRI's 64-bit FNV-1a hash, which the web app computes too, so a second
source over the same tiles keeps those ids.

## The app's own state in TripleTrail

Jobs, export jobs, dataset status, ingest runs and ERATV live in a third TripleTrail dataset,
`atlas`, next to `prod` and `uat`. There is no SQL database.

- **Records with shapes.** Each kind is a class with a node shape in the `atlas` dataset's own
  shape set:
  - `atlas:Job` (kind, env, status, times);
  - `atlas:Export` (the request as JSON, status, progress, file name, graphs read, expiry);
  - `dcat:Dataset` per ERA graph (fingerprint, status, triples, error, explorer metadata), with an
    `atlas:Validation` for its last check (counts, status, shapes used, report graph);
  - `atlas:IngestRun`;
  - `atlas:EratvType` (the XML, its Turtle and summary) and `atlas:EratvRequest`.

  TripleTrail's REST API (`/atlas/api/v1/{class}`) then reads and writes them as JSON. A write is
  checked against the shapes first and refused with 422, which replaces the `CHECK`s of
  `init.sql`.
- **Queues.** A worker claims a job with one SPARQL update, which TripleTrail runs as one
  transaction, so two workers never take the same job. The update's `WHERE` picks the oldest
  queued job in a sub-select (`ORDER BY ?created LIMIT 1`), deletes its `atlas:status "queued"`
  and inserts `"running"` with `atlas:claimedBy` the worker's id. The worker then reads back the
  job it claimed.
- **Not in a triple store.** The export files stay on a shared volume, as today. Only their
  metadata is in `atlas`. The validation reports go into the environment's dataset, as the named
  graph `urn:atlas:quality:{graph}`, so the map's quality facet (`tts:qualityReport`) reads them
  where the data is.
- **Kept small.** Finished jobs and expired exports are deleted by the worker after the retention
  period, as today. The dataset holds thousands of triples, not millions.
- **A bonus.** The dataset catalogue is real DCAT. TripleTrail can serve it read-only
  (`/atlas/api/v1/Dataset`, or SPARQL) as an open catalogue of what the atlas has indexed, with no
  extra code.

The risk is the job queue's write rate: a progress update every batch of an export. If that
proves slow, progress can stay in the worker's memory and be written every few seconds.

## Describe from TripleTrail too

1.x describes an element and draws its graph view live from ERA's GraphDB, the one call that
reaches ERA. With every graph in TripleTrail, 2.0 answers these locally. On an operational point
of Infrabel (67 triples, the same set as ERA's):

| | ERA (GraphDB) | TripleTrail |
|---|---|---|
| outgoing triples (SPARQL) | 115 ms (666 ms first) | 1 to 10 ms |
| incoming triples | 115 ms | 1 to 2 ms |
| the atlas's `/api/describe` (with labels), first call | 2.3 to 8.7 s | n/a |

So 2.0 drops the live describe and ERA is only a data source. The data is then as fresh as the
last poll (30 minutes) instead of live. That is the same as for the map today.

[RINF Describe](https://github.com/Matdata-eu/rinf-describe) can use TripleTrail the same way, in
one of two forms:
- point its SPARQL endpoint at the atlas's TripleTrail (`/tt/{env}/sparql`, read-only), which
  needs no code change. This is the same open decision as the public SPARQL endpoint below;
- or let TripleTrail's own describe pages replace it. TripleTrail reads rinf-describe's `shapes/`
  as they are, and on ERA's Luxembourg sample all 237 pages show the same groups and rows as
  rinf-describe. The atlas's "Full describe" link (`ATLAS_DESCRIBE_URL`) then points at
  `/tt/{env}/describe?iri={iri}` (TripleTrail runs with `--base-path /tt`, 0.3.1, #588).

## Work, in order

1. Done: tripletrail#436 to #439 are fixed in 0.3.0 and re-measured
   (`rinf-atlas-plans/tripletrail/verdict-v0.3.0.md`). #555 (uncached tile speed) has to be
   fixed before the public switch (step 6), not before the build.
2. Start the `2.0` branch:
   - compose with `tripletrail`, `worker`, `api` and `web`;
   - the worker writes graphs, shapes and reports to TripleTrail;
   - the `atlas` dataset with its shapes, and the dataset status there.

   Done so far (the `2.0` branch): `docker-compose.2.yml` (project `rinf-atlas-2`) with
   `tripletrail` 0.3.0 (tokens required) and the worker's `atlas2 run`
   ([worker/atlas/cli2.py](../worker/atlas/cli2.py)). It writes ERA's graphs straight to
   TripleTrail ([ingest.py](../worker/atlas/ingest.py)) and keeps the dataset status, the
   ingest runs, a job queue and the installed shapes' digest in the `atlas` dataset
   ([state.py](../worker/atlas/state.py)), whose own shapes give TripleTrail's REST API
   (`/atlas/api/v1/datasets`, `/jobs`, `/ingest-runs`).

   Validation ([quality2.py](../worker/atlas/quality2.py)): after each sync, the graphs whose data
   or run fingerprint changed are read back from TripleTrail and checked with `tripletrail
   validate`, as in 1.x. Each report goes into the environment's dataset as
   `urn:atlas:quality:{graph}`, the outcome onto the graph's `dcat:Dataset` record (`qa_*`), and
   the results about features into `urn:atlas:quality`, which the shape set names with
   `tts:qualityReport` for the map's `quality` facet (one graph only until tripletrail#562).
   The report graphs are part of the environment's union default graph, so a plain SPARQL query
   over it also sees their `sh:ValidationResult` triples; a query about the data alone uses
   `GRAPH ?g { … } FILTER(!STRSTARTS(STR(?g), "urn:atlas:quality"))`, as describe does.
   `atlas2 validate [--force]` queues a pass. When a report has at most `html_max_results`
   results and the `shacl-report` CLI is installed (it is in the worker image), the worker also
   renders shacl-report's HTML viewer, as 1.x does. The page is not RDF, so it is a gzipped file
   on the `reports` volume (`{env}/{sha256(graph)[:32]}.html.gz`, `ATLAS_REPORTS`), written by the
   worker and read by the api, which serves it in the same sandbox as 1.x
   (`/api/quality/report?format=html`). A graph that is removed, or whose next report is too
   large, loses its page.

   The api's first part ([api/app2](../api/app2/main.py), service `api`): `/api/health`, `envs`,
   `meta`, `datasets`, `quality/summary`, `quality/report`, `quality/shapes`, `shapes`,
   `shapes/file` and `describe`, with 1.x's paths and answers, read from TripleTrail. The worker
   publishes the compiled facet shapes for it (setting `defs`, [defs.py](../worker/atlas/defs.py)).
   Describe reads the environment's dataset (5 to 10 ms) instead of ERA.
3. The web app on TripleTrail's map API. Done so far: [web/src/tt.ts](../web/src/tt.ts) answers
   facets, search, extent, the colour legend and the tile URL from TripleTrail for an
   environment whose `/api/envs` entry has `tripletrail` (the api sets it, from
   `ATLAS_TRIPLETRAIL_PUBLIC_URL`, default `/tt`), in 1.x's shapes, so the rest of the app is
   unchanged. The map keeps its layers and adds a copy per class (`{layer}@{class}`, TripleTrail
   has a source layer per collection). `/api/feature` reads a feature's classes, values, data
   quality results and geometry over SPARQL. The web's nginx proxies `/tt/{env}/tiles|ogc|describe`
   read only (not `atlas`), plus `/tt/$/ui/` and `/tt/~/assets/` for the describe pages'
   scripts (TripleTrail runs with `--base-path /tt`); the `web` service is in
   `docker-compose.2.yml` on `ATLAS2_PORT` (8081).

   Since TripleTrail 0.3.1 the map has 1.x's data quality halo (the tiles carry each feature's
   `quality` beside its colour value, `prop.{collection}=quality`, tripletrail#589) and the
   legend's counts per colour class come with the facets (`missing=true`, `bins=5`, #590). Not
   like 1.x yet: the legend lists "Mixed" for features with several values without a count
   (TripleTrail counts them under each of their values), and the results list does not count
   features without a position. Sections
   of line are coloured by their tracks' values, as in 1.x, through TripleTrail's
   `tts:rollsUpTo` (which `import-atlas` writes for running tracks and tracks): the tiles ask for
   `color.section-of-line={key}` too, and the legend names the sections. A range facet gives the
   highest value of the tracks (the lowest for a facet with `atlas:rollUp "lowest"`, which the worker
   installs as a computed facet of the sections), and a terms facet "mixed" when they differ or when one of them has
   several values, as 1.x. The legend counts the tracks only.

   Tests: CI's `End-to-end 2.0` job starts `tripletrail`, `api` and `web` from
   `docker-compose.2.yml`, loads the Luxembourg sample with `atlas2 load-file`
   ([tests/smoke2.sh](../tests/smoke2.sh)) and runs the browser tests in `web/e2e2`
   (`npm run test:e2e2`): class counts, tiles, filters, search, the speed legend's bands and
   counts, feature details and the read-only proxy. Each next 2.0 feature adds its tests there.
4. Vehicle check, line profile and scorecard over SPARQL. Measure the vehicle check first: today
   it is one SQL query per profile over `feature.facets`, and it is the part most likely to be
   slow. A computed facet per rule is the fallback.

   Done so far: `/api/layers` (1.x's module as is), `/api/lines` and `/api/profile`
   ([profile2.py](../api/app2/profile2.py)) with 1.x's answers and ordering code. What 1.x read
   from `feature.facets` and `feature_link` comes from the data with the shapes' paths: a
   section's ends, length and line id are its facet paths, its tracks follow their class's
   `geometry_from` rule (`era:isPartOf|^era:hasPart`), and positions are read as WKT with the
   class's `geometry_path`. On Luxembourg: the 22 sections of Luxembourg - Troisvierges in
   52 ms, the route between its ends in 65 ms (26 ms with the section graph cached), lines in
   18 ms. Ids in the answers are IRIs (2.0 has no numeric feature ids). `/api/lines` reads every
   line once per data version and filters in memory.

   The vehicle check ([compat2.py](../api/app2/compat2.py)) keeps 1.x's rules and answers, but
   evaluates them in Python instead of SQL. Per environment it reads what the rules compare
   into memory once per data version (the datasets' fingerprints): the facet values of tracks,
   sections and linked features (tunnels), the record rows (load capability, raised
   pantographs; the published `defs` now carry a record facet's `fields`), and which tracks
   belong to which section. Tracks with the same values share one evaluation, so a check is one
   evaluation per distinct combination. Checked against 1.x on Luxembourg: the same colour for
   every section on 1,700 profiles, and the same explanation on 3,285 (record rows list their
   fields in the shape's order). On Austria and Luxembourg (17,000 tracks, 1,508 sections)
   the index loads in 2 s and holds about 12 MB; a check then takes 7 to 16 ms. All of PROD
   should load in well under a minute on the first check after a sync.

   The views' scorecard ([views2.py](../api/app2/views2.py)) counts TripleTrail's computed
   check facets: one `/tiles/facets` call for the selection and one per group value. On
   Luxembourg its counts equal 1.x's for every view, check and corridor. Since TripleTrail
   0.3.1 it has kilometres (`measure=length`, tripletrail#591) and a row for the sections
   without a group value (no corridor, `{group}.missing=true`), as 1.x.
5. Exports from TripleTrail, with the same writers and recipes
   ([exporter2.py](../worker/atlas/exporter2.py), [exports2.py](../api/app2/exports2.py)). The
   api stores an `atlas:Export` record with the selection as map API parameters, and the worker
   runs it in a thread pool beside its poll loop:
   - the selection is TripleTrail's `/tiles/features` (every filter the map has), paged into a
     small SQLite file next to the export;
   - tables and GIS files take TripleTrail's geometry from the OGC API items of each class, so
     derived geometry (a tunnel on its section) comes too. The whole class was paged, because
     pages with a `bbox` had no stable order (tripletrail#592); since 2.6 a small selection
     reads only its box;
   - every element is resolved over SPARQL with 1.x's resolver, each provider graph as the
     default graph (`default-graph-uri`);
   - progress and cancel go through the record. The api writes only these records, with the
     update token.

   On Luxembourg the Turtle has the same triples as 1.x's (TripleTrail keeps ERA's lexical
   form `"413.0"`, where 1.x's mirror wrote `"413"`) and the CSV the same cells, apart from the
   order of some values in a cell, the point and the 7th decimal of some coordinates. 13,514 Austrian and Luxembourg tracks take 20 s
   as GeoJSON and 42 s as GeoPackage.

   The quick export ([quick2.py](../api/app2/quick2.py)) reads facets with a path over SPARQL
   per batch of 500, and the computed ones (views' checks, data quality) from `/tiles/features`
   filtered on each value. A view's quick export equals 1.x's on Luxembourg. It also fills the
   text facets (names, identifiers), which 1.x left empty, and has no WKT (full exports do).

   ERATV lookups ([store2.py](../worker/atlas/eratv/store2.py), [eratv2.py](../api/app2/eratv2.py))
   keep the types and requests as `atlas:EratvType` and `atlas:EratvRequest` records. 1.x's
   `Lookups` does the requests through a storage backend (PostgreSQL or TripleTrail). The bulk
   harvest stays 1.x only (ERATV's CAPTCHA, docs/eratv.md).

   Describe and the graph view from TripleTrail instead of ERA.
6. Run 2.0 next to 1.x on the public data, compare, switch the public name, and archive 1.x.
   Nothing in TripleTrail is due before the switch any more. TripleTrail 0.3.2 fixed the last
   blocker, tripletrail#643 (measured on all of PROD, 2026-12-01). Uncached `tunnel` tiles,
   whose geometry comes from their section, now take under 1 ms alone and 1 to 8 ms 8 at once,
   where they took 2 to 8 s each and 8 at once took the server from 4.3 to 10.8 GB. Opening the
   app at zoom 5 with the vehicle check on: slowest tile 0.4 s, server at 5.7 GB at most (it
   was 11 to 22 s and 12.7 GB). Map ready after 495 s, 5.3 GB.

   Fixed in TripleTrail 0.3.1 (measured on all of PROD, 2026-11-30): #603, where the zoom-3
   tile now takes 0.3 s instead of 26 s with no memory growth, and #555, where uncached tiles
   of the app's other 30 collections take 1 to 5 ms at zoom 5 to 12, alone or 8 at once. The
   server holds 5.3 GB after a warm-up of 559 s.

   Checked on all of PROD (101 datasets, 2026-11-30, one 4-core container with 15 GB):
   - sync of every dataset into TripleTrail: 16 min; map ready 470 to 650 s after each start,
     4.2 to 4.7 GB;
   - vehicle check: index 38 s, api 609 MB; answer 0.35 s, 4.2 MB (550 kB gzipped) for 69,711
     sections; the browser colours the map at zoom 10 (uncached tiles 4 to 10 s, #555);
   - `/api/lines` 0.19 s; a line profile (100 sections) 5 s first, 0.05 s cached;
   - whole-class exports: sections of line as GeoPackage in 281 s (222 MB), running tracks as
     GeoJSON in 67 min (1.5 GB), operational points as CSV in 182 s (716 MB, most of it
     `era:digitalSchematicOverview` literals of up to 24 MB);
   - quick exports filtered on a check (12 s) and on quality (0.6 s warm, 3,904 rows) are
     correct;
   - validation: 82 graphs in 46 min, the machine at 10.6 GB at most. Germany (11.7 million
     triples) needs more than 8.6 GB for `tripletrail validate`: set `ATLAS_QUALITY_MAX_TRIPLES`
     to skip it, or give the worker more memory.

   Again with TripleTrail 0.7.0 (2026-12-23, the same 101 datasets, one 4-core container with
   16 GB): counts warm 7 to 8 minutes after installing the shapes, and until then facet counts can
   be missing or time out (503). `tripletrail validate` on Germany (11.9 million triples plus the
   vocabularies) peaked at 8.0 GB with ERA's shapes v4.0.2 and 11.6 GB with v3.2.2, about 6 minutes
   each, with a temporary report of 12 to 13 GB on disk.

   Gaps that can stay after the switch: no count of the features with several values in the
   legend, and exports paged whole classes until 2.6 (tripletrail#592). The halo, "mixed" (#589), the
   legend's class counts (#590), the scorecard's kilometres (#591) and the path prefix (#588)
   came with 0.3.1.

## Open decisions

1. **Public SPARQL.** 2.0 could expose `/tt/{env}/sparql` read-only, with a timeout. That gives
   users a fast local endpoint, at the cost of load on the server that draws the map.
2. **One server or two.** One TripleTrail server with three datasets (proposed), or one per
   environment. One server shares the 256 MiB tile cache and the memory: about 2.6 GB for 8 PROD
   IMs, so expect about 4 to 5 GB for all of PROD plus UAT.

## Risks

- Uncached tiles take milliseconds since 0.3.1 (#555) and 0.3.2 (#643, the tunnels). A
  collection whose index the warm-up had no time for gets it right after, in the background;
  until then its tiles are slower. Repeats come from
  TripleTrail's tile cache, and nginx can cache `/tt/*/tiles/` for 5 minutes. Every update
  empties TripleTrail's tile cache.
- Warm-up takes about 5 minutes per start on 8 IMs (0.3.0), and the server holds 2.6 GB. On
  all of PROD it takes 8 to 11 minutes and 4.2 to 4.7 GB. Start the web app after TripleTrail is ready
  (healthcheck on `/$/ready`).
- The vehicle check reads its index again after every sync: the first check after one waits
  for it (2 s for Austria, 38 s for all of PROD).
