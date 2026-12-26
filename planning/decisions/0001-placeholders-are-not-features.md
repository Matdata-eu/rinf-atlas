# 0001: An element that only says "not applicable" is no feature

**Status:** Accepted (2026-12-26), for #276.

## Context

70,703 of the 72,275 `era:HABD` elements on PROD hold only `era:notApplicable` or
`era:notYetAvailable` statements: the provider says there is no detector, or nothing yet. Atlas draws
and counts them all. The other 1,572 say something about a device. In ten other classes (level
crossings, signals, switches, tunnels, sidings, platforms and so on) not one element is like this.

What is on the map is a TripleTrail collection, chosen by `sh:targetClass`. TripleTrail has no other
condition on a collection.

## Decision

The class shape names the properties that show an element exists:

```turtle
atlas:presentWhen era:hotAxleBoxDetectorTSICompliant, era:hotAxleBoxDetectorLocation,
    era:hotAxleBoxDetectorIdentification, era:hotAxleBoxDetectorGeneration,
    era:hotAxleBoxDetectorDirection, era:netReference, gsp:hasGeometry ;
```

- The worker writes `<element> a atlas:Present-{class key}` in the graph `urn:atlas:presence` for each
  element of the class with a value for one of them, next to `urn:atlas:validity` and in the same way.
- In the shapes it installs in TripleTrail, and only there, the worker replaces the class's
  `sh:targetClass` with that marker class. `class_iri` in the compiled shapes stays `era:HABD`.

Counts, tiles, results, search, exports and the OGC API then agree without a filter. A class without
`atlas:presentWhen` works as before.

## Consequences

- A placeholder still opens by its link (`/api/feature` reads the ERA class), without a geometry.
- The marker graph must be written before the shapes are installed. If writing it fails, the previous
  graph stays; without any, the shape keeps its ERA class. Showing too much is better than hiding all.
- `era:HABD` must then be among the classes hidden from TripleTrail's map (`hidden_classes`), and
  `count_features` must leave the placeholders out.
- Between loading a graph and writing the markers, a new detector is missing for a moment.

Tried on all of PROD: 1,572 detectors in the counts, results and OGC API; the markers take 0.3 s.

## Alternatives

- **A filter on every request**, as for the validity: each caller has to add it, and the OGC API and
  other clients of TripleTrail would not.
- **Deleting the type from the local copy**: describe, exports and data quality would no longer show
  what the provider published.
- **A condition on collections in TripleTrail**: possible later. Then only the worker's part goes.
