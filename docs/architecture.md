# Architecture

RINF Atlas 2.0 is four containers started by one `docker-compose.yml`.

```mermaid
flowchart LR
  subgraph ERA
    EXP[Dataset explorer API]
    GDB[(GraphDB rinf-plus<br/>SPARQL + RDF4J REST)]
  end
  subgraph RINF Atlas
    W[worker<br/>Python, atlas CLI]
    TT[(TripleTrail<br/>datasets prod, uat, atlas)]
    API[api<br/>FastAPI]
    WEB[web<br/>nginx + MapLibre UI]
  end
  EXP -- what changed --> W
  GDB -- graph downloads --> W
  W -- graphs, shapes, reports, state --> TT
  TT --> API
  API -- /api --> WEB
  TT -- /tt/{env}/ map API, OGC API, describe --> WEB
  WEB --> U((browser))
```

| Service | Technology | Role |
|---|---|---|
| `tripletrail` | [TripleTrail](https://github.com/Matdata-eu/tripletrail) 0.7.2 | The store: one dataset per environment (`prod`, `uat`) with a named graph per ERA graph, the facet shapes as its shape set, and the data quality results; plus the dataset `atlas` with the app's own state. From the shapes it serves the map API (vector tiles, facet counts, feature lists), an OGC API – Features, describe pages and SPARQL. |
| `worker` | Python 3.14, TripleTrail (Python package and CLI), shacl-report | Polls ERA and writes changed named graphs to TripleTrail (one Graph Store PUT each), installs the facet shapes, validates each changed dataset against ERA's SHACL shapes (`tripletrail validate`), also against earlier versions of those shapes, writes what Atlas derives from the data (what is valid today, which elements exist, names) into graphs of its own, runs the export jobs and ERATV lookups the api queues. See [datasets.md](datasets.md). |
| `api` | Python 3.14, FastAPI, uvicorn | What TripleTrail does not answer itself: environments and metadata, dataset status and data quality, the compiled shapes, feature details and describe (over SPARQL), line profiles, the vehicle check, the views' scorecard, export jobs and quick exports, ERATV lookups and the proxy for extra map layers. Contract: [api.md](api.md). |
| `web` | TypeScript, Vite, MapLibre GL JS, vis-network, nginx | The single-page UI; nginx serves the build, proxies `/api/` to the api and `/tt/{env}/tiles\|ogc\|describe` to TripleTrail, read only. |

## Key design choices

- **No live ERA queries.** ERA's endpoint is too slow for interactive faceting
  over about a million elements, so everything comes from the local copy in
  TripleTrail, describe and the graph view included.
- **Facets are SHACL.** `shapes/*.ttl` holds one node shape per
  `era:InfrastructureElement` subclass, with property paths annotated as
  facets (`terms`, `range`, `boolean`, `text`, `link`). The worker turns them
  into TripleTrail's shape set (`tripletrail shapes import-atlas`), which builds
  its map and facet indexes from them. An element is drawn at its own position,
  and at that of what it belongs to (`atlas:geometryFrom`: its primary location,
  its section) only when it has none, which `atlas_pack` adds to that set; the api and UI read the compiled facet
  list. A shape change rebuilds the indexes from the data TripleTrail holds,
  without downloading anything.
- **The map is TripleTrail's.** Tiles have one source layer per class
  (collection), with each feature's colour value and worst data quality
  severity; the UI adds a copy of each map layer per class. Facet counts,
  search and the results list come from TripleTrail's `/tiles/facets` and
  `/tiles/features`. The search reads TripleTrail's full-text index: labels
  plus the values of each class's `text` facets (codes such as a uopid), on
  any path (TripleTrail 0.4.0, tripletrail#820).
- **Facet semantics.** Shared facets (country, infrastructure manager) apply
  to every class. A class's own facets are scoped to that class
  (`class/key`), so filtering operational points leaves other classes alone.
  Counts for a facet ignore that facet's own selection (multi-select).
- **Valid today by default.** Datasets can hold several editions of the network.
  The worker marks the elements that are not valid today, and the map, counts,
  results, exports, line profile and vehicle check leave them out unless asked
  ([datasets.md](datasets.md#validity)). What Atlas derives like this is in
  graphs of its own, next to ERA's
  ([0008](../planning/decisions/0008-derived-facts-in-own-graphs.md)).
- **The vehicle check runs in the api.** Its rules are shared with other apps
  ([0002](../planning/decisions/0002-shared-vehicle-rules.md)) and evaluated in
  Python over an index of the tracks' values. Each api process reads that index
  from TripleTrail after a change of data and keeps it in memory; the index
  before it answers until the new one is ready.
- **One validator.** Data quality comes from `tripletrail validate`
  ([0007](../planning/decisions/0007-one-shacl-validator.md)). Results against
  other versions of ERA's shapes are files, so that comparing versions writes
  nothing to TripleTrail. The filter and the map read one worst severity per
  element, not the report, because a report leaves results out above its limits
  ([0009](../planning/decisions/0009-worst-severity-per-element.md)).
- **State as RDF.** Dataset status, ingest runs, the job queue, export
  records and ERATV lookups live in TripleTrail's `atlas` dataset, whose
  shapes give them a REST API. There is no other database.
- **Exports from the local copy.** Full exports (RDF, tables with every RINF
  property, GIS files) are worker jobs that read TripleTrail, so they never hit
  ERA's endpoint ([export.md](export.md)).
- **Environments side by side.** PROD and UAT are two datasets of one
  TripleTrail server; the UI switches between them.

Measured on all of PROD (101 datasets, about one million elements, a 4-core
box) with TripleTrail 0.3.1 and 0.3.2, around 1 December 2026: sync 16 minutes, validation
46 minutes more, TripleTrail 6.3 GB on disk and 5 to 6 GB of memory after a
warm-up of 8 to 11 minutes; uncached tiles 1 to 5 ms; the index of the vehicle
check about 600 MB per api process (there are two), and twice that while it is
read again. With 0.7.0 (23 December) the warm-up took 7 to 8 minutes, and
validating Germany, the largest dataset, 11.8 GB of memory (0.7.2, 29
December). Until the
warm-up ends, counts can be missing and the app says so. Details in [tripletrail-migration.md](tripletrail-migration.md), which
also records how 2.0 replaced 1.x's Oxigraph mirror and PostGIS index.

More detail: [DESIGN.md](DESIGN.md).
