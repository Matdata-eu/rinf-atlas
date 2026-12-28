# RINF Atlas: roadmap

What Atlas is for and what comes first. The PM keeps this page up to date, and Mathias approves
changes to its scope or order. An issue's release is its milestone.

## Who it is for

- **Railway undertakings and vehicle engineers**: where can this vehicle or train run, and what
  stops it? They use the vehicle check, the line profile and the map colours.
- **Infrastructure managers' data stewards**: what did we publish, is it right, what is missing?
  They use the datasets, data quality and exports.
- **Policy makers and researchers**: how far are ERTMS, electrification and the TEN-T corridors, per
  country? They use the views, the requirements tables and exports.
- **GIS and linked data developers**: the same data in their own tools, through the OGC API, vector
  tiles and full exports.
- **Anyone curious** about a station or a line, often on a phone and through a shared link.

## Principles

1. **A right answer before a new feature.** A wrong count, length, position or vehicle check
   result ranks above anything missing.
2. **Say what the data says.** A gap in RINF is shown as a gap with its reason, never as "no" and
   never as "compatible".
3. **Fast, from our own copy.** Nothing the app shows queries ERA live.
4. **Configured, not coded.** Facets, rules and views are SHACL files.
5. **Links last.** A link shared today opens the same view next year.

## What it won't do

- Replace the railway undertaking's route compatibility check, or plan paths and timetables.
- Correct or complete an infrastructure manager's data silently.
- Edit RINF, or be another place to upload it to.
- Be a general SPARQL workbench, or a map server for other data: that is TripleTrail.

## Now: 2.6.0, clear for a first visit and for reuse

2.5.0, right answers, is done and waits to be published.

**Goal:** someone who opens Atlas for the first time finds a station or line, understands the values,
and can reuse the data without asking.

Most of it is on `main`: names, units and codes, the empty search, citing the data, keyboard and
screen reader, routes across a border, links that are partly out of date. What is left:

| | Issues |
|---|---|
| Things that are not where the map says | #285 |
| Results that belong to the search before | #390 |
| Exports and GIS that say the same as the app | #387, #388, #389 |
| Needs a TripleTrail release after 0.7.2 | #287, #315, #379 |

**Exit criteria**

- A search says why it finds nothing, never shows the results of another search, and goes to where
  the station is.
- Every number in the details and exports has a unit, and column names in an export are unique.
- The documented way into QGIS works as written, and an export says how to cite it.
- An automated accessibility check finds no serious problem on the main screens.
- A requirement check that could not be computed comes back by itself.

2.6.0 waits for the TripleTrail release with the fixes for #287 and #315, but not for #379.

## Next: 2.7.0, more of what the data says

**Goal:** the map and the tables show every value a track or section has, with the declared lengths.

| | Issues |
|---|---|
| Kilometres as declared | #273 (needs TripleTrail) |
| Map colours for tracks with several values | #279 (needs TripleTrail) |
| The station itself first in a search | #298 (needs TripleTrail) |
| An OGC API with only what a GIS user needs | #290 (needs TripleTrail) |
| Less old code and faster checks | #391, #395, #393, #392, #394 |

**Exit criteria**

- The kilometres of a requirements table match the declared lengths.
- A map of class B systems or gauging shows the most frequent combinations instead of "Mixed".
- The searches of #298 give the station as the first result.

No release waits for the clean-ups in the last row. About one item in five that is ready to build is
one of them.

## Later

Not scheduled, no order yet.

- **The remaining TSI OPE Appendix D1 checks** in the vehicle check: #162 with #213, #215, #216 and
  #217, #166 and #364.
- **Macro and meso levels** of the network: #67, parked until it is thought through.
- **Austria's sections of line**, drawn too long until its data is corrected: #316.
- **New directions**, each needing an issue and Mathias's go first: what changed between two versions
  of a dataset, completeness per infrastructure manager, comparing PROD with UAT, and own data on top
  of RINF.
