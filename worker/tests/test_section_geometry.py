"""Which line TripleTrail draws, measures and exports for a section of line that has more than one
(#316). Skipped when the `tripletrail` command is not installed."""
import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from atlas.tt_store import TripleTrail, atlas_pack

BIN = shutil.which("tripletrail")
pytestmark = pytest.mark.skipif(BIN is None, reason="the tripletrail command is not installed")
REPO = Path(__file__).resolve().parents[2]
OWN, NET = [[6, 49.6], [6.1, 49.6]], [[5.8, 49.6], [6, 49.61], [6.1, 49.61], [6.3, 49.6]]


def _line(points):
    wkt = ", ".join(f"{x} {y}" for x, y in points)
    return f'gsp:hasGeometry [ gsp:asWKT "LINESTRING ({wkt})"^^gsp:wktLiteral ]'


SECTIONS = {"both": (f"{_line(OWN)} ; era:netReference [ {_line(NET)} ]", OWN),
            "net-only": (f"era:netReference [ {_line(NET)} ]", NET),
            "own-only": (_line(OWN), OWN)}


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([BIN, "serve", "--bind", f"127.0.0.1:{port}", "--location", str(tmp_path_factory.mktemp("tt")),
                          "--dataset", "prod", "--union-default-graph", "prod"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{url}/$/ready").json().get("ready"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    tt = TripleTrail(url, "prod")
    data = "\n".join(f'ex:{name} a era:SectionOfLine ; rdfs:label "{name}" ; {says} .' for name, (says, _) in SECTIONS.items())
    tt.update("PREFIX era: <http://data.europa.eu/949/> PREFIX ex: <http://ex/> PREFIX gsp: <http://www.opengis.net/ont/geosparql#> "
              f"PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> INSERT DATA {{ GRAPH ex:g {{ {data} }} }}")
    tt.put_shapes(atlas_pack(REPO / "shapes", BIN))
    yield f"{url}/prod"
    p.terminate()
    p.wait(10)


def _km(points):
    """Good enough for lines along one parallel."""
    return sum(((x2 - x1) ** 2 * 0.42 + (y2 - y1) ** 2) ** 0.5 for (x1, y1), (x2, y2) in zip(points, points[1:], strict=False)) * 111.2


@pytest.mark.parametrize("name", SECTIONS)
def test_export_geometry(base, name):
    r = httpx.get(f"{base}/ogc/collections/section-of-line/items", params={"limit": 10})
    r.raise_for_status()
    got = {f["id"].split("/")[-1]: f["geometry"]["coordinates"] for f in r.json()["features"]}
    assert got[name] == SECTIONS[name][1]


def test_map_length(base):
    r = httpx.get(f"{base}/tiles/facets", params={"collection": "section-of-line", "measure": "length"})
    r.raise_for_status()
    (c,) = r.json()["collections"]
    assert c["features"] == len(SECTIONS)
    assert c["km"] == pytest.approx(sum(_km(want) for _, want in SECTIONS.values()), rel=0.01)
