# 0013: A route uses the same station of the edition that is valid

**Status:** Accepted (2027-01-01), for #462. That the route opens without a click, with one line that says so,
is the PM's choice there.

## Context

DB InfraGO publishes its network per year, and each edition gives every element another address. A route link
holds the addresses of its ends, and a route uses only what is valid today (#272). So on 1 January every
route link to a German station of the year before stopped working: "no route: Köln Hbf is no longer valid".

On ERA PROD that day, 9,633 operational points are outside what is valid today. 9,521 of them, all of them
German, have exactly one point with the same `era:uopid` in their own dataset that is valid today. The other
112 have none. None has several.

## Decision

- **The same station** is the operational point with the same `era:uopid` **in the same dataset**, when exactly
  one of those is in the chosen scope. Never by name or distance, and never one of several: Atlas then says
  what it says today.
- **`/api/profile` replaces such a point before it looks for the route**: start, end and via points, and only
  those outside the scope. A point in the scope is used as it is, so "Everything" changes nothing.
- **The same rule for every scope.** With "Not valid yet" a station of this year becomes next year's; with "No
  longer valid" one of this year becomes last year's.
- **The answer says it** in `replaced`: `[{iri, label, period, status, by: {iri, label, period}}]`, empty when
  nothing was replaced. The line profile shows it in one line.
- **The link keeps the addresses it was opened with.** Another choice under "Show" then starts from what the
  sender chose, and opening a link adds no step to the history.
- Only for routes. A list of sections shows the sections it names, also when they are no longer valid.

## Consequences

- A new field in the answer; the request and the link format stay the same.
- One small query more, only when a point is outside the scope.
- It works while the old station is still in the dataset. Once the provider removes it, nothing says what its
  address stood for: #468.
- The details of an element that is no longer valid can offer today's by the same rule: #469.

Checked with PROD's sections: the link of #462 gives 135 sections and 568.2 km, where the route of 2026 has 134
and 568.0. A trial of the rule passed the api's tests on TripleTrail 0.7.2.

## Alternatives

- **`era:canonicalURI`**: gives the same 9,521, but 5,556 operational points have none, and every provider's
  points have a UOPID. It fits other classes, which have no UOPID (#469).
- **Across datasets**: 3,640 UOPIDs are in more than one dataset.
- **Writing the new addresses in the link**: lasts one edition longer, but loses the sender's choice, and
  links already sent stay as they are.
- **Offering the route behind a click**: every opened link would start with an error.
- **Taking both editions as one place in the graph**, as for border points (#277): routes
  could then mix the networks of two years.
