# 0006: The facet shapes say which property identifies an element

**Status:** Accepted (2026-12-26), for #282.

## Context

The codes that identify an element in RINF (UOPID, track ID and so on) are `text` facets, used for search
only, and `/api/feature` leaves those out. No rule on the existing shapes picks them: some text facets
are names, and comparing with the title drops exactly the platform and tunnel IDs.

## Decision

A new annotation on a property shape, `atlas:identifier true`:

- on `era:uopid`, `era:trackId`, `era:sidingId`, `era:platformId`, `era:tunnelIdentification` and
  `era:primaryLocationCode`;
- not on `radioNetworkId` or `referenceBorderPoint.borderPointId`: they identify something else than the
  element itself.

It says nothing about search or filters: `atlas:kind` stays `text`. `/api/feature` returns the marked
properties in a new field `identifiers` (`[{key, label, values}]`, in `sh:order`), apart from `facets`, so
clients that list `facets` see no change. The Properties tab shows them first, each value with a copy
button. An identifier is shown when it equals the title too: the user has to see that it is the code.

## Consequences

- An instance with its own shapes marks its own identifiers without code.
- `tripletrail shapes import-atlas` does not know the term and leaves it out, which changes nothing.

## Alternatives

- **`dash:propertyRole dash:IDRole`**: the standard term, and TripleTrail reads DASH roles on describe pages.
  Every other annotation in `shapes/` is `atlas:`, and one meaning in two vocabularies is harder to edit.
- **A new `atlas:kind "identifier"`**: search, the exports and TripleTrail's import all depend on `text`.
- **A list in the web code**: against "configured, not coded".
