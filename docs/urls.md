# Shareable links

Everything that shapes what you see in RINF Atlas is in the address bar, in
the part after `#`. Copying the URL (or using **Share** in the top bar)
gives a link that opens the same view for someone else: environment, map
position, classes, filters, search text, datasets, selected feature and its
tab, map colours, data issues, classes drawn at every zoom, line profile,
vehicle profile and map layers.

The code is `web/src/url.ts`. This page is the contract: links that work
today keep working.

## Example

```
#env=prod&map=9.5/50.84/4.36&c=section-of-line&f=country:cty:BEL;section-of-line/lengthOfSectionOfLine:1000..
&q=Brussel&sel=era:functionalInfrastructure/sectionsOfLine/SOL_BE1&tab=describe
&col=running-track/maximumPermittedSpeed&colh=bin:0&qa=1&lp=line,0500
&veh=wheelSetGauge:erac:nominal-track-gauges/30;trainLength:200&vehn=My+EMU
```

(One line in practice; broken here for reading.)

## Parameters

Parameters are `key=value` pairs joined with `&`, in the order below. A
parameter that is absent has its default. When a link is opened, or on
Back / Forward, every parameter that is absent is reset to its default.

| Key | Value | Default |
|---|---|---|
| `env` | Environment key (`prod`, `uat`, ...) | the server's default environment |
| `map` | `zoom/lat/lng`, at most 2 / 5 / 5 decimals, trailing zeros dropped; zoom 0 to 22, latitude -90 to 90, longitude -180 to 180 | the initial view |
| `c` | Selected classes, `,` separated (`section-of-line,tunnel`) | none |
| `f` | Facet filters, see [Filters](#filters) | none |
| `q` | Search text | empty |
| `ds` | Datasets (provider graph IRIs), `,` separated [items](#items) | all |
| `val` | What counts by its validity period: `not_yet`, `no_longer` or `all` (everything) | what is valid today |
| `v` | `1` = limit results to the map view | off |
| `sel` | Selected feature IRI, an [item](#items) | none |
| `tab` | Detail tab of the selected feature: `describe` or `graph` | `properties` |
| `nav` | Describe tab: the IRIs followed from the selected feature, `,` separated items | none |
| `dir` | Describe tab: `in` = incoming triples | `out` |
| `side` | Side panel tab: `results` | `filters` |
| `col` | Map colouring: facet key, plain or `class/key` | off |
| `colh` | Legend entries hidden, `,` separated items (`bin:0`, `__nodata__`, values) | none |
| `qa` | `1` = show data issues on the map | off |
| `az` | Classes drawn at every zoom, ignoring their minimum zoom, `,` separated | none |
| `lp` | Line profile open; its subject, see [Line profile](#line-profile). Present and empty = open with nothing chosen | closed |
| `lpc` | Codes of the two ends of a route, see [Line profile](#line-profile) | none |
| `lpr` | Line profile rows (facet keys), `,` separated; `-` = no rows | the user's own rows |
| `veh` | Vehicle compatibility on the map with this vehicle, see [Vehicle](#vehicle) | off |
| `vehn` | Name of that vehicle | `Shared vehicle` |
| `vp` | `1` = the Vehicle check panel is open | closed |
| `orm` | `1` = OpenRailwayMap overlay | off |
| `vw` | Open [view](api.md#views) (its key, e.g. `corridors`): the filter panel lists its parameters and checks first | none |
| `lyr` | ids of the instance's extra map layers that are on, `,` separated ([layers.md](layers.md)); unknown ids are dropped | none |

`tab`, `nav` and `dir` are read only with `sel`; `colh` only with `col`;
`lpr` only with `lp`, `lpc` only with a route in `lp`; `vehn` only with `veh`.

### Values that do not exist

A mistyped or outdated value is dropped without a message, and the rest of
the link applies. The address bar then shows the link without it.
- A `map` that is incomplete, not numeric or out of range opens the initial
  view.
- Classes the environment does not have are left out of `c` and `az`, and so
  are filters in `f` on such a class (`siding-track/gauge`). With no class
  left, the link opens as if the parameter were absent.
- Properties the environment does not have are left out of `f`, on their own
  (`nofacet`) or on a class (`running-track/nofacet`). In `col` such a
  property gives class colours, and `colh` goes with it. Text and links, such
  as a track's own name, count as unknown too: Atlas does not filter on them.

Classes and properties are checked once those of the environment are known
(`/api/meta`), before anything is counted, listed or drawn. A value that a
known filter does not have (`country:cty:XYZ`) stays, and gives no results.

## Encoding

Values are percent-encoded, except `/ : , ; @`, which are safe after `#` and
are left as they are to keep links readable. A space is written `+`.

### Items

Lists use `,` between items. Filters and the vehicle use `;` between
entries. Inside an item, `%`, `,` and `;` are written `%25`, `%2C` and `%3B`.
In `colh` a space is written `%20`, so older space-separated links can still
be told apart.

IRIs in these namespaces are shortened to `prefix:local`:

| Prefix | Namespace |
|---|---|
| `erac` | `http://data.europa.eu/949/concepts/` |
| `era` | `http://data.europa.eu/949/` |
| `cty` | `http://publications.europa.eu/resource/authority/country/` |
| `eu` | `http://publications.europa.eu/resource/authority/` |
| `sh` | `http://www.w3.org/ns/shacl#` |
| `atlas` | `https://rinf-atlas.matdata.eu/ns#` |

The longest matching namespace wins. A mapping is never changed or removed,
because old links depend on it. A new one can be added. Full IRIs are always
accepted too.

Values in filters and the vehicle are typed:
- `!t` and `!f` are the booleans true and false.
- A bare number (`1435`, `-2.5`, `1e3`) is a number.
- Anything else is a string.

A string that would read as something else gets a leading `'`. That covers
the empty string, a string starting with `'` or `!`, a number-like string,
a string containing `..`, and a string that looks like a known prefix.
Examples: `'50` is the text "50", and `'era:x` is the literal text "era:x".

### Filters

`f` holds `key:value,value;key:min..max`:
- The key is the facet key (`country`, `operational-point/opType`). A `:`
  inside a key is written `%3A`.
- Terms and boolean facets list their items. The item `__nodata__` stands for
  the elements that RINF gives no value for, next to the other items listed.
- Range facets give `min..max`, either side may be empty (`1000..`, `..80`).
  A property with a value that means unknown, such as a curve radius of 0, can
  have `__nodata__` instead.

### Line profile

`lp` is one of:
- `line,<line id>[,<dataset IRI>]`: a national line, optionally from one dataset.
- `sec,<section IRI>,<section IRI>,...`: a list of sections of line.
- `route,<from operational point IRI>,<to IRI>`: a route. A point that is not valid in the chosen
  `validity` is replaced by the same station that is, and the profile says so. The link keeps its address.

`lpc` holds the codes of the two ends of a route, in the order of `lp`: `<UOPID>[,<dataset IRI>]` per end, with
`;` between them, both [items](#items), as in
`lpc=DE000KK,era:graph/0080;DE000MH,era:graph/0080`. An end without a code leaves its place empty
(`;DE000MH,era:graph/0080`). The app adds it once it has the route. It is used only for an address that is no
longer in the data: then the route goes to the operational point with that UOPID, in the dataset of the link
or else in any, when that is exactly one.

The mode gets `-r` when the sequence is reversed (`line-r,0500`).

### Vehicle

`veh` holds the filled-in characteristics of the vehicle profile shown on the
map, in the form `key:value,value;key:number`. The keys are the
compatibility rules' keys (see `/api/compatibility/rules`).

For a train, `veh` holds the train's combined values (what the check uses)
and `vehn` its name: the composition itself is not in the link. Export the
train as JSON to share it with its vehicles. The recipient sees it as one
shared vehicle.

Saved vehicle profiles stay in the user's browser and are never put in a
link. When the link is opened:
- If the recipient has a saved profile with the same name and values, it is
  used.
- Otherwise the vehicle is shown as "Shared: name (not saved)", with a
  **Save to my profiles** button.

### Self-contained links

A link carries everything it needs: the vehicle's values and the line
profile's rows travel in the link, not only a reference to the sender's
browser storage. What a link leaves out comes from the recipient's own
settings: theme, saved profiles, and default profile rows when `lpr` is
absent.

## Outgoing links

Besides ERA's own pages (the resource IRI, the portal), the detail panel can
link to a page-style description of a resource elsewhere, for example
[RINF Describe](https://github.com/Matdata-eu/rinf-describe). The deployment
sets the address with `ATLAS_DESCRIBE_URL` (or `describe_url` per
environment in `config/environments.yaml`), a template in which `{iri}` and
`{env}` are replaced:

```
ATLAS_DESCRIBE_URL=https://describe.example.org/describe?uri={iri}&env={env}
```

Both values are URL encoded (`encodeURIComponent`), so IRIs with `#`, `?` or
`&` survive. `{env}` is the Atlas environment key (`prod`, `uat`). With a
template set, **Full describe ↗** shows in the Properties tab for the selected
feature and in the Describe tab for the IRI at the end of the breadcrumb.
Without one, the link opens TripleTrail's own describe page of the resource
(`/tt/{env}/describe?iri={iri}`). The worker installs rinf-describe's shapes
([describe-shapes/](../describe-shapes/README.md)) in TripleTrail, so that page has
RINF Describe's groups, tabs and widgets (route diagram, summaries over the tracks,
RINF parameter index...); `ATLAS_DESCRIBE_SHAPES=none` leaves them out.
`ATLAS_DESCRIBE_URL=none` hides it.

The vehicle check links the checked vehicle, or train, to
[RINF Routing](https://github.com/Matdata-eu/rinf-routing)'s network view,
where it shows where the train may run on the whole network. The deployment
sets RINF Routing's address with `ATLAS_ROUTING_URL` (or `routing_url` per
environment); without one there is no link. **Open in RINF Routing** opens

```
https://routing.example.org/#screen=network&env=prod&trn=<name>&train=<train>
```

in RINF Routing's own link format (its `docs/urls.md`, "The train"): the
vehicle profiles with their values under the rule keys both apps share,
ERATV type ids for profiles loaded from ERATV, the train's groups with their
count and roles (leading cab, pantograph up), deflated and base64url after a
version byte. Atlas's own option IRIs (`atlas:BrakeEmergencyOnly`, …) go back
to the rules' (`rr:…`). Longer than 6,000 characters, the ERATV ids are left
out; still longer, the link names the train only. The train travels in the
fragment, so it never reaches a server.

## History

- **Push.** A new history entry is added for navigation, so Back undoes it.
  Navigation is a change of environment, classes, filters, datasets, search
  text, selection, detail tab, Describe step or direction, map colouring,
  data issues, classes drawn at every zoom, opening or changing the line
  profile, opening or closing
  the Vehicle check panel, or switching vehicle.
  Several such changes within 1.5 s share one entry, for example ticking a
  few values.
- **Replace.** Continuous changes replace the current entry. These are pan
  and zoom, legend toggles, profile rows, vehicle values, and the side panel
  tab.
- Back / Forward and editing the hash by hand apply the URL without adding
  an entry.

## Older links

Links from before this scheme are read as before and rewritten in the new
form once the page has opened them:

| Old form | Now |
|---|---|
| `f` as JSON (`{"country":["http://..."]}`) | `f=country:cty:BEL` |
| `lp` as JSON (`{"mode":"line","line":"0500"}`) | `lp=line,0500` |
| `ds` and `colh` separated by spaces | `,` separated |
| full IRIs in `sel`, `ds`, `f` | `prefix:local` |
| `map` with fixed decimals (`8.00/50.85000/4.35000`) | `8/50.85/4.35` |
| `side=vehicle` (the vehicle check was a side tab) | `vp=1` |

## Keeping links short

A typical link with a selected feature, colours, a line profile and a vehicle
is 600 to 700 characters. Most of that is the vehicle's values. Without the
vehicle, the same link is about 350 characters.
