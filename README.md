# RINF Atlas

[![CI](https://github.com/Matdata-eu/rinf-atlas/actions/workflows/ci.yml/badge.svg)](https://github.com/Matdata-eu/rinf-atlas/actions/workflows/ci.yml)
[![Images](https://github.com/Matdata-eu/rinf-atlas/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/Matdata-eu/rinf-atlas/pkgs/container/rinf-atlas-web)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A fast map + faceted search over ERA's Register of Infrastructure (RINF), for
every subclass of `era:InfrastructureElement` (operational points, sections of
line, tracks, sidings, tunnels, platforms, kilometric posts, ...), with PROD
and UAT side by side.

**Demo:** https://rinf-atlas.matdata.eu. It runs on a home
server and is hosted on a best-effort basis, so expect occasional downtime.

Documentation: [how datasets are updated](docs/datasets.md),
[exporting data](docs/export.md),
[architecture](docs/architecture.md), [HTTP API](docs/api.md),
[shareable links](docs/urls.md), [design notes](docs/DESIGN.md),
[extra map layers](docs/layers.md), [privacy statement](docs/privacy.md).

![RINF Atlas: operational points and sections of line in Belgium](docs/screenshots/overview.png)

What you can do with it:

- **Search and filter** every class at once, with facets defined in SHACL
  (below), and see the matches on one map; limit to the map view or to one
  dataset.
- **Colour the map** by any facet (maximum speed, electrification, ...) with a
  legend whose entries can be hidden.
- **Line profile**: lay a national line, a series of sections of line picked
  on the map, or the route between two operational points out as a strip along
  the distance, with one row per parameter of their tracks (maximum speed,
  electrification, gauge, ETCS level, gauging, line category...; rows are
  configurable), linked to the map and downloadable as CSV.
- **Views**: open a ready-made lens such as the European transport corridors
  (TEN-T), rail freight corridors, ERTMS or electrification, pick a corridor or
  country, and see where the lines meet the requirements of Regulation (EU)
  2024/1679 on the map and in a requirements table. Views are SHACL files in
  [`shapes/views/`](shapes/views/), so adding one needs no code.
- **Vehicle check**: fill in a vehicle profile, or compose a complete train of
  vehicles, and see which sections of line it is compatible with, with an
  explanation per track.
- **Data quality**: every dataset is validated against ERA's SHACL shapes;
  features with issues can be shown on the map.
- **Export** the results as CSV, Excel or Turtle, or open them in a desktop
  GIS ([Use in QGIS](#use-in-qgis)).
- **Describe** and a graph view of any element, from the local copy.
- **Share** any view as a link ([docs/urls.md](docs/urls.md)). The **?** button
  opens an in-app guide.

RINF Atlas 2.0 keeps a copy of ERA's RINF graphs in
[TripleTrail](https://github.com/Matdata-eu/tripletrail), a SPARQL store with a map API. A
worker fills it from ERA and validates every dataset; TripleTrail answers the map, the facets,
search and the OGC API itself, and a small api adds the rest (datasets, data quality, the line
profile, the vehicle check, views, exports). Nothing in the app queries ERA live.

```
ERA dataset explorer API ──┐                          ┌── web (nginx + MapLibre UI) :8080
ERA GraphDB (rinf-plus) ───┴─> worker ─> TripleTrail ─┤   /tt/{env}/: map tiles, facets, OGC API
                                         (prod, uat,  └── api (FastAPI): datasets, quality,
                                          atlas)          profile, vehicle check, exports
```

## Run it

With the published images (amd64 and arm64, from GitHub Container Registry):

```sh
cp .env.example .env        # set ATLAS_TRIPLETRAIL_TOKEN; optional: port, environments, graph subset
docker compose pull
docker compose up -d
docker compose logs -f worker
```

`ATLAS_TRIPLETRAIL_TOKEN` is required: a long random string (`openssl rand -hex 32`) that
the worker and api send for writes. Or build from source with `docker compose up -d --build`.
`latest` is the newest release: only version tags (`v2.0.0`) publish it, so a host that pulls
`latest` on a schedule gets released versions only. Set `ATLAS_VERSION` in `.env` to pin a
release (for example `2.0.0`, or `2.0` for its latest patch), or to `edge` to follow every push
to main.

Open `http://<host>:8080`. The first sync loads every provider graph of PROD and UAT into
TripleTrail (about 40 M and 27 M triples; the largest are DB InfraGO and SNCF Réseau).
Measured on a 4-core test box with all of PROD (101 datasets): the sync took 16 minutes and
data quality validation 46 minutes more; the map fills in as graphs land. After each start
TripleTrail needs about 6 minutes to warm up on all of PROD before the map draws (TripleTrail
0.4.0, 4 cores). To try it on
a few countries first, set for example `ATLAS_ONLY_GRAPHS=0088,0084,0082` (Infrabel, ProRail,
CFL) in `.env`.

Disk, measured for PROD: 6.3 GB for TripleTrail; plan for about 11 GB with UAT too, plus
space for exports.

Memory, measured for PROD: checking the data quality of Germany, the largest dataset, needs
11.8 GB beside TripleTrail's 6.4 GB. With the api and the worker, plan for 23 GB. On a machine
of 15 GB the system stopped both TripleTrail and the check. With less memory, set
`ATLAS_QUALITY_MAX_TRIPLES=10000000` to leave out Germany, or `ATLAS_QUALITY=0` to check
nothing. An upgrade can check every dataset once more, as the one to 2.6 does.
[Validator and memory](docs/datasets.md#validator-and-memory) has the numbers, and what users
then see.

Measured on all of PROD: uncached map tiles 1 to 5 ms (the slowest at zoom 3, 0.3 s), a
vehicle check over 69,711 sections 0.35 s, a line profile of 100 sections 5 s the first time
and 0.05 s cached.

### Deploying to a server

Every release tag is deployed to the project's own server by the **Deploy** workflow the night
after it is tagged (by hand at once for urgent fixes), with a backup first; [deploy/server/README.md](deploy/server/README.md) has the details. Forks can
reuse it with their own host, key and pinned host keys.

### Upgrading TripleTrail

A new `tripletrail` image in `docker-compose.yml` is a newer TripleTrail. When its store format is
new too (from 0.3.x to 0.4.0; 0.4.0 to 0.7.2 share one), it upgrades each dataset as it opens it,
with `upgrade:` lines in its log; on all of PROD that took 16 s. A dataset it has upgraded cannot
be opened by the older version, so back up the `tripletrail` volume first:

```sh
docker compose stop tripletrail
# back up the volume (`docker volume inspect rinf-atlas-2_tripletrail` shows where it is)
docker compose pull && docker compose up -d
```

After a format upgrade TripleTrail also keeps a restore point in each dataset (`pre-upgrade-<version>/`).
Count on the store's size once more on disk (3 GB for PROD) until you remove it. To go back to
the older image, stop the server and roll each dataset back with the newer image; the worker
syncs again what was written since:

```sh
docker compose stop tripletrail
for ds in prod uat atlas; do
  docker compose run --rm --no-deps tripletrail store rollback --location /data --dataset $ds
done
```

Once the new version runs well, remove the restore points the same way with
`store upgrade --finish --location /data --dataset $ds` (with `tripletrail` stopped).

### Upgrading from 1.x

2.0 has no PostGIS, no mirror and no migration path: it loads everything from ERA again. It
is a Compose project of its own (`rinf-atlas-2`), so it never touches 1.x's volumes, and the
two can run side by side on different ports while you compare. 1.x is kept on the
[`1.x` branch](https://github.com/Matdata-eu/rinf-atlas/tree/1.x), whose own
`docker-compose.yml` runs the 1.x images, which stay published (`ATLAS_VERSION=1.6`).

```sh
docker compose stop                        # 1.x, while its docker-compose.yml is still there
git pull                                   # docker-compose.yml is now 2.0
# in .env: set ATLAS_TRIPLETRAIL_TOKEN; drop POSTGRES_PASSWORD and PG_SHARED_BUFFERS
docker compose pull && docker compose up -d
# once 2.0 is ready and you no longer need 1.x, remove its containers and volumes
# with 1.x's own compose file:
git worktree add ../rinf-atlas-1.x 1.x && (cd ../rinf-atlas-1.x && docker compose down -v)
```

To compare the two first, leave 1.x running (start it from that `1.x` worktree) and set
another `ATLAS_PORT` for 2.0.

What changed for users is listed in the release notes and the app's What's new. For
deployers: the OGC API and the vector tiles moved from `/api/ogc` and `/api/tiles` to
TripleTrail's under `/tt/{env}/` ([Use in QGIS](#use-in-qgis)); "Full describe" opens
TripleTrail's describe page unless `ATLAS_DESCRIBE_URL` names another; and the ERATV bulk
harvest (`ATLAS_ERATV=1`) is gone (single lookups stay).

## How new data is picked up

Users see what the backend has processed in the **Datasets** dialog (the
"54/54 datasets processed" button top right): every dataset per
environment with its infrastructure manager, country, file name, publication
date, status (processed, processing, waiting, failed with the error, removed),
feature and triple counts and when it was processed, plus when the worker last
checked for new datasets. "Show on map" limits the map and facets to that
dataset (shareable via the URL).

Every `poll_interval_minutes` (default 30) the worker, per environment:

1. reads the dataset explorer API
   (`{datasets_api}/dataset/published?latest=true&groupBy=im`, the same call
   the explorer page makes) for the latest dataset per infrastructure manager;
2. lists the repository's named graphs (`/contexts`); provider data lives in
   `http://data.europa.eu/949/graph/{IM code}`;
3. fingerprints each graph as *dataset id | publication date | triple count*
   and only downloads graphs whose fingerprint changed (one streaming N-Triples
   export per graph via the RDF4J `/statements` endpoint). A graph that is
   already loaded is downloaded again once the new fingerprint is the same at
   two polls in a row, so a dataset ERA is still loading is fetched once;
4. writes the graph to TripleTrail with one Graph Store PUT, as a named graph of
   the environment's dataset; graphs that disappeared are removed. TripleTrail
   derives the map, facets and geometry from the facet shapes itself;
5. validates changed graphs against the SHACL shapes ERA publishes
   (`graph/rinf/shacl`) with `tripletrail validate`. The Datasets dialog shows
   the violations and warnings per dataset, the map can ring features with
   issues, a feature's details list its results, and each report downloads as a
   standard `sh:ValidationReport` to explore in
   [shacl-report](https://github.com/Matdata-eu/shacl-report). See
   [docs/datasets.md](docs/datasets.md#data-quality).

The worker keeps its own state (dataset status, runs, the job queue, exports and ERATV
lookups) as RDF in TripleTrail's `atlas` dataset.

## Facets are SHACL you own

`shapes/*.ttl` holds one SHACL node shape per class, plus `shared.ttl` for
facets every class has (country, infrastructure manager). They were generated
from the ERA ontology and the real data (properties used by fewer than 10
instances were left out) and are meant to be edited:

```turtle
shape:operational-point a sh:NodeShape ;
    atlas:key "operational-point" ;
    sh:targetClass era:OperationalPoint ;
    atlas:geometryPath [ sh:alternativePath ( ( era:netReference gsp:hasGeometry gsp:asWKT )
                                              ( gsp:hasGeometry gsp:asWKT ) ) ] ;
    sh:property [
        sh:path era:opType ;            # any SHACL path: sequence, inverse, alternative, *, +, ?
        atlas:facet "opType" ;
        rdfs:label "Type of operational point" ;
        atlas:kind "terms" ;            # terms | range | boolean | text (search only) | link
        sh:order 50 ;
    ] .
```

All annotations are documented in `shapes/atlas.ttl`. The worker notices a
changed shape set on its next loop (within a minute) and installs it in
TripleTrail (`tripletrail shapes import-atlas`), which rebuilds its map and
facet indexes from the data it holds; nothing is downloaded again. Invalid
shapes are logged and the current set is kept.

The search finds features by their label and by the values of their `text`
facets (codes such as a uopid, a track or tunnel ID, a border point ID). TripleTrail
indexes them from the installed shapes, so a new text facet is searchable once the
worker has installed it; nothing to configure.

Geometry comes from `atlas:geometryPath`; features without their own
geometry get one from linked features: `atlas:lineBetween (era:opStart
era:opEnd)` for sections of line, `atlas:geometryFrom` (for tracks: the
operational point or section of line they are part of; platforms: their
track; and so on, resolved in chains).

## Use in QGIS

Atlas layers load straight into a desktop GIS from TripleTrail's OGC API –
Features (one layer per class, with every facet as an attribute) and its vector
tiles. On the demo, where PROD is the dataset `rinf-prod` (on your own
installation it is `/tt/prod/`, unless `ATLAS_TRIPLETRAIL_DATASETS` names another):

| | URL |
|---|---|
| OGC API – Features | `https://rinf-atlas.matdata.eu/tt/rinf-prod/ogc` |
| One class as GeoJSON | `https://rinf-atlas.matdata.eu/tt/rinf-prod/ogc/collections/tunnel/items?limit=1000` |
| Vector tiles | `https://rinf-atlas.matdata.eu/tt/rinf-prod/tiles/all/{z}/{x}/{y}.mvt?collection=tunnel` |
| Vector tile style | `https://rinf-atlas.matdata.eu/tt/rinf-prod/tiles/style.json` |

- **Features:** Layer › Add Layer › Add WFS / OGC API – Features Layer ›
  New, paste the URL, Connect, pick the classes. QGIS fetches what is in view,
  page by page. ArcGIS Pro: Insert › Connections › Server › New OGC API
  Server. GDAL: `ogrinfo OAPIF:https://rinf-atlas.matdata.eu/tt/rinf-prod/ogc`.
  Uncached pages take a few seconds each for now (tripletrail#732), so the
  vector tiles are the faster way to look at a whole country.
- **Filtered:** in the app, choose one class and filters, open Results and
  click **Open in GIS**: it gives that class's GeoJSON with the filters as a
  CQL2 filter, and a vector tile URL that keeps the classes, filters, search and
  datasets.
- **Vector tiles:** Layer › Add Layer › Add Vector Tile Layer › New Generic
  Connection, the tiles URL as URL (max zoom 16) and the style URL as Style
  URL for TripleTrail's class colours. `collection=` repeats for more classes;
  each class is its own source layer.

Details: [docs/api.md](docs/api.md#gis-access-ogc-api--features-vector-tiles).

## Commands

Run inside the worker container (`docker compose exec worker atlas ...`).
While the poll loop runs it owns TripleTrail's datasets, so most commands queue
a job for the loop (`--now` runs `sync` or `validate` in the calling process
instead):

| Command | What it does |
|---|---|
| `atlas sync [--env prod] [--force] [--now]` | poll now; `--force` loads every graph again |
| `atlas validate [--env prod] [--force] [--now]` | data quality: validate the graphs not checked with the current shapes (every graph with `--force`) |
| `atlas shapes [--env prod] [--force]` | install the facet shapes in TripleTrail now when they changed |
| `atlas status [--env prod]` | datasets, last runs and queued jobs |
| `atlas exports` | run the queued exports in this process (`atlas run` does this too, [docs/export.md](docs/export.md)) |
| `atlas eratv import FILE.xml\|DIR...` | store ERATV XML exports for the vehicle check ([docs/eratv.md](docs/eratv.md)) |
| `atlas eratv vocab\|status` | read the ERATV vocabulary from the ontology now; what is stored |
| `atlas load-file --env prod --graph IRI [--vocab] [--no-validate] file.nt` | load a local N-Triples file as a graph (testing; the end-to-end tests use it) |

## Configuration

`config/environments.yaml` lists the environments (SPARQL repository,
dataset explorer API, vocabulary graphs) and the provider-graph pattern.
The `quality:` block there (and `ATLAS_QUALITY*` in `.env`) tunes or turns
off the data quality validation, per environment if needed: which SHACL
shapes (ERA's published graph, or a pinned tag of ERA's ontology repository
such as `v3.3.4`) and the largest dataset to validate (15M triples by
default).

`.env` (start from `.env.example`) sets:

| Variable | Default | |
|---|---|---|
| `ATLAS_TRIPLETRAIL_TOKEN` | required | token for TripleTrail's writes and admin requests (the worker and api send it) |
| `ATLAS_PORT` | `8080` | host port of the web UI |
| `ATLAS_TRIPLETRAIL_PORT`, `ATLAS_API_PORT` | `7878`, `8079` | host ports, on `127.0.0.1` only, of TripleTrail (its own UI, SPARQL, map and OGC API) and the api |
| `ATLAS_HOST_IP` | `0.0.0.0` | host address of the web UI; `127.0.0.1` behind a reverse proxy on the same host |
| `ATLAS_TRIPLETRAIL_EXTRA_ARGS` | | extra arguments for `tripletrail serve`, e.g. datasets of another app sharing this TripleTrail ([deploy/server/README.md](deploy/server/README.md)) |
| `ATLAS_TRIPLETRAIL_DATASETS` | | TripleTrail dataset of each environment when not its key, e.g. `prod=rinf-prod,uat=rinf-uat` on a TripleTrail other apps share (also `dataset:` in config/environments.yaml) |
| `ATLAS_ENVS` | all | environments to load and serve (`prod,uat`) |
| `ATLAS_ONLY_GRAPHS` | all | graphs to load (IM codes like `0088,0084` or graph IRIs) |
| `ATLAS_POLL_MINUTES` | `30` | how often the worker checks for new datasets |
| `ATLAS_MAX_SHRINK_PERCENT` | `30` | keep the loaded copy of a dataset that lost more than this percentage of its triples at ERA; `0` = off ([docs/datasets.md](docs/datasets.md#a-dataset-that-shrinks)) |
| `ATLAS_ORG_REGISTER_URL` | teleref's download | ERA's Organisation Code register, for the names of the infrastructure managers; `none` leaves it out ([docs/datasets.md](docs/datasets.md#the-update-cycle)) |
| `ATLAS_PUBLIC_URL` | from the request | public address behind a TLS proxy (e.g. `https://rinf-atlas.example.org`), used in absolute links and for search engines |
| `ATLAS_EXPORT_WORKERS`, `ATLAS_EXPORT_RETENTION_HOURS` | `2`, `24` | export jobs run in parallel by the worker, and how long their files are kept ([docs/export.md](docs/export.md)) |
| `ATLAS_EXPORT_MAX_ENTITIES`, `ATLAS_EXPORT_QUEUE` | no cap, `20` | most entities in one export, and most queued plus running jobs |
| `ATLAS_QUALITY` | `1` | `0` turns data quality validation off |
| `ATLAS_QUALITY_MAX_TRIPLES`, `ATLAS_QUALITY_MINUTES`, `ATLAS_QUALITY_SHAPES_TAG` | `environments.yaml` | size limit, time budget per dataset and pinned shapes tag; one value or `prod=…,uat=…` ([docs/datasets.md](docs/datasets.md#data-quality)) |
| `ATLAS_ERATV_LOOKUP`, `ATLAS_ERATV_LOOKUPS_PER_HOUR` | `1`, `30` | users can load one vehicle type from ERATV in the vehicle check; the worker fetches it (two requests), at most this many per hour across all users ([docs/eratv.md](docs/eratv.md)) |
| `ATLAS_ERATV_CONTACT` | empty | an e-mail or URL for the User-Agent of those requests |
| `ATLAS_SHACL_REPORT_URL` | `https://shacl-report.matdata.eu/` | shacl-report instance the UI links to (empty = no link) |
| `ATLAS_DESCRIBE_URL` | TripleTrail's describe | "Full describe" link template, e.g. `https://describe.example.org/describe?uri={iri}&env={env}` for [RINF Describe](https://github.com/Matdata-eu/rinf-describe); `none` hides the link; `describe_url` in `environments.yaml` overrides it per environment ([docs/urls.md](docs/urls.md#outgoing-links)) |
| `ATLAS_DESCRIBE_SHAPES` | `/app/describe-shapes` | folder of [RINF Describe](https://github.com/Matdata-eu/rinf-describe)'s shapes ([describe-shapes/](describe-shapes/README.md)) the worker installs in TripleTrail, so its describe pages show RINF Describe's groups and widgets; `none` leaves them out |
| `ATLAS_ROUTING_URL` | empty | [RINF Routing](https://github.com/Matdata-eu/rinf-routing)'s address: the vehicle check then links the vehicle or train to RINF Routing's network view; empty = no link; `routing_url` in `environments.yaml` overrides it per environment ([docs/urls.md](docs/urls.md#outgoing-links)) |
| `ATLAS_LAYER_*` | | keys of the extra map layers ([docs/layers.md](docs/layers.md)) |
| `ATLAS_IMAGE`, `ATLAS_VERSION` | `ghcr.io/matdata-eu/rinf-atlas`, `latest` (the newest release) | published images to run; `edge` follows main |

The `api` container also reads `.env` itself, so `ATLAS_PROFILE_MAX_SECTIONS`
(3000 sections per line profile) can be set there too, as can
`ATLAS_COMPAT_WARM` (`1`: read the vehicle check index when the api starts and
after each data change, in the background; `0` reads it on the first check) and
`ATLAS_COMPAT_REFRESH_SECONDS` (60: how often the api looks for changed data),
`ATLAS_PROFILE_WARM` (`1`: read the national lines and their sections in the
background as well) and `ATLAS_PROFILE_THREADS` (8: questions a line profile
asks TripleTrail at the same time).

To publish a privacy statement for your instance, put a page at
`site/privacy.html` (start from `site/privacy.example.html`); the app then
links it as **Privacy**. [docs/privacy.md](docs/privacy.md) explains how and
lists what the app processes, as a basis for what to disclose.

To add your own map layers (aerial photos, a WMS, vector tiles, including
private ones that need an API key), list them in `config/layers.yaml` (start
from `config/layers.example.yaml`); they appear in the **Map layers** menu.
Keys go in `.env` and stay on the server: the API proxies those tiles.
[docs/layers.md](docs/layers.md) explains how and the trade-offs.

Search engines are asked not to index an instance until `ATLAS_PUBLIC_URL` is
set; then it gets a canonical address, link previews, `robots.txt` and a
sitemap. [docs/seo.md](docs/seo.md) lists what the app does and the steps
that remain for a public instance (domain, redirects, Search Console).

## Layout

| Path | |
|---|---|
| `worker/` | the worker (`atlas` CLI): discovery, loading graphs into TripleTrail, data quality, exports, ERATV lookups |
| `api/` | FastAPI app (`app2/`, with helpers in `app/`): datasets, data quality, shapes, features and describe, line profile, vehicle check, views' scorecard, exports, extra map layers |
| `web/` | TypeScript + MapLibre + vis-network frontend (built into the nginx image, which also proxies TripleTrail's map and OGC API read only) |
| `shapes/` | facet shapes (edit these); `shapes/export/` the export profiles; `shapes/views/` the views |
| `config/` | `environments.yaml` (environments, data quality), `layers.example.yaml` (extra map layers) |
| `site/` | optional pages for your instance, such as `privacy.html` |
| `tests/` | `smoke.sh` end-to-end test and its sample data in `fixtures/` |
| `scripts/` | `check-commits.sh` (Conventional Commits check) |
| `deploy/server/` | deploying releases to the project's server (the Deploy workflow's script, Caddy site, pinned host keys) |
| `third_party/` | licences of third-party material (ERA ontology and shapes) |
| `docs/api.md` | HTTP API contract |
| `docs/urls.md` | shareable links: the URL scheme of the web app |
| `docs/datasets.md` | how datasets are updated |
| `docs/export.md` | exporting data: full exports, formats, export profiles |
| `docs/eratv.md` | ERATV vehicle types: lookups, conversion to RDF, mapping |
| `docs/architecture.md` | architecture overview |
| `docs/DESIGN.md` | design notes |
| `docs/tripletrail-migration.md` | how 2.0 moved from PostGIS to TripleTrail, with the measurements |
| `docs/privacy.md` | adding a privacy statement; what the app processes |
| `docs/layers.md` | adding your own map layers, with API keys |
| `docs/seo.md` | search engines and link previews; steps for a public instance |

## Feedback

Bugs, feature requests and questions: [open an issue](https://github.com/Matdata-eu/rinf-atlas/issues/new/choose).
The web app links here from its About dialog (the ⓘ button at the top right).

## Support the project

RINF Atlas is free and MIT licensed, and stays that way. It is built and
maintained by [Matdata](https://matdata.eu), together with the tools it works
alongside, such as [shacl-report](https://github.com/Matdata-eu/shacl-report)
for the data quality reports. Matdata offers paid work around all of them, and
that work is also what keeps them moving:

- **Sponsor a feature.** Need a facet, layer, export, check or report view
  that isn't there yet? Matdata can build it upstream, on a quote, so everyone
  benefits.
- **Hosted instance.** Your own RINF Atlas (and shacl-report), run and kept up
  to date for you, with agreed availability instead of the best-effort demo.
- **Integration help.** Tailoring the SHACL facets, adding your own map
  layers, or wiring the API and OGC endpoints into your GIS or tools.

Get in touch through [matdata.eu](https://matdata.eu).

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md): `tests/smoke.sh` loads a small
Luxembourg sample (`tests/fixtures/`) into a running stack and checks the
endpoints, after which the Playwright tests in `web/e2e/` drive the UI in a
browser at desktop and phone sizes. CI runs lint, tests, the frontend build and
the end-to-end suite; pushes to `main` and version tags publish the images.

## Licence and data

Code: [MIT](LICENSE). The MIT licence covers this repository's code only, not
the data the app shows or the services it loads at runtime:

- **RINF data** comes from the European Union Agency for Railways' Register of
  Infrastructure (RINF). ERA publishes it because EU law requires it
  (Directive (EU) 2016/797, Regulation (EU) 2019/777). The infrastructure
  managers who submit it remain responsible for it, and ERA's
  [RINF terms of use](https://www.era.europa.eu/system/files/2022-11/rinf_terms_of_use_en.pdf)
  apply. No data is stored in this repository except the small test extracts in
  `tests/fixtures/`, which credit their sources. This project is not affiliated
  with ERA.
- **ERA vocabulary**: the facet shapes in `shapes/` use class and property IRIs
  and labels from the [ERA ontology](https://data-interop.era.europa.eu/era-vocabulary/)
  (EUPL 1.2).
- **Basemap**: raster tiles from the [OpenStreetMap](https://www.openstreetmap.org/copyright)
  tile server (data © OpenStreetMap contributors, ODbL). The servers are
  donated, so follow the [tile usage policy](https://operations.osmfoundation.org/policies/tiles/):
  a busy deployment should point at its own or a commercial tile server.
- **Rail overlay** (optional): [OpenRailwayMap](https://www.openrailwaymap.org/) tiles
  (CC-BY-SA 2.0, data ODbL), free only for small, public, non-commercial use
  ([conditions](https://wiki.openstreetmap.org/wiki/OpenRailwayMap/API)).
- **ERA SHACL shapes** (the data quality rules), © ERA, are licensed under the
  [EUPL 1.2](third_party/era-ontology/LICENSE), as the shapes and ERA's
  [ontology repository](https://gitlab.com/era-europa-eu/public/interoperable-data-programme/era-ontology/era-ontology)
  state. The worker mirrors them from ERA's repository like the data, or, when
  `quality.shapes_tag` is set, downloads them from that GitLab repository at
  the tag (same licence) into its cache; they are not part of the images.
  `tests/fixtures/era-shacl.nt.gz` is an unmodified copy for the tests,
  credited in [tests/fixtures/README.md](tests/fixtures/README.md).
- **shacl-report**: the worker image includes the
  [shacl-report](https://github.com/Matdata-eu/shacl-report) 1.1.0 binary
  (Apache-2.0, by Mathias Vanden Auweele) to render the reports; its `LICENSE`
  and `THIRD_PARTY_NOTICES.md` (the licences of the libraries compiled into it
  and embedded in its HTML reports, all permissive) ship with it in the image
  under `/usr/share/licenses/shacl-report/`.
- **TripleTrail**: the `tripletrail` service runs its published 0.7.2 image
  ([TripleTrail](https://github.com/Matdata-eu/tripletrail), Apache-2.0)
  unmodified, and the worker image includes the same binary to validate the
  datasets and convert the facet shapes; its `LICENSE`, `NOTICE` and
  `THIRD_PARTY_LICENSES.md` ship with it in the image under
  `/usr/share/licenses/tripletrail/`.
- **Dependencies** are under permissive licences (MIT, BSD, ISC, Apache-2.0)
  or weak copyleft used unmodified at build time only: lightningcss (MPL-2.0).
