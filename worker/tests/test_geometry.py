"""Where TripleTrail puts an element: its own position, or its primary location's (section's,
operational point's) only when it has none (#285)."""
from __future__ import annotations

import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from atlas.tt_store import TripleTrail, atlas_pack

REPO = Path(__file__).resolve().parents[2]
ERA = "http://data.europa.eu/949/"
BIN = shutil.which("tripletrail")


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
INSERT DATA {{ GRAPH <{ERA}graph/0073> {{
  # Both: its own net reference, and a primary location that RINF writes latitude first
  <http://ex/op/both> a era:OperationalPoint ; rdfs:label "Paris-Nord" ;
     era:netReference [ gsp:hasGeometry [ gsp:asWKT "POINT(2.3572 48.8808)"^^gsp:wktLiteral ] ] ;
     era:primaryLocation <http://ex/pl/both> .
  <http://ex/pl/both> a era:PrimaryLocation ;
     era:netReference [ gsp:hasGeometry [ gsp:asWKT "POINT(48.8816 2.3561)"^^gsp:wktLiteral ] ] .
  <http://ex/op/primary> a era:OperationalPoint ; rdfs:label "Only primary" ; era:primaryLocation <http://ex/pl/only> .
  <http://ex/pl/only> a era:PrimaryLocation ;
     era:netReference [ gsp:hasGeometry [ gsp:asWKT "POINT(5.5 45.5)"^^gsp:wktLiteral ] ] .
  <http://ex/op/none> a era:OperationalPoint ; rdfs:label "Nowhere" .
  # The same rule for what is part of something else: a siding with a position, and one without
  <http://ex/siding/own> a era:Siding ; rdfs:label "Own" ; era:isPartOf <http://ex/op/both> ;
     gsp:hasGeometry [ gsp:asWKT "POINT(2.4 48.9)"^^gsp:wktLiteral ] .
  <http://ex/siding/part> a era:Siding ; rdfs:label "Part" ; era:isPartOf <http://ex/op/both> .
  # Two rounds: a siding of a point that has only its primary location's position
  <http://ex/siding/far> a era:Siding ; rdfs:label "Far" ; era:isPartOf <http://ex/op/primary> .
}} }}""")
    yield base
    p.terminate()
    p.wait(20)


def _features(base: str, collection: str, **params) -> dict[str, tuple[float, float]]:
    r = httpx.get(f"{base}/prod/tiles/features", params={"collection": collection, "limit": 50, **params}, timeout=30)
    return {f["iri"].removeprefix("http://ex/"): (f.get("lon"), f.get("lat")) for f in r.raise_for_status().json()["features"]}


def test_an_operational_point_is_at_its_own_position(tt):
    at = _features(tt, "operational-point")
    assert at["op/both"] == pytest.approx((2.3572, 48.8808))
    assert at["op/primary"] == pytest.approx((5.5, 45.5))
    assert at["op/none"] == (None, None)
    assert set(_features(tt, "operational-point", bbox="1,45,6,50")) == {"op/both", "op/primary"}
    assert _features(tt, "operational-point", bbox="-30,-10,60,34") == {}


def test_the_extent_of_a_search_holds_only_own_positions(tt):
    r = httpx.get(f"{tt}/prod/tiles/features", params={"collection": "operational-point", "q": "Paris-Nord"}, timeout=30)
    assert r.json()["bbox"] == pytest.approx([2.3572, 48.8808, 2.3572, 48.8808])


def test_a_siding_takes_the_position_of_its_point_only_without_its_own(tt):
    at = _features(tt, "siding")
    assert at["siding/own"] == pytest.approx((2.4, 48.9))
    assert at["siding/part"] == pytest.approx((2.3572, 48.8808))
    assert at["siding/far"] == pytest.approx((5.5, 45.5))


def test_ogc_api_gives_the_same_positions(tt):
    items = httpx.get(f"{tt}/prod/ogc/collections/operational-point/items", params={"geometries": "all"}, timeout=30).json()
    at = {f["id"].rsplit("/", 1)[-1]: f["geometry"] for f in items["features"]}
    assert at["both"] == {"type": "Point", "coordinates": [2.3572, 48.8808]}
    assert at["primary"] == {"type": "Point", "coordinates": [5.5, 45.5]}
