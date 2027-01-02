"""Line profile and national lines for 2.0, over SPARQL on TripleTrail (1.x read PostGIS).

  GET  /api/lines?env&q     national lines whose id contains q, per dataset
  POST /api/profile         sections of a line, a list of sections, or a route between
                            operational points, in order, with the parameters of their tracks

The answers are 1.x's (web/src/api.ts ProfileResponse). What 1.x kept in `feature.facets`
and `feature_link` is read from the data with the facet paths of the published shapes
(`defs`): a section's ends (opStart / opEnd), its length and line id, the tracks that are part
of it (their class's `geometry_from` rule) and positions (the class's `geometry_path`).
The ordering and the strip cells are 1.x's own code (app/profile.py).
"""
from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from app import profile as pf
from app.query import Validity
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from . import main as m
from . import validity2

router = APIRouter()
log = logging.getLogger("atlas.api2.profile")
# A profile asks TripleTrail a dozen small questions; most do not depend on each other, so they go
# out together: while the data is not in memory each one can take a second.
_pool = ThreadPoolExecutor(max_workers=int(os.environ.get("ATLAS_PROFILE_THREADS", "8")), thread_name_prefix="profile")
# jobs that themselves wait on _pool run here, so that they can never hold every _pool thread
_jobs = ThreadPoolExecutor(max_workers=8, thread_name_prefix="profile-job")


def _together(*fns):
    """The results of fns, run at the same time."""
    futures = [_pool.submit(fn) for fn in fns]
    return [f.result() for f in futures]

SECTION_CLASS = "section-of-line"
TRACK_CLASSES = ["running-track", "track"]
OP_CLASS = "operational-point"
LINE_KEY = "nationalLine.lineId"
LENGTH_KEY = "lengthOfSectionOfLine"
DIRECTION_KEY = "trackDirection"
DEFAULT_PROFILE_PARAMS = [
    "maximumPermittedSpeed", "contactLineSystem.contactLineSystemType", "contactLineSystem.energySupplySystem",
    "wheelSetGauge", "etcs.etcsLevelType", "gaugingProfile", "lineCategory",
]
MAX_PROFILE_SECTIONS = int(os.environ.get("ATLAS_PROFILE_MAX_SECTIONS", "3000"))
CHUNK = 300  # IRIs per VALUES block
PREFIXES = {
    "era": "http://data.europa.eu/949/", "gsp": "http://www.opengis.net/ont/geosparql#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#", "skos": "http://www.w3.org/2004/02/skos/core#",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
}
PREFIX_SPARQL = "".join(f"PREFIX {p}: <{u}>\n" for p, u in PREFIXES.items())


# ---------- reading facet values over SPARQL ----------
def _facet(d: dict, key: str, classes: list[str]) -> dict | None:
    """The facet `key` of one of `classes` (or of every class), with a path."""
    for f in d["facets"]:
        if f["key"] == key and f.get("path") and (f["class"] in classes or f["class"] == "*"):
            return f
    return None


def _class(d: dict, key: str) -> dict | None:
    return next((c for c in d["classes"] if c["class"] == key), None)


def _chunks(xs: list, n: int = CHUNK):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def _values_block(var: str, iris: list[str]) -> str:
    return f"VALUES ?{var} {{ {' '.join(f'<{m.iri_ok(i)}>' for i in iris)} }}"


def facet_values(env: str, iris: list[str], facets: list[dict]) -> dict[str, dict[str, list]]:
    """{feature IRI: {facet key: [typed values]}} for the given features and facets."""
    out: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    facets = [f for f in facets if f and f.get("path")]
    if not iris or not facets:
        return out
    seen: dict[str, dict] = {}
    for f in facets:
        seen.setdefault(f["key"], f)
    parts = " UNION ".join(f"{{ BIND({m.lit(k)} AS ?k) ?f {f['path']} ?v }}" for k, f in seen.items())
    for chunk in _chunks(list(dict.fromkeys(iris))):
        for r in m.select(env, f"SELECT DISTINCT ?f ?k ?v WHERE {{ {_values_block('f', chunk)} {parts} }}"):
            out[r["f"]["value"]][r["k"]["value"]].append(m._typed(r["v"]))
    return out


def full_labels(env: str, iris: set[str]) -> dict[str, str]:
    """The labels as RINF has them, most with the validity period at the end."""
    iris = {i for i in iris if isinstance(i, str) and i.startswith("http")}
    out: dict[str, str] = {}
    for chunk in _chunks(sorted(iris)):
        q = f"""SELECT ?s ?l WHERE {{ {_values_block('s', chunk)} ?s <{m.RDFS_LABEL}>|<{m.SKOS_PREF}> ?l
  FILTER(lang(?l) = 'en' || lang(?l) = '') }}"""
        for r in m.select(env, q):
            out.setdefault(r["s"]["value"], r["l"]["value"])
    return out


