"""RINF Atlas 2.0 HTTP API, on TripleTrail alone (docs/tripletrail-migration.md).

The map, facets, search, results list, extent and OGC API are TripleTrail's own (the web app
calls them under `/tt/`). This API answers what TripleTrail does not, from TripleTrail:
- the app's state in the dataset `atlas` (worker/atlas/state.py): datasets, their validation,
  the compiled facet shapes (setting `defs`, worker/atlas/defs.py);
- the validation reports in each environment's dataset (`urn:atlas:quality:{graph}`);
- describe, from the environment's own dataset instead of ERA's SPARQL endpoint.

Same paths and answers as 1.x (docs/api.md) for what is ported so far: health, envs, meta,
datasets, quality summary / report / shapes, shapes, describe. The vehicle check, line profile,
scorecard, exports, ERATV and extra layers follow.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from urllib.parse import quote

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.middleware.gzip import GZipMiddleware

CONFIG = Path(os.environ.get("ATLAS_CONFIG", "/app/config/environments.yaml"))
SHAPES_DIR = Path(os.environ.get("ATLAS_SHAPES", "/app/shapes"))
TT_URL = os.environ.get("ATLAS_TRIPLETRAIL_URL", "http://tripletrail:7878").rstrip("/")
STATE = os.environ.get("ATLAS_STATE_DATASET", "").strip() or "atlas"
# Writes (the export records) need TripleTrail's update token when the server has one.
TT_TOKEN = os.environ.get("ATLAS_TRIPLETRAIL_TOKEN", "").strip()
# shacl-report's HTML viewers of the validation reports, written by the worker (a shared volume).
REPORT_DIR = Path(os.environ.get("ATLAS_REPORTS", "/data/reports"))
SHACL_REPORT_URL = os.environ.get("ATLAS_SHACL_REPORT_URL", "https://shacl-report.matdata.eu/").strip() or None
# The release (2.3.0), or main-<commit> for a build of main: the image's build argument, as in the
# web app's About dialog. "dev" when run from a checkout.
VERSION = os.environ.get("APP_VERSION", "").strip() or "dev"
# "Full describe" links: by default TripleTrail's own describe page of the IRI (through the web app's /tt/).
# Where browsers reach TripleTrail's read-only map API (the web's nginx proxies /tt/ to it).
TT_PUBLIC = os.environ.get("ATLAS_TRIPLETRAIL_PUBLIC_URL", "/tt").rstrip("/")
# "Full describe": TripleTrail's describe pages unless ATLAS_DESCRIBE_URL names another template.
# Empty (as in 1.x's .env.example) keeps TripleTrail's; `none` hides the link.
TT_DESCRIBE = TT_PUBLIC + "/{env}/describe?iri={iri}"
_describe = os.environ.get("ATLAS_DESCRIBE_URL", "").strip() or TT_DESCRIBE
DESCRIBE_URL = None if _describe.lower() == "none" else _describe
# RINF Routing's base URL, for "Open in RINF Routing" from the vehicle check (rinf-atlas#211);
# empty: no link, so nothing points at a host that is not live yet.
ROUTING_URL = os.environ.get("ATLAS_ROUTING_URL", "").strip() or None

ATLAS = "https://rinf-atlas.matdata.eu/ns#"
SH = "http://www.w3.org/ns/shacl#"
XSD = "http://www.w3.org/2001/XMLSchema#"
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
SKOS_PREF = "http://www.w3.org/2004/02/skos/core#prefLabel"
HIDDEN_KINDS = ("text", "link", "record")
CHECK_RESULTS = {"meets": ATLAS + "Meets", "no_data": ATLAS + "NoData", "fails": ATLAS + "DoesNotMeet"}
# How they are named in the app and the exports, as in the worker (atlas/shapes.py CHECK_LABELS).
CHECK_LABELS = {"meets": "Meets the requirement", "no_data": "Data missing", "fails": "Does not meet the requirement"}
SEVERITY_NAME = {SH + "Violation": "violation", SH + "Warning": "warning", SH + "Info": "info"}
QA_PREFIX = "urn:atlas:quality:"
# Describe reads the data, not the validation reports about it (urn:atlas:quality and urn:atlas:quality:{graph}).
REPORT_GRAPHS = "urn:atlas:quality"
# Nor what the worker derives from the data (urn:atlas:validity).
OWN_GRAPHS = "urn:atlas:"
NOT_REPORTS = f'FILTER(!STRSTARTS(STR(?g), "{OWN_GRAPHS}"))'

# /api/meta waits this long (seconds) for the class counts, and asks again after COUNTS_RETRY without them.
COUNTS_TIMEOUT = 3
COUNTS_RETRY = 10
_last_counts: dict[str, tuple[list[str], dict[str, int]]] = {}  # environment -> its classes and their last known counts

log = logging.getLogger("atlas.api2")
_envs: dict[str, dict] = {}
# Environment key -> its TripleTrail dataset (worker/atlas/config.py dataset_names: the key unless
# the environment's `dataset:` or ATLAS_TRIPLETRAIL_DATASETS names another).
_datasets: dict[str, str] = {}
_http: httpx.Client | None = None
_cache: dict = {}
STARTUP: list = []  # called once the environments and the TripleTrail client are set up


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _http
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    enabled = [s.strip().lower() for s in os.environ.get("ATLAS_ENVS", "").split(",") if s.strip()]
    for k, e in (raw.get("environments") or {}).items():
        if not enabled or k.lower() in enabled:
            _envs[k] = e
    _datasets.clear()
    _datasets.update(dataset_names(raw))
    if not _envs:
        raise RuntimeError(f"ATLAS_ENVS={os.environ.get('ATLAS_ENVS')!r} matches no environment in environments.yaml")
    _http = httpx.Client(timeout=httpx.Timeout(10, read=120))
    for start in STARTUP:
        start()
    yield
    _http.close()


app = FastAPI(title="RINF Atlas API", version=VERSION, lifespan=lifespan,
              docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(GZipMiddleware, minimum_size=1024)


# --- TripleTrail -------------------------------------------------------------------------------
def dataset_names(raw: dict) -> dict[str, str]:
    out = {k: str(e.get("dataset") or k).strip() for k, e in (raw.get("environments") or {}).items()}
    for pair in os.environ.get("ATLAS_TRIPLETRAIL_DATASETS", "").split(","):
        if "=" in pair:
            k, v = (x.strip() for x in pair.split("=", 1))
            if k and v:
                out[k] = v
    for k, v in out.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", v):
            raise RuntimeError(f"environment {k}: TripleTrail dataset name {v!r} may only hold letters, digits, - and _")
    return out


def ds(env: str) -> str:
    """The TripleTrail dataset of an environment key; any other name (the state dataset) as it is."""
    return _datasets.get(env, env)


def tt(env: str) -> str:
    """The TripleTrail base URL of an environment's dataset."""
    return f"{TT_URL}/{ds(env)}"


