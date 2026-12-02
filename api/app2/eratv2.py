"""ERATV vehicle types for the vehicle check on 2.0 (docs/eratv.md), as 1.x's api/app/eratv.py.

The types and lookups are `atlas:EratvType` and `atlas:EratvRequest` records in TripleTrail's
`atlas` dataset (worker/atlas/state.py, worker/atlas/eratv/store2.py). The api never contacts
ERATV: it queues a lookup (a Type ID, or an uploaded XML export) and the worker does it.

A file a user uploads is not trusted: it never replaces a type fetched from ERATV, it does not
answer a later lookup of that Type ID and it is not listed (`source = upload`).

  GET  /api/eratv                         whether lookups are on, how many types are stored
  GET  /api/eratv/types?q=                stored types (name or Type ID), without uploads
  GET  /api/eratv/types/{type_id}         one stored type: summary, Turtle, values not converted
  POST /api/eratv/types/{type_id}/fetch   look a type up (stored: answers at once)
  POST /api/eratv/upload?filename=        an XML export downloaded from ERATV (request body)
  GET  /api/eratv/requests/{id}           how a lookup is going
"""
from __future__ import annotations

import base64
import json
import os
import re
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, Request

from . import main as m

router = APIRouter()

LOOKUP = (os.environ.get("ATLAS_ERATV_LOOKUP") or "1").strip().lower() not in ("0", "false", "no", "off")
TYPE_ID = re.compile(r"^\d{2}-\d{3}-\d{4}-\d(?:-\d{3}){1,2}$")
RID = re.compile(r"^[0-9a-f]{32}$")
QUEUE_LIMIT = 20
MAX_UPLOAD = 5 * 1024 * 1024
VIEW_URL = "https://eratv.era.europa.eu/Eratv/Home/View/"
A = m.ATLAS


def _type_id(raw: str) -> str:
    tid = raw.strip()
    if not TYPE_ID.match(tid):
        raise HTTPException(400, "a Type ID looks like 11-256-0001-3-002-001")
    return tid


def _type_iri(tid: str) -> str:
    return f"urn:atlas:eratv:type:{tid}"


def _req_iri(rid: str) -> str:
    return f"urn:atlas:eratv:request:{rid}"


def _dt(v) -> str:
    return f'"{v.isoformat()}"^^<{m.XSD}dateTime>'


def _request(iri: str) -> dict:
    fields = ("type_id", "status", "reason", "message", "requested_at", "finished_at")
    props = {"type_id": "typeId", "status": "status", "reason": "reason", "message": "message",
             "requested_at": "requestedAt", "finished_at": "finishedAt"}
    opt = " ".join(f"OPTIONAL {{ <{iri}> <{A}{props[f]}> ?{f} }}" for f in fields)
    rows = m.select(m.STATE, f"SELECT * WHERE {{ <{iri}> a <{A}EratvRequest> . {opt} }}")
    if not rows:
        raise HTTPException(404, "no such lookup (they are kept for a day)")
    r = {f: m.value(rows[0].get(f)) for f in fields}
    return {"id": iri.rsplit(":", 1)[-1], "typeId": r["type_id"], "status": r["status"], "reason": r["reason"],
            "message": r["message"], "requestedAt": r["requested_at"], "finishedAt": r["finished_at"]}


def _queue(type_id: str | None, xml: bytes | None = None, filename: str | None = None, refresh: bool = False) -> dict:
    busy = m.select(m.STATE, f"""SELECT (COUNT(?r) AS ?n) WHERE {{ ?r a <{A}EratvRequest> ; <{A}status> ?s
  FILTER(?s IN ("queued", "running")) }}""")
    if busy and int(m.value(busy[0].get("n")) or 0) >= QUEUE_LIMIT:
        raise HTTPException(429, "many ERATV lookups are waiting; try again in a minute")
    if xml is None:
        same = m.select(m.STATE, f"""SELECT ?r WHERE {{ ?r a <{A}EratvRequest> ; <{A}typeId> {m.lit(type_id)} ;
  <{A}status> ?s ; <{A}requestedAt> ?at FILTER(?s IN ("queued", "running"))
  FILTER NOT EXISTS {{ ?r <{A}xml> ?x }} }} ORDER BY ?at LIMIT 1""")
        if same:
            return _request(same[0]["r"]["value"])
    iri = _req_iri(uuid.uuid4().hex)
    triples = [f"<{iri}> a <{A}EratvRequest>", f'<{iri}> <{A}status> "queued"',
               f"<{iri}> <{A}requestedAt> {_dt(datetime.now(UTC))}",
               f'<{iri}> <{A}refresh> "{1 if refresh else 0}"^^<{m.XSD}integer>']
    if type_id:
        triples.append(f"<{iri}> <{A}typeId> {m.lit(type_id)}")
    if xml is not None:
        triples.append(f"<{iri}> <{A}xml> {m.lit(base64.b64encode(xml).decode())}")
    if filename:
        triples.append(f"<{iri}> <{A}filename> {m.lit(filename)}")
    m.update(m.STATE, "INSERT DATA { " + " . ".join(triples) + " }")
    return _request(iri)


