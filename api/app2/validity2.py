"""What is valid today (rinf-atlas#272): the scope every selection has, and its reading.

The worker writes which elements are not valid today into the environment's dataset
(worker/atlas/validity.py): `atlas:validity` is atlas:NotValidYet or atlas:NoLongerValid, and an
element without it is valid today or has no validity period. A query state, a line profile and a
vehicle check each take a scope (`validity`), `today` unless the caller asks for another.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime

from app.query import Validity

from . import main as m

GRAPH = "urn:atlas:validity"
KEY = "validity"  # the facet, and the worker's setting
PROPERTY = m.ATLAS + "validity"
IRI = {"not_yet": m.ATLAS + "NotValidYet", "no_longer": m.ATLAS + "NoLongerValid"}
SCOPE_OF = {v: k for k, v in IRI.items()}
WORDS = {"not_yet": "not valid yet", "no_longer": "no longer valid"}
# RINF's labels end with the period (" (from 2027-01-01)"), as `tts:labelStrip` takes out on the map.
_SUFFIX = re.compile(r"\s*\((?:from (\d{4}-\d\d-\d\d))?\s*(?:until (\d{4}-\d\d-\d\d))?\)\s*$")


def strip_period(label: str) -> str:
    out = _SUFFIX.sub("", label)
    return out or label


def period_in(label: str) -> dict | None:
    """{from, until} of the period that strip_period takes off a label."""
    g = _SUFFIX.search(label)
    return {"from": g[1], "until": g[2]} if g and (g[1] or g[2]) else None


def has_facet(d: dict) -> bool:
    return any(f["key"] == KEY and f["class"] == "*" for f in d.get("facets", []))


def params(scope: Validity, d: dict) -> list[tuple[str, str]]:
    """TripleTrail's map API parameters for a scope (web/src/tt.ts params()); none for `all`, or
    when the installed shapes do not have the facet yet."""
    if scope == "all" or not has_facet(d):
        return []
    return [(f"{KEY}.missing", "true")] if scope == "today" else [(KEY, IRI[scope])]


def info(env: str) -> dict | None:
    """The worker's last pass ({date, not_yet, no_longer, version}); None before the first."""
    raw = m.cached(("validity-info", env), 10, lambda: m.setting(env, KEY))
    return json.loads(raw) if raw else None


def meta(env: str, d: dict) -> dict | None:
    """/api/meta: the day looked at and how many elements are outside it; None when nothing can
    be left out yet (no pass of the worker, or shapes without the facet)."""
    i = info(env) if has_facet(d) else None
    return i and {k: i.get(k) for k in ("date", "not_yet", "no_longer")}


def version(env: str) -> str:
    """Changes when an element's validity did: part of the cache keys of what depends on it."""
    return (info(env) or {}).get("version") or ""


def outside(env: str) -> dict[str, str]:
    """{element IRI: "not_yet" | "no_longer"} of the elements that are not valid today."""
    def load():
        rows = m.select_tsv(env, f"SELECT ?f ?s WHERE {{ GRAPH <{GRAPH}> {{ ?f <{PROPERTY}> ?s }} }}")
        next(rows, None)
        return {r[0][1:-1]: SCOPE_OF[r[1][1:-1]] for r in rows if len(r) > 1 and r[1][1:-1] in SCOPE_OF}
    v = version(env)
    return m.cached(("validity", env, v), 24 * 3600, load) if v else {}


def in_scope(out: dict[str, str], iri: str, scope: Validity) -> bool:
    return scope == "all" or out.get(iri, "today") == scope


def belongs(out: dict[str, str], part: str, whole: str) -> bool:
    """Whether a part counts for what it is part of: an expired track does not count for a section
    that is valid today, and a track without a period counts for any edition of its section."""
    p = out.get(part)
    return p is None or p == out.get(whole)


def _date(day: str | None, stamp: str | None) -> str | None:
    """A date as ISO text; a date-time (local midnight, written in UTC) only without one."""
    try:
        if day:
            return date.fromisoformat(day[:10]).isoformat()
        return datetime.fromisoformat(stamp).isoformat() if stamp else None
    except ValueError:
        return None


def successor(env: str, iri: str) -> dict | None:
    """{iri, label, period} of the element that is valid today for one that is no longer valid
    (rinf-atlas#469): of the same class, with the same era:canonicalURI in the same dataset. DB InfraGO gives
    every element another address each year. None when there is none, or more than one."""
    canonical = "<http://data.europa.eu/949/canonicalURI>"
    rows = m.select(env, f"""SELECT DISTINCT ?y WHERE {{ GRAPH ?g {{ <{iri}> {canonical} ?u ; a ?c . ?y {canonical} ?u ; a ?c }} }}""")
    out = outside(env)
    found = [y for y in (r["y"]["value"] for r in rows) if y != iri and in_scope(out, y, "today")]
    if len(found) != 1:
        return None
    from .profile2 import _name, full_labels  # it imports this module
    return {"iri": found[0], **_name(full_labels(env, set(found)).get(found[0]), found[0])}


def of_feature(env: str, iri: str) -> dict:
    """{status: "today" | "not_yet" | "no_longer", periods: [{from, until}], successor} of one element
    (`successor`: for one that is no longer valid only, else None)."""
    t = "http://www.w3.org/2006/time#"
    opt = " ".join(f"OPTIONAL {{ ?v <{t}{side}>/<{t}{p}> ?{side}{i} }}"
                   for side in ("hasBeginning", "hasEnd") for i, p in enumerate(("inXSDDate", "inXSDDateTimeStamp")))
    rows = m.select(env, f"SELECT * WHERE {{ <{iri}> <http://data.europa.eu/949/validity> ?v . {opt} }}")
    periods: dict[str, dict] = {}
    for r in rows:
        g = {k: b["value"] for k, b in r.items()}
        periods.setdefault(g["v"], {"from": _date(g.get("hasBeginning0"), g.get("hasBeginning1")),
                                    "until": _date(g.get("hasEnd0"), g.get("hasEnd1"))})
    st = m.select(env, f"SELECT ?s WHERE {{ GRAPH <{GRAPH}> {{ <{iri}> <{PROPERTY}> ?s }} }}")
    status = SCOPE_OF.get(st[0]["s"]["value"], "today") if st else "today"
    return {"status": status, "periods": sorted((p for p in periods.values() if p["from"] or p["until"]),
                                                key=lambda p: p["from"] or ""),
            "successor": successor(env, iri) if status == "no_longer" else None}