def select(dataset: str, query: str, timeout: float | None = None) -> list[dict]:
    try:
        r = _http.post(f"{tt(dataset)}/query", content=query.encode(), **({"timeout": timeout} if timeout else {}),
                       headers={"Content-Type": "application/sparql-query",
                                "Accept": "application/sparql-results+json"})
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"TripleTrail: {e}")
    return r.json()["results"]["bindings"]


_TSV_ESC = {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f", '"': '"', "'": "'", "\\": "\\"}
_BARE_INT = re.compile(r"[+-]?\d+")
_BARE_DEC = re.compile(r"[+-]?\d*\.\d+")


def _tsv_term(t: str) -> dict | None:
    """One SPARQL TSV term as a JSON results binding ({type, value, datatype?})."""
    if not t:
        return None
    if t[0] == "<":
        return {"type": "uri", "value": t[1:-1]}
    if t.startswith("_:"):
        return {"type": "bnode", "value": t[2:]}
    if t[0] == '"':
        end = t.rfind('"')
        raw, rest = t[1:end], t[end + 1:]
        if "\\" in raw:
            out, i = [], 0
            while i < len(raw):
                c = raw[i]
                if c == "\\" and i + 1 < len(raw):
                    n = raw[i + 1]
                    if n in "uU":
                        w = 4 if n == "u" else 8
                        out.append(chr(int(raw[i + 2:i + 2 + w], 16)))
                        i += 2 + w
                        continue
                    out.append(_TSV_ESC.get(n, n))
                    i += 2
                    continue
                out.append(c)
                i += 1
            raw = "".join(out)
        b = {"type": "literal", "value": raw}
        if rest.startswith("^^<"):
            b["datatype"] = rest[3:-1]
        elif rest.startswith("@"):
            b["xml:lang"] = rest[1:]
        return b
    if t in ("true", "false"):
        return {"type": "literal", "value": t, "datatype": XSD + "boolean"}
    dt = "integer" if _BARE_INT.fullmatch(t) else "decimal" if _BARE_DEC.fullmatch(t) else "double"
    return {"type": "literal", "value": t, "datatype": XSD + dt}


def select_tsv(dataset: str, query: str):
    """The variables of a SELECT, then each row as a list of raw TSV terms (`<iri>`, `"x"^^<dt>`,
    or "" when unbound), streamed from TripleTrail: for callers that read millions of rows and
    convert each distinct term once (the vehicle check index), not a dict per binding."""
    try:
        with _http.stream("POST", f"{tt(dataset)}/query", content=query.encode(),
                          headers={"Content-Type": "application/sparql-query",
                                   "Accept": "text/tab-separated-values"}) as r:
            r.raise_for_status()
            lines = r.iter_lines()
            yield [h.lstrip("?$") for h in next(lines, "").split("\t")]
            for line in lines:
                if line:
                    yield line.split("\t")
    except httpx.HTTPError as e:
        raise HTTPException(502, f"TripleTrail: {e}")


def select_rows(dataset: str, query: str):
    """The rows of a SELECT as dicts of bindings (as select()), streamed from TripleTrail's TSV:
    for large results, which then never sit in memory as one JSON document."""
    rows = select_tsv(dataset, query)
    head = next(rows, [])
    for line in rows:
        row = {}
        for k, t in zip(head, line):
            b = _tsv_term(t)
            if b is not None:
                row[k] = b
        yield row


def update(dataset: str, query: str) -> None:
    """A SPARQL update (the api writes only export records in the `atlas` dataset)."""
    headers = {"Content-Type": "application/sparql-update"}
    if TT_TOKEN:
        headers["Authorization"] = f"Bearer {TT_TOKEN}"
    try:
        r = _http.post(f"{tt(dataset)}/update", content=query.encode(), headers=headers)
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"TripleTrail: {e}")


def value(b: dict | None):
    if not b:
        return None
    v, dt = b["value"], b.get("datatype", "")
    if dt in (XSD + "integer", XSD + "long", XSD + "int"):
        return int(v)
    return v


def lit(s: str) -> str:
    # a JSON string is a valid SPARQL string literal, unless it escapes an emoji as two halves
    return json.dumps(s, ensure_ascii=False)


def iri_ok(iri: str) -> str:
    if not iri or any(c in iri for c in '<>" {}|\\^`\n'):
        raise HTTPException(400, "invalid IRI")
    return iri


def _env(key: str) -> dict:
    if key not in _envs:
        raise HTTPException(404, f"unknown environment {key!r}")
    return _envs[key]


def cached(key, seconds: float, fn, none_seconds: float | None = None):
    """fn()'s answer, kept for `seconds`; None ("not known now") for `none_seconds` when given."""
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < (none_seconds if hit[1] is None and none_seconds is not None else seconds):
        return hit[1]
    v = fn()
    if len(_cache) > 2000:
        _cache.clear()
    _cache[key] = (time.time(), v)
    return v


