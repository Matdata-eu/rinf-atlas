# 0010: "No issues found" needs a checked dataset

**Status:** Accepted (2026-12-30), for #428.

## Context

TripleTrail makes the `quality` facet from `urn:atlas:quality` (record 0009): the worst severity of an
element, else `ok`. It doesn't know which datasets were checked. So all elements without a result count as
`ok` when their dataset is too large to check, when its check failed and there is no earlier one, or when it
is new and its first check has not ended. The docs promise the opposite.

On 2026-12-29 all 101 PROD and 52 UAT datasets were checked, so nobody sees it today.

A class whose shape has a facet with the key `quality` keeps that one: TripleTrail then adds none.

## Decision

- **A fifth value, `unchecked` ("Not checked")**, for an element without a result that is in at least one
  dataset that was not checked. A severity found in any dataset goes first. `ok` then means: every dataset
  that holds the element was checked, and nothing was found.
- **The mark is on the dataset, not on its elements**: `<provider graph> a atlas:UncheckedDataset`, in the
  graph `urn:atlas:quality-unchecked` (0008). Normally that graph is empty.
- **Atlas installs its own `quality` facet** on each class shape, in place of `tts:qualityReport`. It is
  TripleTrail's pattern with one more test: whether a graph that holds the element has the mark.
- **Checked means that the dataset's severities are in `urn:atlas:quality`**, not that its record says so. The
  worker keeps the list of those datasets with the setting `quality-elements`.
- **The order of writing makes a mistake fall on "Not checked"**: the mark goes in before a new graph is
  loaded and before severities are taken out, and goes away after the severities are in.
- A dataset that changed, or whose last check failed, keeps the results of the check before, as now. Its
  elements are not "Not checked".

## Consequences

- The filter, the legend, the results and the quick export all show the value, because they read the facet.
  It only appears when there is such a dataset.
- The value is new in the API. Until now the docs said "no value", but the elements got `ok`. Old links work.
- On a new installation everything is "Not checked" until the first pass ends.
- After the upgrade TripleTrail makes its facets again once, as with any change of the shapes. No dataset is
  checked again.
- Setting or clearing a mark makes TripleTrail read the facet again for every element, in the background. Until
  that is done it answers with the previous values.

Tried with TripleTrail 0.7.2 on the PROD data of Luxembourg, Belgium, the Netherlands, Greece and Switzerland
(110,798 elements), with made-up results:

| | |
|---|---|
| Map and facets ready after a restart, with TripleTrail's facet | 45.4 s |
| The same with a mark per dataset, and with a mark per element | 43.9 s, 44.9 s |
| Counts right after marking Switzerland | 21 s |
| A new graph, marked before it was loaded | its elements never counted as `ok` |

## Alternatives

- **No value instead of `unchecked`**, as the docs had it: the legend would say "No data" and the filter would
  need a special case to offer it. A value says the reason everywhere by itself.
- **A mark on every element**: TripleTrail can then follow a small change without reading the whole facet. But
  the worker would have to list the elements after each load, and until then they would count as `ok`.
- **Marking the checked datasets instead**: the safe side when a mark is missing, but every graph that types an
  element would need one, also the vocabularies and Atlas's own.
- **Correcting it in the api**: the map and the counts don't pass through the api (0008).
- **A setting in TripleTrail** that names the graphs a report covers: useful to others too, and it could replace
  our facet later. Not needed for this.
