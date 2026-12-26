# 0002: Atlas pins a tag of the shared vehicle rules and lists what it leaves out

**Status:** Accepted (2026-12-26), for #278.

## Context

The vehicle check rules come from `Matdata-eu/rinf-routing-rules`. Atlas pins a commit from before that
repository existed. Since then the rules treat class B "None" on a track as "asks for none in the cab".
They also gained five rules and many terms that `atlas.shared_rules` does not know.

`gaps()` only looks at the rule and its braking node. It misses terms inside other nodes, such as
`rr:noLimitFor` on a field, `rr:over` on an implied value, and `rr:unknownValue` on a speed selection.

## Decision

1. Atlas pins a **tag** of the rules repository, never `main`. First `v1.2.0`, which has the train
   protection fix.
2. What Atlas does not take is written in one table in `atlas/shared_rules.py`: whole rules, and terms
   per rule, each with its reason and issue. `gaps()` looks in every nested node, by the place of a term
   and not only its name, and a test fails when it finds something that is not in the table.
3. A term may be left out only when the result without it is the same or stricter. If leaving it out
   could turn "not compatible" or "unknown" into "compatible", the whole rule is left out.
4. A track that asks for nothing is a result of its own in the evaluator, next to compatible, unknown,
   conditions and not compatible. For the rules with `rr:trackNoneReason`:

| The track states | Class B rule | Train protection as a whole |
|---|---|---|
| "None" and a real system | compared on the real system | as today |
| only "None", and only ETCS level N, 0 or NTC | not asked | compatible: the track asks for no train protection |
| only "None", and another ETCS level or none stated | not asked | the ETCS rules decide; unknown when the vehicle's ETCS level is not filled in |
| nothing | unknown | as today |

   A "None" of the vehicle is no system: it no longer makes the class B rule compatible everywhere.

   Level NTC with only "None" contradicts itself, as NTC means a national system. The rules choose
   "asks for none" for it on purpose (`docs/rules.md` in `v1.2.0`), and Atlas follows them. No track
   valid today on PROD states both (26 December 2026). If one appears, the question belongs in the
   rules repository.

## Consequences

Measured on all of PROD with a prototype, sections of line valid today. The prototype has every change
that `v1.2.0` makes to the existing rules, but the vehicles only state train protection:

| Vehicle | Green | Yellow | Red |
|---|--:|--:|--:|
| ETCS 1 and 2 with PZB 90 | 18,802 → 20,441 | 33,623 → 33,623 | 7,041 → 5,402 |
| PZB 90 only | 13,881 → 15,520 | 16,275 → 17,039 | 29,310 → 26,907 |
| KVB, no ETCS installed | 7 → 1,646 | 24,495 → 24,838 | 34,964 → 32,982 |
| Class B "None" only | 59,451 → 1,654 | 15 → 17,092 | 0 → 40,720 |

The other changes in `v1.2.0` follow in steps of their own (see the issue), as does `v1.3.0` once it is
tagged.

## Alternatives

- **Change the rule in the overlay only**: two meanings of one rule, which is what sharing them prevents.
- **Map everything in one pull request**: it holds the fix back behind five rules nobody waits for.
- **Pin `main`**: the rules' own README asks not to, and a result could change without a release.
