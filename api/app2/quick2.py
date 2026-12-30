"""Quick export for 2.0 (GET /api/export): the facet columns of every feature matching the query
state, as CSV (streamed) or XLSX (one sheet per class), as 1.x (api/app/export.py writes both).

1.x read the stored facet values from PostGIS. Here:
- the features come from TripleTrail's `/tiles/features` (the map's own selection), class by class;
- facets with a SHACL path are read over SPARQL per batch of 500 features (one query per batch,
  a UNION per facet; record facets one query each, as the vehicle check reads them);
- facets TripleTrail computes (`tts:select`: the views' checks, data quality) have no path: their
  values come from `/tiles/features` filtered on each value, with the labels `/tiles/facets` gives;
- the geometry is a point on the feature (longitude, latitude); full exports carry the whole of it.
"""
from __future__ import annotations

import base64
import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
from app import export as xp
from app.query import QueryState
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from . import main as m
from . import profile2 as p2
from .compat2 import _typed
from .exports2 import selection

router = APIRouter()
BATCH = 500
# Values of computed facets as 1.x stored them (the data quality facet has names), with
# their labels (worker/atlas/quality.py TERM_LABELS).
QA_IN = {"violation": m.SH + "Violation", "warning": m.SH + "Warning", "info": m.SH + "Info",
         "ok": m.ATLAS + "NoIssues", "unchecked": m.ATLAS + "NotChecked"}
FIXED_LABELS = {**{m.CHECK_RESULTS[k]: v for k, v in m.CHECK_LABELS.items()}, QA_IN["violation"]: "Violation",
                QA_IN["warning"]: "Warning", QA_IN["info"]: "Info", QA_IN["ok"]: "No issues found",
                QA_IN["unchecked"]: "Not checked"}
# In place of "No issues found" when the dataset's report leaves results out (rinf-atlas#423).
LEFT_OUT = m.ATLAS + "ResultsLeftOut"
FIXED_LABELS[LEFT_OUT] = "Not known: the report leaves results out"
FACET_KINDS = ("terms", "range", "boolean", "link", "text", "record")


def _get(env: str, path: str, params: list) -> dict:
    try:
        r = m._http.get(f"{m.tt(env)}/{path}", params=params)
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"TripleTrail: {e}")
    return r.json()


def _pages(env: str, params: list[tuple[str, str]]) -> Iterator[tuple[str, list[dict]]]:
    """(class, features) per page of 500, class by class."""
    colls = [v for k, v in params if k == "collection"]
    rest = [(k, v) for k, v in params if k != "collection"]
    for coll in colls:
        offset = 0
        while True:
            j = _get(env, "tiles/features", [("collection", coll), *rest, ("limit", str(BATCH)), ("offset", str(offset))])
            feats = j.get("features") or []
            if feats:
                yield coll, feats
            offset += len(feats)
            if not feats or offset >= int(j.get("total") or 0):
                break


def _facets_of(d: dict, coll: str, keys: set[str]) -> list[dict]:
    """The facet definitions of one class among these keys, the class's own before shared ones."""
    out, seen = [], set()
    for scope in (coll, "*"):
        for f in d["facets"]:
            if f["class"] == scope and f["key"] in keys and f["key"] not in seen and f["kind"] in FACET_KINDS:
                seen.add(f["key"])
                out.append(f)
    return out


