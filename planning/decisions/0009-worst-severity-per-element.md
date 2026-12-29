# 0009: The map reads one worst severity per element, not the report

**Status:** Accepted (2026-12-29), for #424.

## Context

The worker copies the results of every stored report into `urn:atlas:quality`, and TripleTrail makes the
`quality` facet from it: the worst severity of each element, else `ok`. A stored report is capped at 10,000
results per rule and 200,000 per dataset, so an element whose results were left out counts as `ok`. That
goes for 16 of the 101 PROD datasets, which hold most of the elements.

Measured on SBB's PROD dataset (0085, 4.4 million triples) on 2026-12-29, with a prototype of this decision:

| | |
|---|---|
| Results found, and kept in the report | 1,372,791 and 171,141 |
| Elements with a result | 158,623 |
| of which the report has no result at all | 88,025 |
| of which it has some, but not the worst severity | 743 |
| of which at least one result is left out | 143,238 |

"Elements" are all resources that ERA's rules look at, also those that Atlas has no class for. The validator's
report lists its results in no fixed order, so which ones are kept, and which elements counted as `ok`,
changes from one check to the next.

The worker reads every result before it applies the caps (`tt_shacl.read_report`), and drops the severity
of those above them.

## Decision

- **One worst severity for every element with a result**, in all datasets, not only a marker for what was
  left out. `urn:atlas:quality` no longer copies the reports. It holds one node per element and dataset, in
  the form TripleTrail reads: `sh:focusNode` and `sh:resultSeverity`. The facet, the map, the counts and the
  quick export are then right without a change to them.
- **The severity comes from the results as they stream past**, before the caps. The validator needs no change.
- A node of an element with results left out also has `atlas:resultsLeftOut` (how many) and `atlas:dataset`
  (the provider's graph), so that the details can say exactly what is missing, per dataset.
- **Each dataset's nodes are a file in the report volume**, beside its results per rule, and the graph is all
  files together. The graph is written only when every checked dataset has its file and their content changed.
  Until then the previous graph stays (0008).
- **A checked dataset without its file is checked again.** That brings every server over once, and repairs a
  lost volume. `TT_CHECK_VERSION` stays as it is: raising it would also repeat the comparison with other
  versions of ERA's shapes, about two hours, for nothing.
- The worker records when the graph last took in all files. For a dataset over the limits that was checked
  after that, the app keeps saying that results may have been left out (#423).

## Consequences

- The reports, their limits and the download stay the same.
- After the upgrade every dataset is checked once more: about 46 minutes of the worker for all of PROD. The
  server answers as usual meanwhile, with slower describe pages, as after a change of ERA's shapes. The
  right severities appear when the pass ends, not per dataset. Say so in the release notes.
- For SBB the graph grows from about 342,000 to about 604,000 triples. For all of PROD it should stay near
  today's 2.8 million, because datasets under the limits go from one node per result to one per element. The
  pull request measures it.
- The text of #423 stays, but shows only between a check and the end of its pass. Otherwise the details give
  the element's worst severity and the number of results that the report leaves out.
- Counts in the filter are per element. Those in the Datasets window stay per result.

## Alternatives

- **Only a marker for what was left out**: smaller for the datasets under the limits, but an element with
  some results kept can still have a wrong severity, and the graph would have two kinds of content.
- **Higher limits**: the reports grow with them, and a large dataset has more than a million results.
- **A summary per element from `tripletrail validate`**: the worker reads the whole report anyway, to count.
- **The severities in the report graph**: they would be in the download.
- **One graph per dataset, all named with `tts:qualityReport`**: TripleTrail can read several, but the facet
  would then look through 101 graphs, and the shapes would change with every new dataset.
- **Checking only the 16 datasets over the limits again**: they take most of the time anyway, and the others
  would need a second way to make their file.