@router.get("/api/eratv", tags=["ERATV"])
def eratv_info():
    n = m.select(m.STATE, f"""SELECT (COUNT(?t) AS ?n) WHERE {{ ?t a <{A}EratvType> ; <{A}source> ?s
  FILTER(?s != "upload") }}""")
    ready = m.setting("eratv", "vocab-version") is not None
    return {"lookup": LOOKUP, "stored": int(m.value(n[0].get("n")) or 0) if n else 0, "ready": ready,
            "source": "https://eratv.era.europa.eu/"}


@router.get("/api/eratv/types", tags=["ERATV"])
def eratv_types(q: str = "", limit: int = Query(20, ge=1, le=100)):
    q = q.strip().lower()
    rows = m.select(m.STATE, f"""SELECT ?id ?name ?cat ?man ?at WHERE {{ ?t a <{A}EratvType> ; <{A}typeId> ?id ;
  <{A}source> ?s ; <{A}fetchedAt> ?at FILTER(?s != "upload")
  OPTIONAL {{ ?t <{A}name> ?name }} OPTIONAL {{ ?t <{A}category> ?cat }} OPTIONAL {{ ?t <{A}manufacturer> ?man }} }}""")
    items = [{"typeId": r["id"]["value"], "name": m.value(r.get("name")), "category": m.value(r.get("cat")),
              "manufacturer": m.value(r.get("man")), "fetchedAt": m.value(r.get("at"))} for r in rows]
    if q:
        def hit(x):
            return x["typeId"].lower().startswith(q) or q in (x["name"] or "").lower() or q in (x["manufacturer"] or "").lower()
        items = sorted((x for x in items if hit(x)),
                       key=lambda x: (not x["typeId"].lower().startswith(q), (x["name"] or "").lower().find(q) % 1000, x["typeId"]))
    else:
        items.sort(key=lambda x: x["fetchedAt"] or "", reverse=True)
    return items[:limit]


@router.get("/api/eratv/types/{type_id}", tags=["ERATV"])
def eratv_type(type_id: str):
    tid = _type_id(type_id)
    iri = _type_iri(tid)
    fields = {"summary": "summary", "unmapped": "unmapped", "coverage": "coverage", "ttl": "turtle",
              "fetched_at": "fetchedAt", "converted_at": "convertedAt", "source": "source"}
    opt = " ".join(f"OPTIONAL {{ <{iri}> <{A}{p}> ?{f} }}" for f, p in fields.items())
    rows = m.select(m.STATE, f"SELECT * WHERE {{ <{iri}> a <{A}EratvType> . {opt} }}")
    if not rows:
        raise HTTPException(404, f"{tid} is not stored; look it up first")
    r = {f: m.value(rows[0].get(f)) for f in fields}
    return {"typeId": tid, "summary": json.loads(r["summary"] or "{}"), "unmapped": json.loads(r["unmapped"] or "[]"),
            "coverage": float(r["coverage"]) if r["coverage"] else None, "ttl": r["ttl"],
            "fetchedAt": r["fetched_at"], "convertedAt": r["converted_at"], "source": r["source"],
            "url": VIEW_URL + tid}


@router.post("/api/eratv/types/{type_id}/fetch", tags=["ERATV"])
def eratv_fetch(type_id: str, refresh: bool = False):
    tid = _type_id(type_id)
    if not refresh:
        # a copy a user uploaded is not trusted, so it does not answer a lookup
        rows = m.select(m.STATE, f"""SELECT ?at WHERE {{ <{_type_iri(tid)}> <{A}source> ?s ; <{A}fetchedAt> ?at
  FILTER(?s != "upload") }}""")
        if rows:
            return {"id": None, "typeId": tid, "status": "done", "reason": None, "message": "already stored",
                    "requestedAt": None, "finishedAt": m.value(rows[0]["at"])}
    if not LOOKUP:
        raise HTTPException(503, "looking types up in ERATV is turned off here; upload the type's XML export")
    return _queue(tid, refresh=refresh)


@router.post("/api/eratv/upload", tags=["ERATV"])
async def eratv_upload(request: Request, filename: str = ""):
    too_big = HTTPException(413, "an ERATV XML export is smaller than 5 MB")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_UPLOAD:
        raise too_big
    body = bytearray()
    async for chunk in request.stream():      # stop reading at the limit, whatever the header says
        body += chunk
        if len(body) > MAX_UPLOAD:
            raise too_big
    body = bytes(body)
    if not body:
        raise HTTPException(400, "send the XML export as the request body")
    if b"<" not in body[:1024]:
        raise HTTPException(400, "this is not an XML file")
    name = os.path.basename(filename)[:200] or None
    if name and re.search(r"_(DRAFT|CANCELLED)\.xml$", name, re.I):
        raise HTTPException(400, "only published types are used: this file is a draft or a cancelled record")
    return _queue(None, xml=body, filename=name)


@router.get("/api/eratv/requests/{rid}", tags=["ERATV"])
def eratv_request(rid: str):
    if not RID.match(rid):
        raise HTTPException(404, "no such lookup (they are kept for a day)")
    return _request(_req_iri(rid))