def _path_values(env: str, facets: list[dict], iris: list[str]) -> dict[str, dict[str, list]]:
    """{IRI: {key: [values]}} of the facets that have a SHACL path, for one batch."""
    out: dict[str, dict[str, list]] = {}
    vals = "VALUES ?f { " + " ".join(f"<{i}>" for i in iris) + " }"

    def add(iri: str, key: str, v) -> None:
        cur = out.setdefault(iri, {}).setdefault(key, [])
        if v not in cur:
            cur.append(v)

    plain = [f for f in facets if f.get("path") and f["kind"] != "record"]
    for i in range(0, len(plain), 40):
        part = plain[i:i + 40]
        union = " UNION ".join(f"{{ BIND({m.lit(f['key'])} AS ?k) ?f {f['path']} ?v }}" for f in part)
        kinds = {f["key"]: f["kind"] for f in part}
        for r in m.select_rows(env, f"SELECT DISTINCT ?f ?k ?v WHERE {{ {vals} {union} }}"):
            if "f" in r and "k" in r and "v" in r:
                v = _typed(r["v"], kinds[r["k"]["value"]])
                if v is not None:
                    add(r["f"]["value"], r["k"]["value"], v)
    for f in facets:
        fields = f.get("fields") or []
        if f["kind"] != "record" or not f.get("path") or not fields:
            continue
        opt = " ".join(f"OPTIONAL {{ ?n {x['path']} ?x{i} }}" for i, x in enumerate(fields))
        recs: dict[tuple[str, str], dict] = {}
        for r in m.select_rows(env, f"SELECT ?f ?n {' '.join(f'?x{i}' for i in range(len(fields)))} WHERE {{ "
                                    f"{vals} ?f {f['path']} ?n . {opt} }}"):
            if "f" not in r or "n" not in r:
                continue
            rec = recs.setdefault((r["f"]["value"], r["n"]["value"]), {})
            for i, x in enumerate(fields):
                b = r.get(f"x{i}")
                v = _typed(b, x["kind"]) if b else None
                if v is not None and x["name"] not in rec:
                    rec[x["name"]] = v
        for (iri, _), rec in sorted(recs.items()):
            if rec:
                add(iri, f["key"], rec)
    return out


def _computed(env: str, params: list[tuple[str, str]], keys: set[str]) -> tuple[dict[tuple[str, str], dict[str, list]], dict[str, str]]:
    """{(class, IRI): {key: [values]}} of the facets TripleTrail computes, and their values' labels."""
    out: dict[tuple[str, str], dict[str, list]] = {}
    labels: dict[str, str] = dict(FIXED_LABELS)
    if not keys:
        return out, labels
    r = _get(env, "tiles/facets", params)
    todo: dict[tuple[str, str], set[str]] = {}
    for c in r.get("collections", []):
        for f in c.get("facets", []):
            if f["key"] in keys:
                for v in f.get("values", []):
                    todo.setdefault((c["collection"], f["key"]), set()).add(v["value"])
                    if v.get("label") and f["key"] != "quality":
                        labels.setdefault(v["value"], v["label"])
    rest = [(k, v) for k, v in params if k != "collection"]
    for (coll, key), values in todo.items():
        # The state's own filter on this facet goes: TripleTrail reads several values of one key
        # as alternatives (and a bare key with a scoped one as both), so keeping it would give a
        # feature values it does not have, or ask for none. Features outside the selection that
        # this brings back are not looked up.
        own = (key, f"{coll}.{key}")
        others = [(k, v) for k, v in rest if k not in own]
        # A feature has one quality (its worst finding), so a selection filtered on quality only
        # holds the filtered values: asking the others would page the whole class for nothing.
        wanted = {v for k, v in rest if k in own}
        if key == "quality" and wanted:
            values = values & wanted
        for val in sorted(values):
            for _, feats in _pages(env, [("collection", coll), *others, (f"{coll}.{key}", val)]):
                for x in feats:
                    out.setdefault((coll, x["iri"]), {}).setdefault(key, []).append(
                        QA_IN.get(val, val) if key == "quality" else val)
    return out, labels


def decode_state(s: str) -> QueryState:
    """The query state as the web sends it: base64url JSON."""
    try:
        return QueryState(**json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))))
    except Exception as e:  # noqa: BLE001 - any malformed state is the client's
        raise HTTPException(400, f"bad state: {e}")