def labels(env: str, iris: set[str]) -> dict[str, str]:
    return {i: validity2.strip_period(x) for i, x in full_labels(env, iris).items()}


def _name(label: str | None, iri: str) -> dict:
    """`label` without its validity period, and the `period` ({from, until} or None)."""
    return {"label": validity2.strip_period(label) if label else m._local(iri),
            "period": validity2.period_in(label or "")}


def _value_label(v, lab: dict[str, str]) -> str:
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, str):
        return lab.get(v, m._local(v) if v.startswith("http") else v)
    return str(v)


# ---------- positions (WKT from the class's geometry_path) ----------
_NUM = r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"


def _coords(text: str) -> list[list[float]]:
    out = []
    for pair in text.split(","):
        nums = re.findall(_NUM, pair)
        if len(nums) >= 2:
            out.append([round(float(nums[0]), 6), round(float(nums[1]), 6)])
    return out


def wkt_geojson(wkt: str) -> dict | None:
    """POINT, LINESTRING and MULTILINESTRING (with or without a CRS IRI first) as GeoJSON."""
    s = re.sub(r"^\s*<[^>]*>\s*", "", wkt).strip()
    head = s.split("(", 1)[0].strip().upper()
    body = s[len(s.split("(", 1)[0]):]
    if head.startswith("POINT"):
        c = _coords(body.strip("() "))
        return {"type": "Point", "coordinates": c[0]} if c else None
    if head.startswith("LINESTRING"):
        c = _coords(body.strip("() "))
        return {"type": "LineString", "coordinates": c} if len(c) > 1 else None
    if head.startswith("MULTILINESTRING"):
        parts = [_coords(p) for p in re.findall(r"\(([^()]*)\)", body)]
        parts = [p for p in parts if len(p) > 1]
        return {"type": "MultiLineString", "coordinates": parts} if parts else None
    return None


def _simplify(pts: list[list[float]], tol: float = 0.00005) -> list[list[float]]:
    """Douglas-Peucker, like 1.x's ST_SimplifyPreserveTopology(geom, 0.00005)."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = pts[a], pts[b]
        dx, dy = x2 - x1, y2 - y1
        norm = math.hypot(dx, dy) or 1e-12
        best, idx = 0.0, -1
        for i in range(a + 1, b):
            d = abs(dy * pts[i][0] - dx * pts[i][1] + x2 * y1 - y2 * x1) / norm
            if d > best:
                best, idx = d, i
        if best > tol and idx > 0:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(pts, keep) if k]


def simplify(g: dict | None) -> dict | None:
    if not g:
        return g
    if g["type"] == "LineString":
        return {**g, "coordinates": _simplify(g["coordinates"])}
    if g["type"] == "MultiLineString":
        return {**g, "coordinates": [_simplify(p) for p in g["coordinates"]]}
    return g


def geo_length_km(g: dict | None) -> float | None:
    if not g:
        return None
    lines = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"] if g["type"] == "MultiLineString" else []
    km = sum(pf.haversine_km(tuple(p), tuple(q)) for line in lines for p, q in zip(line, line[1:]))
    return km or None


def _path(p: str) -> str:
    """A compact path from the shapes (era:a/gsp:b) is valid SPARQL with PREFIX_SPARQL."""
    if not re.fullmatch(r"[\w:/|^<>#.\-() ]+", p):
        raise HTTPException(500, f"unexpected position path {p!r}")
    return p


def positions(env: str, d: dict, cls: str, iris: list[str]) -> dict[str, dict]:
    """{IRI: GeoJSON} from the class's own coordinates (its geometry_path rules, in order)."""
    c = _class(d, cls)
    rules = ((c or {}).get("position_rules") or {}).get("geometry_path") or []
    if not rules or not iris:
        return {}
    alts = " UNION ".join(f"{{ BIND({i} AS ?r) ?f {_path(p)} ?w }}" for i, p in enumerate(rules))
    out: dict[str, tuple[int, dict]] = {}
    for chunk in _chunks(list(dict.fromkeys(iris))):
        for r in m.select(env, f"{PREFIX_SPARQL}SELECT ?f ?r ?w WHERE {{ {_values_block('f', chunk)} {alts} }}"):
            g = wkt_geojson(r["w"]["value"])
            rank = int(r["r"]["value"])
            if g and (r["f"]["value"] not in out or rank < out[r["f"]["value"]][0]):
                out[r["f"]["value"]] = (rank, g)
    return {k: v[1] for k, v in out.items()}


