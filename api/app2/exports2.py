"""Export jobs for 2.0 (docs/export.md): queue, follow and download exports the worker writes.

As 1.x's api/app/exports.py, with the jobs as `atlas:Export` records in the `atlas` dataset
(worker/atlas/state.py) instead of the `export` table. The selection is stored as TripleTrail
map API parameters (the query state as web/src/tt.ts sends it); the worker (atlas.exporter2)
pages TripleTrail's features with them, resolves every element over SPARQL and writes the file
to the exports volume, which this service mounts read only.

  POST   /api/exports                   queue an export        -> the export
  GET    /api/exports/profiles?env=     export profiles, formats, limits
  GET    /api/exports/{id}              status and progress
  GET    /api/exports/{id}/download     the file (when done)
  GET    /api/exports/{id}/recipe       how the file was made (text)
  DELETE /api/exports/{id}              cancel (or forget) an export
"""
from __future__ import annotations

import json
import os
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

import httpx
from app.query import QueryState
from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import main as m
from .views2 import tt_params

router = APIRouter()

EXPORT_DIR = Path(os.environ.get("ATLAS_EXPORTS", "/data/exports"))
# 0 = no limit on the number of elements per export.
MAX_ENTITIES = int(os.environ.get("ATLAS_EXPORT_MAX_ENTITIES") or 0)
QUEUE_LIMIT = int(os.environ.get("ATLAS_EXPORT_QUEUE") or 20)
PROFILES_KEY = "export-profiles"
HAS_PART = "http://data.europa.eu/949/hasPart"

FORMATS = [
    {"key": "ttl", "label": "Turtle", "kind": "rdf", "ext": "ttl",
     "description": "Resolved RDF: every element with its components (net references, geometries, validity, contact line systems…)."},
    {"key": "nt", "label": "N-Triples", "kind": "rdf", "ext": "nt",
     "description": "The same triples one per line; the simplest to stream into any triple store."},
    {"key": "jsonld", "label": "JSON-LD", "kind": "rdf", "ext": "jsonld",
     "description": "One nested JSON object per element, components embedded, referenced elements and concepts with their labels."},
    {"key": "csv", "label": "CSV", "kind": "table", "ext": "csv",
     "description": "One table; columns from the chosen profile, or one row per value (long)."},
    {"key": "xlsx", "label": "Excel", "kind": "table", "ext": "xlsx",
     "description": "One sheet per class with the profile's columns, plus an Export sheet describing the query."},
    {"key": "geojson", "label": "GeoJSON", "kind": "gis", "ext": "geojson",
     "description": "FeatureCollection with the map's geometry and the profile's columns as properties."},
    {"key": "gpkg", "label": "GeoPackage", "kind": "gis", "ext": "gpkg",
     "description": "One layer per class for QGIS or ArcGIS, with the profile's columns."},
]
RDF = {"ttl", "nt", "jsonld"}
# As the README's "Licence and data" and the About dialog (web/src/about.ts) say it.
SOURCE = "European Union Agency for Railways (ERA), Register of Infrastructure (RINF)"
TERMS = ("The infrastructure managers who submit the data remain responsible for it, and ERA's RINF terms of use apply:",
         "https://www.era.europa.eu/system/files/2022-11/rinf_terms_of_use_en.pdf")
