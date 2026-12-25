"""The search (TripleTrail's `q=`) finds features by their codes, not only by their label.

Since TripleTrail 0.4.0 (tripletrail#820) its map search also reads the `atlas:kind "text"`
facets of the installed shapes, on any path, as 1.x put those values in its search text: a
uopid such as NOKVG finds Kongsvinger, a border point ID its operational point. These tests check
the search against a real TripleTrail server started as docker-compose.yml starts it.
"""
import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest
import yaml
from atlas.defs import defs
from atlas.shapes import load_shapes
from atlas.tt_store import TripleTrail, atlas_pack

BIN = shutil.which("tripletrail")
REPO = Path(__file__).resolve().parents[2]
ERA = "http://data.europa.eu/949/"


def test_compose_passes_no_text_properties():
    # TripleTrail indexes the text facets from the shapes; flags would only add properties.
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "--text-properties" not in compose["services"]["tripletrail"]["command"]


def test_shapes_have_text_facets_on_a_path():
    shapes = load_shapes(REPO / "shapes")
    nested = {(c.key, f.key) for c in shapes.classes for f in c.facets if f.kind == "text" and not f.simple}
    assert ("operational-point", "referenceBorderPoint.borderPointId") in nested


@pytest.fixture(scope="module")
def tt(tmp_path_factory):
    if BIN is None:
        pytest.skip("the tripletrail command is not installed")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([BIN, "serve", "--bind", f"127.0.0.1:{port}", "--location", str(tmp_path_factory.mktemp("tt")),
                          "--dataset", "prod", "--union-default-graph", "prod"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/$/ready").json().get("ready"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    t = TripleTrail(base, "prod")
    t.put_shapes(atlas_pack(REPO / "shapes", BIN), {"name": "test"})
    t.update(f"""PREFIX era: <{ERA}> PREFIX gsp: <http://www.opengis.net/ont/geosparql#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
INSERT DATA {{ GRAPH <{ERA}graph/0076> {{
  <http://ex/op/kvg> a era:OperationalPoint ; rdfs:label "Kongsvinger" ; era:opName "Kongsvinger" ;
     era:uopid "NOKVG" ; gsp:hasGeometry <http://ex/geo/kvg> .
  <http://ex/geo/kvg> gsp:asWKT "POINT(12.0 60.19)"^^gsp:wktLiteral .
  <http://ex/op/bv> a era:OperationalPoint ; rdfs:label "Bettembourg-Voyageurs" ;
     era:uopid "LUBt-V" ; gsp:hasGeometry <http://ex/geo/bv> .
  <http://ex/op/border> a era:OperationalPoint ; rdfs:label "Border" ; era:uopid "XXBRD" ;
     era:referenceBorderPoint <http://ex/bp/1> ; gsp:hasGeometry <http://ex/geo/border> .
  <http://ex/bp/1> era:borderPointId "EU00063" .
  <http://ex/geo/border> gsp:asWKT "POINT(6.0 50.0)"^^gsp:wktLiteral .
  <http://ex/geo/bv> gsp:asWKT "POINT(6.1 49.5)"^^gsp:wktLiteral .
  <http://ex/tunnel/1> a era:Tunnel ; rdfs:label "Tunnel" ; era:tunnelIdentification "TUN-0042" ;
     gsp:hasGeometry <http://ex/geo/t1> .
  <http://ex/geo/t1> gsp:asWKT "LINESTRING(12.0 60.1, 12.1 60.2)"^^gsp:wktLiteral .
  <http://ex/sol/1> a era:SectionOfLine ; rdfs:label "Aa <-> Bb" ; era:nationalLine <http://ex/line/0360> ;
     gsp:hasGeometry <http://ex/geo/s1> .
  <http://ex/sol/2> a era:SectionOfLine ; rdfs:label "Bb <-> Cc" ; era:nationalLine <http://ex/line/0361> ;
     gsp:hasGeometry <http://ex/geo/s2> .
  <http://ex/line/0360> era:lineId "0360" .
  <http://ex/line/0361> era:lineId "0361" .
  <http://ex/geo/s1> gsp:asWKT "LINESTRING(4.0 50.1, 4.1 50.2)"^^gsp:wktLiteral .
  <http://ex/geo/s2> gsp:asWKT "LINESTRING(4.1 50.2, 4.2 50.3)"^^gsp:wktLiteral .
}} }}""")
    yield base
    p.terminate()
    p.wait(10)


def hits(base: str, q: str) -> list[str]:
    r = httpx.get(f"{base}/prod/tiles/features",
                  params=[("collection", "operational-point"), ("collection", "tunnel"),
                          ("collection", "section-of-line"), ("q", q), ("limit", "10")])
    r.raise_for_status()
    return [f["iri"] for f in r.json()["features"]]


@pytest.mark.parametrize("q", ["NOKVG", "nokvg", "NOKV", "Kongsvinger"])
def test_search_finds_an_operational_point_by_its_uopid(tt, q):
    assert hits(tt, q) == ["http://ex/op/kvg"]


def test_search_finds_a_code_with_a_hyphen(tt):
    assert hits(tt, "LUBt-V") == ["http://ex/op/bv"]


def test_search_finds_other_identifier_codes(tt):
    assert hits(tt, "TUN-0042") == ["http://ex/tunnel/1"]


def test_search_finds_a_code_on_a_longer_path(tt):
    # operational-point referenceBorderPoint.borderPointId: era:referenceBorderPoint/era:borderPointId
    assert hits(tt, "EU00063") == ["http://ex/op/border"]


def test_search_finds_the_sections_of_a_line_by_its_number(tt):
    assert hits(tt, "0360") == ["http://ex/sol/1"]
    # the filter on the same path still works
    r = httpx.get(f"{tt}/prod/tiles/features", params={"collection": "section-of-line", "nationalLine.lineId": "0361"})
    assert [f["iri"] for f in r.raise_for_status().json()["features"]] == ["http://ex/sol/2"]


def test_a_facet_that_is_only_for_the_search_is_not_shown():
    d = defs(load_shapes(REPO / "shapes"))
    keys = [f["key"] for f in d["facets"] if f["class"] == "section-of-line"]
    assert "nationalLine.lineId" in keys and "nationalLine.lineId.search" not in keys
    # a text facet with a path of its own is listed as before
    assert any(f["class"] == "operational-point" and f["key"] == "uopid" for f in d["facets"])
