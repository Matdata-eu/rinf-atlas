# 0005: "Not given in RINF" is a filter value, and a manager's datasets bound it

**Status:** Accepted (2026-12-26), for #352.

## Context

Most infrastructure managers do not name themselves on their operational points: 58,815 of 63,800 on PROD
have no `era:infrastructureManager`. The filter then shows 0 points for Infrabel. Atlas must not fill the
gap in (roadmap, principle 2), and nothing in RINF says whose such a point is. The dataset it is in is
the only lead.

TripleTrail can already combine the parts. Infrabel, valid today, on all of PROD:

| Request | Operational points | Sections | Running tracks |
|---|--:|--:|--:|
| manager = Infrabel | 0 | 1,694 | 6,000 |
| … or no manager given | 49,215 | 1,694 | 6,000 |
| … or no manager given, in Infrabel's dataset | 1,323 | 1,694 | 5,999 |

## Decision

- **"Not given in RINF"** is a value of a terms filter, with its count. In the query state and the link it
  is `__nodata__`, the word `colh` already uses, and it becomes TripleTrail's `{key}.missing=true`.
  Beside other values it means "one of these, or none given". It works for every terms facet; the panel
  offers it for the infrastructure manager first.
- **A manager's datasets** are those that hold at least 10 % of the elements that name the manager. The
  api derives them from the data and gives them in `/api/manager-datasets`, which the app asks for when a
  manager is chosen: in `/api/meta` a slow answer after a start would hold up the whole app. The bound leaves out datasets that name
  another manager on a few border elements, and keeps both datasets of a manager that is in two.
- With a manager chosen, the panel says: "1,323 operational points in this manager's dataset have no
  infrastructure manager in RINF", with a button **Include them**. The button adds `__nodata__` to the
  filter and sets the dataset filter (`ds`). Both show as ordinary filters and can be removed.
- Nothing is relabelled: details and results keep saying that the manager is not given.

## Consequences

- No new link parameter and no new data. An old link means what it meant.
- With the points included, the few elements that name the manager in another dataset are left out (one
  running track for Infrabel), because the dataset filter applies to everything.
- A dataset shared by several managers (SBB's and the Schweizerische Trassenvergabestelle's) gives all
  its points without a manager. The sentence therefore speaks of the dataset, not of the manager's points.

## Alternatives

- **The provider as the manager**, marked as such: the PM ruled it out, and it is wrong for shared datasets.
- **A derived facet written by the worker**: exact, but some 60,000 triples and a second manager
  property that has to be explained everywhere it appears.