MEDIA = {"ttl": "text/turtle; charset=utf-8", "nt": "application/n-triples; charset=utf-8",
         "jsonld": "application/ld+json", "csv": "text/csv; charset=utf-8",
         "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "geojson": "application/geo+json", "gpkg": "application/geopackage+sqlite3"}

# The atlas:Export record (worker/atlas/state.py RECORDS["atlas:Export"]): field -> (property, kind).
FIELDS = {
    "env": ("env", "str"), "request": ("request", "str"), "status": ("status", "str"),
    "total": ("total", "int"), "done": ("done", "int"), "bytes": ("bytes", "int"),
    "filename": ("filename", "str"), "path": ("path", "str"), "warning": ("warning", "str"),
    "error": ("error", "str"), "datasets": ("datasets", "str"), "created_at": ("createdAt", "dt"),
    "started_at": ("startedAt", "dt"), "finished_at": ("finishedAt", "dt"), "expires_at": ("expiresAt", "dt"),
}
_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class ExportRequest(BaseModel):
    state: QueryState
    format: str = Field(pattern="^(ttl|nt|jsonld|csv|xlsx|geojson|gpkg)$")
    profile: str | None = None
    include: list[str] | None = None
    values: str = Field("label", pattern="^(label|iri|both)$")
    headers: str = Field("label", pattern="^(label|rinf|path)$")
    shape: str = Field("wide", pattern="^(wide|long)$")
    parts: bool = False
    gzip: bool = False
    # The app's link to this selection, for the citation in the recipe.
    link: str | None = Field(None, pattern=r"^https?://[^\s<>\"]+$", max_length=20000)


def _iri(eid: str) -> str:
    if not _ID.match(eid):
        raise HTTPException(404, "unknown export")
    return f"urn:atlas:export:{eid}"


def _lit(v, kind: str) -> str:
    if kind == "int":
        return f'"{int(v)}"^^<{m.XSD}integer>'
    if kind == "dt":
        return f'"{v.isoformat()}"^^<{m.XSD}dateTime>'
    return m.lit(str(v))


def _set(eid: str, **fields) -> None:
    """Replace these fields of the record (as State._set in the worker)."""
    iri, a = _iri(eid), m.ATLAS
    old = " ".join(f"<{iri}> <{a}{FIELDS[f][0]}> ?o{i} ." for i, f in enumerate(fields))
    where = " ".join(f"OPTIONAL {{ <{iri}> <{a}{FIELDS[f][0]}> ?o{i} }}" for i, f in enumerate(fields))
    new = " ".join(f"<{iri}> <{a}{FIELDS[f][0]}> {_lit(v, FIELDS[f][1])} ." for f, v in fields.items() if v is not None)
    m.update(m.STATE, f"DELETE {{ {old} }} INSERT {{ <{iri}> a <{a}Export> . {new} }} WHERE {{ {where} }}")


def _records(where: str) -> list[dict]:
    a = m.ATLAS
    opt = " ".join(f"OPTIONAL {{ ?r <{a}{p}> ?{f} }}" for f, (p, _) in FIELDS.items())
    rows = m.select(m.STATE, f"SELECT ?r {' '.join('?' + f for f in FIELDS)} WHERE {{ ?r a <{a}Export> . {where} {opt} }}")
    return [{"id": r["r"]["value"].rsplit(":", 1)[-1], **{f: m.value(r.get(f)) for f in FIELDS}} for r in rows]


def _row(eid: str) -> dict:
    rows = _records(f"FILTER(?r = <{_iri(eid)}>)")
    if not rows:
        raise HTTPException(404, "unknown export")
    r = rows[0]
    r["request"] = json.loads(r["request"] or "{}")
    r["datasets"] = json.loads(r["datasets"]) if r["datasets"] else None
    return r


def _iso(t):
    if isinstance(t, str):
        return t
    return t.isoformat() if t else None


def _public(r: dict) -> dict:
    req = r["request"]
    status = r["status"]
    return {
        "id": r["id"], "env": r["env"], "status": status,
        "format": req.get("format"), "profile": req.get("profile"), "shape": req.get("shape"),
        "values": req.get("values"), "headers": req.get("headers"), "parts": bool(req.get("follow")),
        "gzip": bool(req.get("gzip")), "state": req.get("state"),
        "total": r["total"], "done": r["done"], "bytes": r["bytes"], "filename": r["filename"],
        "warning": r["warning"], "error": r["error"],
        "created_at": _iso(r["created_at"]), "started_at": _iso(r["started_at"]),
        "finished_at": _iso(r["finished_at"]), "expires_at": _iso(r["expires_at"]),
        "download": f"/api/exports/{r['id']}/download" if status == "done" else None,
        "recipe": f"/api/exports/{r['id']}/recipe",
    }


def _profiles(env: str) -> list[dict]:
    text = m.setting(env, PROFILES_KEY)
    return json.loads(text) if text else []


def selection(st: QueryState, d: dict) -> list[tuple[str, str]]:
    """TripleTrail's map API parameters for the query state (every class when none is chosen)."""
    classes = st.classes or [c["class"] for c in d["classes"]]
    return [p for p in tt_params(st, classes) if p[0] != "measure"]


def count(env: str, params: list[tuple[str, str]]) -> int:
    try:
        r = m._http.get(f"{m.tt(env)}/tiles/features", params=[*params, ("limit", "1")])
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"TripleTrail: {e}")
    return int(r.json().get("total") or 0)


