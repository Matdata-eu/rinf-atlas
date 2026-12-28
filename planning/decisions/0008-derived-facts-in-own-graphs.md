# 0008: What Atlas derives goes into graphs of its own

**Status:** Accepted (2026-12-28). It records how #272, #276, #280 and #286 were built, and is the rule for
what comes next.

## Context

Counts, tiles, results, exports and the OGC API all come from TripleTrail. A fact that Atlas works out
itself, such as "not valid today", is in all of them only when TripleTrail has it. The worker therefore
writes such facts next to ERA's data. In one week that became a habit, with two kinds of names and one
exception, and no page that says which to use.

| Graph | Holds |
|---|---|
| `urn:atlas:validity` | elements that are not valid today, and why (#272) |
| `urn:atlas:presence` | elements that exist, where the provider also lists absent ones (#276, record 0001) |
| `urn:atlas:quality`, `urn:atlas:quality:{graph}` | the data quality results |
| `https://rinf-atlas.matdata.eu/graph/organisation-names` | names of the infrastructure managers (#239) |
| `https://rinf-atlas.matdata.eu/graph/code-names` | names of codes that no graph names (#280) |

## Decision

- A derived fact goes into a graph of its own, never into a provider's graph. The worker can write it
  again at any time, from ERA's data and, for the managers' names, ERA's organisation code register.
- **`urn:atlas:…`** is for what Atlas says *about* the data. The element details and the Describe tab
  leave these graphs out. TripleTrail's own describe pages ("Full describe") show them, so what is in
  them needs an English label.
- **`https://rinf-atlas.matdata.eu/graph/…`** is for names that a reader should see everywhere, describe
  included.
- Write the exceptions, not the rule, when they are the smaller part: `validity` marks what is *not*
  valid today. Where the mark is missing, the element is shown.
- When a step fails, the previous graph stays. Showing too much is better than hiding data.
- Write a graph only when it changed: each write makes TripleTrail count its facets again, which takes
  minutes on all of PROD.

**The one exception:** a provider's names for what ERA's vocabularies or its organisation code register
name (a country, a code, an infrastructure manager) are deleted from the local copy, because TripleTrail
shows one label per IRI, whichever graph it comes from (#239, #286). For the infrastructure managers this
goes for every other graph, ERA's own included, also when the register does not know the code. Only labels
go, and never those of a provider's own elements.

## Consequences

- A SPARQL query over the union of all graphs sees these graphs too. A query about ERA's data alone
  leaves out what starts with `urn:atlas:`.
- "Valid today" is as fresh as the worker's last pass. Another date than today would need another way:
  TripleTrail's `datetime` parameter was not used, as it drops the elements without a period and runs a
  query per tile.
- The local copy of a provider's graph can have fewer labels than ERA's.

## Alternatives

- **A condition on every request**: each caller would have to add it, and the OGC API and other clients
  of TripleTrail would not.
- **Changing the provider's graph**: describe, exports and data quality would no longer show what was
  published.
- **Computing in the api**: right for one feature or one check (the vehicle check does it), but the map
  and the counts do not pass through the api.
