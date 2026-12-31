# 0012: A number that means "unknown" is no value on the map

**Status:** Accepted (2026-12-31), for #455. Colour and filter giving the same answer is the PM's choice there.

## Context

4,755 running tracks, 4 tracks and 149 sidings on PROD have a minimum curve radius of 0 m, and no other
value. It says nothing about the track, and the vehicle check treats it as unknown. The map draws it as the
tightest class: 4,755 of the 6,834 running tracks of up to 150 m.

The details, the exports and the OGC API must keep what the provider published.

## Decision

- **`atlas:unknownValue` on a range facet** (0011) goes for the element itself too: on the map such a value
  is no value. The colour is "No data", a range filter leaves the element out, and "Not given in RINF" finds
  it.
- **The worker splits the property in the installed shapes**, for each class with the annotation:
  - the property as it is, hidden from the map and without its `tts:key`. The OGC API takes the name from the
    path, which is the same;
  - a computed facet (`tts:select`) with the key, for the map only, that leaves the value out.
- **A section gets its own computed facet also when only `atlas:unknownValue` is given**, then with the
  highest value. TripleTrail does not roll up a computed facet, so the section would lose its colour.
- **The filter panel offers "Not given in RINF"**, with its count, below the minimum and maximum of such a
  property, and says: "0 m means unknown in RINF, and counts as not given." The details show the 0. The
  choice and a range exclude each other: setting one clears the other. In the link it is `__nodata__` (0005),
  which already works for a range.
- **The OGC link in "Open in GIS" says it in its filter**, as the OGC API keeps the 0: a range adds
  `AND … <> 0`, and "Not given in RINF" is `(… IS NULL OR … = 0)`.
- Only the radius gets the annotation now. In other properties 0 can be a real value.

## Consequences

- `/api/meta` gets `unknown_values` on such a facet. Links keep working; a range that starts at 0 finds fewer
  elements, which is the point.
- Exports select with the map's filters and read the values from the data, so they need no change.

Tried with TripleTrail 0.7.2 on all of PROD's running tracks and sidings, with made-up positions:

| | Now | With this |
|---|---|---|
| Running tracks up to 150 m, colour and filter | 6,834 | 2,079 |
| Running tracks without a value | 11,976 | 16,731 |
| Sidings up to 150 m | 2,041 | 1,892 |
| Map ready after a restart | 16.0 s | 16.0 s |

The OGC API still gave the 0.

## Alternatives

- **"Not given in RINF" for every range**: useful, but each one offered costs a count of its own at every
  change of the selection. It can follow when somebody asks for it.
- **One property with `tts:select`**: the OGC API then loses the property. Tried.
- **Two properties with the same `tts:key`**: TripleTrail refuses the shapes. Tried.
- **Deleting the zeros from the local copy**: details and exports would no longer show what was published.
- **A class "0 m" in the legend**: honest, but a range filter would still find these tracks as tight curves.
