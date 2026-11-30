"""2.0 exports (atlas.exporter2): geometry conversions. The jobs against a real TripleTrail are
in api/tests/test_app2_exports.py, with the api that queues them."""
import struct

import httpx
import pyoxigraph as ox

from atlas.exporter2 import TTStore, bounds, point_on, wkb, wkt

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