def op_points(env: str, d: dict, iris: set[str]) -> dict[str, dict]:
    """Operational points: {IRI: {iri, id, label, period, lon, lat}} (id: the IRI; 2.0 has no numeric ids)."""
    iris = {i for i in iris if i and not i.startswith("?")}
    pos, lab = _together(lambda: positions(env, d, OP_CLASS, sorted(iris)), lambda: full_labels(env, iris))
    out = {}
    for i in iris:
        g = pos.get(i)
        pt = g["coordinates"] if g and g["type"] == "Point" else None
        out[i] = {"iri": i, "id": i, **_name(lab.get(i), i), "lon": pt[0] if pt else None, "lat": pt[1] if pt else None}
    return out


# ---------- sections ----------
def _section_facets(d: dict) -> list[dict]:
    return [_facet(d, k, [SECTION_CLASS]) for k in ("opStart", "opEnd", LENGTH_KEY, LINE_KEY)]


def _first(vals: dict, k: str):
    v = vals.get(k) or []
    return v[0] if v else None


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def sections(env: str, d: dict, iris: list[str], extra: list[dict] = ()) -> dict[str, dict]:
    """{IRI: {iri, label, period, graph_iri, a, b, len, geometry, facets}} for sections of line (`facets`:
    their values of the `extra` facets as well, read in the same question)."""
    if not iris:
        return {}
    def graphs_of() -> dict[str, str]:
        # The validation reports' graphs are left out here, not with m.NOT_REPORTS: TripleTrail
        # 0.4.0 takes seconds for a FILTER on STR(?g) after a VALUES block, whatever its size,
        # and that one query was most of a line profile's time on the public server.
        out: dict[str, str] = {}
        for chunk in _chunks(list(dict.fromkeys(iris))):
            q = f"SELECT DISTINCT ?f ?g WHERE {{ {_values_block('f', chunk)} GRAPH ?g {{ ?f a ?c }} }}"
            for r in m.select(env, q):
                if not r["g"]["value"].startswith(m.REPORT_GRAPHS):
                    out.setdefault(r["f"]["value"], r["g"]["value"])
        return out
    vals, geo, lab, graphs = _together(lambda: facet_values(env, iris, _section_facets(d) + list(extra)),
                                       lambda: positions(env, d, SECTION_CLASS, iris),
                                       lambda: full_labels(env, set(iris)), graphs_of)
    out = {}
    for i in iris:
        if i not in graphs:
            continue
        v = vals.get(i, {})
        out[i] = {"iri": i, "id": i, **_name(lab.get(i), i), "graph_iri": graphs[i],
                  "a": _first(v, "opStart"), "b": _first(v, "opEnd"), "len": _num(_first(v, LENGTH_KEY)),
                  "geometry": geo.get(i), "facets": v}
    return out


def _edge(r: dict) -> pf.Edge:
    length = r["len"] or geo_length_km(r.get("geometry"))
    return pf.Edge(r["iri"], r["a"], r["b"], length or 0.0)


def _class_iri(d: dict, cls: str) -> str:
    c = _class(d, cls)
    if not c:
        raise HTTPException(404, f"no class {cls} in this environment")
    return c["class_iri"]


def sections_of_line(env: str, d: dict, line: str, scope: Validity = "today") -> list[str]:
    out = validity2.outside(env)
    return [s for s in line_sections(env, d).get(line, []) if validity2.in_scope(out, s, scope)]


def line_sections(env: str, d: dict) -> dict[str, list[str]]:
    """{national line id: [section IRIs]} (of any validity) of the environment, read in one go and kept until the
    data changes: asking TripleTrail for one line's sections took 1 to 5 s on a cold store."""
    f = _facet(d, LINE_KEY, [SECTION_CLASS])
    if not f:
        return {}

    def load():
        out: dict[str, list[str]] = defaultdict(list)
        rows = m.select_tsv(env, f"SELECT DISTINCT ?f ?v WHERE {{ ?f a <{_class_iri(d, SECTION_CLASS)}> ; {f['path']} ?v }}")
        next(rows, None)
        for r in rows:
            if len(r) < 2 or not r[0].startswith("<"):
                continue
            b = m._tsv_term(r[1])
            if b and b["type"] == "literal":
                out[b["value"]].append(r[0][1:-1])
        return dict(out)
    return m.cached(("line-sections", env, data_version(env), f["path"]), 24 * 3600, load)