@router.get("/api/exports/profiles", tags=["Exports"])
def profiles(env: str):
    """Export profiles (shapes/export/*.ttl, which the worker publishes), with the column tree per
    class, plus the formats and limits of this instance."""
    m._env(env)
    d = m.defs(env)
    by_iri = {c["class_iri"]: c["class"] for c in d["classes"]}
    out = []
    for p in _profiles(env):
        classes = {}
        for iri, cp in (p.get("classes") or {}).items():
            key = by_iri.get(iri)
            if key:
                classes[key] = {"label": cp["label"], "columns": cp["columns"]}
        out.append({"key": p["key"], "label": p["label"], "comment": p.get("comment"), "classes": classes})
    return {"profiles": out, "formats": FORMATS,
            "limits": {"max_entities": MAX_ENTITIES or None, "queue": QUEUE_LIMIT},
            "parts_predicate": HAS_PART}


@router.post("/api/exports", status_code=202, tags=["Exports"])
def create(req: ExportRequest):
    """Queues an export of every feature matching the query state. The worker runs it; poll
    GET /api/exports/{id} until `status` is `done`, then fetch `download`."""
    st = req.state
    m._env(st.env)
    d = m.defs(st.env)
    params = selection(st, d)
    n = count(st.env, params)
    if n == 0:
        raise HTTPException(400, "nothing matches this selection")
    if MAX_ENTITIES and n > MAX_ENTITIES:
        raise HTTPException(413, f"this instance limits exports to {MAX_ENTITIES} elements ({n} selected); narrow the selection")
    needs_profile = req.format in ("geojson", "gpkg") or (req.format in ("csv", "xlsx") and req.shape == "wide")
    if needs_profile:
        keys = {p["key"] for p in _profiles(st.env)}
        if not keys:
            raise HTTPException(503, "no export profile is published on this instance yet (shapes/export/*.ttl)")
        if req.profile and req.profile not in keys:
            raise HTTPException(400, f"unknown export profile {req.profile!r}")
    pending = m.select(m.STATE, f"""SELECT (COUNT(?r) AS ?n) WHERE {{ ?r a <{m.ATLAS}Export> ;
  <{m.ATLAS}status> ?s FILTER(?s IN ("queued", "running")) }}""")
    if pending and int(m.value(pending[0].get("n")) or 0) >= QUEUE_LIMIT:
        raise HTTPException(429, "too many exports are queued right now; try again in a few minutes")
    state = {k: v for k, v in json.loads(st.model_dump_json()).items() if v not in (None, [], {})}
    request = {
        "env": st.env, "format": req.format, "sql": "", "params": params, "state": state,
        "profile": req.profile if req.format not in RDF else None,
        "include": req.include if req.format not in RDF and req.shape == "wide" else None,
        "values": req.values, "headers": req.headers, "shape": req.shape if req.format in ("csv", "xlsx") else "wide",
        "follow": [HAS_PART] if req.parts else [], "gzip": bool(req.gzip and req.format not in ("xlsx", "gpkg")),
        "link": req.link, "version": m.VERSION if m.VERSION != "dev" else None,
    }
    eid = secrets.token_urlsafe(12)
    _set(eid, env=st.env, request=json.dumps(request), status="queued", total=n, done=0,
         created_at=datetime.now(UTC))
    return _public(_row(eid))


@router.get("/api/exports/{eid}", tags=["Exports"])
def status(eid: str):
    return _public(_row(eid))


@router.get("/api/exports/{eid}/download", tags=["Exports"])
def download(eid: str):
    r = _row(eid)
    if r["status"] != "done":
        raise HTTPException(409, f"export is {r['status']}")
    path = EXPORT_DIR / (r["path"] or "")
    if not r["path"] or "/" in r["path"] or not path.is_file():
        raise HTTPException(410, "the file is no longer available")
    fmt = r["request"].get("format")
    media = "application/gzip" if r["request"].get("gzip") else MEDIA.get(fmt, "application/octet-stream")
    return FileResponse(path, media_type=media, filename=r["filename"] or path.name,
                        headers={"Cache-Control": "private, max-age=3600"})


def _citation(r: dict) -> list[str]:
    req = r["request"]
    atlas = " ".join(filter(None, ["RINF Atlas", req.get("version")]))
    cite = f"{SOURCE}, retrieved through {atlas} on {_iso(r['finished_at'] or r['created_at'])[:10]}"
    return ["Source, terms and citation", "-" * 26,
            f"Source:    {SOURCE}" + (", the datasets above" if r["datasets"] else ""),
            f"Terms:     {TERMS[0]}", f"           {TERMS[1]}",
            f"Citation:  {cite}" + (f", {req['link']}" if req.get("link") else ""), ""]