# --- the atlas dataset --------------------------------------------------------------------------
DATASET_FIELDS = {
    "graph": "graph", "kind": "kind", "title": "http://purl.org/dc/terms/title", "provider": "provider",
    "country": "country", "modified": "http://purl.org/dc/terms/modified", "dataset_id": "datasetId",
    "file_name": "fileName", "triples": "triples", "fingerprint": "fingerprint", "status": "status",
    "held_since": "heldSince", "held_triples": "heldTriples",
    "error": "error", "ingested_at": "ingestedAt", "features": "features", "qa_status": "qaStatus", "qa_violations": "qaViolations",
    "qa_warnings": "qaWarnings", "qa_infos": "qaInfos", "qa_note": "qaNote", "qa_shapes": "qaShapes",
    "qa_at": "qaAt",
}


def _prop(p: str) -> str:
    return f"<{p}>" if p.startswith("http") else f"<{ATLAS}{p}>"


def datasets_of(env: str) -> list[dict]:
    opt = " ".join(f"OPTIONAL {{ ?d {_prop(p)} ?{k} }}" for k, p in DATASET_FIELDS.items() if k != "graph")
    rows = select(STATE, f"""SELECT ?graph {' '.join('?' + k for k in DATASET_FIELDS if k != 'graph')} WHERE {{
  ?d a <http://www.w3.org/ns/dcat#Dataset> ; <{ATLAS}env> {lit(env)} ; <{ATLAS}graph> ?graph . {opt} }}""")
    return [{k: value(r.get(k)) for k in DATASET_FIELDS} for r in rows]


def setting(env: str, key: str) -> str | None:
    rows = select(STATE, f"""SELECT ?v WHERE {{ ?s a <{ATLAS}Setting> ; <{ATLAS}env> {lit(env)} ;
  <{ATLAS}key> {lit(key)} ; <{ATLAS}value> ?v }} LIMIT 1""")
    return rows[0]["v"]["value"] if rows else None


def defs(env: str) -> dict:
    """The compiled facet shapes the worker installed (worker/atlas/defs.py), cached for a few seconds."""
    def load():
        raw = setting(env, "defs")
        if not raw:
            raise HTTPException(503, f"the worker has not installed the shapes of {env!r} yet")
        return json.loads(raw)
    return cached(("defs", env), 10, load)


def last_check(env: str) -> str | None:
    rows = select(STATE, f"""SELECT (MAX(?t) AS ?last) WHERE {{ ?r a <{ATLAS}IngestRun> ; <{ATLAS}env> {lit(env)} ;
  <{ATLAS}finishedAt> ?t }}""")
    return value(rows[0].get("last")) if rows else None


# --- endpoints ----------------------------------------------------------------------------------
@app.get("/api/health")
def health():
    try:
        r = _http.get(f"{TT_URL}/$/ready")
        ok = r.status_code == 200 and STATE in (r.json().get("datasets") or {})
    except (httpx.HTTPError, ValueError):
        ok = False
    if not ok:
        raise HTTPException(503, "TripleTrail is not ready")
    return {"ok": True}


def describe_url(e: dict, key: str = "") -> str | None:
    if "describe_url" in e:
        return (e["describe_url"] or "").strip() or None
    if DESCRIBE_URL and DESCRIBE_URL == TT_DESCRIBE and key and ds(key) != key:
        # TripleTrail's own page is on the environment's dataset, which need not be named as its key.
        return DESCRIBE_URL.replace("{env}", quote(ds(key), safe=""))
    return DESCRIBE_URL


def routing_url(e: dict) -> str | None:
    """RINF Routing's base URL for an environment: its own routing_url, else ATLAS_ROUTING_URL;
    only http(s), since the browser puts it in an href."""
    url = (e["routing_url"] or "").strip() if "routing_url" in e else ROUTING_URL
    return url if url and re.match(r"^https?://", url, re.I) else None


@app.get("/api/envs")
def envs():
    return [{"key": k, "label": e.get("label", k.upper()), "sparql": e["sparql"],
             "portal": e.get("portal"), "describe_url": describe_url(e, k), "routing_url": routing_url(e), "default": bool(e.get("default")),
             "tripletrail": f"{TT_PUBLIC}/{ds(k)}"}
            for k, e in _envs.items()]


def class_counts(env: str, classes: list[str]) -> dict[str, int] | None:
    """Features per class, located or not and of any validity, from TripleTrail's unfiltered facets
    (precomputed there). When it does not answer in COUNTS_TIMEOUT: the last known counts, as while
    the worker writes a dataset, or None without any: after a start with other shapes it makes its
    indexes first, which can take minutes (#328)."""
    if not classes:
        return {}
    try:
        r = _http.get(f"{tt(env)}/tiles/facets", params=[("collection", c) for c in classes],
                      timeout=COUNTS_TIMEOUT)
        r.raise_for_status()
    except httpx.HTTPError as e:  # e.g. shapes not installed yet: the classes, without counts
        log.warning("%s class counts from TripleTrail: %s", env, e or type(e).__name__)
        known, last = _last_counts.get(env, (None, None))
        return last if known == classes else None
    counts = {c["collection"]: (c.get("features") or 0) + (c.get("unlocated") or 0)
              for c in r.json().get("collections", [])}
    _last_counts[env] = (classes, counts)
    return counts


@app.get("/api/meta")
def meta(env: str):
    _env(env)
    d = defs(env)
    counts = cached(("counts", env), 60, lambda: class_counts(env, [c["class"] for c in d["classes"]]),
                    none_seconds=COUNTS_RETRY)
    ds = [r for r in datasets_of(env) if r["kind"] == "provider" and r["status"] != "removed"]
    loaded = [r for r in ds if r["status"] == "loaded"]
    return {
        "classes": [{"class": c["class"], "class_iri": c["class_iri"], "label": c["label"], "color": c["color"],
                     "geometry": c["geometry"], "min_zoom": c["min_zoom"], "draw_order": c.get("draw_order"),
                     "count": None if counts is None else counts.get(c["class"], 0)} for c in d["classes"]],
        "facets": [{"key": f["key"], "class": f["class"], "label": f["label"], "kind": f["kind"],
                    "datatype": f["datatype"], "unit": f["unit"], "position": f["position"],
                    "color_by": f.get("color_by"), **{k: f[k] for k in ("roll_up", "unknown_values") if f.get(k)}}
                   for f in d["facets"] if f["kind"] not in HIDDEN_KINDS and f["key"] != validity2.KEY],
        "views": d["views"],
        "check_results": CHECK_RESULTS,
        "check_labels": CHECK_LABELS,
        "limits": {"export_max": None},
        "datasets": {"total": len(ds), "loaded": len(loaded), "failed": sum(r["status"] == "failed" for r in ds),
                     "pending": sum(r["status"] in ("pending", "loading") for r in ds),
                     "last_ingest": max((r["ingested_at"] for r in ds if r["ingested_at"]), default=None),
                     "last_check": last_check(env)},
        "quality": quality_meta(env, d, ds),
        "validity": validity2.meta(env, d),
    }


