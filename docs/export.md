# Exporting data

RINF Atlas exports what the map shows: every element matching the current
selection (classes, facet filters, search, datasets, map view). Two kinds of
export exist, both behind **Export…** in the Results panel.

| | Quick export | Full export |
|---|---|---|
| What | The facet columns, read from TripleTrail | Every RINF property of each element, resolved from the local copy of ERA's data in TripleTrail |
| Formats | CSV, Excel | Turtle, N-Triples, JSON-LD; CSV, Excel; GeoJSON, GeoPackage |
| Geometry | A point on each element (longitude, latitude) | The whole geometry |
| How | Streamed at once (`GET /api/export`) | A job the worker runs; the link appears when it is ready |
| Limit | none | `ATLAS_EXPORT_MAX_ENTITIES` (none by default); `ATLAS_EXPORT_QUEUE` jobs at a time |

**Columns of the quick export.** IRI, Label, Class, Dataset, Provider,
Longitude and Latitude, then one column per facet, named as in the filter panel
with its unit as on screen: `Maximum permitted speed [km/h]`. No two columns
have the same name. Where facets share one, the check of a view gets the name of
its view, `Electrified (Electrification)`, and a facet of a single class the name
of that class, `European transport corridor (Running track)`. A column keeps its
name whatever classes or view are exported.

**Texts that start like a formula.** In CSV files, quick and full, a text that
starts with `=`, `+`, `-`, `@`, a tab or a carriage return gets an apostrophe in
front, so that a spreadsheet does not run it. Numbers and texts of only digits,
signs, points, commas, brackets and spaces, such as a gradient profile
(`+0.0(15.109),+0.8(16.174)`), are written as RINF has them, also several of
them in one cell, joined with `; `.

The full export answers the request for "more advanced exporting": the former
Turtle export fetched one hop live from ERA and stopped at 20,000 elements,
and the tables only held the facets.

## What a full export contains

For each selected element the worker reads its **resolved description** from
the element's provider graph in TripleTrail (over SPARQL, that graph as the
default graph), hop by hop:

- the element's own triples;
- every **component** it points to that has triples in the same graph (net
  references and their LRS / topological coordinates, geometries, validity
  periods, contact line systems, ETCS, train detection, load capabilities,
  documents…), recursively, up to 8 hops;
- **other infrastructure elements** (the tracks of an operational point, the
  operational points of a section of line…) stay **references**: their IRI
  plus the label RINF Atlas indexed. Tick *Include parts* to also resolve the
  elements linked by `era:hasPart` one level deep (tracks of an operational
  point, platforms of a track);
- **concepts, countries, organisations** and other IRIs without triples in
  the graph are references with their `skos:prefLabel` / `rdfs:label` from the
  vocabulary graphs. A concept (`skos:Concept`) stays a reference when the
  dataset describes it itself, as Greece does with its codes; what the dataset
  says about it is not in the file.

Blank nodes are written as blank nodes again. Nothing is queried live: an
export is reproducible from the datasets it names, and its **recipe**
(`/api/exports/{id}/recipe`, linked from the job card) spells out the
selection, the datasets with their dataset explorer fingerprint, and the
SPARQL patterns used, so anyone can check an element against ERA's endpoint.
It also has the source, the terms that apply and a suggested citation with
the link to the selection.
If a dataset changed while the export ran, the job carries a warning.

## Formats

- **Turtle / N-Triples**: the resolved triples, one block per element in
  Turtle with a comment naming its class and graph. Loads into any triple
  store.
- **JSON-LD**: one nested object per element (components embedded, references
  as `{"@id", "rdfs:label"}`), with an `atlas:export` header describing the
  query.
- **CSV / Excel**, *one row per element* ("wide"): the base columns (IRI,
  label, class, dataset, provider, longitude/latitude of a point on the
  feature, WKT geometry) followed by the columns of an **export profile** (see
  below). Several values in a cell are joined with `; `. Every class with an
  infrastructure manager has a column **Infrastructure manager** with its name
  (its address with *Values: IRIs*); the parts of the manager's role that RINF
  describes, such as the organisation code, are in columns of their own beside
  it for the classes whose profile has them. Excel gets one sheet
  per class plus an `Export` sheet describing the query.
- **CSV / Excel**, *one row per value* ("long"): `IRI, Class, Dataset,
  Property path, Value, Value IRI, Datatype, Language`; every property in the
  data, nested components as dotted paths (`netReference.startsAt.…`). No
  profile needed.
