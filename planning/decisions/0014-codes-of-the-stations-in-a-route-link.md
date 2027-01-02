# 0014: A route link also holds the codes of its stations

**Status:** Accepted (2027-01-02), for #468. It adds to the link format and to `/api/profile`; old links and
old versions of Atlas keep working.

## Context

A route link holds the addresses of its ends. Decision 0013 finds the station of another edition through the
old one, so the old one still has to be in the data. DB InfraGO's dataset holds no edition that ended before
2026. Once it drops 2026 too, nothing says what an address of that year stood for.

What ERA PROD says of `era:uopid` on 2 January 2027:

- Each of the 63,800 operational points has exactly one.
- 54,006 UOPIDs are in use on that day, and 53,845 of them (99.7 %) belong to one address. That an
  UOPID is in several datasets (3,640) mostly means that several datasets have the same address.
- The other 161 belong to several addresses. 154 are EU border codes, which each country's manager publishes.
  Only 3 UOPIDs have several addresses within one dataset.
- Of the 126 of those whose positions are known, 125 lie within 1 km of each other. One pair is 3 km apart.
- Of the 9,521 German stations that are in both editions with the same UOPID, 23 changed their name and 6
  moved more than 1 km.

So a UOPID names a place, and the dataset tells the two sides of a border apart. The country would not: the
border codes start with EU.

## Decision

- **A parameter of its own, `lpc`**, next to `lp=route`: for each point its UOPID and its dataset, in the order
  of the route. `lpc=DE000KK,era:graph/0080;DE000MH,era:graph/0080`. A point without a UOPID leaves its place
  empty.
- **The address stays what counts.** The code is used only for an address that is not in the data. A point
  that is there but not valid in the chosen scope follows 0013.
- **Which point has the code:** the one in the scope in the dataset of the link. When that dataset has none in
  the scope, the one in any dataset. Each time only when it is exactly one address, otherwise Atlas chooses
  none and says so.
- **`/api/profile` takes and gives `codes`**, `[{iri, uopid, graph}]`, for start, end and via points. The web app
  puts what it got in the link, and sends what the link holds.
- **The answer says it in `replaced`**, as in 0013, with the new `status` `gone`.
- **The link keeps its addresses and its codes**, also after the route was found through the codes.

## Consequences

- Only links made or opened after this ships are safe. A link without codes can't be repaired once the edition
  is gone, so it should ship before DB InfraGO drops 2026.
- A route link gets about 50 characters longer.
- One small query more per route, for the codes of its points, asked together with the others. The codes of a
  link are looked up only when there is no route and an address is missing.
- With "Everything", a station that is there in two editions has two addresses, and Atlas chooses neither.
- Links to one element (`sel`) and to a list of sections (`lp=sec`) have the same problem. Only operational
  points have a UOPID, so those need another code: #480.

A trial passed the api's tests of the line profile on TripleTrail 0.7.2, and gave the expected answer for a
missing address with a code in its dataset, in another one, in several places and in none.

## Alternatives

- **The UOPID without the dataset:** 161 codes would then find nothing, almost all at borders, where
  international routes are cut.
- **Only the dataset of the link, as in 0013:** a station would be lost when its dataset gets another address,
  for example when a manager is renamed. 0013 has the old station to compare with; here the code is all there
  is, and it names one place.
- **The codes inside `lp=route`:** older versions of Atlas would skip them, but nothing would then tell a code
  from a via point, if links get those later.
- **The code instead of the address:** breaks links in older versions, and loses the edition the sender chose.
- **Keeping a list of old addresses on the server:** repairs old links as well, but it is data that has to be
  kept for ever, is lost with a new installation, and differs between installations.
- **The name or the position of the station in the link:** 0013 rules out guessing by name or distance.