MANAGER_SHARE = 0.1


def manager_datasets(env: str, loaded: set[str]) -> dict[str, list[str]] | None:
    """{infrastructure manager: the datasets that hold at least a tenth of the elements naming it}.
    Most managers do not name themselves on their operational points, and the dataset is all that is
    known about these (rinf-atlas#352). A dataset that names the manager on a few border elements is
    left out; a dataset can be of several managers. None while TripleTrail does not answer."""
    def load():
        try:
            rows = select(env, """SELECT ?im ?g (COUNT(DISTINCT ?s) AS ?n) WHERE {
  GRAPH ?g { ?s <http://data.europa.eu/949/infrastructureManager> ?im } } GROUP BY ?im ?g""")
        except HTTPException:
            return None
        n: dict[str, dict[str, int]] = {}
        for r in rows:
            if r["im"]["type"] == "uri" and r["g"]["value"] in loaded:
                n.setdefault(r["im"]["value"], {})[r["g"]["value"]] = int(r["n"]["value"])
        return {im: sorted(g for g, k in by.items() if k >= MANAGER_SHARE * sum(by.values())) for im, by in sorted(n.items())}
    return cached(("manager-datasets", env, frozenset(loaded)), 300, load, none_seconds=COUNTS_RETRY)


@app.get("/api/manager-datasets")
def manager_datasets_of(env: str):
    """Apart from /api/meta, which the app waits for: this can take long while TripleTrail makes its indexes."""
    _env(env)
    found = manager_datasets(env, {r["graph"] for r in datasets_of(env) if r["kind"] == "provider" and r["status"] == "loaded"})
    if found is None:
        raise HTTPException(503, "TripleTrail does not answer yet")
    return found


def found_results(r: dict) -> int:
    """How many results the last check of a dataset found, also those that its report leaves out."""
    return sum(r[k] or 0 for k in ("qa_violations", "qa_warnings", "qa_infos"))


def kept_results(env: str, ds: list[dict]) -> dict[str, int | None]:
    """{graph: results in its report}, for the datasets with results; None: not known now. The worker
    keeps a limited number per rule and per dataset (rinf-atlas#423). One report at a time, each once
    per check: all of them in one query takes seconds on full PROD. The counts of one call take
    COUNTS_TIMEOUT at most; the next call goes on from there."""
    deadline, asked, pause = time.monotonic() + COUNTS_TIMEOUT, 0, ("kept-results-pause", env)

    def count(graph: str) -> int | None:
        nonlocal deadline, asked
        left = deadline - time.monotonic()
        if left <= 0 or time.time() - _cache.get(pause, (0,))[0] < COUNTS_RETRY:
            return None
        asked += 1
        try:
            rows = select(env, f"SELECT (COUNT(?f) AS ?n) WHERE {{ GRAPH <{QA_PREFIX}{graph}> {{ ?r <{SH}focusNode> ?f }} }}",
                          timeout=left)
        except HTTPException:
            deadline = 0
            if asked == 1:  # it had all the time: TripleTrail is too busy, so leave it alone for a while
                _cache[pause] = (time.time(), None)
            return None
        return int(rows[0]["n"]["value"])
    return {r["graph"]: cached(("kept-results", env, r["graph"], r["qa_at"]), 86400, partial(count, r["graph"]), none_seconds=0)
            for r in ds if r["status"] != "removed" and found_results(r)}


def incomplete(env: str, ds: list[dict]) -> dict[str, bool | None]:
    """{graph: whether an element there can have issues that Atlas does not know of}; None: not known now.
    That is so when the report holds fewer results than the check found (rinf-atlas#423), until the
    worker has put the worst severity of every element in urn:atlas:quality: at the end of its pass,
    which it notes in the setting `quality-elements` (planning/decisions/0009). When its last check failed
    the severities can come from the stored report, so it stays so."""
    raw = cached(("quality-elements", env), 10, lambda: setting(env, "quality-elements"))
    at = datetime.fromisoformat(json.loads(raw)["at"]) if raw else None
    newer = [r for r in ds if found_results(r)
             and (r["qa_status"] == "failed" or not (at and r["qa_at"] and _when(r["qa_at"]) <= at))]
    kept = kept_results(env, newer)

    def lacks(r: dict) -> bool | None:
        n = kept.get(r["graph"])
        return None if n is None else n < found_results(r)
    return {**{r["graph"]: False for r in ds}, **{r["graph"]: lacks(r) for r in newer}}


def _when(v: str) -> datetime:
    t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def quality_meta(env: str, d: dict, ds: list[dict]) -> dict:
    unsure = incomplete(env, [r for r in ds if r["status"] != "removed"])
    checked = [r for r in ds if r["qa_status"] not in (None, "skipped", "failed")]
    q = _envs[env].get("quality") or {}
    return {"enabled": any(f["key"] == "quality" for f in d["facets"]), "validated": len(checked),
            "violations": sum(r["qa_violations"] or 0 for r in ds), "warnings": sum(r["qa_warnings"] or 0 for r in ds),
            "infos": sum(r["qa_infos"] or 0 for r in ds),
            "too_large": sum((r["qa_note"] or "").startswith("not validated: too large") for r in ds),
            "checked_at": max((r["qa_at"] for r in ds if r["qa_at"]), default=None),
            "shapes": next((r["qa_shapes"] for r in ds if r["qa_shapes"]), None),
            "shapes_graph": q.get("shapes_graph"), "shacl_report_url": SHACL_REPORT_URL,
            "incomplete": None if None in unsure.values() else sorted(g for g, v in unsure.items() if v),
            "versions": versions_meta(env, ds)}


