"""Which elements are not valid today, from `era:validity` (rinf-atlas#272).

Infrastructure managers publish elements with a validity period, and some publish several editions
of their network in one dataset: DB InfraGO's holds all of it once until 2026-12-31 and once from
2027-01-01. The map, counts and checks show what is valid today, so the worker works out which
elements are not and writes that into the environment's dataset, in the graph `urn:atlas:validity`:

    <element> atlas:validity atlas:NotValidYet .     # begins after today
    <element> atlas:validity atlas:NoLongerValid .   # ended before today

An element without this property is valid today, or has no validity period (a quarter of RINF):
what the infrastructure manager says nothing about is never hidden, and neither is anything while
this graph is still empty. The shared facet `validity` (shapes/shared.ttl) reads it, and
`validity.missing=true` keeps what is valid today; the facet index of TripleTrail answers that,
where its `datetime` parameter takes a query per tile and drops the elements without a period.

The graph is worked out again when the day (UTC) or a provider graph changed since the last time.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path

from .state import State
from .tt_store import TripleTrail

log = logging.getLogger(__name__)

GRAPH = "urn:atlas:validity"
KEY = "validity"  # setting of the environment: {"date", "data", "version", "not_yet", "no_longer"} (JSON)
ATLAS = "https://rinf-atlas.matdata.eu/ns#"
PROPERTY = ATLAS + "validity"
NOT_YET = ATLAS + "NotValidYet"
NO_LONGER = ATLAS + "NoLongerValid"
LABELS = {NOT_YET: "Not valid yet", NO_LONGER: "No longer valid"}
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
# Up to this many changes go in one SPARQL update, which TripleTrail's map index follows;
# more are written as a new graph.
MAX_UPDATE = 20_000

PREFIXES = "PREFIX era: <http://data.europa.eu/949/>\nPREFIX time: <http://www.w3.org/2006/time#>\n"


@lru_cache(maxsize=20_000)
def _day(text: str) -> date | None:
    """An xsd:date, with or without a time zone (`2099-12-31-00:00`)."""
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


@lru_cache(maxsize=20_000)
def _instant(text: str) -> datetime | None:
    try:
        t = datetime.fromisoformat(text)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _side(day: str, stamp: str) -> date | datetime | None:
    """One end of a period. Some managers give a date and a date-time (local midnight in UTC, so
    the day before): the date is what they mean."""
    return (_day(day) if day else None) or (_instant(stamp) if stamp else None)


def _after(x: date | datetime | None, now: datetime) -> bool:
    return x is not None and (x > now if isinstance(x, datetime) else x > now.date())


def _before(x: date | datetime | None, now: datetime) -> bool:
    return x is not None and (x < now if isinstance(x, datetime) else x < now.date())


def status(periods: list[tuple[date | datetime | None, date | datetime | None]], now: datetime) -> str | None:
    """NOT_YET or NO_LONGER, or None when one of the (begin, end) periods holds `now`. A missing
    side is open, and an end date covers its day."""
    if any(not _after(b, now) and not _before(e, now) for b, e in periods):
        return None
    return NOT_YET if any(_after(b, now) for b, _ in periods) else NO_LONGER if periods else None


def find(tt: TripleTrail, now: datetime) -> dict[str, str]:
    """{element IRI: NOT_YET | NO_LONGER} of the environment's elements that are not valid now."""
    today = now.date().isoformat()
    stamp = "(time:inXSDDate|time:inXSDDateTimeStamp)"
    # ISO dates compare as text, so only the periods that can matter are read, and judged here.
    q = f"""{PREFIXES}SELECT ?f ?v ?bd ?bt ?ed ?et WHERE {{
  {{ SELECT DISTINCT ?f WHERE {{
      {{ ?f era:validity/time:hasBeginning/{stamp} ?x FILTER(STR(?x) > "{today}") }}
      UNION {{ ?f era:validity/time:hasEnd/{stamp} ?x FILTER(STR(?x) < "{today}Z") }} }} }}
  ?f era:validity ?v .
  OPTIONAL {{ ?v time:hasBeginning/time:inXSDDate ?bd }} OPTIONAL {{ ?v time:hasBeginning/time:inXSDDateTimeStamp ?bt }}
  OPTIONAL {{ ?v time:hasEnd/time:inXSDDate ?ed }} OPTIONAL {{ ?v time:hasEnd/time:inXSDDateTimeStamp ?et }}
  FILTER(isIRI(?f)) }}"""
    periods: dict[str, dict[str, tuple]] = defaultdict(dict)
    for f, v, bd, bt, ed, et in tt.select_csv(q):
        periods[f].setdefault(v, (_side(bd, bt), _side(ed, et)))
    found = ((f, status(list(ps.values()), now)) for f, ps in periods.items())
    return {f: s for f, s in found if s}


