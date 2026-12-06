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
| `tripletrail` | [TripleTrail](https://github.com/Matdata-eu/tripletrail) 0.4.0 | The store: one dataset per environment (`prod`, `uat`) with a named graph per ERA graph, the facet shapes as its shape set, and the data quality results; plus the dataset `atlas` with the app's own state. From the shapes it serves the map API (vector tiles, facet counts, feature lists), an OGC API – Features, describe pages and SPARQL. |
| `worker` | Python 3.14, TripleTrail (Python package and CLI), shacl-report | Polls ERA and writes changed named graphs to TripleTrail (one Graph Store PUT each), installs the facet shapes, validates each changed dataset against ERA's SHACL shapes (`tripletrail validate`), runs the export jobs and ERATV lookups the api queues. See [datasets.md](datasets.md). |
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
  its map and facet indexes from them; the api and UI read the compiled facet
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
- **State as RDF.** Dataset status, ingest runs, the job queue, export
  records and ERATV lookups live in TripleTrail's `atlas` dataset, whose
  shapes give them a REST API. There is no other database.
- **Exports from the local copy.** Full exports (RDF, tables with every RINF
  property, GIS files) are worker jobs that read TripleTrail, so they never hit
  ERA's endpoint ([export.md](export.md)).
- **Environments side by side.** PROD and UAT are two datasets of one
  TripleTrail server; the UI switches between them.

Measured on all of PROD (101 datasets, about one million elements, a 4-core
box): sync 16 minutes, validation 46 minutes more, TripleTrail 6.3 GB on disk
and 5 to 6 GB of memory after a warm-up of 8 to 11 minutes; uncached tiles
1 to 5 ms. Details in [tripletrail-migration.md](tripletrail-migration.md), which
also records how 2.0 replaced 1.x's Oxigraph mirror and PostGIS index.

More detail: [DESIGN.md](DESIGN.md).