# --- data quality under other versions of ERA's shapes (worker/atlas/quality_versions.py, #262) ---
def versions_index(env: str) -> dict:
    """The worker's index of the comparison: versions, and counts per graph and version
    (REPORT_DIR/{env}/versions/index.json), read again when it changes."""
    path = REPORT_DIR / env / "versions" / "index.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {"versions": [], "datasets": {}}
    hit = _cache.get(("versions", env))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        idx = json.loads(path.read_text())
    except (OSError, ValueError):
        return hit[1] if hit else {"versions": [], "datasets": {}}
    idx.setdefault("versions", [])
    idx.setdefault("datasets", {})
    _cache[("versions", env)] = (mtime, idx)
    return idx


def _main_quality(env: str, r: dict) -> dict:
    """A dataset record's main check, as /api/datasets shows it."""
    return {"status": r["qa_status"], "violations": r["qa_violations"], "warnings": r["qa_warnings"],
            "infos": r["qa_infos"], "kept": r.get("qa_kept"), "checked_at": r["qa_at"], "note": r["qa_note"], "shapes": r["qa_shapes"],
            "report": r["qa_status"] not in (None, "skipped", "failed"), "html": html_report(env, r["graph"]).is_file()}


def version_quality(env: str, r: dict, v: dict, idx: dict) -> dict | None:
    """A dataset's result under one version (the main check's when the version is the current one)."""
    if v.get("current"):
        return _main_quality(env, r)
    e = idx["datasets"].get(r["graph"], {}).get(v["tag"])
    if not e:
        return None
    return {"status": e.get("status"), "violations": e.get("violations"), "warnings": e.get("warnings"),
            "infos": e.get("infos"), "kept": e.get("kept"), "checked_at": e.get("at"), "note": e.get("note"), "shapes": v.get("label"),
            "report": bool(e.get("report")), "html": bool(e.get("html"))}


def versions_meta(env: str, ds: list[dict]) -> list[dict]:
    idx = versions_index(env)
    out = []
    for v in idx["versions"]:
        rows = [q for q in (version_quality(env, r, v, idx) for r in ds if r["status"] == "loaded") if q]
        out.append({"tag": v["tag"], "label": v.get("label"), "version": v.get("version"), "url": v.get("url"),
                    "current": bool(v.get("current")), "error": v.get("error"),
                    "validated": sum(q["status"] not in (None, "skipped", "failed") for q in rows),
                    "violations": sum(q["violations"] or 0 for q in rows), "warnings": sum(q["warnings"] or 0 for q in rows),
                    "infos": sum(q["infos"] or 0 for q in rows),
                    "too_large": sum((q["note"] or "").startswith("not validated: too large") for q in rows),
                    "checked_at": max((q["checked_at"] for q in rows if q["checked_at"]), default=None)})
    return out


def _version(env: str, version: str | None) -> dict | None:
    """The comparison version a request names (None: the main check); 404 when it is not compared."""
    if not version:
        return None
    for v in versions_index(env)["versions"]:
        if v["tag"] == version:
            return None if v.get("current") else v
    raise HTTPException(404, f"shapes version {version!r} is not compared")


def version_file(env: str, tag: str, graph: str, suffix: str) -> Path:
    """A comparison result file (worker/atlas/quality_versions.py: tag_dir, graph_key)."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", tag).strip("_") or "x"
    return REPORT_DIR / env / "versions" / safe / f"{hashlib.sha256(graph.encode()).hexdigest()[:32]}{suffix}"


@app.get("/api/datasets")
def datasets(env: str):
    _env(env)
    idx = versions_index(env)
    out = []
    ds = [r for r in datasets_of(env) if r["kind"] == "provider"]
    kept = kept_results(env, ds)
    for r in ds:
        r["qa_kept"] = None if r["qa_status"] in (None, "skipped", "failed") else kept.get(r["graph"], 0)
        q = {k[3:]: r.pop(k) for k in list(r) if k.startswith("qa_")}
        r.pop("fingerprint", None)
        r.pop("kind", None)
        r["graph_iri"] = r.pop("graph")
        r["quality"] = {"status": q["status"], "violations": q["violations"], "warnings": q["warnings"],
                        "infos": q["infos"], "kept": q["kept"], "checked_at": q["at"], "note": q["note"], "shapes": q["shapes"],
                        "report": q["status"] not in (None, "skipped", "failed"),
                        "html": html_report(env, r["graph_iri"]).is_file()}
        if idx["versions"]:
            rec = {**{f"qa_{k}": v for k, v in q.items()}, "graph": r["graph_iri"]}
            r["quality_versions"] = {v["tag"]: version_quality(env, rec, v, idx) for v in idx["versions"]
                                     if not v.get("error")}
        out.append(r)
    out.sort(key=lambda r: r["modified"] or "", reverse=True)  # newest first, as 1.x
    return out


@app.get("/api/quality/summary")
def quality_summary(env: str, graph: str, limit: int = Query(50, ge=1, le=500), version: str | None = None):
    """Results per shape and constraint for one dataset, most frequent first (under one of the
    compared shapes versions with `version`)."""
    _env(env)
    v = _version(env, version)
    if v is not None:
        path = version_file(env, v["tag"], iri_ok(graph), ".summary.json")
        if not path.is_file():
            raise HTTPException(404, "this dataset is not checked against that version yet")
        return json.loads(path.read_text())[:limit]
    stored = summary_file(env, iri_ok(graph))
    if stored.is_file():  # counted by the worker over every result, also those the report leaves out
        return json.loads(stored.read_text())[:limit]
    # Checked by a worker from before 2.3.1: count the results the report holds (capped per rule).
    g = QA_PREFIX + iri_ok(graph)
    rows = select(env, f"""SELECT ?shape ?component ?severity (COUNT(?r) AS ?n) (SAMPLE(?m) AS ?message) WHERE {{
  GRAPH <{g}> {{ ?r a <{SH}ValidationResult> ; <{SH}resultSeverity> ?severity ;
                 <{SH}sourceConstraintComponent> ?component .
                 OPTIONAL {{ ?r <{SH}sourceShape> ?shape }} OPTIONAL {{ ?r <{SH}resultMessage> ?m }} }} }}
