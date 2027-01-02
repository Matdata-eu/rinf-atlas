# RINF Atlas HTTP API

All endpoints are served by the `api` service under `/api` (nginx in `web`
proxies `/api/` to it). `env` is an environment key from
`config/environments.yaml` (`prod`, `uat`). Interactive docs: `/api/docs`.
`/api/openapi.json` gives the version of the release (`info.version`), or
`main-<commit>` for a build of `main`.
The web app's own links (the `#...` state of a view) are described in
[urls.md](urls.md).

The api reads TripleTrail (the environment's dataset and the `atlas` dataset);
nothing goes live to ERA. The map, facet counts, search, the results list and the
OGC API are TripleTrail's own and are not part of this api: the web's nginx serves
them read only under `/tt/{env}/` (see [Map, facets and search](#map-facets-and-search-tripletrail)
and [GIS access](#gis-access-ogc-api--features-vector-tiles)).

A **query state** describes a selection. The api takes it for the scorecard,
quick exports and export jobs; the web app turns the same state into TripleTrail's
map API parameters (`web/src/tt.ts`):

```json
{
  "env": "prod",
  "classes": ["operational-point", "tunnel"],   // empty = all classes
  "filters": {                                  // per facet key
    "country": ["http://publications.europa.eu/resource/authority/country/BEL"],
    "lengthOfTunnel": {"min": 100, "max": 5000},
    "etcs.etcsLevelType": ["http://data.europa.eu/949/concepts/etcs-levels/30"],
    "localRulesOrRestrictions": [true]
  },
  "validity": "today",                          // default; or "not_yet", "no_longer", "all" (see Validity)
  "q": "brussel",                               // optional full text (prefix match), or a full IRI
  "bbox": [3.0, 50.5, 5.0, 51.5],               // optional [w,s,e,n], EPSG:4326
}
```

Values inside one facet are OR-ed, different facets are AND-ed. A filter only
constrains the classes that have that facet: `opType = station` with classes
`[operational-point, tunnel]` returns stations plus all tunnels. One exception: a section of line is
made of running tracks and tracks, so a plain filter on a facet of those (ETCS
level, energy supply, maximum speed...) also narrows the sections of line, to
those with a matching track, and the facet counts count a section once per value
of its tracks (the same roll-up as in map colouring and the vehicle check; a
`class/key` filter stays on its class). For a facet with `roll_up` or
`unknown_values` a section has one value, the one that colours it.

The value `"__nodata__"` in the list of a terms filter stands for the elements
that RINF gives no value for ("Not given in RINF" in the web app). Next to other
values it is one more alternative: `"infrastructureManager": ["<INFRABEL>",
"__nodata__"]` gives the elements of Infrabel and those without a manager. On
TripleTrail's map API it is `{key}.missing=true`.

A range facet with `unknown_values` in `/api/meta` (`atlas:unknownValue` in the shapes: a
curve radius of 0 says that it is unknown) takes `["__nodata__"]` too, in the place of a
range. An element with only such a value counts as one without a value, on the map, in the
filters and in the counts. The details, the exports and the OGC API keep the published
value, so an OGC filter has to leave it out itself (`minimumHorizontalRadius <> 0`).

Facet keys are the local names of the shape's `sh:path`, joined with `.` for
sequence paths (`etcs.etcsLevelType` = `era:etcs/era:etcsLevelType`). Terms
values are IRIs or plain strings, boolean values are JSON booleans, range
values are numbers.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET  | `/api/envs` | | `[{key,label,sparql,portal,describe_url,routing_url,default,tripletrail}]` (`describe_url` = the "Full describe" link template with `{iri}` and `{env}` placeholders, from the environment's `describe_url` or `ATLAS_DESCRIBE_URL`, by default TripleTrail's describe page `/tt/{env}/describe?iri={iri}`; null = no link (`none`), see [urls.md](urls.md#outgoing-links); `tripletrail` = where the browser reaches the environment's TripleTrail dataset, `/tt/{env}`; `routing_url` = RINF Routing's address for "Open in RINF Routing", from the environment's `routing_url` or `ATLAS_ROUTING_URL`, http(s) only, null = no link) |
| GET  | `/api/meta?env=` | | `{classes:[{class,class_iri,label,color,geometry,min_zoom,draw_order,count}], facets:[{key,class,label,kind,datatype,unit,position,color_by,roll_up?,unknown_values?}], limits:{export_max}, views:[view], check_results:{meets,no_data,fails}, check_labels:{meets,no_data,fails}, validity:{date,not_yet,no_longer}, datasets:{total,loaded,failed,pending,last_ingest,last_check}, quality:{enabled,validated,violations,warnings,infos,too_large,incomplete,checked_at,shapes_graph,shapes_loaded_at,shapes,shapes_error,max_triples,shacl_report_url,versions}}` (`draw_order` = the shape's `atlas:drawOrder`: higher is drawn on top among points, lines or areas; `count` is the last known one while TripleTrail does not answer the counts within 3 s, and null when there is none yet, as after a start with other shapes, when it makes its indexes first; `class` `*` = facet applies to every class; `text` facets are search-only and, like `link` facets, not listed). `quality` sums the data quality results of the loaded datasets; `enabled` is false when the worker does not validate (`quality.enabled: false`); `shacl_report_url` is the shacl-report instance the UI links to (`ATLAS_SHACL_REPORT_URL`, null = none); `shapes` = `{kind:"graph"\|"tag", graph, label, url, tag, repo, file, version, modified}`, the SHACL shapes used (ERA's shapes graph, or a pinned tag of ERA's ontology repository), which the environment validates with now; `shapes_error` says why the configured shapes could not be loaded (an unknown tag, GitLab unreachable); `max_triples` is the size limit and `too_large` the number of datasets above it. `incomplete` = the datasets (graph IRIs) whose report leaves results out and that were checked just now, or whose last check failed: until the worker's pass ends, or the next check succeeds, the facet `quality` can call their elements with issues `ok`; null = not known now. `versions` = `[{tag, label, version, url, current, error, validated, violations, warnings, infos, too_large, checked_at}]`: the other versions of ERA's shapes the datasets are compared against ([datasets.md](datasets.md#comparing-shapes-versions)), with their totals; `current` = the same shapes as the main check (its totals are the main ones), `error` = its shapes could not be loaded; empty when nothing is compared. `validity` = the day (UTC) the validity periods were last compared with, and how many elements are not valid yet or no longer valid; null while nothing can be left out. The class counts are of every element, whatever its validity. `limits.export_max` is `ATLAS_EXPORT_MAX_ENTITIES` (null = no cap). `views` and `check_results`: see [Views](#views) |
| GET  | `/api/manager-datasets?env=` | | `{managerIRI:[graphIRI]}`: per infrastructure manager the datasets that hold at least 10 % of the elements naming it, for the note on what a filter on a manager leaves out. The web app asks for it when a manager is chosen. 503 while TripleTrail does not answer, as after a start, when it makes its indexes first |
| GET  | `/api/feature?env=&iri=` or `?env=&id=&class=` | `id` = the numeric feature id of TripleTrail's tiles for that class | `{iri, label, classes:[...], class_iri, graph_iri, provider, dataset, geometry_source, identifiers:[{key,label,values:[value]}], position, facets:{key:[{value,label}]}, facet_labels:{key:label}, facet_kinds:{key:kind}, geometry: GeoJSON, quality, validity:{status, periods:[{from,until}], successor:{iri,label,period}\|null}}` (`identifiers`: the codes that identify the element in RINF, such as the UOPID of an operational point, in the order of the shape: its properties with `atlas:identifier true`, which `facets` leaves out when they are search text. `geometry_source`: `path` = the element's own coordinates, `from` = copied from what it is part of, `line` = straight line between two elements, null = no geometry. `validity.successor`: for an element that is no longer valid, the one of the same class that is valid today and has the same `era:canonicalURI` in the same dataset; null when there is none or more than one, and for every other element. `position` = `{source, rules:{geometry_path:[...], line_between:[a,b]\|null, geometry_from:[...]}, shape_file, links:[{rule, iri, label, class}], more_links}`: the class's position rules from its facet shape as compact SPARQL paths, the `shapes/` file it is defined in, and for `from` / `line` the indexed elements the position came from (at most 20; `rule` is `from`, `lineA` or `lineB`). `link` facets hold IRIs of other indexed features, e.g. a section's `opStart` / `opEnd`). `quality` = `{status, checked_at, note, reason, shapes, results:[{severity:"violation"\|"warning"\|"info", message, path, value, value_label, shape, component}], truncated, worst, left_out, incomplete, report, html, others:[{graph_iri, provider, dataset, …}]}`: the SHACL results whose focus node is this IRI (at most 200, worst first; `truncated` when there are more), how many of the element's results the dataset's report leaves out (`left_out`) and the worst severity of all of them (`worst`: `violation`, `warning`, `info`; null = no result), whether both can be out of date (`incomplete`: the dataset's report leaves results out, and it was checked just now or its last check failed, so this element can have more; null = not known now), the same for every other dataset that has the element or a result on it (`others`: the facet `quality` has the worst of all of them), the validation `status` of its dataset (null = not validated yet, `ok` = validated, whatever was found, `skipped`, `failed`, with `note`), `reason` (see datasets), the `shapes` used (as in `/api/meta`), and whether the dataset report exists as Turtle (`report`) and HTML (`html`). `path` is a SPARQL property path, `value` an N-Triples term. The `quality` facet is not repeated in `facets` |
| GET  | `/api/lines?env=&q=&limit=&validity=` | `limit` ≤ 100 (default 20); `validity` as in a query state | National lines whose id (`nationalLine.lineId` of sections of line) contains `q`, exact and prefix matches first: `[{line, graph_iri, provider, sections, length_km}]`. Line ids are national, so the same id can come back once per dataset |
| POST | `/api/places` | `{env, iris:[IRI]}` (at most 500) | The country and the infrastructure manager of features, for the second line of a result: `{env, features:{iri:{country:[label], infrastructureManager:[label]}}}`, empty lists where the data has none |
| POST | `/api/labels` | `{env, iris:[IRI]}` (at most 500) | The names of filter values, for a link whose values have no results (TripleTrail's facet counts name only the values they count): `{env, labels:{iri:label}}`, without the IRIs that have no name |
| POST | `/api/profile` | see [Line profile](#line-profile) | Sections in order along a line, a list of sections or a route, with track parameters per section |
| GET  | `/api/describe?env=&iri=&direction=out\|in` | `limit` (default 1000) | From the environment's dataset in TripleTrail (the data quality report graphs left out). `{iri, direction, triples:[{s,p,o:{type:"uri"\|"literal"\|"bnode",value,datatype?,lang?}}], labels:{iri:label}, truncated}`. `truncated`: there are more triples than `limit` |
| | | | Query states also accept `graphs: [graph IRI]` to keep only features from those datasets. A filter or `facets` key written `class/key` (e.g. `operational-point/opType`) applies to that class only; a plain key applies to every class that has the facet. The UI uses plain keys for the shared facets (country, IM) and `class/key` for the facets behind each class's filter icon. |
| GET  | `/api/datasets?env=` | | `[{graph_iri,title,provider,country,modified,status,triples,ingested_at,error,dataset_id,file_name,features,held_since,held_triples,quality,quality_versions}]`: every provider graph the worker knows; `status` is pending, loading, loaded, failed or removed. `held_since` and `held_triples` are set while ERA's copy is [held back](datasets.md#a-dataset-that-shrinks) because it has far fewer triples than the loaded one: since when, and how many it has. `quality` = `{status, violations, warnings, infos, focus_nodes, kept, checked_at, seconds, note, reason, limit, shapes, report, html}`: the dataset's validation against ERA's SHACL shapes (`status` null = not validated yet, else the worst that was found: `violations`, `warnings`, `info` or `conforms`; `skipped`; `failed`, also when the check ran out of time; `reason` says why it was skipped: `too_large` (more triples than `limit`, the size limit then in force; it has no counts and no report, and its features have the `quality` facet value `unchecked`, so they never show as "no issues") or `no_shapes`; `shapes` = the shapes it was validated with, as in `/api/meta`; `focus_nodes` = resources with results; `kept` = results in the report, fewer than the counts when the report [leaves some out](datasets.md#results-that-a-report-leaves-out); null = not known). `quality_versions` (only when versions are compared) = `{tag: quality or null}`: the same under each compared version, null while it is not checked yet. Shown in the UI's Datasets dialog |
| GET  | `/api/quality/summary?env=&graph=&limit=&version=` | `limit` ≤ 500 (default 50); `version` = a compared tag (`404` when it is not compared or the dataset is not checked against it yet) | `[{shape, component, severity, count, message}]`: the dataset's results grouped by shape and constraint component, worst severity and most frequent first. Counts are exact even when results were capped |
| GET  | `/api/quality/report?env=&graph=&format=ttl\|html&download=&version=` | `version` = a compared tag: that version's report | The dataset's validation report. `ttl` (default): a standard `sh:ValidationReport` in Turtle, as a download; open it in [shacl-report](https://github.com/Matdata-eu/shacl-report) together with `/api/quality/shapes`. `html`: the self-contained viewer shacl-report generated for it (only when the worker has the `shacl-report` binary and the report has at most `quality.html_max_results` results), served inline under `Content-Security-Policy: sandbox …`; `download=true` makes it an attachment. `404` when there is none |
| GET  | `/api/shapes` | | The facet shapes this instance runs with: `[{name, size, classes:[{class, label}]}]`, one entry per file in `shapes/` (as the worker last published them) with the classes it defines |
| GET  | `/api/shapes/file?name=&download=` | | One of those files, as written (Turtle); `download=true` makes it an attachment. `404` for an unknown name |
| GET  | `/api/quality/shapes?env=` | | The SHACL shapes the environment validates with (ERA's shapes graph or the pinned tag's file), as Turtle (a download named after the tag or version). The file starts with comments naming the source URL, `owl:versionInfo` and `dct:modified`. `404` before the worker loaded them |
| GET  | `/api/export?state=&format=csv\|xlsx&values=label\|iri&view=` | `state` = base64url(JSON query state, as for tiles; bbox is honoured) | **Quick export**: every matching feature as a download, with the facet columns. Columns: IRI, label, class, dataset, provider, longitude/latitude (a point on the feature; the full exports carry the geometry), then one column per facet of the exported classes (shared facets first). Multiple values are joined with `; `. `values=label` (default) writes labels for IRI values, `iri` keeps the IRIs. The data quality of an element is "Not known: the report leaves results out" (`https://rinf-atlas.matdata.eu/ns#ResultsLeftOut`) instead of "No issues found" while the dataset is in `incomplete` of `/api/meta`. **CSV**: one UTF-8 table (with BOM, for Excel), streamed. **XLSX**: one sheet per class plus an `Export` sheet describing the query; cells over Excel's 32 767 character limit are left empty. `view=` (a view key): the columns are that view's parameters and checks only. Full exports (RDF, every property, GIS) are jobs: see [Exports](#exports) |
| POST | `/api/scorecard` | query state + `view` (view key) | The view's requirements table, see [Views](#views). 404 for an unknown view, 400 for a view without checks |
| GET  | `/api/compatibility/rules?env=` | | Vehicle compatibility rules (from `shapes/compatibility.ttl`): `{track_classes, section_class, class_labels:{class:label}, rules:[{key,label,comment,path:[IRI],constraint,kind,datatype,unit,facets:[key],applies_to,when_missing,none_value,none_from,missing_reason,without_value,without_label,without_matches:[IRI],track_none_values:[IRI],track_none_reason,aliases,also_fits,may_match,maybe_message,fits_in_country,term_values:{IRI:number},path_factor,section_facets:[key], options:[{value,label,order,any,matches,maybe,path_value,count}], record, record_filter, braking, linked_class, group, combine_over, combine_by, combine_text, vehicle_default, length_from, infra:[{key,label,path,classes,kind,unit}], source, explanation:{vehicle_path,steps:[{topic,text}]}, values:[{value,label,count,none?,without?}] \| range:{min,max,count}}]}`. `kind` is `terms`, `boolean` or `number`; `values` / `range` describe the indexed infrastructure data for the compared facets (for value pickers); `values` then lists the rest of the facets' ERA code list (SKOS concept scheme) with `count` 0, so a vehicle can pick a value no track has yet. `when_missing` (`unknown` or `incompatible`) is what a track without a value gives; a rule with `none_value` (e.g. "not electrified") lists it first in `values` with `none: true` and `count` = the tracks without a value, and a vehicle that has it is compatible with them (also for the rules whose `none_from` names it). A rule with `without_value` (e.g. "No ETCS installed") lists it first with `without: true`, labelled `without_label`, and `count` = the tracks with one of its `without_matches` values: a vehicle that has it is compared with those values instead (the track values a vehicle without the system runs on), so a track with only other values is not compatible. `track_none_values` (class B "None"): values that say the track has no such system. A track with only these does not ask for it, for the reason `track_none_reason`, whatever the vehicle has; when the track asks for another system of the `any_of` group (ETCS) that system decides, and the track is unknown when the vehicle has no value for it. `aliases` (`{value:[IRI]}`): what a vehicle value stands for; `also_fits` (`{value:[IRI]}`, transitive): the track values it fits too; `fits_in_country` (`[{value, fits:[IRI], facet, countries:[IRI]}]`): those it fits only where the track's `facet` is one of `countries`; `may_match` (`{value:[IRI]}`): those it may work with, where a track that offers nothing better is unknown, with `maybe_message` (`{edge}` the track's values, `{vehicle}` the vehicle's). A numeric rule with `term_values` (e.g. axle load) is compared with a facet of concepts (e.g. line categories) through the number each concept stands for; its `range` is that of the numbers of the concepts in the data. `path_factor`: the ERA property along `path` holds the value times this factor (Turtle import / export). For explaining a rule ("How is this checked?"): `infra` lists each compared facet with its label, the RINF property path it is read from (prefixed, e.g. `era:contactLineSystem/era:energySupplySystem`) and the classes indexing it; `source` is the rule as Turtle (`null` until the worker has republished its definitions); `explanation` is generated from the rule's annotations, `vehicle_path` the prefixed vehicle property path and `steps` one plain-language sentence per topic `compare` (the constraint), `missing` (a track without a value), `none` (the vehicle's "none" option), `without` (the vehicle's "does not have the system" option), `trackNone` (a track that says it has no such system), `fallback` (the section of line's value), `rollup` (how tracks make the section's colour), `category` (an operational or derogable rule: a failure leaves the vehicle compatible with conditions) and `empty`, in that order, each present only when it applies. Besides the SHACL constraints, `constraint` is `input` (a value only read by other rules, e.g. the maximum speed; no facets), `requires` (a track whose value is true requires what the vehicle may lack), `record` (`record:{fields:[{field,constraint,characteristic,no_limit_for}], select:{field,characteristic,cap_facets,unknown_values}}`: the row of a record facet that applies at the vehicle's speed; a vehicle with the value `no_limit_for` is not limited by the rows with a higher one, and a row whose select field is one of `unknown_values` (a speed of 0) can make a track unknown, never compatible) or `brakingDistance` (`braking:{speed_from,speed_facets,caveat_facets,gradient_facets,response_from,response_default,declared_from,stopping_from,stopping_speed_from}`: the distance is v·t + v²/2a, with t the `response_from` characteristic or else `response_default` seconds and a the deceleration less g·i/1000 on the steepest gradient i of the `gradient_facets`; a stopping distance comes first: the one entered (`stopping_from` m from `stopping_speed_from` km/h, both needed, counted only where the train runs at that speed or slower), else the declared one (`declared_from`, from `speed_from`)). A rule with `options` takes one of their `value`s instead of track values (`count`: tracks compatible with that choice). `record_filter` limits the compared values to the rows of a record facet that apply; `linked_class` compares the features of that class that are part of the track (its tunnels). For trains: `combine_over` (`all`, `pantograph`, `leading`, `tail` or `train`) says which vehicles count, `combine_by` (`sum`, `max`, `min`, `intersection`, `union`, `all`, `spacing`) how their values combine, `combine_text` both in words; `group` is the heading the characteristic is listed under. `any_of`: rules with the same key are alternatives (e.g. ETCS or class B train protection; the best counts); `all_of`: within that group, rules with the same key make one alternative together (e.g. ETCS level and ESC; the worst of them counts). `not_applicable_when` (`[{characteristic, value}]`) and `not_applicable_reason`: the rule does not concern a train whose input (an `input` with `options`, e.g. the service) has that value; every track is then compatible with that note. `not_applicable_rule` (a rule's key, or null): on a track where that rule gives a result this one does not apply, for the same reason (axle load, where the line category is judged). `when_missing` can also be `not_applicable`: a track without a value is compatible, with `missing_reason`. `technical_unless` (a boolean input's key, or null): a failure is technical when the train's input is false (a vehicle fitted with the brake cannot switch it off), operational when true, and the note says when it is not stated; only the vehicles fitted with the rule's system count for that input (an `input` is a number, true/false when its `kind` is `boolean`, or one of its `options`). `category` (`technical` or `operational`) and `derogable` say what a failure means (rinf-atlas#163): only a failed technical rule that is not derogable is not compatible; the others are compatible with conditions. With `technical_unless` a train whose input is false (it cannot switch the system off) makes a failure technical and not derogable, whatever `category` and `derogable` say; when true or not stated the rule's own category stands. `check` (`{facets, ignore, message}`, or null): a specific check: a track with a value on one of `facets`, other than the `ignore` values, is unknown where it would be compatible, and its detail note is `message` with `{check}` replaced by those values (rr:checkPath in RINF Routing; the steps add `check`). `unknown_values`: track values that count as no value (e.g. ESC "Not Defined"); they are left out of `values`, and the `steps` then add `together` and `unknown` where they apply. 404 when no rules are configured |
| POST | `/api/compatibility/combine` | `{train:{name, vehicles:[{name, count, roles:["leading"\|"pantograph"], values:{key: value}}], values:{key: value}}}` | A train's vehicles (front to back; identical ones grouped with a `count`; the last is the tail) combined into the values the check uses: `{profile:{key: value}, sources:{key:{by, over, from:[i], missing:[i], entered?}}}`. `from` are the indexes of the vehicles that set the value, `missing` those that count but have no value (the characteristic is then not checked), `entered` when the train's own value is used (`values`, for rules with `combine_over: train`) |
| POST | `/api/compatibility` | `{env, profile:{key: [values] \| number}}` or `{env, train}` (as for `/combine`); optional `validity` as in a query state | Status of every section of line (valid today by default) for a vehicle profile (or a train, combined first; the response then adds its `profile` and `sources`): `{env, version, checked:[key], ignored:[key], counts:{green,yellow,orange,red}, green:[id], yellow:[id], orange:[id], red:[id]}`. `orange` is compatible with conditions (rinf-atlas#163): the best track fails only operational or derogable rules. `some_tracks:{colour:[id]}` lists the sections whose worst track has another status than the section (its best track), by that worst colour, and `some_tracks_count` counts them (rinf-atlas#165). Ids are feature IRIs. `version` identifies the data the check read (the datasets' fingerprints). 400 when no filled-in characteristic has a rule or a value has the wrong type |
| POST | `/api/compatibility/points` | `{env, profile \| train, iris:[IRI]}` of operational points (at most 5000) | Their status from their own tracks and sidings (rinf-atlas#165), for the line profile: `{env, points:{iri: {status, tracks, worst?} \| null}}`. `status` is the best track's colour (the track checks only; section checks are about sections of line), `worst` the worst track's where it differs, `tracks` how many tracks the point has; `null` when none are indexed |
| POST | `/api/compatibility/explain` | `{env, profile, iri}` (or `id`) of a section of line | Why it has its status: `{iri, id, status, checked, ignored, section:[check], tracks:[{id,iri,label,class,status,direction,results:[check]}], some_tracks?}` (`direction`: the label of the track's `era:trackDirection`, or null) (`some_tracks = {worst, tracks, with_status}` when only `with_status` of its `tracks` have the section's status and the worst is `worst`, rinf-atlas#165) with `check = {key, result: "ok"\|"unknown"\|"conditions"\|"fail", category, derogable, condition?, values:[{value,label}], note?, bypass?, alternative?, own_result?}` (`status` is then also `orange`; `condition` says what a `conditions` result asks for: an operational condition the railway undertaking handles, or an exceptional transport request to the infrastructure manager) (the infrastructure values compared; `note` says why a track without a value got its result, e.g. "No contact line", or that it is compatible only because the vehicle has the rule's `none_value` and can do without the system, e.g. "Compatible in “Not electrified” mode"; `bypass` is that none value IRI; `alternative` is the key of another rule of the same `any_of` group, e.g. class B train protection for the ETCS level, that gave this check a better `result` than its `own_result`, with note "Not needed: compatible through …" or "Not needed: the track asks for no train protection"). For rows picked by speed (load capability, raised pantographs) the note names the speed used, the lower of the vehicle's maximum speed and the track's maximum permitted speed, or "Compatible up to …" when only a slower row allows the vehicle. With a `train` each check adds `source:{entered, text, from:[vehicle name]}`: how the train's value was found and the vehicles that set it |
| GET  | `/api/layers` | | The extra map layers of this instance (`config/layers.yaml`, see [layers.md](layers.md)): `[{id,label,description,type:"raster"\|"wms"\|"vector",tiles:[url],proxied,tile_size,min_zoom,max_zoom,opacity,attribution,position:"below"\|"above",style?}]`. `tiles` are MapLibre tile URL templates; for a `proxied` layer they point at the proxy below, and neither its provider URL nor its keys are listed. `style` (vector only) holds MapLibre style layers without `id` and `source`. `[]` when none are configured |
| GET  | `/api/layers/{id}/{z}/{x}/{y}` | | One tile of a proxied layer, fetched from the provider with the configured keys and headers (a WMS GetMap for the tile's EPSG:3857 box). `204` where the provider has no tile or outside `min_zoom`..`max_zoom`, `404` for an unknown or unproxied layer, `502` when the provider fails. `Cache-Control: public, max-age=cache_seconds` |
| GET  | `/api/health` | | `{ok:true}` |

## Exports

Full exports ([export.md](export.md)) are jobs the worker runs from TripleTrail;
the api stores them as records in the `atlas` dataset and serves the files.

| Method | Path | Body / params | Returns |
|---|---|---|---|
| GET  | `/api/exports/profiles?env=` | | `{profiles:[{key,label,comment,classes:{classKey:{label,columns:[{key,label,path:[IRI],rinf?,datatype?,children?:[column]}]}}}], formats:[{key,label,kind:"rdf"\|"table"\|"gis",ext,description}], limits:{max_entities,queue}, parts_predicate}`: the export profiles compiled from `shapes/export/*.ttl` (columns per indexed class; a column with `children` is a nested component, its `key` selects them all), the formats and limits of this instance |
| POST | `/api/exports` | `{state, format:"ttl"\|"nt"\|"jsonld"\|"csv"\|"xlsx"\|"geojson"\|"gpkg", profile?, include?:[columnKey], values:"label"\|"iri"\|"both", headers:"label"\|"rinf"\|"path", shape:"wide"\|"long", parts:false, gzip:false, link?}` | `202` with the job (below). `state` is a query state (bbox honoured). `profile` (default: the first profile) and `include` apply to wide tables and GIS files; `shape:"long"` (CSV/XLSX) needs no profile; `parts` also resolves the `era:hasPart` elements; `gzip` compresses text formats; `link` (an http or https URL) is the app's link to the selection, for the citation in the recipe. `400` when nothing matches or the profile is unknown, `413` above `ATLAS_EXPORT_MAX_ENTITIES`, `429` when `ATLAS_EXPORT_QUEUE` jobs are pending, `503` when a profile is needed and none is defined |
| GET  | `/api/exports/{id}` | | `{id, env, status:"queued"\|"running"\|"done"\|"failed"\|"cancelled"\|"expired", format, profile, shape, values, headers, parts, gzip, state, total, done, bytes, filename, warning, error, created_at, started_at, finished_at, expires_at, download, recipe}`. `done`/`total` is the progress; `download` is set once `done`; `warning` names datasets that changed while the export ran; `404` for an unknown id |
| GET  | `/api/exports/{id}/download` | | The file (`Content-Disposition` with `filename`, e.g. `rinf-atlas-prod-full-20261018-1820.csv`; `.gz` when gzipped). `409` while not done, `410` after the retention period (`ATLAS_EXPORT_RETENTION_HOURS`, 24 h) |
| GET  | `/api/exports/{id}/recipe` | | Plain text: how the file was made, the terms of the data and a suggested citation (selection, datasets read with their fingerprints, the SPARQL patterns of the resolution, how to check an element against ERA) |
| DELETE | `/api/exports/{id}` | | `204`: cancels a queued or running job (the worker stops at its next batch) or expires a finished one; the worker deletes the file within a minute |

## Line profile

`POST /api/profile` takes one of three inputs:

```json
{"env": "prod", "line": "0500", "graph": "http://data.europa.eu/949/graph/0088"}   // a national line (graph optional)
{"env": "prod", "sections": ["http://data.europa.eu/949/sectionOfLine/..."]}       // sections in any order
{"env": "prod", "from": "<operational point IRI>", "to": "<IRI>", "via": []}        // shortest chain of sections
```

plus optional `params` (facet keys for the rows; default: maximum speed,
contact line system type, energy supply system, nominal track gauge, ETCS
level, gauging, line category; unknown keys and `text`/`link` facets are
dropped) and `reverse: true`.

Sections are edges between their start and end operational point (`opStart` /
`opEnd` link facets). For a line or a list, each connected group contributes
its longest path; what is left (branches, parallel sections) and separate
groups are chained to the nearest end, and the section after each break gets
`gap_before: true` with `gap_km`, the straight-line distance between the two
operational points. The sequence runs the way most of its sections are
recorded (start to end, normally the line's kilometres); `reverse` flips it.
A route is the shortest path by length over every section of the
environment. Where the sections alone don't connect, it goes on across a border:
the border points that two infrastructure managers each publish count as one
place when they have the same `era:referenceBorderPoint`, or the same EU code
(`EU00090`) as UOPID. They are never joined by name or distance. Such a point
has `same_as: {iri, label, period}`, the other manager's border point, and the
kilometres go on over it. Without a route, or when start and end are the same place, the answer is `404`.

A point of a route (`from`, `to`, `via`) that is outside `validity` is replaced by the same station as it is in
that scope: the operational point with the same `era:uopid` in the same dataset, when there is exactly one.
DB InfraGO gives every station another address each year, so links would stop working at New Year otherwise.
`replaced` says so, and is `[]` when nothing was replaced:

```json
"replaced": [{"iri": ".../operationalPoint/6988c6bc3a", "label": "Köln Hbf", "status": "no_longer",
              "period": {"from": "2026-01-01", "until": "2026-12-31"},
              "by": {"iri": ".../operationalPoint/2ca1bd0b91", "label": "Köln Hbf",
                     "period": {"from": "2027-01-01", "until": null}}}]
```

The optional `codes` of a request say which point an address stood for, in case it is no longer in the data:
`[{iri, uopid, graph}]`, at most 100 (`graph`, the dataset, can be null). They are used only for such an address.
Atlas then takes the operational point in the scope with that `era:uopid` in that dataset or, when the dataset
has none, in any dataset, and only when it is exactly one. `replaced` has it with the `status` `gone` and no period.
Otherwise the `404` says whether no point has the code, or several. The answer to a route has `codes` too, in the same
form, for the points that were asked for, so that a link can hold them ([urls.md](urls.md#line-profile)).

Lengths are `lengthOfSectionOfLine`, else the geometry's length
(`length_estimated: true`).

Parameters are read from the section itself and from every track (running
track or track) that is part of it (`era:isPartOf` / `era:hasPart`, kept by
the worker as the track's `atlas:geometryFrom` link). With several tracks, a `range` row gives the
lowest and highest value, a `terms`/`boolean` row lists every value with the
number of tracks having it (`n`); `tracks` has the values per track with its
running direction for the detail.

```json
{
  "env": "prod", "mode": "line",              // line | sections | route
  "line": {"id": "0500", "graph_iri": "...", "provider": "Infrabel",
           "alternatives": [{"graph_iri": "...", "provider": "Infrabel", "sections": 31}]},
  "params": [{"key": "maximumPermittedSpeed", "label": "Maximum permitted speed", "kind": "range", "unit": "KiloM-PER-HR"}],
  "length_km": 117.9, "gaps": 0,
  "sections": [{
    "id": 123, "iri": "...", "label": "Brussel-Zuid – Aalst", "period": {"from": "2020-06-14", "until": null}, "graph_iri": "...",
    "from": "<op IRI>", "to": "<op IRI>", "reversed": false,
    "start_km": 0, "end_km": 12.1, "length_km": 12.1, "length_estimated": false,
    "gap_before": false, "gap_km": null, "geometry": {"type": "LineString", "coordinates": [[4.33, 50.83], [4.04, 50.94]]},
    "cells": {"maximumPermittedSpeed": {"min": 120, "max": 160},
              "etcs.etcsLevelType": {"values": [{"value": "<IRI>", "label": "ETCS level 1", "n": 2}]}},
    "tracks": [{"iri": "...", "label": "...", "direction": "Normal", "values": {"maximumPermittedSpeed": [{"value": 160, "label": "160"}]}}]
  }],
  "points": [{"iri": "...", "id": 7, "label": "Brussel-Zuid", "period": null, "km": 0, "lon": 4.33, "lat": 50.83}],
  "missing": [],          // requested section IRIs that are not indexed
  "truncated": false      // more than ATLAS_PROFILE_MAX_SECTIONS (3000) sections
}
```

`label` is the name without the validity period that RINF puts at its end, `period` is that period
(`null` when the label has none).

`points` has the operational point at the start of the sequence, at both
sides of each gap, and at the end of every section. A route between
operational points that no chain of sections connects answers 404. So does a
route with a start, end or `via` point that no dataset has: `detail` then says
which of them, with its address, and nothing about a missing connection. A
point that exists but is outside `validity` is named with its period instead
("is not valid yet").

## Validity

RINF elements can have a validity period (`era:validity`), and some datasets hold
several editions of the same network. Everything the api selects is what is
**valid today** unless `validity` asks for another scope: `not_yet` (begins later),
`no_longer` (has ended) or `all`. An element without a period, or with an open
side, counts as valid. It is a member of a query state, of `/api/profile`
(for `line` and `from`/`to`; an explicit `sections` list is taken as it is) and
of `/api/compatibility`, and a parameter of `/api/lines`. A track that is not
valid today does not count for a section that is.

On TripleTrail's map API the same selection is `validity.missing=true` (today),
`validity=https://rinf-atlas.matdata.eu/ns%23NotValidYet` or
`…NoLongerValid`; without a parameter it answers with everything. How the worker
sets it: [datasets.md](datasets.md#validity).

## Notes

- Describe and feature answers are read from TripleTrail on each request
  (5 to 10 ms); the vehicle check and `/api/lines` keep an index in memory per
  data version. Each api worker reads the vehicle check index when it starts and
  again after a data change, in the background (about 30 s of CPU on all of
  PROD); until the new one is read, checks answer from the index read before.
  `/api/compatibility/rules` is counted once per index.
- Vehicle compatibility: a profile maps characteristic keys (`/api/compatibility/rules`)
  to IRIs or booleans (terms, boolean) or one number; missing, `null` or empty
  values are not checked, unknown keys are reported in `ignored`. Each rule
  plugs the vehicle value(s) into a SHACL constraint applied to the indexed
  values of its facets: `hasValue` (the infrastructure has one of the
  vehicle's values), `in` (every infrastructure value is one of the
  vehicle's), `minInclusive` / `maxInclusive` / `minExclusive` /
  `maxExclusive` (every infrastructure value compared with the vehicle's
  number). Per track: `fail` if a check fails, else `unknown` if a facet has
  no value, else `ok`. A section of line is `green` when at least one of its
  tracks (found through `era:isPartOf` / `era:hasPart`) is ok, `yellow` when
  none fails but at least one is unknown (also when no track is indexed),
  `red` otherwise; checks on the section itself (`applies_to: "section"`)
  can only make it worse. Results are cached until the data changes.

## Map, facets and search (TripleTrail)

The browser reads TripleTrail's map API of the environment's dataset, under
`/tt/{env}/tiles/` (nginx proxies it read only; see TripleTrail's documentation
for every parameter). Each class of the facet shapes is a collection with the
class key as its id (`operational-point`, `tunnel`, ...).

| Method | Path | Returns |
|---|---|---|
| GET | `/tt/{env}/tiles/all/{z}/{x}/{y}.mvt?collection=…` | Vector tile with one source layer per collection (max zoom 16). Features carry a numeric id per collection; `prop.{collection}=quality` adds the worst data quality severity, `color.{collection}={facet}` the colour value (`value`) |
| GET | `/tt/{env}/tiles/facets?collection=…` | Per collection: `features`, `unlocated` and its `facets` (values with counts, or range bins); shared facets (country, IM) also once under `shared` |
| GET | `/tt/{env}/tiles/features?collection=…&limit=&offset=` | `{total, bbox, features:[{iri,collection,label,lon,lat}]}`: the results list (at most 500 a page; `limit=0` counts only) |
| GET | `/tt/{env}/tiles/style.json` | MapLibre style drawing every collection in TripleTrail's colours |

Filters are query parameters: `{collection}.{facet}=value` for a class's own
facet, a plain `{facet}=value` for a shared one (repeat for OR), ranges as
`min..max`, plus `q` (search), `bbox` and `graph`. Values within a facet are
OR-ed, facets AND-ed, and a facet's counts ignore its own selection, as in the
query state above. Tiles take a shared filter by its plain key too, once for all their
collections (TripleTrail 0.3.4, tripletrail#733); `web/nginx.conf` accepts request lines up to
64 kB for long filters.

Differences with 1.x's `/api/facets` and `/api/search` (removed in 2.0): facet value counts leave
out features without a position, while the results list includes them; and the
`quality` facet holds a feature's worst severity only (or `ok` or `unchecked`).

## GIS access (OGC API – Features, vector tiles)

For desktop GIS (QGIS, ArcGIS Pro, GDAL/OGR, OWSLib); see "Use in QGIS" in the
README. Both are TripleTrail's, read only, under `/tt/{env}/`.

**OGC API – Features** at `/tt/{env}/ogc`: landing page, conformance,
`collections` (one per class, id = the class key, e.g. `tunnel`; the internal
classes TripleTrail finds in the data, such as `Geometry`, are left out),
`collections/{id}/queryables`, and `collections/{id}/items` as paged GeoJSON
with `next` links (`limit` at least 1). Items take a `bbox` and a CQL2 `filter`
on the facets (`filter-lang=cql2-text`); the web app's **Open in GIS** builds one
from the current filters for the selected class, and from the map view when
"Limit to map view" is on. Uncached item pages currently
take several seconds each (tripletrail#732), so for a whole country the vector
tiles are faster.

**Vector tiles**: the map API's tiles above, with `collection=` repeated for the
classes you want, and `/tt/{env}/tiles/style.json` as the style. **Open in GIS**
gives a tile URL that keeps the classes, filters, search and datasets, not the map view.

**From a web page on another site**: GET on `/tt/{env}/tiles…` and `/tt/{env}/ogc…` answers with
`Access-Control-Allow-Origin: *`, for example
`fetch('https://rinf-atlas.matdata.eu/tt/rinf-prod/ogc/collections/tunnel/items?limit=10')`.
Nothing else does (`/api/`, the describe pages), and credentials are not allowed.

Links are absolute and built from `ATLAS_PUBLIC_URL` when set (e.g.
`https://rinf-atlas.matdata.eu`), otherwise from `X-Forwarded-Proto` and
`X-Forwarded-Host` (nginx forwards those of a proxy in front of it, or its own
scheme and `Host`).

## Map colouring

The map is coloured by one facet through TripleTrail: `color.{collection}={facet}`
on the tiles puts the feature's value in `value`, and the legend's values, bins and
counts come from `/tiles/facets` (`bins=5`, `missing=true`). Terms facets get
colours from their 8 most frequent values over the whole environment, so
filtering never repaints a value; range facets use the classes fixed by the
shapes (`atlas:colorClasses`) or rounded quantiles. Sections of line are coloured
from their tracks (TripleTrail's `tts:rollsUpTo`): the value all tracks agree on,
"mixed" when they differ or when one of them has several values, the highest
number for a range facet. A facet with `roll_up: "lowest"` in `/api/meta` (`atlas:rollUp`
in the shapes, as for the minimum curve radius) gives the lowest number instead, without the
values that say nothing (`atlas:unknownValue`, a radius of 0). The legend counts the tracks only, and lists "mixed"
without a count.

`/tiles/facets` counts only the elements with a position, in `values`, the classes of
a range and `missing`; `unlocated` has the number of the others per collection. So
where a selection has such elements, the app counts "No data" with
`/tiles/features?{key}.missing=true`, and the legend and the filter panel say how many
elements the numbers of the values leave out.
A value that only such elements have is not in `values` at all, and the panel says so.
Data quality has a fixed list of values: there the app counts each one that is missing with
`/tiles/features?quality=…&limit=0`, only in the classes with such elements, and offers those that
an element has.

## Views

A view (`shapes/views/*.ttl`, vocabulary in `shapes/atlas.ttl`) is a named
lens: classes, filters, map colouring, the parameters listed first and, when it
has any, **requirement checks**. `/api/meta` lists them:

```
views: [{key, label, comment, classes, group_by, group_label, color_by,
         filters: {facet key: [values]}, params: [facet key],
         check_classes, section_class, summary_key, summary_label, file,
         checks: [{key, label, comment, deadline, constraint, facets, values,
                   unit, applies_when: [{facet, values}], when_missing}]}]
check_results: {meets: IRI, no_data: IRI, fails: IRI}
check_labels: {meets: text, no_data: text, fails: text}   # their names, as the exports write them
```

The checks are computed facets in TripleTrail's shape set (the worker writes
them with the facet shapes), so each is a terms facet under the check's key: one of the three
`check_results` IRIs (`atlas:Meets`, `atlas:NoData`, `atlas:DoesNotMeet`). A
feature the check does not apply to has no value. So checks work everywhere a
facet does: filters, facet counts, colouring, the feature's `facets`, exports.
`summary_key` holds the worst result of the checks that apply; the
`section_class` holds, per key, the best result of its tracks. `file` is the
view's file name for `/api/shapes/file`.

`POST /api/scorecard` (query state + `view`) counts the view's section class
per group (`group_by` values, ignoring any filter on that facet) and check, from
TripleTrail's facet counts:

```
{view, group_by, classes, keys: [summary key, check keys...],
 groups: [{value, label, count, km,
           checks: {key: {meets|no_data|fails|not_applicable: {count, km}}},
           errors: {key: why}}],
 total: {count, km, checks, errors}}
```

`errors` names the checks that TripleTrail could not compute for that row, such as
one past its time limit of 10 s; it is empty when all is well. Every `count` and
`km` of such a check is null: it says nothing about the network. When the sections
themselves could not be counted, the answer is `502`.

Sections without a group value form one group with `value` null. `km` is the
length of the sections.

## Data quality

The worker validates each provider graph against the SHACL shapes ERA
publishes (`quality.shapes_graph`, by default
`http://data.europa.eu/949/graph/rinf/shacl`) and stores the results in
TripleTrail; see [datasets.md](datasets.md#data-quality). The api reads them from
there:

- A shared facet `quality` (label "Data quality (ERA SHACL)") holds each
  feature's worst severity in any dataset: `violation`, `warning` or `info`.
  Without one it is `unchecked` when a dataset that holds the feature was not
  validated (yet): its first check has not ended, was skipped, or failed with
  no earlier one. Else it is `ok`. It
  filters, counts and exports like any other facet (`quality=violation` on the
  map API).
- Tiles carry it too (`prop.{collection}=quality`); the map's "Data issues"
  layer rings features by it.
- Reports name the shapes they used as triples on the `sh:ValidationReport`
  node: `atlas:shapesSource` (label), `atlas:shapesKind`, `dct:source` (the
  file at the tag, or the shapes graph), `atlas:shapesTag`,
  `atlas:shapesRepository`, `atlas:shapesFile`, `atlas:shapesVersion`
  (`owl:versionInfo`) and `atlas:shapesModified`, with
  `atlas: <https://rinf-atlas.matdata.eu/ns#>`.
- Only results whose focus node is an indexed feature can be shown on the
  map; results on other resources (a track, a contact line system) are in the
  dataset counts, the summary and the report.
