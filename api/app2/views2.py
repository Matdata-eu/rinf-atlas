"""The views' scorecard for 2.0, from TripleTrail's facet counts (1.x summed `feature.facets` in SQL).

  POST /api/scorecard   per group of a view (e.g. per corridor): how many sections of line (or
                        checked features) meet each requirement check, do not, or have no data

TripleTrail computes the views' requirement checks as facets (`tts:select`, from the shapes'
views), so a scorecard is one `/tiles/facets` call for the whole selection and one per group
value, filtered on it, and one for the features without a group value (no corridor,
`{group}.missing=true`), as 1.x. Kilometres come with the counts (`measure=length`,
TripleTrail 0.3.1, tripletrail#591): the geodesic length of each feature's drawn line.
"""
from __future__ import annotations

import httpx
from app.query import NODATA, QueryState, Range, split_key
from fastapi import APIRouter, HTTPException

from . import main as m
from . import validity2

router = APIRouter()

RESULTS = {m.CHECK_RESULTS[k]: k for k in ("meets", "no_data", "fails")}
QA_OUT = {m.SH + "Violation": "violation", m.SH + "Warning": "warning", m.SH + "Info": "info"}


class ScorecardRequest(QueryState):
    view: str


def tt_params(st: QueryState, classes: list[str], skip: str | None = None) -> list[tuple[str, str]]:
    """TripleTrail's map API parameters for a query state (web/src/tt.ts params())."""
    p = [("collection", c) for c in classes]
    for k, f in st.filters.items():
        scope, key = split_key(k)
        if key == skip:
            continue
        tk = f"{scope}.{key}" if scope else key
        if isinstance(f, Range):
            if f.min is not None:
                p.append((f"{tk}.min", repr(f.min)))
            if f.max is not None:
                p.append((f"{tk}.max", repr(f.max)))
            continue
        for v in f:
            if v == NODATA:
                p.append((f"{tk}.missing", "true"))
                continue
            v = QA_OUT.get(v, v) if key == "quality" else v
            p.append((tk, "true" if v is True else "false" if v is False else str(v)))
    p += validity2.params(st.validity, m.defs(st.env))
    p += [("graph", g) for g in st.graphs]
    if st.q:
        p.append(("q", st.q))
    if st.bbox:
        p.append(("bbox", ",".join(repr(x) for x in st.bbox)))
    return p + [("measure", "length")]


def tt_facets(env: str, params: list[tuple[str, str]]) -> dict:
    try:
        r = m._http.get(f"{m.tt(env)}/tiles/facets", params=params)
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"TripleTrail: {e}")
    d = r.json()
    for c in d.get("collections", []):
        if c.get("counted") is False:  # no answer for the whole class, not an empty one
            raise HTTPException(502, f"TripleTrail could not count {c['collection']}: {c.get('error')}")
    return d


def _km(x: dict) -> float | None:
    v = x.get("km")
    return round(float(v), 3) if isinstance(v, (int, float)) else None


def _add(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else round(a + b, 3)


def errors(r: dict, keys: list[str]) -> dict[str, str]:
    """{key: why} for the checks that TripleTrail could not compute, such as one past its time limit.
    It answers them without values, which is not the same as a check that applies to nothing."""
    return {f["key"]: str(f["error"]) for c in r.get("collections", []) for f in c.get("facets", [])
            if f["key"] in keys and f.get("error")}


def cells(r: dict, keys: list[str]) -> tuple[dict, int, float | None]:
    """{key: {result: {count, km}}}, the features counted and their km, over the response's collections.
    The counts and km of a check that could not be computed are None."""
    out = {k: {res: {"count": 0, "km": 0.0} for res in (*m.CHECK_RESULTS, "not_applicable")} for k in keys}
    total, total_km = 0, 0.0
    for c in r.get("collections", []):
        n, n_km = int(c.get("features") or 0), _km(c)
        total, total_km = total + n, _add(total_km, n_km)
        facets = {f["key"]: f for f in c.get("facets", [])}
        for k in keys:
            seen, seen_km = 0, 0.0
            for v in (facets.get(k) or {}).get("values", []):
                res = RESULTS.get(v["value"])
                if res is None:
                    continue
                cell = out[k][res]
                cell["count"] += v["count"]
                cell["km"] = _add(cell["km"], _km(v))
                seen, seen_km = seen + v["count"], _add(seen_km, _km(v))
            na = out[k]["not_applicable"]
            na["count"] += n - seen
            na["km"] = _add(na["km"], None if n_km is None or seen_km is None else max(n_km - seen_km, 0.0))
    if total_km is None:  # TripleTrail gives no lengths (tripletrail#591): no km at all
        for k in keys:
            for cell in out[k].values():
                cell["km"] = None
    for k in errors(r, keys):
        out[k] = {res: {"count": None, "km": None} for res in out[k]}
    return out, total, total_km


def _row(r: dict, keys: list[str]) -> dict:
    checks, n, km = cells(r, keys)
    return {"count": n, "km": km, "checks": checks, "errors": errors(r, keys)}


@router.post("/api/scorecard")
def scorecard(req: ScorecardRequest):
    """A view's requirement checks per group (e.g. per corridor), for the query state without
    its filter on the group facet, as 1.x."""
    m._env(req.env)
    d = m.defs(req.env)
    v = next((x for x in d["views"] if x["key"] == req.view), None)
    if v is None:
        raise HTTPException(404, f"unknown view {req.view!r}")
    if not v.get("checks"):
        raise HTTPException(404, f"view {req.view!r} has no requirement checks")
    keys = ([v["summary_key"]] if v.get("summary_key") else []) + [c["key"] for c in v["checks"]]
    classes = [v["section_class"]] if v.get("section_class") else list(v["check_classes"])
    group = v.get("group_by")
    base = tt_params(req, classes, skip=group)
    top = tt_facets(req.env, base)
    out = []
    if group:
        values: dict[str, str | None] = {}
        for c in top.get("collections", []):
            for f in c.get("facets", []):
                if f["key"] == group:
                    if f.get("error"):
                        raise HTTPException(502, f"TripleTrail could not list {group}: {f['error']}")
                    for x in f.get("values", []):
                        values.setdefault(x["value"], x.get("label"))
        for val, label in values.items():
            r = tt_facets(req.env, base + [(group, val)])
            out.append({"value": val, "label": label or m._local(val), **_row(r, keys)})
        none = _row(tt_facets(req.env, base + [(f"{group}.missing", "true")]), keys)
        if none["count"]:
            out.append({"value": None, "label": None, **none})
    out.sort(key=lambda g: (g["value"] is None, -(g["km"] if g["km"] is not None else g["count"]), str(g["label"])))
    return {"view": v["key"], "group_by": group, "classes": classes, "keys": keys, "groups": out,
            "total": _row(top, keys)}
