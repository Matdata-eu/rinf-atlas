# 0011: A section takes the lowest value of a property that is itself a lowest value

**Status:** Accepted (2026-12-31), for #449.

## Context

Zoomed out, a section of line has the colour of its tracks' highest number. TripleTrail does that
(`tts:rollsUpTo`) and has no setting for the lowest. For the minimum curve radius it hides what a reader looks
for: 1,851 sections on PROD have a track with a curve of 300 m or less and the colour of a wider one.

The word "minimum" doesn't decide it. The minimum wheel diameter is a demand on the train, so its highest
value is the strictest.

A radius of 0 says nothing: the shared vehicle rules list it as an unknown value. 787 sections have tracks
with 0 and tracks with a real radius. Just taking the lowest would show them as the tightest curves of all.

## Decision

- **The rule**: a property that is the lowest value found along a track takes the lowest of the tracks. All
  others keep the highest. Today that makes two: `minimumHorizontalRadius` and
  `contactLineSystem.minimumContactWireHeight`.
- **The shapes say it**, on the facet of the tracks: `atlas:rollUp "lowest"`. Without it, the highest counts.
- **`atlas:unknownValue`**, which the vehicle rules already have, may be on such a facet too. The section
  leaves these values out. With nothing else on its tracks it has no value: "No data".
- **Atlas installs a computed facet** (`tts:select`) with the same key on the section's shape, for the map
  only. TripleTrail rolls up only what the parent lacks, so this one is used in its place. The worker writes
  it from the annotation, as it does the `quality` facet (0010).
- It is not a facet of the section in the api or the filter panel. `/api/meta` says `roll_up: "lowest"` on the
  tracks' facet, so that the legend and the tooltip can name the right end.

This is about the colour only. The vehicle check still judges a section by its best track.

## Consequences

- Links, filters and the legend's counts, which count tracks, stay the same. Sections change colour.
- 991 sections whose tracks only have a radius of 0 turn from the tightest class to "No data". The tracks
  themselves still show 0 as the tightest class: that is #455.
- A track with several values of its own keeps the highest: 7 tracks for the radius, 13 for the wire height.
- Each such property is one more computed facet for TripleTrail to read. Worth it for a few, not for all.

Tried with TripleTrail 0.7.2 on all of PROD's sections and running tracks (71,421 and their links, radii and
speeds, with made-up positions):

| | Highest (now) | Lowest, without 0 |
|---|---|---|
| Sections with a radius | 59,054 | 58,063 |
| Of 300 m or less | 12,215 (991 of them 0) | 13,075 |
| First answer after a restart | 27.9 s | 27.3 s |

## Alternatives

- **A setting in TripleTrail** (`tts:rollsUpTo` with the lowest): tidier, and it would cover a track's own
  values too. But it means waiting for a release, and it would also need a way to leave out 0. When it
  comes, only the worker's part changes.
- **The lowest for every property called "minimum"**: wrong for the wheel diameter.
- **Lowest and highest both, as a choice in the legend**: more to understand, for a question that has one
  sensible answer per property.
- **The worker writing the value as triples** (0008): a copy to keep up to date with every load.
