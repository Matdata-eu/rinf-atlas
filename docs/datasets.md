# How datasets are updated

RINF Atlas never answers a search, facet count or map tile from ERA directly.
A background **worker** keeps a copy of ERA's RINF data in
[TripleTrail](https://github.com/Matdata-eu/tripletrail), which draws the map
and counts the facets from it, and refreshes it when ERA publishes something new.

## Where the data comes from

Each infrastructure manager (IM) uploads its RINF data to ERA. ERA publishes
it in a GraphDB repository per environment, with one named graph per IM:

| | PROD | UAT |
|---|---|---|
| SPARQL repository | `https://graph.data.era.europa.eu/repositories/rinf-plus` | `https://graph.uat.data.test-era.europa.eu/repositories/rinf-plus` |
| Dataset explorer API | `https://rinf.data.era.europa.eu/api/v1` | `https://rinf.uat.data.test-era.europa.eu/api/v1` |

- Provider graphs: `http://data.europa.eu/949/graph/{IM code}`, for example
  `…/graph/0088` for Infrabel. Which graphs count as provider data is set by
  `provider_graph_pattern` in `config/environments.yaml`.
- Vocabulary graphs: the ERA ontology, the SKOS concept schemes, the
  country list, the reference border points, the NUTS regions and the EU
  legislation (`…/graph/rinf/ontology`, `…/rinf/skos`, `…/rinf/countries`,
  `…/rinf/borders` or `…/borders`, `…/nuts`, `…/lex`). They provide labels,
  are used to generate the facet shapes, and are part of the data the SHACL
  shapes are checked against (as on ERA's side): an operational point's
  reference border point or NUTS region is only valid when it is found there.
  A change to them validates every provider graph again.
- ERA's Organisation Code register, downloaded from
  `https://teleref.era.europa.eu/DownloadOrganizationCodes.aspx` at most once
  a day: the names of the infrastructure managers (see step 7 below).

## The update cycle

Every `poll_interval_minutes` (default 30, `ATLAS_POLL_MINUTES` in `.env`)
the worker runs one cycle per enabled environment:

1. **Ask the dataset explorer** what is published:
   `GET {datasets_api}/dataset/published?latest=true&groupBy=im`, the call
   the explorer web page makes. It returns the latest dataset per IM: its id,
   file name, publication date and the IM's name and country. If the explorer
   is down, the cycle continues with the repository alone.
2. **List the repository's named graphs** (`GET {repo}/contexts`) and keep
   the provider graphs (optionally narrowed with `ATLAS_ONLY_GRAPHS`).
3. **Fingerprint each graph** as *dataset id | publication date | triple
   count* (the count comes from `GET {repo}/size?context=…`). A graph whose
   fingerprint matches the last successful load is skipped, so a cycle with
   no new uploads costs a few small requests. While the dataset explorer is
   down, the previous dataset id and date are kept and only the triple count
   is compared, so an outage does not re-download every graph. A graph that
   [lost much of its triples](#a-dataset-that-shrinks) is held back.
4. **Download changed graphs** as one streaming N-Triples export
   (`GET {repo}/statements?context=…`), to a temporary file.
5. **Write each one to TripleTrail** with one Graph Store `PUT`, as the named
   graph of the same IRI in the environment's dataset (`prod`, `uat`), so
   TripleTrail swaps it in one step. Vocabulary graphs and ERA's SHACL shapes
   graph are written again when their size changed.
6. **Remove graphs that disappeared** from the repository, or that
   `ATLAS_ONLY_GRAPHS` now leaves out (Graph Store `DELETE`).
7. **Name the infrastructure managers.** RINF links every element to the IM
   *role* of a body (`…/organisationRole/0084_IM`), whose only label is a
   generic "IM role of the body with an organisation code 0084", or none. The
   worker writes the graph `https://rinf-atlas.matdata.eu/graph/organisation-names`
   with one `rdfs:label` per role the data uses and deletes the roles' other
   `rdfs:label`s (TripleTrail shows one label per IRI). The name is, first hit
   wins: the register's organisation with that code (also a second or revoked
   code), the dataset explorer's name of the publisher with that code, a label
   the data gives the role or its body other than the generic one, the
   register's revoked codes, else "Organisation code 0109", with "(in the data
   of …)" when one publisher's data uses it. Without the register (download
   failed and no copy cached in `/data`), the names written before stay.
   `ATLAS_ORG_REGISTER_URL=none` leaves the register out.
   What ERA's vocabulary graphs name (countries, codes, NUTS regions) keeps
   ERA's name: the worker deletes the labels a provider graph gives the same IRI
   (Greece's dataset calls the country "GRC").
   A code that datasets use but no graph names, such as one ERA has retired, gets
   a name in the graph `https://rinf-atlas.matdata.eu/graph/code-names`: the one
   in `worker/atlas/codes.py`, "No ETCS (retired code 10)", else the code with its
   list, `gsmr-versions/30`.
8. **Install the facet shapes** when they changed (`tripletrail shapes
   import-atlas`). TripleTrail derives the map, the facets and missing
   geometry from them itself: tracks, sidings and platforms take their position
   from the operational point or section of line they belong to, sections of
   line without a geometry a line between their ends. Just before it, the worker
   marks which elements of some classes really exist (see
   [Placeholders](#placeholders)).
9. **Validate the data quality** of each changed graph against the SHACL
   shapes ERA publishes (see below).

A graph that fails (network error, unparsable data) is marked *failed* with
the error and retried on the next cycle; the others carry on. What was written,
each graph's fingerprint and status, and every run are kept in TripleTrail's
`atlas` dataset.

## A dataset that shrinks

ERA sometimes has only a part of a dataset in its repository, for example when
loading it stopped halfway. When a provider graph has over 30 % fewer triples
than the copy Atlas has loaded, the loaded copy stays:

- While the dataset explorer shows no newer dataset for it, the graph is looked
  at again at every poll, and loaded when its count is back.
- When the explorer does show a newer dataset, the smaller graph is loaded once
  its count has been the same for 24 hours, as a provider can really publish
  less.

The Datasets dialog and the worker's log say that the graph is held back, since
when, and both counts. `atlas sync --force` takes it at once (with every other
graph). `max_shrink_percent` in `config/environments.yaml`, or
`ATLAS_MAX_SHRINK_PERCENT`, sets the threshold; 0 turns this off. Vocabulary
graphs, and graphs that disappear from the repository, are not held back.

## Shape changes

Editing a file in `shapes/` changes what TripleTrail indexes, not what is
downloaded. The worker notices the new shape set within a minute and installs
it; TripleTrail rebuilds its indexes from the graphs it holds, without
contacting ERA.

## Manual runs

Inside the worker container (`docker compose exec worker atlas …`):

| Command | Effect |
|---|---|
| `atlas sync` | run a cycle now (`--env prod` for one environment) |
| `atlas sync --force` | download and write everything again, ignoring fingerprints |
| `atlas shapes` | install the facet shapes now when they changed (`--force`: always) |
| `atlas validate` | validate the graphs not yet validated with the current SHACL shapes (`--force` for all) |
| `atlas status` | datasets, last runs and queued jobs |

While the poll loop runs, these commands are queued and picked up by the loop
within a minute; `--now` runs `sync` or `validate` in the calling process.

## Seeing what was processed

The **Datasets** button at the top right of the web app (and
`GET /api/datasets?env=…`) lists every dataset per environment: IM, country,
file name, publication date, status (processed, processing, waiting, failed
with the error, removed), feature and triple counts, when it was processed,
and when the worker last checked for new datasets.

## Validity

RINF elements have a validity period (`era:validity`). DB InfraGO's dataset, for
example, holds its whole network twice around a change of year. Atlas shows what
is valid today by default, so in every pass (first of all, and again after the
datasets) the worker compares the periods
with the current day (UTC), when the day or a dataset changed, and writes the
elements outside them into the named graph `urn:atlas:validity`
(`atlas:NotValidYet` or `atlas:NoLongerValid`). An end date is the last valid
day. Elements without a period are always shown. If this step fails, the previous
result stays; before the first one, everything is shown.

## Placeholders

Some RINF elements only say that there is nothing. Of the 72,275 hot axle box
detectors on PROD (26 December 2026), 70,703 have no more than
`era:notApplicable` or `era:notYetAvailable` statements: the track has no
detector, or the data is not there yet. Atlas does not count, draw, list or
export these as detectors, and leaves them out of the number of features of a
dataset. The other 1,572 have a value for at least one property, if only for
whether they comply with the TSI. The label says nothing: real detectors are
called "None" too.

A placeholder stays in the data. It opens by its link, without a place on the
map, and can be described.

The class shape names the properties that show an element exists
(`atlas:presentWhen` in `shapes/hot-axle-box-detector.ttl`), and only this class
has the rule. The worker gives each element with a value for one of them the class
`atlas:Present-hot-axle-box-detector`, in the named graph `urn:atlas:presence`,
when a dataset or the rule changed. That class takes the place of `era:HABD` in
the shapes installed in TripleTrail, so TripleTrail's results and OGC API are
right as well, and name it as the class of a detector. If this step fails, the
previous result stays; before the first one, every element is shown.

## Data quality

ERA publishes SHACL shapes for RINF data in the repository
(`http://data.europa.eu/949/graph/rinf/shacl`). The worker loads them with the
vocabularies and, after writing a graph, validates it against them with
`tripletrail validate`: the graph and the vocabularies are read back from
TripleTrail into a scratch store that the pass removes afterwards. The results
go back to TripleTrail: per dataset the number of violations, warnings and info
results (the **Data quality** column of the Datasets dialog, which unfolds into
the most frequent problems), per feature its results (the feature's detail
panel), each report as the named graph `urn:atlas:quality:{graph}`, and the
worst severity of every element with a result in `urn:atlas:quality`, from
which every class gets a `quality` facet and the map its "Data issues" halo
(violation, warning, info, ok).

An element without a result only counts as "No issues found" (`ok`) when every
dataset that holds it was checked. Otherwise it is "Not checked" (`unchecked`):
its dataset is too large, its check failed and there is no earlier one, or its
first check has not ended yet. The worker names those datasets in the graph
`urn:atlas:quality-unchecked`, before it loads a new one
([0010](../planning/decisions/0010-elements-of-unchecked-datasets.md)). After a
change there, TripleTrail reads the facet again in the background, and answers
with the previous values until it is done.

That severity counts every result, also those that a report leaves out because
of its limits ([0009](../planning/decisions/0009-worst-severity-per-element.md)).
An element with results left out also has their number there
(`atlas:resultsLeftOut`) and its dataset (`atlas:dataset`). Each dataset's part
is a file beside its report's viewer (`{hash}.elements.nt.gz` in the report
volume); at the end of a pass the worker joins them, and writes the graph only
when something in them changed. While a checked dataset has no file, the graph
stays as it is. A dataset whose check fails keeps the file of the check before,
or gets one from its stored report when there is none.

Each dataset's report can be downloaded as a standard `sh:ValidationReport`
(Turtle) and opened, together with the shapes, in
[shacl-report](https://github.com/Matdata-eu/shacl-report); when the report is
small enough (`html_max_results`), the worker also renders shacl-report's HTML
viewer (the binary is in the worker image), opened with **Report**.

### Results that a report leaves out

A report keeps at most 10,000 results per rule and 200,000 per dataset
(`max_results_per_constraint` and `max_results_per_graph`). The numbers per
dataset and per rule, and the filter and the map, count every result. The
details of an element say how many of its results are not in the report, and the
worst severity of all. The Datasets dialog says how many results the report
keeps; for the other shapes versions, it does so from their next check on.

The severities reach the map at the end of the worker's pass. Until then, an
element of a dataset that was just checked, and whose report leaves results out,
can still count as "No issues found". The worker notes when the severities last
were complete, and of which datasets (the setting `quality-elements`), and for datasets checked after
that, or whose last check failed:

- the details of an element say "Not known", or that the list may be incomplete;
- the data quality filter, and the legend when the map is coloured by it, say
  that "No issues found" can include elements with issues;
- the quick export writes "Not known: the report leaves results out". The full
  export has no data quality.

### Which shapes

By default each environment validates with the shapes graph ERA publishes in
its own repository (`http://data.europa.eu/949/graph/rinf/shacl`), so it
follows ERA's updates. To validate against a fixed release instead, set
`shapes_tag` to a tag of ERA's ontology repository on GitLab
(`gitlab.com/era-europa-eu/public/interoperable-data-programme/era-ontology/era-ontology`),
for every environment in the `quality:` block or for one environment in its
own `quality:` block, or with `ATLAS_QUALITY_SHAPES_TAG` (`v3.3.4`, or
`prod=v3.3.4,uat=v4.0.0`).
The worker downloads the tag's `era-shacl/ERA-RINF-shapes.ttl` (from v3.1.8;
older tags fall back to `era-shapes.ttl`, which covers all of ERA's registers)
once into its cache on the `worker` volume, and validates every dataset
again from TripleTrail: no data is downloaded again. The Datasets dialog, each report and the shapes download name the
source and version used. If a tag cannot be fetched, the error shows in the
Datasets dialog and the previous results stay.

### Comparing shapes versions

Data providers often publish under the rules of an earlier version of ERA's
shapes, so the Datasets dialog can also show each dataset's data quality under
other versions (issue #262). By default (`compare_tags: auto`) these are the
newest patch of each of ERA's last three minor versions, read from the
repository's release tags (`vX.Y.Z`; rc, test and other tags are ignored): on
2026-12-22 v4.0.2, v3.3.4 and v3.2.2. A new minor release moves the window by
itself. `compare_tags` can also list tags, or be `none` (in the `quality:`
block, or `ATLAS_QUALITY_COMPARE_TAGS`: `auto`, `none`, `v3.3.4+v4.0.2`, or per
environment `prod=auto,uat=none`); `compare_count` sets how many minors `auto`
takes.

After the main check, each sync runs a comparison pass: every provider graph is
read once from TripleTrail and checked with the same rules and limits against
each version it is pending for. A version whose `owl:versionInfo` is that of
the shapes the main check uses (ERA's shapes graph said 4.0.2 on 2026-12-22) is
not run twice; the dialog shows the main results for it.

The pass is kept light for the live server:

- results are files in the report volume (`/data/reports/{env}/versions/`: an
  `index.json` with the counts, and per graph and version the gzipped report,
  its rules and counts, and the shacl-report HTML when small enough). Nothing is
  written to the environment's TripleTrail dataset, so the pass does not clear
  TripleTrail's dataset profile (tripletrail#1539) and does not slow describe
  pages, and the map's data quality filter and the feature details stay on the
  main check;
- a pass stops starting graphs after `compare_minutes_per_pass` (20 minutes;
  `ATLAS_QUALITY_COMPARE_MINUTES`, 0 = no limit) and the next sync goes on where
  it stopped, so new data never waits behind it. A first comparison of all of
  PROD against two versions takes about two hours of worker time, spread over
  the syncs;
- a graph is checked again for a version only when its data, or that version's
  shapes, rules left out, vocabularies or validator, change.

`atlas validate-versions [--env E] [--force] [--minutes M]` runs the pass by
hand. In the dialog, "Show" picks the current shapes, one version, or
"Compare versions" (a column per version, totals on top).

### Too large to validate

Datasets with more than `max_triples` triples (default 15 million, which
covers every PROD dataset of 2026-10; per environment, or
`ATLAS_QUALITY_MAX_TRIPLES`) are not validated. The Datasets dialog shows them
as "Not validated: too large (N triples > limit M)"; they have no counts and no
report. In the data quality filter, the map colours and the quick export their
features are "Not checked". Raising the limit validates them on the next cycle;
lowering it turns datasets above it back into "too large".

### When it runs

A graph is validated again when its data or the shapes change, or when its file
with the worst severities is missing: once for every dataset after the upgrade
to 2.6. Settings
live in the `quality:` block of `config/environments.yaml`: the shapes
graph, the per-graph time budget (60 minutes; a check that hits it is shown as
failed), result caps, the maximum graph size (15M triples) and
rules to leave out. By default two very slow ERA warnings on running tracks
are left out (see [DESIGN.md](DESIGN.md#data-quality)); set
`exclude_shapes: []` to check them too. `ATLAS_QUALITY=0` turns validation off;
`ATLAS_QUALITY_MAX_TRIPLES` and `ATLAS_QUALITY_MINUTES` override the limits.

### Validator and memory

2.0 always validates with TripleTrail (`tripletrail validate`, complete SHACL
Core and SHACL-SPARQL; the binary is in the worker image). TripleTrail fills in
the variables of an ERA rule's message (such as `{?trackLabel}`) itself; the
worker still fills in the element and the value where a message keeps a
placeholder.

Measured on all of PROD (101 datasets, 4 cores, 15 GB of memory, TripleTrail
0.7.2, ERA's shapes 3.3.4, December 2026). These are the highest values of each
process, measured one by one:

| Process | Memory |
|---|---|
| `tripletrail validate`, Germany (0080, 11.9 million triples) | 11.8 GB |
| `tripletrail validate`, France (0087, 7.5 million triples) | 6.5 GB |
| TripleTrail's server with all of PROD | 6.4 GB |
| The worker itself, while it handled Germany's results | 2.4 GB |
| The api, per process (there are two) | 1.0 GB |

Together that is 23 GB with Germany, and 17 GB without it. The second
total is with France, the next largest. On the test machine the system stopped
both TripleTrail's server and the check when they ran side by side for Germany.

With less memory:

- `ATLAS_QUALITY_MAX_TRIPLES=10000000` leaves out Germany and checks the
  others. The Datasets dialog and the details of its elements say that the
  dataset was not validated, because it is too large. The data quality filter,
  the map colours and the quick export call its elements "Not checked".
- `ATLAS_QUALITY=0` checks nothing. The app then has no data quality filter,
  colours or results.

An upgrade can check every dataset once more, as the one to 2.6 does. That took
42 minutes for all of PROD, of which Germany 10.

## No live queries

Nothing in the app queries ERA live any more: describe and the graph view read
the environment's dataset in TripleTrail (5 to 10 ms), so they show the same
data as the map.
