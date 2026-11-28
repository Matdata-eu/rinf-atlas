# Moving RINF Atlas to TripleTrail

Status: plan; phase 1 is implemented (2026-11-28). The figures come from TripleTrail 0.2.0 and
`main`, on the same 8 PROD infrastructure managers (DE, FR, AT, CH, BE, NL, LU, NO: 616,026
elements), 4 cores.

## Goal

Today the atlas keeps the data twice and serves it with its own code:
- the worker mirrors every ERA graph in an embedded Oxigraph store;
- it extracts every element into PostGIS;
- FastAPI answers facets, search, tiles, colouring, extent, feature details and OGC API Features
  from PostGIS.

[TripleTrail](https://github.com/Matdata-eu/tripletrail) 0.2.0 does all of that from the RDF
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
    ST[(state<br/>jobs, exports, dataset status, ERATV)]
    WEB[web<br/>nginx + MapLibre UI]
  end
  EXP --> W
  GDB -- graph downloads --> W
  W -- GSP PUT/DELETE, shapes, reports --> TT
  W <--> ST
  API -- SPARQL --> TT
  API <--> ST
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

## Where TripleTrail stands (0.2.0, 8 PROD IMs)

| Atlas feature | TripleTrail 0.2.0 | Status |
|---|---|---|
| Ingest a graph | GSP `PUT /{env}/data?graph=G`: all 8 IMs in 5.6 min, one IM 2 to 156 s | ready |
| Facet shapes | `shapes import-atlas` + `PUT /$/datasets/{env}/shapes/files` | ready; needs `tts:hidesGenerated` added (#439) |
| Facet counts, filters, multi-class, shared facets | `/tiles/facets?collection=…` | ready, faster than PostGIS |
| Roll-up of track facets to sections | `tts:rollsUpTo` | ready (first filter can take 18 s) |
| Search box | `/tiles/search` | ready, faster |
| Vector tiles, low-zoom generalisation, colouring | `/tiles/all`, `color.{c}=` | ready; uncached tiles 2 to 10 times slower from z9, cached ones much faster |
| Legend counts, colour classes | `color=` on facets, `tts:colorClasses` | ready |
| Views and requirement checks | `tts:MapView`, `tts:select` computed facets | ready (import-atlas) |
| Data quality facet | `tts:qualityReport <graph>` | ready |
| OGC API Features | `/{env}/ogc` | ready, as fast |
| "Limit to view" (bbox) | `bbox=` | **41 to 46 s per new box (#436)** |
| One dataset on the map (graphs) | `graph=` | **11 to 13 s per new graph (#437)** |
| Updates while serving | writes invalidate the caches | **first facets 29.5 s after each update (#438)** |
| Class selection on tiles, show at every zoom | n/a | **missing (#439)** |
| Results list (paged, every match, lon/lat) | `/tiles/search` stops at 20 | **missing (#439)** |
| Unlocated counts, extent of a state | n/a | **missing (#439)** |
| Record facets (train length, braking) | left out by import-atlas | **missing (#439)** |
| SHACL validation | `tripletrail validate`, messages filled | ready (already used since #103) |
| Describe | describe pages from rinf-describe shapes, local | ready; the atlas's live ERA describe can stay |

## Phases

Each phase ships on its own and leaves a working atlas.

### Phase 1: TripleTrail beside PostGIS (this PR)

- A `tripletrail` service in `docker-compose.yml` (image `ghcr.io/matdata-eu/tripletrail:0.2.0`),
  one on-disk dataset per environment, union default graph, opt-in through the compose profile
  `tripletrail`. Its UI and APIs are bound to `127.0.0.1` by default.
- The worker writes every graph it mirrors to TripleTrail too (`ATLAS_TRIPLETRAIL_URL`): a GSP
  `PUT` of the downloaded file, a `DELETE` for a removed graph. After the shapes change it
  installs them as the dataset's own shape set (`import-atlas`, with the generated layers hidden).
  A failure there is logged and retried on the next cycle. It never fails the sync, so PostGIS
  stays authoritative.
- `atlas tripletrail-sync [--env E]` copies the whole mirror into TripleTrail once, for an
  existing instance. The worker remembers what it wrote (`{env}.tripletrail.json` next to the
  mirror) and starts over when `ATLAS_TRIPLETRAIL_URL` changes. It cannot see that a server lost
  its data (a removed `tripletrail` volume): run `atlas tripletrail-sync --force` then.
- The worker image ships TripleTrail 0.2.0 (also the SHACL validator).

Nothing in the UI changes. Operators can open TripleTrail's own map and OGC API on the same data
and compare.

### Phase 2: the map from TripleTrail (after #436 to #439)

- nginx proxies `/tt/` to TripleTrail, read-only: only `GET` on `/{env}/tiles/`, `/{env}/ogc/`
  and `/{env}/describe`. Writes and `/$/` stay on the internal network, and the server runs with
  `--auth-config` so only the worker can write.
- `web/src/api.ts` sends facets, search, tiles, colouring, extent and the feature panel to
  TripleTrail. One small module (`tt.ts`) maps the atlas query state onto TripleTrail's
  parameters:
  - `classes` becomes `collection=`;
  - a plain filter key becomes `{key}=` and a `class/key` filter becomes `{class}.{key}=`;
  - range `min`/`max` becomes `.min`/`.max`;
  - `graphs` becomes `graph=`, `bbox` becomes `bbox=` and `q` becomes `q=`;
  - `all_zoom` becomes the new parameter from #439.
- The vehicle check and other id-based colouring switch from PostGIS ids to TripleTrail's MVT
  feature ids: the low 40 bits of the IRI's FNV-1a hash, which the API can compute. Above z8
  tiles carry the `iri` too.
- The OGC API moves to `/tt/{env}/ogc`. `/api/ogc` answers `308` there for a release, so QGIS
  connections keep working.
- The links in `urls.md` stay as they are: the state in the `#` part is unchanged.

### Phase 3: PostGIS and the mirror go

- The remaining API features read TripleTrail over SPARQL instead of `feature.facets`:
  - **vehicle check:** the compiled profile becomes one SPARQL `SELECT` per check over tracks and
    sections, or a computed facet. This is the riskiest part for speed, so it needs its own
    measurement against today's 1 query per profile;
  - **line profile:** sections via `opStart`/`opEnd`. Routing can use TripleTrail's `pgr`
    services or stay in Python on a cached edge list;
  - **scorecard;**
  - **lines search.**
- Exports read `CONSTRUCT`/`SELECT` from TripleTrail instead of the mirror: same recipes, same
  fingerprints.
- Validation reports go to a named graph per dataset (`urn:atlas:quality:{graph}`). One
  `tts:qualityReport` graph collects the results, so the map's quality facet comes from
  TripleTrail.
- Operational state moves out of PostgreSQL. That covers dataset status, ingest runs, jobs,
  export jobs and ERATV requests and types. See the open decision below.
- `db` leaves `docker-compose.yml`. An upgrade note explains how to drop the `pgdata` and
  `mirror` volumes.

## Open decisions

1. **Operational state after phase 3.** The proposal is SQLite in a volume shared by `worker`
   and `api` (WAL mode, one host, as today's compose). The alternatives are a plain PostgreSQL
   without PostGIS (least code change, since everything uses psycopg), or RDF in TripleTrail (a
   DCAT catalogue of the datasets is natural, but job queues are not).
2. **Public SPARQL.** Phase 2 could also expose `/tt/{env}/sparql` read-only, with a timeout. That
   gives users a fast local endpoint, at the cost of load on the server that draws the map.
3. **UAT and PROD.** One TripleTrail server with two datasets (proposed) or one per environment.
   One server shares the 256 MiB tile cache and the memory: about 2.3 GB for 8 PROD IMs, so
   expect about 4 GB for all of PROD plus UAT.

## Risks

- Uncached tiles from z9 up are slower than PostGIS. Repeats come from TripleTrail's tile cache,
  and nginx can cache `/tt/*/tiles/` for 5 minutes as the API's `Cache-Control` does today. Every
  update empties TripleTrail's cache (#438).
- Warm-up is 2 minutes per start on 8 IMs. Start TripleTrail before the web app (healthcheck on
  `/$/ready`).
- The vehicle check over SPARQL is unmeasured. Phase 3 measures it first.