def _graphs(env: str, iris: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    q = f"SELECT DISTINCT ?f ?g WHERE {{ VALUES ?f {{ {' '.join(f'<{i}>' for i in iris)} }} GRAPH ?g {{ ?f a ?c }} }}"
    for r in m.select(env, q):
        found.setdefault(r["f"]["value"], r["g"]["value"])
    return found


@router.get("/api/export", tags=["Exports"])
def export(state: str, format: str = Query("csv", pattern="^(csv|xlsx)$"),
           values: str = Query("label", pattern="^(label|iri)$"), view: str | None = None):
    """Quick export: every feature matching the query state (classes, facets, datasets, search,
    bbox) with its facet columns, as CSV (one table, streamed) or XLSX (one sheet per class).
    `view` (a view key): the columns are that view's parameters and checks only. Resolved
    exports with every RINF property are jobs: POST /api/exports."""
    st = decode_state(state)
    m._env(st.env)
    d = m.defs(st.env)
    only = None
    if view:
        v = next((x for x in d["views"] if x["key"] == view), None)
        if v is None:
            raise HTTPException(404, f"unknown view {view!r}")
        only = list(v["params"]) + ([v["summary_key"]] if v.get("summary_key") else []) + [c["key"] for c in v["checks"]]
    params = selection(st, d)
    order = [c["class"] for c in d["classes"]]
    classes = [c for c in order if ("collection", c) in params]
    class_labels = {c["class"]: c["label"] for c in d["classes"]}
    cols_for = {c: xp.columns_for([c], d, only) for c in classes}
    keys = {c.key for cs in cols_for.values() for c in cs if c.facet}
    computed = {f["key"] for f in d["facets"] if f["key"] in keys and not f.get("path")}
    calc, calc_labels = _computed(st.env, params, computed)
    datasets = {x["graph"]: x for x in m.datasets_of(st.env)}
    unsure = {g for g, v in m.incomplete(st.env, list(datasets.values())).items() if v is not False} if "quality" in computed else set()

    def lookup(iris: set[str]) -> dict[str, str]:
        return {**p2.labels(st.env, {i for i in iris if i not in calc_labels}), **calc_labels}

    vals = xp.Values(lookup, m._local, values == "label")

    def batches() -> Iterator[list[dict]]:
        for coll, feats in _pages(st.env, params):
            iris = [x["iri"] for x in feats]
            got = _path_values(st.env, _facets_of(d, coll, keys - computed), iris)
            graphs = _graphs(st.env, iris)
            rows = []
            for x in feats:
                ds = datasets.get(graphs.get(x["iri"]) or "", {})
                found = calc.get((coll, x["iri"]), {})
                if found.get("quality") == [QA_IN["ok"]] and graphs.get(x["iri"]) in unsure:
                    found = {**found, "quality": [LEFT_OUT]}
                rows.append({"iri": x["iri"], "label": x.get("label"), "class": coll,
                             "facets": {**got.get(x["iri"], {}), **found},
                             "dataset": ds.get("title") or graphs.get(x["iri"]), "provider": ds.get("provider"),
                             "lon": x.get("lon"), "lat": x.get("lat")})
            yield rows

    stamp = datetime.now(UTC)
    name = f"rinf-atlas-{st.env}-{stamp:%Y%m%d-%H%M}"
    if format == "csv":
        cols = xp.columns_for(classes, d, only)
        return StreamingResponse(xp.stream_csv(batches(), cols, vals, class_labels), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
    filters = {k: v.model_dump() if hasattr(v, "model_dump") else v for k, v in st.filters.items()}
    info = [("RINF Atlas export", ""), ("Environment", st.env), ("Exported (UTC)", stamp.strftime("%Y-%m-%d %H:%M")),
            ("Classes", ", ".join(class_labels.get(c, c) for c in classes) or "(none)"),
            ("Filters", json.dumps(filters, ensure_ascii=False) if filters else "(none)")]
    if st.q:
        info.append(("Search", st.q))
    if st.graphs:
        info.append(("Datasets", "; ".join(st.graphs)))
    if st.bbox:
        info.append(("Map view [w,s,e,n]", ", ".join(f"{x:.5f}" for x in st.bbox)))
    if view:
        info.append(("View (columns)", view))
    path = xp.write_xlsx(batches(), lambda c: cols_for.get(c) or xp.columns_for([c], d, only), vals,
                         class_labels, info)
    return FileResponse(path, filename=f"{name}.xlsx", background=BackgroundTask(os.unlink, path),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
