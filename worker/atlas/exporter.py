"""Export jobs: resolved descriptions of the features matching a query, written to a file.

The request, the selection and the writers. atlas.exporter2 runs the jobs: it reads the
selection from TripleTrail, resolves every element (atlas.resolve), streams the chosen format
to `{export_dir}/{id}.{ext}` and keeps the job's progress current in the `atlas` dataset. The
API serves the file. Finished files are removed after `export_retention_hours`.

Formats
  ttl, nt, jsonld   the resolved descriptions as RDF (no profile needed)
  csv, xlsx         one row per element, columns from an export profile ("wide"),
                    or one row per value with its property path ("long")
  geojson, gpkg     the same wide rows with the indexed geometry, for GIS
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import sqlite3
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import tripletrail as ox

from . import mirror, rdfout
from .config import Settings
from .profiles import ClassProfile, Column, Profile, cell, header_text, local
from .resolve import Lit, Node, Ref, Resolver, element_classes

log = logging.getLogger(__name__)

FORMATS = {
    "ttl": ("ttl", "text/turtle; charset=utf-8"),
    "nt": ("nt", "application/n-triples; charset=utf-8"),
    "jsonld": ("jsonld", "application/ld+json"),
    "csv": ("csv", "text/csv; charset=utf-8"),
    "xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "geojson": ("geojson", "application/geo+json"),
    "gpkg": ("gpkg", "application/geopackage+sqlite3"),
}
RDF_FORMATS = ("ttl", "nt", "jsonld")
TABLE_FORMATS = ("csv", "xlsx", "geojson", "gpkg")
BATCH = 500  # default features per batch (Settings.export_batch, ATLAS_EXPORT_BATCH)
XLSX_MAX_ROWS = 1_048_575
XLSX_MAX_CELL = 32_767
ERA = "http://data.europa.eu/949/"
BASE_COLUMNS = [("iri", "IRI"), ("label", "Label"), ("class", "Class"), ("dataset", "Dataset"),
                ("provider", "Provider"), ("lon", "Longitude"), ("lat", "Latitude"), ("wkt", "Geometry (WKT)")]


@dataclass
class Request:
    """What the API stored in export.request."""
    env: str
    format: str
    sql: str = ""                 # 1.x: WHERE over PostGIS (unused; old requests still parse)
    params: list = field(default_factory=list)
    state: dict = field(default_factory=dict)
    profile: str | None = None    # export profile key (tables)
    include: list[str] | None = None   # column keys (a key selects its sub-columns), None = all
    values: str = "label"         # label | iri | both, for IRI values
    headers: str = "label"        # label | rinf | path (table headers)
    shape: str = "wide"           # wide | long (csv, xlsx)
    follow: list[str] = field(default_factory=list)   # predicates whose elements are resolved too (era:hasPart)
    gzip: bool = False

    @classmethod
    def parse(cls, d: dict) -> Request:
        known = {f for f in cls.__dataclass_fields__}
        r = cls(**{k: v for k, v in d.items() if k in known})
        if r.format not in FORMATS:
            raise ValueError(f"unknown format {r.format!r}")
        if r.values not in ("label", "iri", "both") or r.headers not in ("label", "rinf", "path") \
                or r.shape not in ("wide", "long"):
            raise ValueError("bad export options")
        return r


class Cancelled(Exception):
    pass


# --- the job --------------------------------------------------------------------------

class Job:
    """One export. The selection (count, rows, class definitions, element labels, extent,
    progress, datasets) comes from the subclass (atlas.exporter2.Job2, over TripleTrail);
    resolving and the export profiles are here, shared by the writers."""

    cfg: Settings
    req: Request
    store: object
    profiles: dict[str, Profile]
    _resolvers: dict[str, Resolver]
    _supers: dict[str, list[str]] | None

    def count(self) -> int:
        raise NotImplementedError

    def rows(self) -> Iterator[list[dict]]:
        raise NotImplementedError

    def class_defs(self) -> dict[str, dict]:
        raise NotImplementedError

    def element_labels(self, iris: set[str]) -> dict[str, str]:
        raise NotImplementedError

    def present_classes(self) -> list[tuple[str, str]]:
        raise NotImplementedError

    def extent(self, class_key: str) -> tuple | None:
        raise NotImplementedError

    def progress(self, force: bool = False) -> None:
        raise NotImplementedError

    def datasets(self) -> list[dict]:
        raise NotImplementedError

    def resolver(self, graph: str) -> Resolver:
        if graph not in self._resolvers:
            if not hasattr(self, "_elements"):
                shaped = [d["class_iri"] for d in self.class_defs().values()]
                self._elements = element_classes(self.store, shaped)
            self._resolvers[graph] = Resolver(self.store, graph, self._elements, self.element_labels,
                                              follow=self.req.follow)
        return self._resolvers[graph]

    def resolve(self, batch: list[dict]) -> dict[str, Node]:
        out: dict[str, Node] = {}
        by_graph: dict[str, list[str]] = {}
        for r in batch:
            by_graph.setdefault(r["graph_iri"], []).append(r["iri"])
        for g, iris in by_graph.items():
            self.graphs.add(g)
            out.update(self.resolver(g).resolve(iris))
        return out

    # -- profiles -------------------------------------------------------------------

    def profile(self) -> Profile | None:
        if self.req.format in RDF_FORMATS or self.req.shape == "long":
            return None
        key = self.req.profile or ("full" if "full" in self.profiles else next(iter(self.profiles), None))
        if key is None:
            raise ValueError("no export profile is defined (shapes/export/*.ttl)")
        if key not in self.profiles:
            raise ValueError(f"unknown export profile {key!r}")
        return self.profiles[key]

    def supers(self, cls: str) -> list[str]:
        """Superclasses of a class from the mirrored ontology, nearest first."""
        if self._supers is None:
            self._supers = {}
            try:
                q = "SELECT ?c ?s WHERE { ?c <http://www.w3.org/2000/01/rdf-schema#subClassOf> ?s }"
                for r in mirror.select(self.store, q, union=True):
                    if isinstance(r["c"], ox.NamedNode) and isinstance(r["s"], ox.NamedNode):
                        self._supers.setdefault(r["c"].value, []).append(r["s"].value)
            except Exception:  # noqa: BLE001
                pass
        chain, todo = [], list(self._supers.get(cls, []))
        while todo:
            x = todo.pop(0)
            if x not in chain and x != cls:
                chain.append(x)
                todo.extend(self._supers.get(x, []))
        return chain

    def class_profile(self, prof: Profile, class_iri: str) -> ClassProfile | None:
        if class_iri in prof.classes:
            return prof.classes[class_iri]
        for s in self.supers(class_iri):
            if s in prof.classes:
                return prof.classes[s]
        return None

    def columns(self, prof: Profile, class_iri: str) -> list[Column]:
        cp = self.class_profile(prof, class_iri)
        if cp is None:
            return []
        inc = set(self.req.include) if self.req.include is not None else None
        return cp.select(inc)


# --- writers --------------------------------------------------------------------------

def _meta(job: Job, total: int) -> dict:
    return {"environment": job.req.env, "profile": job.req.profile, "format": job.req.format,
            "entities": total, "exported": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "generator": "RINF Atlas", "state": job.req.state}


def write_rdf(job: Job, out, total: int) -> None:
    fmt = job.req.format
    if fmt == "ttl":
        out.write(rdfout.header([
            f"RINF Atlas export: resolved descriptions of {total} infrastructure elements ({job.req.env})",
            f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC. Components (net references, geometries, validity, contact line",
            "systems...) are included; other elements are referenced by IRI. See the export's recipe for the method.",
        ]).encode())

    def batches():
        for batch in job.rows():
            nodes = job.resolve(batch)
            roots = [nodes[r["iri"]] for r in batch]
            job.done += len(batch)
            job.progress()
            yield batch, roots

    if fmt == "jsonld":
        extra: dict[str, dict] = {}

        def roots_iter():
            for batch, roots in batches():
                extra.clear()
                for r, n in zip(batch, roots, strict=True):
                    extra[n.id] = {"atlas:dataset": r["graph_iri"], "atlas:class": r["class"]}
                yield from roots

        for chunk in rdfout.jsonld(roots_iter(), meta=_meta(job, total), extra=extra):
            out.write(chunk)
        return
    for batch, roots in batches():
        comments = {n.id: f"{r['class']} from {r['graph_iri']}" for r, n in zip(batch, roots, strict=True)} \
            if fmt == "ttl" else None
        gen = rdfout.turtle(roots, comments) if fmt == "ttl" else rdfout.ntriples(roots)
        for chunk in gen:
            out.write(chunk)


def _base_cells(r: dict, values: str) -> list:
    return [r["iri"], r["label"] or "", r["class"], r["title"] or r["graph_iri"], r["provider"] or "",
            r["lon"], r["lat"], r["wkt"] or ""]


def _row(job: Job, r: dict, node: Node, cols: list[Column]) -> list:
    return _base_cells(r, job.req.values) + [cell(node, c, job.req.values) for c in cols]


def _dated(cells: list, cols: list[Column]) -> list:
    """A row for Excel, with its days as dates; text where Excel has no such date (before 1900)."""
    first = len(cells) - len(cols)
    for i, c in enumerate(cols, start=first):
        if c.day and cells[i]:
            try:
                d = date.fromisoformat(cells[i])
            except ValueError:
                continue  # several, or not a date
            if d.year >= 1900:
                cells[i] = d
    return cells


def union_columns(job: Job, prof: Profile) -> list[Column]:
    cols: list[Column] = []
    seen: set[str] = set()
    for _, class_iri in job.present_classes():
        for c in job.columns(prof, class_iri):
            if c.key not in seen:
                seen.add(c.key)
                cols.append(c)
    return cols


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# Digits, signs, points, commas, brackets and spaces hold no function and no cell reference: a
# gradient profile, "+0.0(15.109),+0.8(16.174)", stays as RINF has it (#388). So do several of
# them, or of numbers, in one cell, which are joined with "; ".
_HARMLESS = re.compile(r"[-+0-9.,;()\[\] ]*")


def _is_number(v: str) -> bool:
    try:
        float(v)
    except ValueError:
        return False
    return True


def csv_safe(v):
    """Neutralise text a spreadsheet would run as a formula (CSV injection). The quick export has the
    same rule: `_csv_safe` in api/app/export.py."""
    if isinstance(v, str) and v.startswith(_FORMULA_START) and not _is_number(v) and not _HARMLESS.fullmatch(v):
        return "'" + v
    return v


def _long_rows(root: Node, r: dict, values: str):
    """One row per value: (iri, class, dataset, path, value, value_iri, datatype, lang)."""
    seen: set[str] = set()

    def walk(n: Node, path: list[str]):
        if n.id in seen:
            return
        seen.add(n.id)
        for t in n.types:
            if path:
                yield path + ["type"], t, "", "", ""
        for p, vals in n.props.items():
            for v in vals:
                here = path + [local(p)]
                if isinstance(v, Lit):
                    yield here, v.value, "", v.datatype or "", v.lang or ""
                elif isinstance(v, Ref):
                    yield here, v.label or "", v.iri, "", ""
                else:
                    yield from walk(v, here)

    for path, val, iri, dt, lang in walk(root, []):
        yield [r["iri"], r["class"], r["title"] or r["graph_iri"], ".".join(path), val, iri, dt, lang]


LONG_HEADER = ["IRI", "Class", "Dataset", "Property path", "Value", "Value IRI", "Datatype", "Language"]


def write_csv(job: Job, out, total: int) -> None:
    text = io.TextIOWrapper(out, encoding="utf-8-sig", newline="", write_through=True)
    w = csv.writer(text)
    if job.req.shape == "long":
        w.writerow(LONG_HEADER)
        for batch in job.rows():
            nodes = job.resolve(batch)
            for r in batch:
                w.writerows([csv_safe(v) for v in row] for row in _long_rows(nodes[r["iri"]], r, job.req.values))
            job.done += len(batch)
            job.progress()
    else:
        prof = job.profile()
        cols = union_columns(job, prof)
        w.writerow([h for _, h in BASE_COLUMNS] + [header_text(c, job.req.headers) for c in cols])
        for batch in job.rows():
            nodes = job.resolve(batch)
            for r in batch:
                w.writerow([csv_safe(v) for v in _row(job, r, nodes[r["iri"]], cols)])
            job.done += len(batch)
            job.progress()
    text.flush()
    text.detach()


def write_xlsx(job: Job, path: Path, total: int) -> None:
    import xlsxwriter
    wb = xlsxwriter.Workbook(str(path), {"constant_memory": True, "strings_to_urls": False,
                                         "default_date_format": "yyyy-mm-dd"})
    try:
        wrap = wb.add_format({"bold": True})
        about = wb.add_worksheet("Export")
        info = [("RINF Atlas export", ""), ("Environment", job.req.env), ("Exported (UTC)", f"{datetime.now(UTC):%Y-%m-%d %H:%M}"),
                ("Profile", job.req.profile or ("-" if job.req.shape == "long" else "full")),
                ("Entities", str(total)), ("Query state", json.dumps(job.req.state, ensure_ascii=False))]
        for i, (k, v) in enumerate(info):
            about.write(i, 0, k, wrap)
            about.write(i, 1, v)
        sheets: dict[str, tuple] = {}
        used = {"export"}
        prof = None if job.req.shape == "long" else job.profile()

        def sheet(r: dict):
            key = r["class"]
            if key not in sheets:
                name = (job.class_defs().get(key, {}).get("label") or key)
                name = "".join(c for c in name if c not in '[]:*?/\\')[:31] or key[:31]
                n, base = name, name
                i = 2
                while n.lower() in used:
                    n = f"{base[:28]}_{i}"
                    i += 1
                used.add(n.lower())
                ws = wb.add_worksheet(n)
                if prof is None:
                    cols: list[Column] = []
                    ws.write_row(0, 0, LONG_HEADER, wrap)
                else:
                    cols = job.columns(prof, r["class_iri"])
                    ws.write_row(0, 0, [h for _, h in BASE_COLUMNS] + [header_text(c, job.req.headers) for c in cols], wrap)
                sheets[key] = (ws, cols, [1])
            return sheets[key]

        for batch in job.rows():
            nodes = job.resolve(batch)
            for r in batch:
                ws, cols, rowno = sheet(r)
                rows = _long_rows(nodes[r["iri"]], r, job.req.values) if prof is None else [_dated(_row(job, r, nodes[r["iri"]], cols), cols)]
                for cells in rows:
                    if rowno[0] > XLSX_MAX_ROWS:
                        break
                    ws.write_row(rowno[0], 0, [("" if isinstance(c, str) and len(c) > XLSX_MAX_CELL else c) for c in cells])
                    rowno[0] += 1
            job.done += len(batch)
            job.progress()
    finally:
        wb.close()


def write_geojson(job: Job, out, total: int) -> None:
    prof = job.profile()
    out.write(b'{"type": "FeatureCollection", "features": [\n')
    first = True
    for batch in job.rows():
        nodes = job.resolve(batch)
        for r in batch:
            cols = job.columns(prof, r["class_iri"])
            props = dict(zip([k for k, _ in BASE_COLUMNS if k not in ("lon", "lat", "wkt")],
                             _base_cells(r, job.req.values)[:5], strict=True))
            for c in cols:
                v = cell(nodes[r["iri"]], c, job.req.values)
                if v:
                    props[c.key] = v
            feat = {"type": "Feature", "id": r["iri"], "geometry": json.loads(r["geojson"]) if r["geojson"] else None,
                    "properties": props}
            out.write(("" if first else ",\n").encode() + json.dumps(feat, ensure_ascii=False).encode("utf-8"))
            first = False
        job.done += len(batch)
        job.progress()
    out.write(b"\n]}\n")


def _gpkg_blob(wkb: bytes | None) -> bytes | None:
    if not wkb:
        return None
    # GeoPackage binary header: magic, version 0, flags (little endian, no envelope), srs_id 4326.
    return b"GP\x00\x01" + struct.pack("<i", 4326) + bytes(wkb)


def write_gpkg(job: Job, path: Path, total: int) -> None:
    prof = job.profile()
    con = sqlite3.connect(str(path))
    try:
        cur = con.cursor()
        cur.executescript("""
            PRAGMA application_id = 0x47504B47; PRAGMA user_version = 10300;
            CREATE TABLE gpkg_spatial_ref_sys (srs_name TEXT NOT NULL, srs_id INTEGER PRIMARY KEY, organization TEXT NOT NULL,
                organization_coordsys_id INTEGER NOT NULL, definition TEXT NOT NULL, description TEXT);
            INSERT INTO gpkg_spatial_ref_sys VALUES ('Undefined cartesian', -1, 'NONE', -1, 'undefined', NULL),
                ('Undefined geographic', 0, 'NONE', 0, 'undefined', NULL),
                ('WGS 84', 4326, 'EPSG', 4326, 'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563,AUTHORITY["EPSG","7030"]],AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","4326"]]', 'WGS 84');
            CREATE TABLE gpkg_contents (table_name TEXT NOT NULL PRIMARY KEY, data_type TEXT NOT NULL, identifier TEXT UNIQUE,
                description TEXT DEFAULT '', last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                min_x DOUBLE, min_y DOUBLE, max_x DOUBLE, max_y DOUBLE, srs_id INTEGER,
                CONSTRAINT fk_gc_r_srs_id FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id));
            CREATE TABLE gpkg_geometry_columns (table_name TEXT NOT NULL, column_name TEXT NOT NULL, geometry_type_name TEXT NOT NULL,
                srs_id INTEGER NOT NULL, z TINYINT NOT NULL, m TINYINT NOT NULL, CONSTRAINT pk_geom_cols PRIMARY KEY (table_name, column_name));
        """)
        tables: dict[str, tuple[str, list[Column], list[str]]] = {}

        def table(r: dict):
            key = r["class"]
            if key not in tables:
                name = "".join(c if c.isalnum() else "_" for c in key)
                cols = job.columns(prof, r["class_iri"])
                names = []
                used: set[str] = set()
                for c in cols:
                    n = "".join(ch if ch.isalnum() else "_" for ch in c.key)[:60]
                    while n.lower() in used or n.lower() in ("fid", "geom", "iri", "label", "class", "dataset", "provider"):
                        n += "_"
                    used.add(n.lower())
                    names.append(n)
                defs = ", ".join(f'"{n}" {"DATE" if c.day else "TEXT"}' for n, c in zip(names, cols, strict=True))
                cur.execute(f'CREATE TABLE "{name}" (fid INTEGER PRIMARY KEY AUTOINCREMENT, geom GEOMETRY, iri TEXT, label TEXT, '
                            f'class TEXT, dataset TEXT, provider TEXT{", " + defs if defs else ""})')
                cur.execute("INSERT INTO gpkg_contents (table_name, data_type, identifier, description, srs_id) VALUES (?, 'features', ?, ?, 4326)",
                            (name, job.class_defs().get(key, {}).get("label") or key, f"RINF Atlas export ({job.req.env})"))
                cur.execute("INSERT INTO gpkg_geometry_columns VALUES (?, 'geom', 'GEOMETRY', 4326, 0, 0)", (name,))
                tables[key] = (name, cols, names)
            return tables[key]

        for batch in job.rows():
            nodes = job.resolve(batch)
            for r in batch:
                name, cols, names = table(r)
                vals = [_gpkg_blob(r["wkb"]), r["iri"], r["label"], r["class"], r["title"] or r["graph_iri"], r["provider"]]
                vals += [cell(nodes[r["iri"]], c, job.req.values) or None for c in cols]
                extra_cols = "".join(f', "{n}"' for n in names)
                cur.execute(f'INSERT INTO "{name}" (geom, iri, label, class, dataset, provider{extra_cols}) '
                            f"VALUES ({', '.join('?' * len(vals))})", vals)
            con.commit()
            job.done += len(batch)
            job.progress()
        for key, (name, _, _) in tables.items():
            ext = job.extent(key)
            if ext:
                cur.execute("UPDATE gpkg_contents SET min_x=?, min_y=?, max_x=?, max_y=? WHERE table_name=?", (*ext, name))
        con.commit()
    finally:
        con.close()
