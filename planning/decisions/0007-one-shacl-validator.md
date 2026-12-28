# 0007: TripleTrail is the only SHACL validator

**Status:** Accepted (2026-12-28), for #392.

## Context

Atlas 1.x checked the data with a validator of its own, in Python over its local mirror
(`worker/atlas/shacl.py`). Since November 2026 `tripletrail validate` does the same work: Infrabel's
dataset takes 17 s instead of 368 s, with the same counts ([docs/DESIGN.md](../../docs/DESIGN.md)).

2.0 always uses TripleTrail. The Python validator is still in the repository, about 760 lines that only
tests reach. The setting `quality.engine: builtin` names it, but has no other effect than to validate
every dataset again, with TripleTrail.

## Decision

- `tripletrail validate` is the only validator. The Python one and the setting go.
- Atlas keeps what is about its own use of the results: the limits, the shapes that are left out, the
  report, the counts per rule and the results on the map.
- A constraint that TripleTrail gets wrong is reported there, with a small file that shows it. Until the
  fix, Atlas leaves the shape out by configuration (`exclude_shapes`), and the report says so.

## Consequences

- Without the `tripletrail` command the quality step fails with a clear message, as it does today.
- There is no second validator to compare results with. When TripleTrail or ERA's shapes change, compare
  the counts of the Luxembourg sample, and of one large dataset, with those of the version before.
- The run fingerprint must stay the same when the setting goes, or every server validates all its
  datasets once more (46 minutes for all of PROD).

## Alternatives

- **Keep the Python validator as a fallback**: it is 20 times slower, and nobody would see that its
  results drift from TripleTrail's.
- **Keep it for the tests only**: the tests would then guard code that no user runs.