GROUP BY ?shape ?component ?severity ORDER BY DESC(?n) LIMIT {int(limit) * 3}""")
    rank = {"violation": 3, "warning": 2, "info": 1}
    out = [{"shape": value(r.get("shape")), "component": value(r.get("component")),
            "severity": SEVERITY_NAME.get(value(r.get("severity")), "info"), "count": value(r.get("n")),
            "message": value(r.get("message"))} for r in rows]
    out.sort(key=lambda x: (-rank[x["severity"]], -x["count"], x["shape"] or ""))
    return out[:limit]


def _code(graph: str) -> str:
    return "".join(c for c in graph.rstrip("/").rsplit("/", 1)[-1] if c.isalnum() or c in "-_") or "dataset"


def _graph_turtle(env: str, graph: str) -> bytes | None:
    try:
        r = _http.get(f"{tt(env)}/data", params={"graph": graph}, headers={"Accept": "text/turtle"})
    except httpx.HTTPError as e:
        raise HTTPException(502, f"TripleTrail: {e}")
    if r.status_code == 404:
        return None
    if r.status_code >= 400:
        raise HTTPException(502, f"TripleTrail: {r.status_code}")
    return r.content


def summary_file(env: str, graph: str) -> Path:
    """The worker's results per rule of a graph's last check (worker/atlas/quality2.py summary_path)."""
    return REPORT_DIR / env / f"{hashlib.sha256(graph.encode()).hexdigest()[:32]}.summary.json"


def html_report(env: str, graph: str) -> Path:
    """The worker's gzipped shacl-report viewer of a graph's report (worker/atlas/quality2.py html_path)."""
    return REPORT_DIR / env / f"{hashlib.sha256(graph.encode()).hexdigest()[:32]}.html.gz"


@app.get("/api/quality/report")
def quality_report(env: str, graph: str, format: str = Query("ttl", pattern="^(ttl|html)$"), download: bool = False,
                   version: str | None = None):
    """The dataset's sh:ValidationReport (Turtle), or shacl-report's HTML viewer of it (under one
    of the compared shapes versions with `version`)."""
    _env(env)
    v = _version(env, version)
    tag = f"-{re.sub(r'[^A-Za-z0-9._-]+', '_', v['tag'])}" if v else ""
    name = f"rinf-atlas-{env}-{_code(graph)}{tag}-shacl-report"
    if format == "html":
        path = version_file(env, v["tag"], iri_ok(graph), ".html.gz") if v else html_report(env, iri_ok(graph))
        if not path.is_file():
            raise HTTPException(404, "no HTML report for this dataset (too many results, or shacl-report not installed)")
        # Inline, in a sandbox: the page is generated by shacl-report from data published by others.
        # The sandbox has an opaque origin without web storage, which YASGUI needs (#96).
        headers = {"Content-Security-Policy": "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox "
                                              "allow-downloads allow-modals allow-forms"}
        if download:
            headers["Content-Disposition"] = f'attachment; filename="{name}.html"'
        return Response(with_storage_shim(gzip.decompress(path.read_bytes())), media_type="text/html; charset=utf-8",
                        headers=headers)
    if v:
        path = version_file(env, v["tag"], iri_ok(graph), ".ttl.gz")
        body = gzip.decompress(path.read_bytes()) if path.is_file() else None
    else:
        body = _graph_turtle(env, QA_PREFIX + iri_ok(graph))
    if not body:
        raise HTTPException(404, "no validation report for this dataset")
    return Response(body, media_type="text/turtle; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.ttl"'})


@app.get("/api/quality/shapes")
def quality_shapes(env: str):
    """ERA's SHACL shapes graph the datasets were validated with (Turtle)."""
    e = _env(env)
    g = (e.get("quality") or {}).get("shapes_graph") or "http://data.europa.eu/949/graph/rinf/shacl"
    body = _graph_turtle(env, g)
    if not body:
        raise HTTPException(404, "shapes not loaded yet")
    return Response(body, media_type="text/turtle; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="era-shacl-shapes-{env}.ttl"'})


@app.get("/api/shapes")
def shapes(env: str | None = None):
    """The facet shapes this instance was configured with (shapes/), and the classes each file defines."""
    d = defs(env or next(iter(_envs)))
    by_file: dict[str, list[dict]] = {}
    for c in d["classes"]:
        if c.get("shape_file"):
            by_file.setdefault(c["shape_file"], []).append({"class": c["class"], "label": c["label"]})
    return [{"name": n, "size": size, "classes": by_file.get(n, [])} for n, size in sorted(d["files"].items())]


@app.get("/api/shapes/file")
def shape_file(name: str, download: bool = False):
    """One facet shape file, as written in shapes/ (Turtle)."""
    path = (SHAPES_DIR / name).resolve()
    if SHAPES_DIR.resolve() not in path.parents or path.suffix != ".ttl" or not path.is_file():
        raise HTTPException(404, "no such shape file")
    headers = {"Content-Disposition": f'attachment; filename="{path.name}"'} if download else {}
    return Response(path.read_bytes(), media_type="text/turtle; charset=utf-8", headers=headers)


def _term(b: dict) -> dict:
    t = {"type": "uri" if b["type"] == "uri" else "bnode" if b["type"] == "bnode" else "literal", "value": b["value"]}
    if b.get("datatype"):
        t["datatype"] = b["datatype"]
    if b.get("xml:lang"):
        t["lang"] = b["xml:lang"]
    return t


FEATURE_RESULTS = 200
FEATURE_KINDS = ("terms", "range", "boolean", "link")


def _local(v: str) -> str:
    return v.rstrip("/#").rsplit("/", 1)[-1].rsplit("#", 1)[-1]


def iri_of_id(env: str, cls: str, id_: int) -> str | None:
    """A low-zoom tile's feature number back to its IRI (TripleTrail's /tiles/iris)."""
    try:
        r = _http.get(f"{tt(env)}/tiles/iris/{cls}", params={"id": str(id_)})
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"TripleTrail: {e}")
    hits = r.json().get(str(id_)) or []
    return hits[0] if hits else None