def _triple(f: str, s: str) -> str:
    return f"<{f}> <{PROPERTY}> <{s}> ."


def write(tt: TripleTrail, found: dict[str, str], tmp_dir: Path) -> int:
    """Make the graph say `found`. Returns how many elements changed."""
    old = {f: s for f, s in tt.select_csv(f"SELECT ?f ?s WHERE {{ GRAPH <{GRAPH}> {{ ?f <{PROPERTY}> ?s }} }}")}
    gone = [(f, s) for f, s in old.items() if found.get(f) != s]
    new = [(f, s) for f, s in found.items() if old.get(f) != s]
    changes = len({f for f, _ in gone} | {f for f, _ in new})
    if not changes:
        return 0
    labels = [f'<{s}> <{RDFS_LABEL}> "{text}"@en .' for s, text in LABELS.items()]
    if len(gone) + len(new) <= MAX_UPDATE:
        parts = []
        if gone:
            parts.append(f"DELETE DATA {{ GRAPH <{GRAPH}> {{ {' '.join(_triple(*x) for x in gone)} }} }}")
        parts.append(f"INSERT DATA {{ GRAPH <{GRAPH}> {{ {' '.join(labels + [_triple(*x) for x in new])} }} }}")
        tt.update(" ;\n".join(parts))
        return changes
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"validity-{uuid.uuid4().hex}.nt"
    try:
        tmp.write_text("\n".join(labels + [_triple(*x) for x in sorted(found.items())]) + "\n", encoding="utf-8")
        tt.put_graph(GRAPH, tmp)
    finally:
        tmp.unlink(missing_ok=True)
    return changes


def refresh(tt: TripleTrail, state: State, env: str, tmp_dir: Path, now: datetime | None = None) -> bool:
    """Work the graph out again when the day or the provider graphs changed. True when it did."""
    now = now or datetime.now(UTC)
    loaded = sorted(f"{g}={r['fingerprint']}" for g, r in state.datasets(env).items()
                    if r["kind"] == "provider" and r["status"] == "loaded")
    data = hashlib.sha256("\n".join(loaded).encode()).hexdigest()[:16]
    last = json.loads(state.setting(env, KEY) or "{}")
    if (last.get("date"), last.get("data")) == (now.date().isoformat(), data):
        return False
    found = find(tt, now)
    changed = write(tt, found, tmp_dir)
    counts = {k: sum(s == v for s in found.values()) for k, v in (("not_yet", NOT_YET), ("no_longer", NO_LONGER))}
    version = hashlib.sha256("\n".join(map(" ".join, sorted(found.items()))).encode()).hexdigest()[:16]
    state.set_setting(env, KEY, json.dumps({"date": now.date().isoformat(), "data": data, "version": version,
                                            **counts}))
    log.info("%s validity on %s: %d elements not valid yet, %d no longer valid (%d changed)", env, now.date(),
             counts["not_yet"], counts["no_longer"], changed)
    return True
