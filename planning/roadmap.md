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

## Now: 2.5.0, right answers

**Goal:** what a user reads in Atlas 2.5.0 is what RINF says, on every opened link.

| | Issues |
|---|---|
| Links and pages that open empty or broken | #271, #287, #288 |
| Requirement views that count wrongly or can't be read | #273 (needs TripleTrail), #274, #275, #315 |
| Vehicle check and vehicle profiles | #278, #301, #302, #303 |
| Things that are not where, or what, the map says | #276, #285 (needs TripleTrail), #316 |

**Exit criteria**

- Shared links show their data at every load, also when a part of the link is no longer valid.
- A country without contact line data reads "data missing", not "0 % electrified", and the
  kilometres of a requirements table match the declared lengths.
- A vehicle profile from ERATV or Turtle is never less strict than its source, and a track that
  asks for no train protection refuses no vehicle for it.
- Showing only what is valid today (#272, already on `main`) works in every view.

If one of #273, #278, #285 or #287's Explore button still waits on another project when the rest is
done, 2.5.0 ships without it.

## Next: 2.6.0, clear for a first visit and for reuse

**Goal:** someone who opens Atlas for the first time finds a station or line, understands the values,
and can reuse the data without asking.

| | Issues |
|---|---|
| Values people can read: units, names, codes | #280, #281, #282, #286, #297 |
| Finding things | #283, #293, #298 |
| Reuse: exports, licence, GIS, docs | #284, #289, #290, #294, #295 |
| Accessibility | #291, #292 |
| Map colours and routes across borders | #277, #279 |
| Safe updates from ERA | #251 |

**Exit criteria**

- The searches of #298 and #283 find the station or line, or say why not.
- Every number in the details and exports has a unit, and column names in an export are unique.
- The documented way into QGIS works as written, and an export says how to cite it.
- An automated accessibility check finds no serious problem on the main screens.

## Later

Not scheduled, no order yet.

- **The remaining TSI OPE Appendix D1 checks** in the vehicle check: #162 with #213, #215, #216 and
  #217, and #166.
- **Macro and meso levels** of the network: #67, parked until it is thought through.
- **Small improvements**: #296, #299, #300, #304.
- **New directions**, each needing an issue and Mathias's go first: what changed between two versions
  of a dataset, completeness per infrastructure manager, comparing PROD with UAT, and own data on top
  of RINF.
