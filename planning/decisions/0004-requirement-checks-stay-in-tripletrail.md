# 0004: The requirement checks stay computed in TripleTrail

**Status:** Accepted (2026-12-26), for #315.

## Context

`tent.all`, the summary of the TEN-T checks per section of line, takes 5.4 to 8.4 s as a query on all of
PROD (4 cores), and TripleTrail stops a computed facet after 10 s. That query only runs while
TripleTrail makes its indexes (156 to 382 s after a change of data or shapes here). Once they are ready the whole facet
answer, summary included, takes about 0.5 s.

In TripleTrail 0.7.1 a summary that timed out in that window stays failed after the indexes are ready.
I reproduced this. TripleTrail has fixed it (tripletrail#2193), not yet in a release.

A version of the query that evaluates each track's checks once instead of three times gives the same
results and is hardly faster: 5.1 to 8.4 s. The time goes into the checks themselves.

## Decision

- The checks stay computed facets in TripleTrail. The worker does not store their results.
- Atlas moves to the first TripleTrail release with tripletrail#2193.
- While a check has no result, the app says so (#350) and asks again by itself, so the colours
  appear when the indexes are ready.

## Consequences

- For some minutes after a change of data or shapes the corridors view can say that its summary is not
  ready. It no longer stays that way.
- "At most half the limit, also right after a change" is dropped as a criterion: the rewrite
  I tried does not reach it.

**Reopen this** when the summary is missing with the indexes ready, or when that window grows past ten
minutes on the public server.

## Alternatives

- **Results stored by the worker**, as 1.x did: by estimate about a million triples to write again
  after each change of data, and each write makes TripleTrail's indexes start over.
- **A longer limit in TripleTrail**: the map would wait longer for every facet, to win a few minutes.