def warm() -> None:
    """Started with the api: reads the national lines and their sections now and after each data
    change, so that neither a profile nor the line search waits for them."""
    if os.environ.get("ATLAS_PROFILE_WARM", "1").strip().lower() in ("0", "false", "no", "off"):
        return

    def loop():
        while True:
            for env in list(m._envs):
                try:
                    d = m.defs(env)
                    line_sections(env, d)
                    all_lines(env, d)
                except HTTPException as e:  # the worker has not published the shapes yet
                    log.debug("national lines of %s not read: %s", env, e.detail)
                except Exception:
                    log.exception("reading the national lines of %s", env)
            time.sleep(float(os.environ.get("ATLAS_COMPAT_REFRESH_SECONDS", "60")))
    threading.Thread(target=loop, name="profile-lines-warm", daemon=True).start()


def route_edges(env: str, d: dict, scope: Validity = "today") -> list[pf.Edge]:
    """Every section of the environment in the scope as a graph edge, cached until the data changes."""
    def load():
        fs, fe, fl = (_facet(d, k, [SECTION_CLASS]) for k in ("opStart", "opEnd", LENGTH_KEY))
        if not fs or not fe:
            return []
        length = f"OPTIONAL {{ ?f {fl['path']} ?len }}" if fl else ""
        rows = m.select(env, f"""SELECT ?f (SAMPLE(?a) AS ?sa) (SAMPLE(?b) AS ?sb) (MAX(?len) AS ?l) WHERE {{
  ?f a <{_class_iri(d, SECTION_CLASS)}> ; {fs['path']} ?a ; {fe['path']} ?b . {length} }} GROUP BY ?f""")
        edges, out = [], validity2.outside(env)
        for r in rows:
            ln = _num(m._typed(r["l"])) if r.get("l") else None
            if validity2.in_scope(out, r["f"]["value"], scope):
                edges.append(pf.Edge(r["f"]["value"], r["sa"]["value"], r["sb"]["value"], ln or 1.0))
        return edges
    return m.cached(("route-edges", env, scope, data_version(env)), 3600, load)


_EU_CODE = re.compile(r"EU\d+")


def border_joins(env: str, scope: Validity = "today") -> list[pf.Edge]:
    """Edges without length between the border points that infrastructure managers each publish for
    the same border (rinf-atlas#277): the same era:referenceBorderPoint, or the same EU code as
    UOPID. Never two points of one manager, and never by name or distance."""
    def load():
        era = PREFIXES["era"]
        rows = m.select(env, f"""SELECT DISTINCT ?g ?f ?k WHERE {{ GRAPH ?g {{
  {{ ?f <{era}referenceBorderPoint> ?k }} UNION {{ ?f <{era}uopid> ?k FILTER(STRSTARTS(STR(?k), "EU")) }} }} }}""")
        out = validity2.outside(env)
        same: dict[str, set[tuple[str, str]]] = defaultdict(set)  # code or reference -> (point, dataset)
        for r in rows:
            k, op, g = r["k"], r["f"]["value"], r["g"]["value"]
            if (k["type"] == "uri" or _EU_CODE.fullmatch(k["value"])) and validity2.in_scope(out, op, scope):
                same[k["value"]].add((op, g))
        pairs = {(a, b) for ops in same.values() for a, ga in ops for b, gb in ops if a < b and ga != gb}
        return [pf.Edge(f"border:{a}|{b}", a, b, 0.0) for a, b in sorted(pairs)]
    return m.cached(("border-joins", env, data_version(env), validity2.version(env), scope), 24 * 3600, load)


def tracks_of(env: str, d: dict, section_iris: list[str], keys: list[str]) -> dict[str, list[dict]]:
    """{section IRI: [{iri, label, facets}]}: the tracks positioned from the section (their
    class's geometry_from rule, e.g. era:isPartOf|^era:hasPart), with their facet values."""
    track_classes = [c for c in TRACK_CLASSES if _class(d, c)]
    out: dict[str, list[dict]] = defaultdict(list)
    found: dict[str, set[str]] = defaultdict(set)
    queries: list[str] = []
    for cls in track_classes:
        c = _class(d, cls)
        rules = (c.get("position_rules") or {}).get("geometry_from") or []
        if not rules:
            continue
        path = "|".join(f"({_path(p)})" for p in rules)
        for chunk in _chunks(section_iris):
            queries.append(f"""{PREFIX_SPARQL}SELECT DISTINCT ?s ?t WHERE {{ {_values_block('s', chunk)}
  ?t a <{c['class_iri']}> ; {path} ?s }}""")
    out_of = validity2.outside(env)
    for rows in _together(*[(lambda q=q: m.select(env, q)) for q in queries]):
        for r in rows:
            if not validity2.belongs(out_of, r["t"]["value"], r["s"]["value"]):
                continue
            found[r["s"]["value"]].add(r["t"]["value"])
    all_tracks = sorted({t for ts in found.values() for t in ts})
    facets = [_facet(d, k, track_classes) for k in keys + [DIRECTION_KEY]]
    vals, lab = _together(lambda: facet_values(env, all_tracks, facets), lambda: labels(env, set(all_tracks)))
    for s, ts in found.items():
        rows = [{"iri": t, "label": lab.get(t) or m._local(t), "facets": vals.get(t, {})} for t in ts]
        out[s] = sorted(rows, key=lambda r: (r["label"], r["iri"]))
    return out