@router.get("/api/exports/{eid}/recipe", response_class=PlainTextResponse, tags=["Exports"])
def recipe(eid: str):
    """How the export was made, so anyone can reproduce or verify it against ERA's endpoint."""
    r = _row(eid)
    req = r["request"]
    env = m._env(r["env"])
    lines = [
        "RINF Atlas export recipe", "=" * 24, "",
        f"Export:       {r['id']}  ({r['status']})",
        f"Created:      {_iso(r['created_at'])}",
        f"Environment:  {r['env']}  (ERA SPARQL endpoint: {env.get('sparql')})",
        f"Format:       {req.get('format')}" + (f", profile {req.get('profile')!r}" if req.get("profile") else "")
        + (f", {req.get('shape')} table" if req.get("format") in ("csv", "xlsx") else ""),
        f"Options:      values={req.get('values')}, headers={req.get('headers')}, parts={'yes' if req.get('follow') else 'no'}",
        f"Elements:     {r['total'] if r['total'] is not None else '?'}",
        "", "Selection (RINF Atlas query state; classes, facet filters, search, datasets, map view):",
        "  " + json.dumps(req.get("state"), ensure_ascii=False),
        "", "As TripleTrail map API parameters (GET " + m.TT_PUBLIC + "/" + m.ds(r["env"]) + "/tiles/features):",
        "  " + "&".join(f"{k}={v}" for k, v in req.get("params") or []),
        "",
    ]
    if r["datasets"]:
        lines.append("Datasets read (named graphs of the ERA repository, with the dataset explorer fingerprint):")
        for ds in r["datasets"]:
            lines.append(f"  {ds['graph']}  provider={ds.get('provider') or '-'}  modified={ds.get('modified') or '-'}  "
                         f"fingerprint={ds.get('fingerprint') or '-'}")
        lines.append("")
    if r["warning"]:
        lines += [f"Warning: {r['warning']}", ""]
    lines += _citation(r)
    lines += [
        "Method",
        "------",
        "1. TripleTrail (RINF Atlas's copy of ERA's named graphs) selects the elements matching the selection",
        "   with the parameters above; each belongs to one provider graph G.",
        "2. Each element is read from G in batches, hop by hop:",
        "     SELECT ?s ?p ?o WHERE { GRAPH <G> { VALUES ?s { <iri> ... } ?s ?p ?o } }",
        "   Every IRI object is classified with",
        "     SELECT ?o ?t WHERE { GRAPH <G> { VALUES ?o { <iri> ... } ?o a ?t } }",
        "   - typed as an infrastructure element (rdfs:subClassOf* era:InfrastructureElement): kept as a reference"
        + (" (except the objects of era:hasPart, which are resolved one level too);" if req.get("follow") else ";"),
        "   - anything else with triples in G (net references, geometries, validity periods, contact line systems,",
        "     ETCS, load capabilities, documents...): resolved the same way, up to 8 hops;",
        "   - a concept (skos:Concept in G), or without triples in G (concepts, countries, organisations,\n"
        "     external documents): a reference.",
        "3. References get a label: skos:prefLabel or rdfs:label from any graph",
        "     SELECT ?i ?l WHERE { VALUES ?i { <iri> ... } ?i skos:prefLabel|rdfs:label ?l }",
    ]
    if req.get("format") not in RDF:
        lines += [
            "4. Geometry: the map's (TripleTrail's OGC API items of the element's class).",
            f"5. Table columns come from the export profile {req.get('profile') or 'full'!r} (shapes/export/*.ttl): each column is a",
            "   SHACL property path read from the resolved description; several values are joined with '; '."
            if req.get("shape") != "long" else
            "5. The long table has one row per value, with the property path from the element (dotted local names).",
        ]
    lines += ["", "To check an element against ERA directly, run on the endpoint above:",
              "  SELECT ?s ?p ?o WHERE { GRAPH <G> { <element IRI> ?p ?o . BIND(<element IRI> AS ?s) } }",
              "and repeat for each component IRI it points to.", ""]
    return "\n".join(lines)


@router.delete("/api/exports/{eid}", status_code=204, tags=["Exports"])
def cancel(eid: str):
    """Cancels a queued or running export (the worker stops at its next batch), or expires a finished
    one; the worker deletes the file (this service mounts the exports folder read only)."""
    r = _row(eid)
    now = datetime.now(UTC)
    if r["status"] in ("queued", "running"):
        _set(eid, status="cancelled", finished_at=now)
    else:
        _set(eid, status="expired", expires_at=now)
    return Response(status_code=204)