- **GeoJSON / GeoPackage**: the indexed geometry with the profile's columns as
  properties; a GeoPackage layer per class, for QGIS or ArcGIS.

Options: **Headers** as names, RINF parameter numbers (`1.2.0.0.0.1`) or
property paths; **Values** as labels, IRIs or both; **gzip** for the text
formats.

## Export profiles: which columns

Tabular and GIS exports take their columns from a profile in
`shapes/export/*.ttl`: SHACL node shapes, one per class, each `sh:property`
one column. The bundled **Full RINF** profile (`shapes/export/full.ttl`) is
generated from ERA's own RINF shapes, so it lists every parameter RINF allows
per class, with its `era:rinfIndex` number. A property whose value is a
component with its own shape (`sh:node`) flattens into sub-columns
(`Contact line system / Energy supply system`). In the dialog, *Choose
columns…* picks a subset per class.

The period in which an element is valid is two columns, **Valid from** and **Valid until**, with the first and
the last day as `2027-01-01`: real dates in Excel and GeoPackage, text before 1900 in Excel. A side that RINF
leaves open is empty. Where a dataset gives only a date and time, such as Austria's `1999-12-31T22:00:00+00:00`
(local midnight in UTC), it is the day of the nearest midnight. The RDF formats keep what the dataset says.

A component without a shape of its own is one cell with its properties as text, without those that have a column
of their own: **Net reference** does not repeat the geometry of `Net reference / Geometry / WKT`.

```turtle
xp:full a atlas:ExportProfile ; atlas:key "full" ; rdfs:label "Full RINF" ; atlas:order 20 .

xp:full-OperationalPoint a sh:NodeShape ;
    atlas:profile xp:full ;
    sh:targetClass era:OperationalPoint ;
    rdfs:label "Operational point" ;
    sh:property [ sh:path era:opName ; rdfs:label "Name" ; era:rinfIndex "1.2.0.0.0.1" ; sh:order 10 ] ;
    sh:property [ sh:path ( era:primaryLocation era:latitude ) ; rdfs:label "Primary location / Latitude" ; sh:order 20 ] ;
    sh:property [ sh:path era:contactLineSystem ; rdfs:label "Contact line system" ; sh:node xp:full-ContactLineSystem ; sh:order 30 ] .
```

Edit the file, or add your own profile (another `atlas:ExportProfile` with its
shapes); the worker republishes profiles when the shapes folder changes, like
facets. The full profile was generated from ERA's SHACL shapes (1.x's
`atlas generate-export-profile`); after an ontology update, edit it or generate
it again with 1.x. Annotations are documented in `shapes/atlas.ttl`.

## Running

Export jobs are run by the worker (`atlas run` runs them in a thread pool next
to the poll loop; `atlas exports` runs the queued ones in the calling process).
Each job is an `atlas:Export` record in TripleTrail's `atlas` dataset: the api
writes it, the worker reports progress on it and checks it for a cancel. The
selection is read from TripleTrail's `/tiles/features` (every filter the map
has) and geometry from its OGC API, so derived positions (a tunnel on its
section) come too. Files go
to the `exports` volume (`ATLAS_EXPORTS`, `/data/exports`), which the api
mounts read-only to serve downloads. Settings in `.env`:

| Variable | Default | |
|---|---|---|
| `ATLAS_EXPORT_WORKERS` | `2` | parallel export jobs |
| `ATLAS_EXPORT_RETENTION_HOURS` | `24` | finished files are deleted after this; the job then shows as expired |
| `ATLAS_EXPORT_MAX_ENTITIES` | empty | refuse exports of more elements (`413`); empty = no cap |
| `ATLAS_EXPORT_QUEUE` | `20` | queued + running jobs before `429` |
| `ATLAS_EXPORT_BATCH` | `500` | elements resolved per batch; progress is reported between batches |

The browser remembers its jobs (local storage) and polls them; a job can be
cancelled or removed from the dialog.

On all of PROD: sections of line as GeoPackage in 281 s (222 MB), operational
points as CSV in 182 s (716 MB, most of it `era:digitalSchematicOverview`
literals of up to 24 MB) and running tracks as GeoJSON in 67 minutes (1.5 GB).
For the geometry of a selection, an export pages the elements in the box around it
when that is a small part of the class, else the whole class. An element that has a
position but gets no geometry is in the file without one, and the job says how many
there are.

API: `POST /api/exports`, `GET /api/exports/{id}`, `/download`, `/recipe`,
`DELETE /api/exports/{id}`, `GET /api/exports/profiles` in [api.md](api.md#exports).