# ---------- endpoints ----------
def data_version(env: str) -> str:
    """The loaded data of an environment: its datasets' fingerprints, and which
    elements are not valid today (a cache key)."""
    return m.cached(("data-version", env), 10, lambda: "|".join(
        [*sorted(f"{x['graph']}={x.get('fingerprint')}" for x in m.datasets_of(env)), validity2.version(env)]))


def all_lines(env: str, d: dict, scope: Validity = "today") -> list[dict]:
    """Every national line of the environment, per dataset, with its sections in the scope;
    cached until the data changes."""
    f = _facet(d, LINE_KEY, [SECTION_CLASS])
    if not f:
        return []

    def load():
        fl = _facet(d, LENGTH_KEY, [SECTION_CLASS])
        length = f"OPTIONAL {{ ?f {fl['path']} ?len }}" if fl else ""
        # per validity too: the worker's graph gives the sections that are not valid today one
        rows = m.select(env, f"""SELECT ?v ?g ?s (COUNT(DISTINCT ?f) AS ?n) (SUM(?len) AS ?km) WHERE {{
  GRAPH ?g {{ ?f a <{_class_iri(d, SECTION_CLASS)}> ; {f['path']} ?v }} {m.NOT_REPORTS} {length}
  OPTIONAL {{ ?f <{validity2.PROPERTY}> ?s }}
}} GROUP BY ?v ?g ?s""")
        providers = {x["graph"]: x.get("provider") for x in m.datasets_of(env)}
        out: dict[tuple[str, str], dict] = {}
        for r in rows:
            if scope not in ("all", validity2.SCOPE_OF.get(r["s"]["value"], "today") if r.get("s") else "today"):
                continue
            g = r["g"]["value"]
            x = out.setdefault((r["v"]["value"], g), {"line": r["v"]["value"], "graph_iri": g,
                                                      "provider": providers.get(g), "sections": 0, "length_km": None})
            x["sections"] += int(r["n"]["value"])
            if r.get("km"):
                x["length_km"] = round((x["length_km"] or 0) + float(r["km"]["value"]), 3)
        return list(out.values())
    return m.cached(("lines", env, scope, data_version(env), f["path"]), 3600, load)


@router.get("/api/lines")
def lines(env: str, q: str = "", limit: int = Query(20, ge=1, le=100), validity: Validity = "today"):
    """National lines whose id contains q, with the dataset they belong to (from all_lines,
    so a keystroke does not scan every section again)."""
    m._env(env)
    ql = q.strip().lower()
    out = [x for x in all_lines(env, m.defs(env), validity) if ql in x["line"].lower()]
    out.sort(key=lambda x: (x["line"].lower() != ql, not x["line"].lower().startswith(ql), len(x["line"]),
                            x["line"], x["provider"] or ""))
    return out[:limit]


class PointCode(BaseModel):
    """An operational point of a route link by its UOPID and dataset, for when its address is gone."""
    iri: str
    uopid: str = Field(min_length=1, max_length=200)
    graph: str | None = None


class ProfileRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    env: str
    line: str | None = None
    graph: str | None = None
    sections: list[str] = Field(default_factory=list)
    from_: str | None = Field(None, alias="from")
    to: str | None = None
    via: list[str] = Field(default_factory=list)
    codes: list[PointCode] = Field(default_factory=list, max_length=100)
    params: list[str] | None = None
    reverse: bool = False
    # The sections a line or a route is made of (a list of sections is taken as it is).
    validity: Validity = "today"


def _not_in_data(env: str, d: dict, stops: list[str]) -> list[str]:
    """Which of a route's points no dataset has."""
    if not _class(d, OP_CLASS):
        return []
    points = list(dict.fromkeys(stops))
    known = {r["x"]["value"] for r in m.select(env, f"SELECT DISTINCT ?x WHERE {{ {_values_block('x', points)} "
                                                    f"?x a <{_class_iri(d, OP_CLASS)}> }}")}
    return [x for x in points if x not in known]


# What a point found by its code would be in the scope, for the message that there is none.
_IN_SCOPE = {"today": "is valid today", "not_yet": "will be valid later", "no_longer": "was valid before", "all": "is in RINF"}


