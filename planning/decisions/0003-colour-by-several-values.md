# 0003: The map colours a feature by its set of values

**Status:** Accepted (2026-12-26), for #279. Needs an addition in TripleTrail.

## Context

A tile gives a feature with several values of a facet the value `__mixed__`. On PROD 33,651 of 112,464
running tracks with a class B system have several, but only 32 different combinations. The eight most
common ones cover 98 % of them (TPWS/AWS with ZUB 123: 20,360; KVB with Crocodile: 9,171). Gauging is
different: 115,040 of 189,556 tracks have several values in 90 combinations, and the top eight cover 73 %.

## Decision

- TripleTrail gives the values themselves on request: the tile carries the sorted, distinct values of
  the feature in one text, and the facet counts list the most frequent combinations. Its facet index
  already holds the values. Atlas does not build this itself.
- The legend's eight colours go to the most frequent **combinations**, a single value being one of
  them: "KVB + Crocodile". The rest stays "Other combinations".
- Picking one value in the legend's list shows where it is present, alone or with others. The browser
  finds it in the same text, so no new tiles are needed. This is what makes gauging readable.
- A section of line gets the values of its tracks together, so the legend says "found on its tracks"
  and does not claim that each track has them all.

## Consequences

- Old links keep working: `col` is unchanged, and `__mixed__` in `colh` hides "Other combinations".
  The chosen value is new link state, documented in `docs/urls.md`.
- Until TripleTrail has it, only the legend's text changes (#351).

## Alternatives

- **A computed facet per property that joins the values**: every such facet adds a slow query to
  TripleTrail's warm-up, and a copy of data it already has.
- **Combinations written by the worker**: the same copy, as triples, for each multi-valued facet.
- **Only a filter on one value**: exists today, but hides the rest of the network.
