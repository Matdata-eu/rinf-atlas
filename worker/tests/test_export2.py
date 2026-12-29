"""2.0 exports (atlas.exporter2): geometry conversions. The jobs against a real TripleTrail are
in api/tests/test_app2_exports.py, with the api that queues them."""
import json
import struct
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
import tripletrail as ox
from atlas import exporter2
from atlas.exporter2 import Job2, TTStore, bounds, point_on, wkb, wkt

LINE = {"type": "LineString", "coordinates": [[6.1, 49.6], [6.15, 49.65], [6.2, 49.7]]}
MULTI = {"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]], [[2, 2], [3, 3.5]]]}


def test_wkt_as_postgis_writes_it():
    assert wkt({"type": "Point", "coordinates": [6.12345678, 49.0]}) == "POINT(6.1234568 49)"
    assert wkt(LINE) == "LINESTRING(6.1 49.6,6.15 49.65,6.2 49.7)"
    assert wkt(MULTI) == "MULTILINESTRING((0 0,1 1),(2 2,3 3.5))"
    assert wkt(None) == "" and wkt({"type": "Unknown"}) == ""


def test_wkb():
    p = wkb({"type": "Point", "coordinates": [1.5, 2.5]})
    assert p == struct.pack("<BIdd", 1, 1, 1.5, 2.5)
    m = wkb(MULTI)
    assert struct.unpack("<BII", m[:9]) == (1, 5, 2)  # little endian, MultiLineString of two
    assert struct.unpack("<BII", m[9:18]) == (1, 2, 2)  # its first LineString has two points
    assert wkb(None) is None


def test_bounds_and_point():
    assert bounds(MULTI) == (0, 0, 3, 3.5)
    assert point_on(LINE) == (6.15, 49.65)
    assert point_on(None) == (None, None)


def test_tt_store_reads_a_value_over_16_mb():
    big = "v" * 17_000_000
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["accept"] = req.headers["accept"]
        seen["graph"] = req.url.params.get("default-graph-uri")
        body = ('<?xml version="1.0"?><sparql xmlns="http://www.w3.org/2005/sparql-results#">'
                '<head><variable name="o"/></head><results><result><binding name="o">'
                f'<literal>{big}</literal></binding></result></results></sparql>')
        return httpx.Response(200, content=body.encode(),
                              headers={"Content-Type": "application/sparql-results+xml"})

    store = TTStore("http://tt", "prod", httpx.Client(transport=httpx.MockTransport(handler)))
    rows = list(store.query("SELECT ?o WHERE { ?s ?p ?o }", default_graph=[ox.NamedNode("http://g")]))
    assert seen == {"accept": "application/sparql-results+xml", "graph": "http://g"}
    assert len(rows[0]["o"].value) == 17_000_000


# --- the geometry of a selection: from its box or from the whole class -------------------------------

class Server:
    """TripleTrail with one class of 400 tracks, one per 0.1 degree from 0 to 40. The selection is
    `picked`; `box` is the bbox that the server gives for it, `lost` have no item at all, and every
    IRI has `part` in it."""

    def __init__(self, picked, box=None, lost=(), part="track"):
        self.picked, self.lost, self.asked = list(picked), set(lost), []
        self.iri = f"http://ex/{part}/{{}}".format
        self.box = box or [min(self.picked) / 10, 50, max(self.picked) / 10, 50]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        q = req.url.params
        limit, offset = int(q["limit"]), int(q.get("offset", 0))
        w, _, e, _ = map(float, q["bbox"].split(",")) if "bbox" in q else (-180, 0, 180, 0)
        there = [i for i in (self.picked if "q" in q else range(400)) if w <= i / 10 <= e]
        if req.url.path.endswith("/items"):
            self.asked.append("box" if "bbox" in q else "class")
            there = [i for i in there if i not in self.lost]
            feats = [{"id": quote(self.iri(i), safe=":/"), "geometry": {"type": "Point", "coordinates": [i / 10, 50]}} for i in there]
            return httpx.Response(200, json={"features": feats[offset:offset + limit]})
        feats = [{"iri": self.iri(i), "collection": "track", "lon": i / 10, "lat": 50} for i in there]
        return httpx.Response(200, json={"total": len(there), "features": feats[offset:offset + limit], "bbox": self.box})


def _geometry(server, tmp_path, monkeypatch) -> tuple[Job2, dict]:
    monkeypatch.setattr(exporter2, "OGC_PAGE", 5)  # 80 pages for the class
    cfg = SimpleNamespace(tripletrail_url="http://tt", export_batch=2, export_dir=tmp_path, dataset=lambda env: env)
    state = SimpleNamespace(set_export=lambda *a, **k: None, export=lambda i: {"status": "running"},
                            datasets=lambda env: {}, tt=None)
    rec = {"iri": "urn:x:1", "request": json.dumps({"env": "prod", "format": "geojson",
                                                    "params": [["collection", "track"], ["q", "x"]]})}
    job = Job2(cfg, state, rec, [], {"classes": []}, httpx.Client(transport=httpx.MockTransport(server)))
    monkeypatch.setattr(job, "_graphs", lambda batch: None)
    rows = [r for batch in job.rows() for r in batch]
    assert len(rows) == len(server.picked)  # each once
    return job, {int(r["iri"].rsplit("/", 1)[1]): r["wkt"] for r in rows}


def test_a_small_selection_reads_its_box(tmp_path, monkeypatch):
    server = Server(range(100, 112))
    job, got = _geometry(server, tmp_path, monkeypatch)
    assert got == {i: f"POINT({wkt_num(i)} 50)" for i in server.picked} and not job.without_geometry
    assert server.asked == ["box"] * 3  # 12 of them, 5 a page


@pytest.mark.parametrize("picked", [range(0, 400), range(0, 400, 40)], ids=["most of the class", "a few, far apart"])
def test_a_wide_selection_reads_the_class(picked, tmp_path, monkeypatch):
    server = Server(picked)
    _, got = _geometry(server, tmp_path, monkeypatch)
    assert set(got) == set(picked) and all(got.values())
    assert set(server.asked) == {"class"}


@pytest.mark.parametrize("box", [[10.3, 50, 10.5, 50], [30, 50, 30.2, 50]], ids=["too small", "elsewhere"])
def test_a_wrong_box_loses_no_geometry(box, tmp_path, monkeypatch):
    server = Server(range(100, 112), box)
    job, got = _geometry(server, tmp_path, monkeypatch)
    assert got == {i: f"POINT({wkt_num(i)} 50)" for i in server.picked} and not job.without_geometry
    assert server.asked[0] == "box" and "class" in server.asked


@pytest.mark.parametrize("part", ["plain", "a%2Cb", "a%252Cb", "a%23b"])
@pytest.mark.parametrize("picked", [range(100, 112), range(0, 400)], ids=["box", "class"])
def test_an_iri_with_a_percent_keeps_its_geometry(picked, part, tmp_path, monkeypatch):
    server = Server(picked, part=part)
    job, got = _geometry(server, tmp_path, monkeypatch)
    assert got == {i: f"POINT({wkt_num(i)} 50)" for i in server.picked} and not job.without_geometry
    assert set(server.asked) == {"box" if len(picked) == 12 else "class"}


def test_a_geometry_that_no_page_gives_is_counted(tmp_path, monkeypatch):
    job, got = _geometry(Server(range(100, 112), lost=[103, 104]), tmp_path, monkeypatch)
    assert [i for i, w in got.items() if not w] == [103, 104]
    assert job.without_geometry == 2


def wkt_num(i: int) -> str:
    return f"{i / 10:g}"