def _unknown_points(stops: list[str], gone: list[str], codes: dict[str, PointCode], several: set[str], scope: Validity) -> str:
    """Says which points of a route no dataset has, by their place in it (start, via point, end), and why
    the codes of the link didn't help: `several` are the points whose code fits more than one."""
    vias = len(stops) - 2
    names = ["start", *(f"via point {i + 1}" if vias > 1 else "via point" for i in range(vias)), "end"]
    at = [(n, x) for n, x in zip(names, stops, strict=True) if x in gone]
    if len(at) == 1:
        text = (f"RINF Atlas has no operational point with the address of the {at[0][0]}, {at[0][1]}. "
                "It may have been removed or renamed in RINF.")
    else:
        text = ("RINF Atlas has no operational points with these addresses: "
                + ", ".join(f"{x} ({n})" for n, x in at) + ". They may have been removed or renamed in RINF.")
    for n, x in at:
        if c := codes.get(x):
            its, of = ("Its", "its") if len(at) == 1 else ("The", "the")
            which = c.uopid if len(at) == 1 else f"{c.uopid} ({n})"
            text += (f" {its} UOPID {which} fits several operational points. Choose one." if x in several
                     else f" No operational point with {of} UOPID {which} {_IN_SCOPE[scope]}.")
    return text


def by_code(env: str, d: dict, codes: list[PointCode], scope: Validity) -> tuple[dict[str, str], set[str]]:
    """({address that is no longer in the data: the operational point with its code}, the addresses whose
    code fits several) (planning/decisions/0014): the one in the scope in the dataset of the link, or when
    that has none, in any dataset. Never a guess between two (rinf-atlas#468)."""
    if not codes:
        return {}, set()
    out = validity2.outside(env)
    points: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))  # UOPID -> dataset -> points
    values = " ".join(m.lit(u) for u in dict.fromkeys(c.uopid for c in codes))
    for r in m.select(env, f"""SELECT DISTINCT ?u ?g ?y WHERE {{ VALUES ?u {{ {values} }}
  GRAPH ?g {{ ?y <{PREFIXES['era']}uopid> ?u ; a <{_class_iri(d, OP_CLASS)}> }} }}"""):
        if validity2.in_scope(out, r["y"]["value"], scope):
            points[r["u"]["value"]][r["g"]["value"]].add(r["y"]["value"])
    found, several = {}, set()
    for c in codes:
        per_graph = points.get(c.uopid, {})
        ys = per_graph.get(c.graph) or set().union(*per_graph.values())
        if len(ys) == 1:
            found[c.iri] = next(iter(ys))
        elif ys:
            several.add(c.iri)
    return found, several


def codes_of(env: str, d: dict, stops: list[str], had: dict[str, PointCode]) -> list[dict]:
    """The codes of a route's points, for its link: [{iri, uopid, graph}]. A point that is not in the data
    keeps the one it came with. Of several datasets the first by address, so that a link stays the same."""
    points = list(dict.fromkeys(stops))
    found: dict[str, tuple[str, str]] = {}
    for r in m.select(env, f"""SELECT DISTINCT ?x ?g ?u WHERE {{ {_values_block('x', points)}
  GRAPH ?g {{ ?x <{PREFIXES['era']}uopid> ?u ; a <{_class_iri(d, OP_CLASS)}> }} }}""") if _class(d, OP_CLASS) else ():
        x, at = r["x"]["value"], (r["g"]["value"], r["u"]["value"])
        found[x] = min(at, found.get(x, at))
    return [{"iri": x, "uopid": found[x][1], "graph": found[x][0]} if x in found else had[x].model_dump()
            for x in points if x in found or x in had]


def same_station(env: str, d: dict, stops: list[str], scope: Validity) -> dict[str, str]:
    """{operational point: the same station as it is in the scope} for the stops outside the scope
    (planning/decisions/0013): the point with the same era:uopid in the same dataset, when exactly one is
    in the scope. DB InfraGO gives every station another address each year (rinf-atlas#462)."""
    out = validity2.outside(env)
    gone = [x for x in dict.fromkeys(stops) if not validity2.in_scope(out, x, scope)]
    if not gone or not _class(d, OP_CLASS):
        return {}
    uopid = f"<{PREFIXES['era']}uopid>"
    found: dict[str, set[str]] = defaultdict(set)
    for r in m.select(env, f"""SELECT DISTINCT ?x ?y WHERE {{ {_values_block('x', gone)}
  GRAPH ?g {{ ?x {uopid} ?u . ?y {uopid} ?u ; a <{_class_iri(d, OP_CLASS)}> }} }}"""):
        if validity2.in_scope(out, r["y"]["value"], scope):
            found[r["x"]["value"]].add(r["y"]["value"])
    return {x: next(iter(ys)) for x, ys in found.items() if len(ys) == 1}