def _geometry(env: str, cls: str, iri: str):
    # TripleTrail writes the %, # and ? of an IRI percent-encoded in the id (tripletrail#2615)
    id_ = re.sub("[%#?]", lambda m: quote(m[0]), iri)
    try:
        r = _http.get(f"{tt(env)}/ogc/collections/{cls}/items/{quote(id_, safe='')}",
                      headers={"Accept": "application/geo+json"})
    except httpx.HTTPError:
        return None
    return r.json().get("geometry") if r.status_code == 200 else None


@app.get("/api/feature")
def feature(env: str, iri: str | None = None, id: int | None = None, cls: str | None = Query(None, alias="class")):
    """One feature: its classes, dataset, facet values (with labels), geometry and data quality results."""
    _env(env)
    d = defs(env)
    if not iri:
        if id is None or not cls:
            raise HTTPException(400, "iri, or id and class, required")
        if cls not in {c["class"] for c in d["classes"]}:  # it goes into TripleTrail's path: known classes only
            raise HTTPException(404, "unknown class")
        iri = iri_of_id(env, cls, id)
        if not iri:
            raise HTTPException(404, "no feature with this number")
    iri_ok(iri)
    by_iri = {c["class_iri"]: c for c in d["classes"]}
    rows = select(env, f"""SELECT DISTINCT ?c ?g WHERE {{ GRAPH ?g {{ <{iri}> a ?c }} {NOT_REPORTS} }}""")
    classes = [by_iri[r["c"]["value"]] for r in rows if r["c"]["value"] in by_iri]
    if not classes:
        raise HTTPException(404, "feature not indexed")
    keys = [c["class"] for c in classes]
    graph = next((r["g"]["value"] for r in rows if r["c"]["value"] in by_iri), None)
    facets = [f for f in d["facets"] if f["class"] in keys + ["*"] and f.get("path")
              and (f["kind"] in FEATURE_KINDS or f.get("identifier"))]
    seen, unique = set(), []
    for f in facets:
        if f["key"] not in seen:
            seen.add(f["key"])
            unique.append(f)
    parts = [f"{{ BIND({lit(f['key'])} AS ?k) <{iri}> {f['path']} ?v }}" for f in unique]
    values: dict[str, list] = {}
    if parts:
        q = f"""SELECT ?k ?v ?l WHERE {{ {' UNION '.join(parts)}
  OPTIONAL {{ ?v <{RDFS_LABEL}>|<{SKOS_PREF}> ?l FILTER(lang(?l) = 'en' || lang(?l) = '') }} }} LIMIT 5000"""
        for r in select(env, q):
            k, v = r["k"]["value"], r["v"]
            out = values.setdefault(k, [])
            if any(x["value"] == _typed(v) for x in out):
                continue
            out.append({"value": _typed(v), "label": validity2.strip_period(value(r.get("l")) or _show(v))})
    kinds = {f["key"]: f["kind"] for f in unique}
    labels = {f["key"]: f["label"] for f in unique}
    c0 = classes[0]
    values.pop(validity2.KEY, None)  # in `validity`
    # the codes that identify it in RINF (atlas:identifier): apart from the facets, which leave text out
    identifiers = [{"key": f["key"], "label": f["label"], "values": [x["value"] for x in values[f["key"]]]}
                   for f in sorted(unique, key=lambda f: f["position"] or 0) if f.get("identifier") and f["key"] in values]
    values = {k: v for k, v in values.items() if kinds[k] in FEATURE_KINDS}
    label = next((x["label"] for x in values.get("name", [])), None)
    if not label:
        lr = select(env, f"SELECT ?l WHERE {{ <{iri}> <{RDFS_LABEL}>|<{SKOS_PREF}> ?l }} LIMIT 1")
        label = value(lr[0].get("l")) if lr else _local(iri)
    label = validity2.strip_period(label)
    known = {r["graph"]: r for r in datasets_of(env)}
    ds = known.get(graph, {})
    holders = {r["g"]["value"] for r in rows if r["c"]["value"] in by_iri} | _reported_in(env, iri)
    others = [known[g] for g in sorted(holders - {graph}) if g in known and known[g]["status"] != "removed"]
    return {"iri": iri, "label": label, "classes": keys, "class_iri": c0["class_iri"], "graph_iri": graph,
            "provider": ds.get("provider"), "dataset": ds.get("title"), "geometry_source": None,
            "identifiers": identifiers,
            "position": {"source": None, "rules": c0.get("position_rules"), "shape_file": c0.get("shape_file"),
                         "links": [], "more_links": False},
            "facets": values, "facet_labels": {k: labels[k] for k in values},
            "facet_kinds": {k: kinds[k] for k in values}, "validity": validity2.of_feature(env, iri),
            "geometry": _geometry(env, c0["class"], iri),
            "quality": {**_feature_quality(env, iri, graph, ds),
                        "others": [{"graph_iri": r["graph"], "provider": r["provider"], "dataset": r["title"],
                                    **_feature_quality(env, iri, r["graph"], r)} for r in others]}}


def _reported_in(env: str, iri: str) -> set[str]:
    """The datasets with a result on an element, also one that only refers to it: the quality facet counts
    all of them (rinf-atlas#425)."""
    rows = select(env, f"""SELECT DISTINCT ?g ?d WHERE {{
  {{ GRAPH ?g {{ ?r <{SH}focusNode> <{iri}> }} FILTER(STRSTARTS(STR(?g), "{QA_PREFIX}")) }}
  UNION {{ GRAPH <{REPORT_GRAPHS}> {{ ?r <{SH}focusNode> <{iri}> ; <{ATLAS}dataset> ?d }} }} }}""")
    return {r["d"]["value"] if "d" in r else r["g"]["value"].removeprefix(QA_PREFIX) for r in rows}


