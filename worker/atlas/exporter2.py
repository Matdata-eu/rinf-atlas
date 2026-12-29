"""Export jobs for 2.0: the 1.x writers (atlas.exporter) over TripleTrail instead of PostGIS and the mirror.

The api stores an `atlas:Export` record in the `atlas` dataset with the selection as TripleTrail
map API parameters (the query state, as web/src/tt.ts sends it). This worker claims it, and:

1. pages `/{env}/tiles/features` (TripleTrail's selection, with every filter the map knows) into
   a small SQLite file next to the export: IRI, collection, class, label and point, per class;
2. for tables and GIS files, pages the OGC API items of each class (geometry only), in the box of
   the selection when that is a small part of the class, and keeps the selected ones:
   TripleTrail's own geometry, derived geometry included. Selected features without geometry
   follow without it;
3. resolves every element from the dataset's SPARQL endpoint (atlas.resolve over `TTStore`, a
   Store-like front for SPARQL over HTTP: each provider graph as the default graph);
4. writes the format with atlas.exporter's writers, keeping the record's progress current; a
   record the api marked `cancelled` stops the job at its next batch.

Files go to `{export_dir}/{id}.{ext}` (a volume the api mounts read only); the sweep expires
them after `export_retention_hours` and forgets old records.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import sqlite3
import struct
import threading
import time
import traceback
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

import httpx
import tripletrail as ox

from .config import Settings
from .exporter import (
    FORMATS,
    RDF_FORMATS,
    Cancelled,
    Job,
    Request,
    write_csv,
    write_geojson,
    write_gpkg,
    write_rdf,
    write_xlsx,
)
from .profiles import Profile, load_profiles
from .resolve import _safe
from .state import State, now

log = logging.getLogger(__name__)

PAGE = 500          # /tiles/features page (TripleTrail's maximum)
OGC_PAGE = 1000     # OGC API items page
BOX_PAGE_COST = 10  # what a page of items in a box costs, in pages of the whole class
BOX_ROOM = 0.0001   # degrees around the box of a selection
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
SKOS_PREF = "http://www.w3.org/2004/02/skos/core#prefLabel"
PROFILES_KEY = "export-profiles"


# --- SPARQL over HTTP, as a tripletrail Store for atlas.resolve ------------------------------------

class TTStore:
    """`query()` as the tripletrail Store has it, on one TripleTrail dataset: `default_graph` becomes
    the protocol's default-graph-uri; without it the default graph is the server's union.

    Results come as XML: the JSON (and TSV) results parser refuses a value over 16 MB,
    and RINF PROD has era:digitalSchematicOverview literals of up to 24 MB."""

    def __init__(self, base: str, dataset: str, http: httpx.Client):
        self.url = f"{base.rstrip('/')}/{dataset}/query"
        self.http = http

    def query(self, sparql: str, default_graph=None, use_default_graph_as_union: bool = False):
        params = [("default-graph-uri", g.value) for g in (default_graph or [])]
        r = self.http.post(self.url, params=params, content=sparql.encode(),
                           headers={"Content-Type": "application/sparql-query",
                                    "Accept": "application/sparql-results+xml"})
        r.raise_for_status()
        return ox.parse_query_results(r.content, format=ox.QueryResultsFormat.XML)


# --- GeoJSON geometry as WKT and WKB ---------------------------------------------------------------

def _num(x: float) -> str:
    return f"{float(x):.7f}".rstrip("0").rstrip(".")


def _seq(cs) -> str:
    return ",".join(f"{_num(c[0])} {_num(c[1])}" for c in cs)


def wkt(g: dict | None) -> str:
    """WKT as PostGIS writes it (1.x's ST_AsText): no spaces after the type and the commas."""
    if not g:
        return ""
    t, c = g.get("type"), g.get("coordinates")
    if t == "Point":
        return f"POINT({_num(c[0])} {_num(c[1])})"
    if t == "LineString":
        return f"LINESTRING({_seq(c)})"
    if t == "Polygon":
        return "POLYGON(" + ",".join(f"({_seq(r)})" for r in c) + ")"
    if t == "MultiPoint":
        return "MULTIPOINT(" + ",".join(f"({_num(p[0])} {_num(p[1])})" for p in c) + ")"
    if t == "MultiLineString":
        return "MULTILINESTRING(" + ",".join(f"({_seq(line)})" for line in c) + ")"
    if t == "MultiPolygon":
        return "MULTIPOLYGON(" + ",".join("(" + ",".join(f"({_seq(r)})" for r in p) + ")" for p in c) + ")"
    if t == "GeometryCollection":
        return "GEOMETRYCOLLECTION(" + ",".join(wkt(x) for x in g.get("geometries") or []) + ")"
    return ""


_WKB_TYPES = {"Point": 1, "LineString": 2, "Polygon": 3, "MultiPoint": 4, "MultiLineString": 5,
              "MultiPolygon": 6, "GeometryCollection": 7}


def wkb(g: dict | None) -> bytes | None:
    """Little-endian 2D WKB."""
    if not g or g.get("type") not in _WKB_TYPES:
        return None
    t, c = g["type"], g.get("coordinates")
    head = struct.pack("<BI", 1, _WKB_TYPES[t])

    def pts(cs) -> bytes:
        return struct.pack("<I", len(cs)) + b"".join(struct.pack("<dd", float(p[0]), float(p[1])) for p in cs)

    if t == "Point":
        return head + struct.pack("<dd", float(c[0]), float(c[1]))
    if t == "LineString":
        return head + pts(c)
    if t == "Polygon":
        return head + struct.pack("<I", len(c)) + b"".join(pts(r) for r in c)
    parts = g.get("geometries") if t == "GeometryCollection" else [
        {"type": t.removeprefix("Multi"), "coordinates": x} for x in c]
    return head + struct.pack("<I", len(parts)) + b"".join(wkb(p) or b"" for p in parts)


def _coords(g: dict | None) -> Iterator[list[float]]:
    if not g:
        return
    t, c = g.get("type"), g.get("coordinates")
    if t == "Point":
        yield c
    elif t in ("LineString", "MultiPoint"):
        yield from c
    elif t in ("Polygon", "MultiLineString"):
        for x in c:
            yield from x
    elif t == "MultiPolygon":
        for p in c:
            for r in p:
                yield from r
    elif t == "GeometryCollection":
        for x in g.get("geometries") or []:
            yield from _coords(x)


def bounds(g: dict | None) -> tuple | None:
    xs, ys = [], []
    for p in _coords(g):
        xs.append(p[0])
        ys.append(p[1])
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def point_on(g: dict | None) -> tuple[float, float] | tuple[None, None]:
    """A point of the geometry (its middle vertex), for features TripleTrail gives no point."""
    if not g:
        return None, None
    if g["type"] in ("LineString", "MultiLineString", "Polygon"):
        first = g["coordinates"] if g["type"] == "LineString" else g["coordinates"][0]
        p = first[len(first) // 2]
        return round(p[0], 7), round(p[1], 7)
    p = next(_coords(g), None)
    return (round(p[0], 7), round(p[1], 7)) if p else (None, None)


# --- the job ---------------------------------------------------------------------------------------

def export_id(iri: str) -> str:
    return unquote(iri.rsplit(":", 1)[-1])


class Job2(Job):
    """An export over TripleTrail. Same interface as atlas.exporter.Job, so the same writers."""

    def __init__(self, cfg: Settings, state: State, rec: dict, profiles: list[Profile], d: dict,
                 http: httpx.Client | None = None):
        self.cfg = cfg
        self.state = state
        self.batch = max(1, cfg.export_batch)
        self.id = export_id(rec["iri"])
        self.req = Request.parse(json.loads(rec["request"]))
        self.base = cfg.tripletrail_url.rstrip("/")
        self.http = http or state.tt.http
        self.dataset = cfg.dataset(self.req.env)
        self.store = TTStore(self.base, self.dataset, self.http)
        self.profiles = {p.key: p for p in profiles}
        self.defs = d
        self.started = time.time()
        self.done = 0
        self.total = 0
        self.without_geometry = 0  # features with a position of which no page gave the geometry
        self.graphs: set[str] = set()
        self._last_progress = 0.0
        self._class_defs: dict[str, dict] = {}
        self._resolvers = {}
        self._supers = None
        self._sel: sqlite3.Connection | None = None
        self._bbox: dict[str, list[float]] = {}
        self._extent: dict[str, list[float]] = {}
        self._ds: dict[str, dict] | None = None
        self.sel_path = cfg.export_dir / f"{self.id}.sel"

    # -- selection (TripleTrail's /tiles/features) ---------------------------------------------------

    def _params(self) -> list[tuple[str, str]]:
        return [(str(k), str(v)) for k, v in self.req.params]

    def _get(self, path: str, params: list) -> dict:
        r = self.http.get(f"{self.base}/{self.dataset}/{path}", params=params,
                          headers={"Accept": "application/geo+json, application/json"})
        r.raise_for_status()
        return r.json()

    def _select(self) -> sqlite3.Connection:
        """The selection, once: one row per (IRI, class)."""
        if self._sel is not None:
            return self._sel
        self.sel_path.unlink(missing_ok=True)
        db = sqlite3.connect(str(self.sel_path), check_same_thread=False)
        db.execute("""CREATE TABLE sel (iri TEXT NOT NULL, coll TEXT NOT NULL, class_iri TEXT, label TEXT,
                      lon REAL, lat REAL, done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (coll, iri))""")
        params = self._params()
        colls = [v for k, v in params if k == "collection"]
        rest = [(k, v) for k, v in params if k != "collection"]
        for coll in colls:
            offset = 0
            while True:
                j = self._get("tiles/features", [("collection", coll), *rest, ("limit", str(PAGE)), ("offset", str(offset))])
                feats = j.get("features") or []
                if offset == 0 and j.get("bbox"):
                    self._bbox[coll] = j["bbox"]
                db.executemany("INSERT OR IGNORE INTO sel (iri, coll, class_iri, label, lon, lat) VALUES (?, ?, ?, ?, ?, ?)",
                               [(f["iri"], f.get("collection") or coll, f.get("class"), f.get("label"), f.get("lon"),
                                 f.get("lat")) for f in feats])
                offset += len(feats)
                if not feats or offset >= int(j.get("total") or 0):
                    break
            self.progress()
        db.commit()
        self._sel = db
        return db

    def count(self) -> int:
        return self._select().execute("SELECT count(*) FROM sel").fetchone()[0]

    def _classes_in_order(self) -> list[str]:
        pos = {c["class"]: i for i, c in enumerate(self.defs.get("classes") or [])}
        present = [r[0] for r in self._select().execute("SELECT DISTINCT coll FROM sel")]
        return sorted(present, key=lambda c: (pos.get(c, 999), c))

    def present_classes(self) -> list[tuple[str, str]]:
        cd = self.class_defs()
        return [(c, cd.get(c, {}).get("class_iri") or c) for c in self._classes_in_order()]

    def extent(self, class_key: str) -> tuple | None:
        e = self._extent.get(class_key)
        return tuple(e) if e else None

    def _row(self, r: tuple, geom: dict | None) -> dict:
        iri, coll, class_iri, label, lon, lat = r
        if lon is None and geom:
            lon, lat = point_on(geom)
        if geom:
            b = bounds(geom)
            if b:
                e = self._extent.setdefault(coll, list(b))
                e[:] = [min(e[0], b[0]), min(e[1], b[1]), max(e[2], b[2]), max(e[3], b[3])]
        cd = self.class_defs().get(coll) or {}
        return {"iri": iri, "class": coll, "class_iri": cd.get("class_iri") or class_iri, "label": label,
                "lon": lon, "lat": lat, "wkt": wkt(geom) or None,
                "geojson": json.dumps(geom) if geom else None, "wkb": wkb(geom)}

    def _graphs(self, batch: list[dict]) -> None:
        """Each row's provider graph, its title and provider (from the `atlas` dataset)."""
        if self._ds is None:
            self._ds = self.state.datasets(self.req.env)
        iris = sorted({r["iri"] for r in batch if _safe(r["iri"])})
        found: dict[str, str] = {}
        if iris:
            q = ("SELECT DISTINCT ?f ?g WHERE { VALUES ?f { " + " ".join(f"<{i}>" for i in iris)
                 + " } GRAPH ?g { ?f a ?c } }")
            for s in self.store.query(q):
                f, g = s["f"].value, s["g"].value
                if f not in found or (self._ds.get(g) or {}).get("kind") == "provider":
                    found[f] = g
        for r in batch:
            g = found.get(r["iri"])
            ds = self._ds.get(g) or {} if g else {}
            r.update(graph_iri=g or "", provider=ds.get("provider"), title=ds.get("title"))

    def _batches(self, rows: Iterator[dict]) -> Iterator[list[dict]]:
        batch: list[dict] = []
        for r in rows:
            batch.append(r)
            if len(batch) >= self.batch:
                self._graphs(batch)
                yield batch
                batch = []
        if batch:
            self._graphs(batch)
            yield batch

    def _box(self, coll: str, selected: int) -> str | None:
        """The box to page the geometry of a small selection in, else None: the whole class.

        A page of a box costs TripleTrail about ten times a page of the class (measured on PROD),
        so the box has to hold less than a tenth of the class. Its edges get some room, as
        TripleTrail rounds them."""
        def total(*where: tuple[str, str]) -> int:
            return int(self._get("tiles/features", [("collection", coll), *where, ("limit", "0")]).get("total") or 0)

        def pages(n: int) -> int:
            return -(-n // OGC_PAGE)
        whole = pages(total())
        if pages(selected) * BOX_PAGE_COST > whole:
            return None
        w, s, e, n = self._bbox[coll]
        box = ",".join(f"{x:.6f}" for x in (w - BOX_ROOM, s - BOX_ROOM, e + BOX_ROOM, n + BOX_ROOM))
        return box if pages(total(("bbox", box))) * BOX_PAGE_COST <= whole else None

    def _located(self, coll: str) -> Iterator[dict]:
        """The selected features of one class with TripleTrail's geometry, in OGC API order: from
        the box of a small selection, else from the whole class. The box can be wrong, for example
        when a feature has a second position elsewhere, so what it leaves out is looked for in the
        whole class."""
        db = self._select()
        if not self._bbox.get(coll):
            return  # nothing selected has a geometry
        # TripleTrail gives every feature that has a geometry a point
        located = "SELECT count(*) FROM sel WHERE coll=? AND done=0 AND lon IS NOT NULL"
        box = self._box(coll, db.execute(located, [coll]).fetchone()[0])
        if box:
            yield from self._paged(coll, [("bbox", box)])
            left = db.execute(located, [coll]).fetchone()[0]
            if not left:
                return
            log.info("export %s: %d of %s are not in the selection's box %s; paging the whole class", self.id, left, coll, box)
        yield from self._paged(coll, [])
        self.without_geometry += db.execute(located, [coll]).fetchone()[0]

    def _paged(self, coll: str, where: list[tuple[str, str]]) -> Iterator[dict]:
        """The selected features that the pages of a collection's items give, once each."""
        db = self._select()
        left = db.execute("SELECT count(*) FROM sel WHERE coll=? AND done=0", [coll]).fetchone()[0]
        offset = 0
        while left:
            j = self._get(f"ogc/collections/{coll}/items",
                          [*where, ("limit", str(OGC_PAGE)), ("offset", str(offset)), ("properties", "")])
            feats = j.get("features") or []
            # TripleTrail writes the %, # and ? of an IRI percent-encoded in the id (tripletrail#2615)
            geo = {unquote(f["id"]): f.get("geometry") for f in feats if isinstance(f.get("id"), str)}
            if geo:
                marks = ",".join("?" * len(geo))
                hits = db.execute(f"SELECT iri, coll, class_iri, label, lon, lat FROM sel WHERE coll=? AND done=0 "
                                  f"AND iri IN ({marks})", [coll, *geo]).fetchall()
                db.executemany("UPDATE sel SET done=1 WHERE coll=? AND iri=?", [(coll, h[0]) for h in hits])
                left -= len(hits)
                for h in hits:
                    yield self._row(h, geo[h[0]])
            self.progress()  # also stops a cancelled export that pages a large class for a few features
            offset += len(feats)
            if len(feats) < OGC_PAGE:
                break

    def _unlocated(self, coll: str) -> Iterator[dict]:
        cur = self._select().execute("SELECT iri, coll, class_iri, label, lon, lat FROM sel WHERE coll=? AND done=0 "
                                     "ORDER BY iri", [coll])
        while rows := cur.fetchmany(self.batch):
            for r in rows:
                yield self._row(r, None)

    def rows(self) -> Iterator[list[dict]]:
        """Matching features in batches, class by class (tables and GIS: with geometry first)."""
        db = self._select()
        db.execute("UPDATE sel SET done=0")
        self.without_geometry = 0
        geo = self.req.format not in RDF_FORMATS
        for coll in self._classes_in_order():
            if geo:
                yield from self._batches(self._located(coll))
            yield from self._batches(self._unlocated(coll))

    def class_defs(self) -> dict[str, dict]:
        if not self._class_defs:
            self._class_defs = {c["class"]: {"class_iri": c["class_iri"], "label": c.get("label")}
                                for c in self.defs.get("classes") or []}
        return self._class_defs

    def element_labels(self, iris: set[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        todo = sorted(i for i in iris if _safe(i))
        for i in range(0, len(todo), 500):
            q = (f"SELECT ?i ?l WHERE {{ VALUES ?i {{ {' '.join(f'<{x}>' for x in todo[i:i + 500])} }} "
                 f"?i <{RDFS_LABEL}>|<{SKOS_PREF}> ?l FILTER(lang(?l) = 'en' || lang(?l) = '') }}")
            for s in self.store.query(q):
                out.setdefault(s["i"].value, s["l"].value)
        return out

    # -- progress -----------------------------------------------------------------------------------

    def progress(self, force: bool = False) -> None:
        t = time.time()
        if not force and t - self._last_progress < 2:
            return
        self._last_progress = t
        self.state.set_export(self.id, done=self.done, total=self.total or None)
        rec = self.state.export(self.id)
        if rec is None or rec["status"] == "cancelled":
            raise Cancelled()

    def datasets(self) -> list[dict]:
        ds = self.state.datasets(self.req.env)
        return [{"graph": g, "provider": ds[g].get("provider"), "fingerprint": ds[g].get("fingerprint"),
                 "modified": ds[g]["modified"].isoformat() if ds[g].get("modified") else None,
                 "status": ds[g].get("status")} for g in sorted(self.graphs) if g in ds]

    def close(self) -> None:
        if self._sel is not None:
            self._sel.close()
            self._sel = None
        self.sel_path.unlink(missing_ok=True)


# --- running ---------------------------------------------------------------------------------------

def run_export(cfg: Settings, state: State, rec: dict, profiles: list[Profile], d: dict) -> str:
    """One claimed export to completion. Returns its final status."""
    job = Job2(cfg, state, rec, profiles, d)
    req = job.req
    ext, _ = FORMATS[req.format]
    cfg.export_dir.mkdir(parents=True, exist_ok=True)
    gz = req.gzip and req.format not in ("xlsx", "gpkg")
    final = cfg.export_dir / f"{job.id}.{ext}{'.gz' if gz else ''}"
    tmp = cfg.export_dir / f"{job.id}.part"
    try:
        before = {g: r.get("fingerprint") for g, r in state.datasets(req.env).items() if r.get("kind") == "provider"}
        job.total = job.count()
        job.progress(force=True)
        if req.format == "xlsx":
            write_xlsx(job, tmp, job.total)
        elif req.format == "gpkg":
            write_gpkg(job, tmp, job.total)
        else:
            raw = open(tmp, "wb")  # noqa: SIM115 - closed below, gzip wraps it
            out = gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) if gz else raw
            try:
                if req.format in RDF_FORMATS:
                    write_rdf(job, out, job.total)
                elif req.format == "csv":
                    write_csv(job, out, job.total)
                else:
                    write_geojson(job, out, job.total)
            finally:
                out.close()
                if out is not raw:
                    raw.close()
        os.replace(tmp, final)
        datasets = job.datasets()
        changed = [x["graph"] for x in datasets if before.get(x["graph"]) != x["fingerprint"] or x["status"] != "loaded"]
        warnings = []
        if changed:
            warnings.append(f"{len(changed)} dataset(s) were updated while this export ran; their elements may mix old "
                            f"and new data: {', '.join(changed)}")
        if job.without_geometry:
            warnings.append(f"{job.without_geometry} element(s) have a position in RINF, but TripleTrail gave no geometry "
                            "for them; they are in the file without one")
        stamp = datetime.now(UTC)
        name = f"rinf-atlas-{req.env}-{req.profile or req.format}-{stamp:%Y%m%d-%H%M}.{ext}{'.gz' if gz else ''}"
        if (state.export(job.id) or {}).get("status") == "cancelled":
            raise Cancelled()
        state.set_export(job.id, status="done", done=job.total, total=job.total, bytes=final.stat().st_size,
                         filename=name, path=final.name, warning=". ".join(warnings) or None, datasets=json.dumps(datasets),
                         finished_at=now(), expires_at=now() + timedelta(hours=cfg.export_retention_hours))
        log.info("export %s: %s %s, %d entities, %d bytes in %.0fs", job.id, req.env, req.format, job.total,
                 final.stat().st_size, time.time() - job.started)
        return "done"
    except Cancelled:
        tmp.unlink(missing_ok=True)
        final.unlink(missing_ok=True)
        state.set_export(job.id, finished_at=now())
        log.info("export %s cancelled", job.id)
        return "cancelled"
    except Exception as e:  # noqa: BLE001 - reported on the record
        tmp.unlink(missing_ok=True)
        log.error("export %s failed: %s\n%s", job.id, e, traceback.format_exc())
        state.set_export(job.id, status="failed", error=str(e)[:2000], finished_at=now())
        return "failed"
    finally:
        job.close()


def publish_profiles(state: State, envs: list[str], profiles: list[Profile]) -> None:
    """The compiled export profiles, for the api and the web (setting `export-profiles` per environment)."""
    text = json.dumps(sorted((p.as_dict() for p in profiles), key=lambda p: (p.get("order") or 0, p["key"])),
                      sort_keys=True)
    for env in envs:
        if state.setting(env, PROFILES_KEY) != text:
            state.set_setting(env, PROFILES_KEY, text)


def sweep(cfg: Settings, state: State) -> int:
    """Expires done exports past their retention, deletes the files of expired, failed and cancelled
    ones (the api mounts the folder read only) and forgets records older than a week."""
    n = 0
    t = now()
    for r in state.exports():
        status = r["status"]
        if status == "done" and r["expires_at"] and r["expires_at"] < t:
            state.set_export(export_id(r["iri"]), status="expired")
            status = "expired"
        if status in ("expired", "failed", "cancelled") and r["path"]:
            (cfg.export_dir / r["path"]).unlink(missing_ok=True)
            state.set_export(export_id(r["iri"]), path=None)
            n += 1
        if status in ("expired", "failed", "cancelled") and (r["finished_at"] or r["created_at"] or t) < t - timedelta(days=7):
            state.forget_export(export_id(r["iri"]))
    if cfg.export_dir.is_dir():
        for f in [*cfg.export_dir.glob("*.part"), *cfg.export_dir.glob("*.sel")]:
            if time.time() - f.stat().st_mtime > 86400:
                f.unlink(missing_ok=True)
    return n


def _defs(state: State, env: str) -> dict:
    text = state.setting(env, "defs")
    if not text:
        raise RuntimeError(f"the shapes of {env} are not installed yet")
    return json.loads(text)


class ExportService:
    """Background thread of `atlas2 run`: claims queued exports and runs them in a small pool, so an
    export never waits for a sync."""

    def __init__(self, cfg: Settings, state: State, worker: str, workers: int | None = None):
        self.cfg = cfg
        self.state = state
        self.worker = worker
        self.workers = max(1, workers or cfg.export_workers)
        self.pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="export")
        self.running = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="export-dispatch", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.pool.shutdown(wait=True, cancel_futures=True)

    def requeue(self, worker_prefix: str) -> int:
        stale = [r for r in self.state.exports("running") if (r["claimed_by"] or "").startswith(worker_prefix)]
        for r in stale:
            self.state.set_export(export_id(r["iri"]), status="queued", claimed_by=None, started_at=None)
        return len(stale)

    def _loop(self) -> None:
        last_sweep = 0.0
        while not self._stop.is_set():
            try:
                if time.time() - last_sweep > 60:
                    publish_profiles(self.state, list(self.cfg.envs), load_profiles(self.cfg.shapes_dir))
                    sweep(self.cfg, self.state)
                    last_sweep = time.time()
                while True:
                    with self._lock:
                        if self.running >= self.workers:
                            break
                    rec = self.state.claim_export(self.worker)
                    if rec is None:
                        break
                    with self._lock:
                        self.running += 1
                    self.pool.submit(self._run, rec)
            except Exception:
                log.exception("export dispatcher failed; retrying")
            self._stop.wait(2)

    def _run(self, rec: dict) -> None:
        try:
            env = json.loads(rec["request"])["env"]
            run_export(self.cfg, self.state, rec, load_profiles(self.cfg.shapes_dir), _defs(self.state, env))
        except Exception as e:  # noqa: BLE001 - reported on the record
            log.exception("export %s crashed", rec.get("iri"))
            self.state.set_export(export_id(rec["iri"]), status="failed", error=str(e)[:2000], finished_at=now())
        finally:
            with self._lock:
                self.running -= 1


def run_queued(cfg: Settings, state: State, worker: str = "cli", limit: int = 100) -> int:
    """Runs queued exports in this process (`atlas2 exports --now`; the browser tests use it)."""
    n = 0
    profiles = load_profiles(cfg.shapes_dir)
    publish_profiles(state, list(cfg.envs), profiles)
    while n < limit:
        rec = state.claim_export(worker)
        if rec is None:
            break
        run_export(cfg, state, rec, profiles, _defs(state, json.loads(rec["request"])["env"]))
        n += 1
    sweep(cfg, state)
    return n