def _replaced(env: str, by: dict[str, str], gone: set[str]) -> list[dict]:
    """What the answer says of the points of a route that `same_station` replaced, or `by_code` (`gone`)."""
    if not by:
        return []
    lab, out = full_labels(env, {*by, *by.values()}), validity2.outside(env)
    return [{"iri": x, **_name(lab.get(x), x), "status": "gone" if x in gone else out.get(x, "today"),
             "by": {"iri": y, **_name(lab.get(y), y)}} for x, y in by.items()]


@router.post("/api/profile")
def profile(req: ProfileRequest):
    """Sections of a national line, a list of sections, or a route between operational points,
    ordered along the line with the parameters of their tracks (1.x's answer)."""
    m._env(req.env)
    env = req.env
    d = m.defs(env)
    track_classes = [c for c in TRACK_CLASSES if _class(d, c)]
    kinds = {f["key"]: f["kind"] for f in d["facets"]}
    wanted = DEFAULT_PROFILE_PARAMS if req.params is None else req.params
    params = []
    for k in dict.fromkeys(wanted):
        if kinds.get(k) not in ("terms", "range", "boolean"):
            continue
        fd = next((f for f in d["facets"] if f["key"] == k and f["class"] in track_classes),
                  next(f for f in d["facets"] if f["key"] == k))
        params.append({"key": k, "label": fd["label"], "kind": fd["kind"], "unit": fd.get("unit")})
    keys = [p["key"] for p in params]
    # the sections' own values of the parameters come with the rest of what is read of them
    extra = [f for f in (_facet(d, k, [SECTION_CLASS]) for k in keys) if f]

    line_info = None
    missing: list[str] = []
    instead: dict[str, str] = {}  # points of the route outside the scope -> the same station in it
    gone: set[str] = set()  # those of them that are not in the data: found by their code
    codes_job = None
    same_place: dict[str, str] = {}  # border points of the route -> the other country's one
    if req.line:
        rows = sections(env, d, sections_of_line(env, d, req.line, req.validity), extra)
        per_graph: dict[str, int] = defaultdict(int)
        for r in rows.values():
            per_graph[r["graph_iri"]] += 1
        providers = {x["graph"]: x.get("provider") for x in m.datasets_of(env)}
        graph = req.graph if req.graph in per_graph else max(sorted(per_graph), key=lambda g: per_graph[g], default=None)
        rows = {k: r for k, r in rows.items() if r["graph_iri"] == graph}
        line_info = {"id": req.line, "graph_iri": graph, "provider": providers.get(graph),
                     "alternatives": [{"graph_iri": g, "provider": providers.get(g), "sections": n}
                                      for g, n in sorted(per_graph.items(), key=lambda x: -x[1])]}
        mode = "line"
    elif req.sections:
        rows = sections(env, d, list(dict.fromkeys(req.sections)), extra)
        missing = [s for s in req.sections if s not in rows]
        mode = "sections"
    elif req.from_ and req.to:
        asked = [req.from_, *req.via, req.to]
        instead = same_station(env, d, asked, req.validity)
        stops = [instead.get(x, x) for x in asked]
        steps = pf.route(route_edges(env, d, req.validity), stops, border_joins(env, req.validity))
        codes = {c.iri: c for c in req.codes if c.iri in asked}
        if not steps and (unknown := _not_in_data(env, d, stops)):  # a point without sections gives no route either
            found, several = by_code(env, d, [codes[x] for x in unknown if x in codes], req.validity)
            if left := [x for x in unknown if x not in found]:
                raise HTTPException(404, _unknown_points(stops, left, codes, several, req.validity))
            gone = set(found)
            instead |= found
            stops = [instead.get(x, x) for x in asked]
            steps = pf.route(route_edges(env, d, req.validity), stops, border_joins(env, req.validity))
        if steps is None:
            out = validity2.outside(env)
            for op in stops:
                if not validity2.in_scope(out, op, req.validity) and op in out:
                    raise HTTPException(404, f"no route: {labels(env, {op}).get(op) or m._local(op)} is "
                                             f"{validity2.WORDS[out[op]]}. Choose another operational point, or show everything.")
            raise HTTPException(404, "no connected sections of line between these operational points. At a border, "
                                     "RINF may lack the link between the border points of the two countries")
        for s in steps:
            if s.edge.key.startswith("border:"):
                same_place |= {s.start: s.end, s.end: s.start}
        steps = [s for s in steps if not s.edge.key.startswith("border:")]
        if not steps:
            raise HTTPException(404, "start and end are the same operational point" if stops[0] == stops[-1]
                                else "start and end are the same border point, as two countries have it")
        codes_job = _jobs.submit(codes_of, env, d, asked, codes)
        rows = sections(env, d, [s.edge.key for s in steps], extra)
        mode = "route"
    else:
        raise HTTPException(400, "give a line, a list of sections, or from and to")

    # the tracks of the sections are read while the operational points are
    tracks_job = _jobs.submit(tracks_of, env, d, list(rows), keys)
    truncated = False
    edges = [_edge(r) for r in rows.values()]
    ops = op_points(env, d, {n for e in edges for n in (e.a, e.b) if n})
    coords = {k: (v["lon"], v["lat"]) for k, v in ops.items() if v["lon"] is not None}
    if mode == "route":
        steps = [pf.Step(_edge(rows[s.edge.key]), s.reversed) for s in steps if s.edge.key in rows]
    else:
        steps = pf.default_orientation(pf.order_sections(edges, coords), coords)
    if req.reverse:
        steps = pf.reverse_steps(steps)
    if len(steps) > MAX_PROFILE_SECTIONS:
        steps, truncated = steps[:MAX_PROFILE_SECTIONS], True
    ends = {n for s in steps for n in (s.edge.a, s.edge.b) if n} | same_place.keys()
    if ends - ops.keys():  # ordering may add placeholders of its own (they stay unknown)
        ops |= op_points(env, d, ends - ops.keys())
    coords = {k: (v["lon"], v["lat"]) for k, v in ops.items() if v["lon"] is not None}

    sec_vals = {k: r["facets"] for k, r in rows.items()}
    tracks = tracks_job.result()

    label_iris: set[str] = set()
    for s in steps:
        for src in [sec_vals.get(s.edge.key, {})] + [t["facets"] for t in tracks[s.edge.key]]:
            for k in keys + [DIRECTION_KEY]:
                label_iris |= {v for v in src.get(k, []) if isinstance(v, str)}
    lab = labels(env, label_iris)

    def vals(src: dict, k: str) -> list[dict]:
        return [{"value": v, "label": _value_label(v, lab)} for v in src.get(k, [])]

    sections_out, points = [], []
    km = 0.0
    gaps = 0

    def point(iri: str, at: float):
        o = ops.get(iri) or {}
        other = same_place.get(iri)
        points.append({"iri": None if iri.startswith("?") else iri, "id": o.get("id"),
                       "label": o.get("label") or (None if iri.startswith("?") else m._local(iri)),
                       "period": o.get("period"),
                       "km": round(at, 3), "lon": o.get("lon"), "lat": o.get("lat"),
                       **({"same_as": {"iri": other, "label": ops[other]["label"], "period": ops[other]["period"]}}
                          if other else {})})

    for i, s in enumerate(steps):
        r = rows[s.edge.key]
        gap_km = None
        if i and s.gap_before:
            gaps += 1
            p, q = steps[i - 1].end, s.start
            gap_km = round(pf.haversine_km(coords[p], coords[q]), 3) if p in coords and q in coords else None
        if i == 0 or s.gap_before:
            point(s.start, km)
        length = s.edge.length
        sec = sec_vals.get(s.edge.key, {})
        cells = {}
        for p in params:
            k = p["key"]
            raw = list(sec.get(k, []))
            for t in tracks[s.edge.key]:
                raw += t["facets"].get(k, [])
            cell = pf.summarize(p["kind"], raw)
            if "values" in cell:
                for v in cell["values"]:
                    v["label"] = _value_label(v["value"], lab)
            cells[k] = cell
        sections_out.append({
            "id": r["id"], "iri": r["iri"], "label": r["label"], "period": r["period"], "graph_iri": r["graph_iri"],
            "from": None if s.start.startswith("?") else s.start, "to": None if s.end.startswith("?") else s.end,
            "reversed": s.reversed, "start_km": round(km, 3), "end_km": round(km + length, 3),
            "length_km": round(length, 3), "length_estimated": not r["len"],
            "gap_before": bool(i and s.gap_before), "gap_km": gap_km,
            "geometry": simplify(r.get("geometry")),
            "cells": cells,
            "tracks": [{"iri": t["iri"], "label": t["label"],
                        "direction": (vals(t["facets"], DIRECTION_KEY) or [{"label": None}])[0]["label"],
                        "values": {k: vals(t["facets"], k) for k in keys if t["facets"].get(k)}}
                       for t in tracks[s.edge.key]],
        })
        km += length
        point(s.end, km)
    return {"env": env, "mode": mode, "line": line_info, "params": params, "length_km": round(km, 3),
            "gaps": gaps, "sections": sections_out, "points": points, "missing": missing, "truncated": truncated,
            "replaced": _replaced(env, instead, gone),
            "codes": codes_job.result() if codes_job else []}
