"""rinf-describe's shapes beside the facet shapes: TripleTrail's describe pages ("Full describe")
show its groups and widgets, and the map's layers and facets stay as they were."""
from __future__ import annotations

import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from atlas.ingest import shapes_digest
from atlas.shapes import load_shapes
from atlas.tt_store import TripleTrail, atlas_pack, describe_files, hidden_from_layers

BIN = shutil.which("tripletrail")
REPO = Path(__file__).resolve().parents[2]
DESCRIBE = REPO / "describe-shapes"
ERA = "http://data.europa.eu/949/"


def test_describe_files_are_prefixed_and_optional(tmp_path):
    files = describe_files(DESCRIBE)
    assert "describe-section-of-line.ttl" in files and "describe-describe.ttl" in files
    assert all(n.startswith("describe-") and n.endswith(".ttl") for n in files)
    assert describe_files(None) == {} and describe_files(tmp_path / "missing") == {}


def test_digest_changes_with_the_describe_shapes_only_when_there_are_some(tmp_path):
    base = shapes_digest(REPO / "shapes", "no-such-binary")
    assert shapes_digest(REPO / "shapes", "no-such-binary", None) == base  # deployments without them keep theirs
    assert shapes_digest(REPO / "shapes", "no-such-binary", tmp_path) == base  # an empty folder is none
    with_describe = shapes_digest(REPO / "shapes", "no-such-binary", DESCRIBE)
    assert with_describe != base
    (tmp_path / "x.ttl").write_text("# changed\n", encoding="utf-8")
    assert shapes_digest(REPO / "shapes", "no-such-binary", tmp_path) not in (base, with_describe)


@pytest.fixture(scope="module")
def tt(tmp_path_factory):
    if BIN is None:
        pytest.skip("the tripletrail command is not installed")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([BIN, "serve", "--bind", f"127.0.0.1:{port}", "--location", str(tmp_path_factory.mktemp("tt")),
                          "--dataset", "plain", "--dataset", "described"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/$/ready").json().get("ready"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    data = f"""PREFIX era: <{ERA}> PREFIX gsp: <http://www.opengis.net/ont/geosparql#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
INSERT DATA {{
  <http://ex/sol/1> a era:SectionOfLine, era:InfrastructureElement ; rdfs:label "Testelt - Langdorp" ;
     era:opStart <http://ex/op/a> ; era:opEnd <http://ex/op/b> ; era:lengthOfSectionOfLine "6.0"^^xsd:double ;
     era:hasPart <http://ex/track/1> .
  <http://ex/track/1> a era:RunningTrack ; rdfs:label "Track 1" ; era:maximumPermittedSpeed 120 .
  <http://ex/op/a> a era:OperationalPoint ; rdfs:label "Testelt" ; gsp:hasGeometry <http://ex/geo/a> .
  <http://ex/op/b> a era:OperationalPoint ; rdfs:label "Langdorp" ; gsp:hasGeometry <http://ex/geo/b> .
  <http://ex/geo/a> gsp:asWKT "POINT(4.95 50.96)"^^gsp:wktLiteral .
  <http://ex/geo/b> gsp:asWKT "POINT(4.87 51.00)"^^gsp:wktLiteral .
}}"""
    plain, described = TripleTrail(base, "plain"), TripleTrail(base, "described")
    plain.put_shapes(atlas_pack(REPO / "shapes", BIN), {"name": "test"})
    described.put_shapes(atlas_pack(REPO / "shapes", BIN, DESCRIBE), {"name": "test"})
    plain.update(data)
    described.update(data)
    yield base
    p.terminate()
    p.wait(10)


def widgets(view) -> list[str]:
    out = []

    def walk(o):
        if isinstance(o, dict):
            if o.get("widget"):
                out.append(o["widget"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(view)
    return out


def view(base: str, ds: str, iri: str) -> dict:
    r = httpx.get(f"{base}/{ds}/describe", params={"iri": iri, "format": "view"})
    r.raise_for_status()
    return r.json()


def test_describe_page_has_rinf_describe_groups_and_widgets(tt):
    plain = view(tt, "plain", "http://ex/sol/1")
    described = view(tt, "described", "http://ex/sol/1")
    assert "RouteDiagramViewer" not in widgets(plain)
    assert "RouteDiagramViewer" in widgets(described)
    labels = [g.get("label") for g in described["groups"]]
    assert "Route" in labels and "Track characteristics" in labels


def test_describe_shapes_are_hidden_from_the_map_and_the_ogc_api():
    ttl = hidden_from_layers(describe_files(DESCRIBE))
    hidden = "<https://rinf-describe.matdata.eu/shapes/{}> tts:hiddenFrom tts:Reader-Map, tts:Reader-OgcFeatures ."
    assert hidden.format("infrastructure-element") in ttl and hidden.format("section-of-line") in ttl


def test_map_layers_and_facets_do_not_change(tt):
    style = {ds: httpx.get(f"{tt}/{ds}/tiles/style.json").json()["layers"] for ds in ("plain", "described")}
    assert style["plain"] == style["described"]
    for c in ("section-of-line", "operational-point", "track"):
        assert httpx.get(f"{tt}/plain/tiles/facets/{c}").json() == httpx.get(f"{tt}/described/tiles/facets/{c}").json()


def test_the_ogc_api_lists_the_atlas_classes_only(tt):
    """#339: not the generated Geometry, InfrastructureElement and the like, which hide the classes in a GIS."""
    keys = sorted(c.key for c in load_shapes(REPO / "shapes").classes)
    for ds in ("plain", "described"):
        found = httpx.get(f"{tt}/{ds}/ogc/collections", headers={"Accept": "application/json"}).json()["collections"]
        assert sorted(c["id"] for c in found) == keys
    items = httpx.get(f"{tt}/described/ogc/collections/operational-point/items").json()
    assert len(items["features"]) == 2