def _typed(b: dict):
    v, dt = b["value"], b.get("datatype", "")
    if b["type"] != "literal":
        return v
    if dt == XSD + "boolean":
        return v in ("true", "1")
    if dt in (XSD + "integer", XSD + "int", XSD + "long", XSD + "short", XSD + "nonNegativeInteger"):
        return int(v)
    if dt in (XSD + "double", XSD + "decimal", XSD + "float"):
        return float(v)
    return v


def _show(b: dict) -> str:
    v = _typed(b)
    if v is True:
        return "Yes"
    if v is False:
        return "No"
    return _local(v) if b["type"] == "uri" else str(v)


def _feature_quality(env: str, iri: str, graph: str | None, ds: dict) -> dict:
    """The data quality of an element in one dataset."""
    results, worst, missing = [], None, 0  # `missing`: not in the report
    if graph:
        rows = select(env, f"""SELECT ?sev ?shape ?comp ?path ?val ?msg WHERE {{ GRAPH <{QA_PREFIX}{graph}> {{
  ?r <{SH}focusNode> <{iri}> ; <{SH}resultSeverity> ?sev .
  OPTIONAL {{ ?r <{SH}sourceShape> ?shape }} OPTIONAL {{ ?r <{SH}sourceConstraintComponent> ?comp }}
  OPTIONAL {{ ?r <{SH}resultPath> ?path }} OPTIONAL {{ ?r <{SH}value> ?val }} OPTIONAL {{ ?r <{SH}resultMessage> ?msg }} }} }}
LIMIT {FEATURE_RESULTS + 1}""")
        for r in rows[:FEATURE_RESULTS]:
            v = r.get("val")
            results.append({"severity": SEVERITY_NAME.get(value(r.get("sev")), "info"), "message": value(r.get("msg")),
                            "path": value(r.get("path")), "shape": value(r.get("shape")),
                            "component": value(r.get("comp")),
                            "value": (f"<{v['value']}>" if v["type"] == "uri" else json.dumps(v["value"])) if v else None})
        truncated = len(rows) > FEATURE_RESULTS
        # Its results that the report leaves out, and the worst severity of all (worker/atlas/quality2.py).
        more = select(env, f"""SELECT ?sev ?n WHERE {{ GRAPH <{REPORT_GRAPHS}> {{
  ?r <{SH}focusNode> <{iri}> ; <{SH}resultSeverity> ?sev ; <{ATLAS}dataset> <{graph}> ; <{ATLAS}resultsLeftOut> ?n }} }} LIMIT 1""")
        if more:
            worst, missing = SEVERITY_NAME.get(value(more[0]["sev"]), "info"), int(more[0]["n"]["value"])
        else:
            worst = next((s for s in SEVERITY_NAME.values() if any(r["severity"] == s for r in results)), None)
    else:
        truncated = False
    status = ds.get("qa_status")
    return {"status": None if status is None else "failed" if status == "failed" else
            "skipped" if status == "skipped" else "ok",
            "checked_at": ds.get("qa_at"), "note": ds.get("qa_note"), "shapes": None,
            "results": results, "truncated": truncated, "worst": worst, "left_out": missing,
            "incomplete": incomplete(env, [ds])[graph] if ds else False,
            "report": status not in (None, "skipped", "failed"),
            "html": bool(graph) and html_report(env, graph).is_file()}


@app.get("/api/describe")
def describe(env: str, iri: str, direction: str = Query("out", pattern="^(out|in)$"),
             limit: int = Query(1000, ge=1, le=5000)):
    """The triples of an IRI (or those pointing to it), with labels, from the environment's own dataset."""
    _env(env)
    iri_ok(iri)

    def run():
        if direction == "out":
            rows = select(env, f"SELECT DISTINCT ?p ?o WHERE {{ GRAPH ?g {{ <{iri}> ?p ?o }} {NOT_REPORTS} }} LIMIT {limit + 1}")
            triples = [{"s": iri, "p": b["p"]["value"], "o": _term(b["o"])} for b in rows]
        else:
            rows = select(env, f"SELECT DISTINCT ?s ?p WHERE {{ GRAPH ?g {{ ?s ?p <{iri}> }} {NOT_REPORTS} }} LIMIT {limit + 1}")
            triples = [{"s": b["s"]["value"], "p": b["p"]["value"], "o": {"type": "uri", "value": iri},
                        "s_type": b["s"]["type"]} for b in rows]
        truncated = len(triples) > limit  # one more than asked tells a cut list from one that just fits
        triples = triples[:limit]
        iris = {iri} | {t["p"] for t in triples} | {t["s"] for t in triples}
        iris |= {t["o"]["value"] for t in triples if t["o"]["type"] == "uri"}
        vals = " ".join(f"<{i}>" for i in sorted(iris) if i.startswith(("http", "urn:")) and ">" not in i)
        labels = {}
        if vals:
            for b in select(env, f"""SELECT ?x ?l WHERE {{ VALUES ?x {{ {vals} }}
                ?x <{RDFS_LABEL}>|<{SKOS_PREF}> ?l FILTER(lang(?l) = 'en' || lang(?l) = '') }}"""):
                labels.setdefault(b["x"]["value"], b["l"]["value"])
        return {"iri": iri, "direction": direction, "triples": triples, "labels": labels,
                "truncated": truncated}
    return cached(("describe", env, iri, direction, limit), 600, run)


# --- the rest, in their own modules -------------------------------------------------------------
# Extra map layers configured by the deployer (config/layers.yaml): 1.x's module, it needs no database.
from app import layers as extra_layers  # noqa: E402
from app.sandbox import with_storage_shim  # noqa: E402

from . import compat2, eratv2, exports2, profile2, quick2, results2, validity2, views2  # noqa: E402

app.include_router(extra_layers.router)
app.include_router(profile2.router)
app.include_router(compat2.router)
STARTUP.append(compat2.warm)  # the vehicle check index, read before anyone asks for it
STARTUP.append(profile2.warm)  # the national lines and their sections, for line profiles
app.include_router(views2.router)
app.include_router(exports2.router)
app.include_router(quick2.router)
app.include_router(results2.router)
app.include_router(eratv2.router)
