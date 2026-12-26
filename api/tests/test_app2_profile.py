"""2.0 line profile, national lines and extra layers (api/app2/profile2.py) against a real TripleTrail.
A national line L1 of two sections (A -> B -> C), each with a track, as ERA links them."""
import importlib
import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
BIN = shutil.which("tripletrail")
pytestmark = pytest.mark.skipif(BIN is None, reason="the tripletrail command is not installed")
REPO = Path(__file__).resolve().parents[2]
ATLAS = "https://rinf-atlas.matdata.eu/ns#"
ERA = "http://data.europa.eu/949/"
G = f"{ERA}graph/0082"
WKT = "http://www.opengis.net/ont/geosparql#"
POS = {"geometry_path": ["era:netReference/gsp:hasGeometry/gsp:asWKT", "gsp:hasGeometry/gsp:asWKT"],
       "geometry_from": [], "line_between": None}


def _cls(key, iri, **rules):
    return {"class": key, "class_iri": ERA + iri, "label": key, "color": "#888", "geometry": "line", "min_zoom": 0,
            "draw_order": None, "shape_file": f"{key}.ttl", "position": 1, "position_rules": {**POS, **rules}}


def _facet(key, cls, kind, path, label=None):
    return {"key": key, "class": cls, "label": label or key, "kind": kind, "datatype": None, "unit": None,
            "position": 1, "color_by": None, "path": path}


DEFS = {"classes": [_cls("operational-point", "OperationalPoint"), _cls("section-of-line", "SectionOfLine"),
                    _cls("running-track", "RunningTrack", geometry_from=["era:isPartOf|^era:hasPart"])],
        "facets": [_facet("opStart", "section-of-line", "link", f"<{ERA}opStart>"),
                   _facet("opEnd", "section-of-line", "link", f"<{ERA}opEnd>"),
                   _facet("lengthOfSectionOfLine", "section-of-line", "range", f"<{ERA}lengthOfSectionOfLine>"),
                   _facet("nationalLine.lineId", "section-of-line", "terms", f"(<{ERA}nationalLine>/<{ERA}lineId>)"),
                   _facet("maximumPermittedSpeed", "running-track", "range", f"<{ERA}maximumPermittedSpeed>", "Speed"),
                   _facet("country", "*", "terms", f"<{ERA}inCountry>"),
                   _facet("infrastructureManager", "*", "terms", f"<{ERA}infrastructureManager>"),
                   _facet("trackDirection", "running-track", "terms", f"<{ERA}trackDirection>")],
        "views": [], "compat": None, "files": {}}


def _update(base, ds, q):
    httpx.post(f"{base}/{ds}/update", content=q.encode(),
               headers={"Content-Type": "application/sparql-update"}).raise_for_status()


def _op(name, lon):
    return f"""<http://ex/{name}> a <{ERA}OperationalPoint> ; <http://www.w3.org/2000/01/rdf-schema#label> "{name}" ;
      <{WKT}hasGeometry> [ <{WKT}asWKT> "POINT ({lon} 49.6)"^^<{WKT}wktLiteral> ] ."""


def _sol(name, a, b, km, lon_a, lon_b):
    return f"""<http://ex/{name}> a <{ERA}SectionOfLine> ; <{ERA}opStart> <http://ex/{a}> ; <{ERA}opEnd> <http://ex/{b}> ;
      <{ERA}lengthOfSectionOfLine> {km} ; <{ERA}nationalLine> [ <{ERA}lineId> "L1" ] ;
      <{WKT}hasGeometry> [ <{WKT}asWKT> "LINESTRING ({lon_a} 49.6, {lon_b} 49.6)"^^<{WKT}wktLiteral> ] ."""


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([BIN, "serve", "--bind", f"127.0.0.1:{port}", "--location", str(tmp_path_factory.mktemp("tt")),
                          "--dataset", "prod", "--dataset", "atlas", "--union-default-graph", "prod"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/$/ready").json().get("ready"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    _update(base, "atlas", f"""PREFIX atlas: <{ATLAS}> INSERT DATA {{
  <urn:atlas:prod:dataset:x> a <http://www.w3.org/ns/dcat#Dataset> ; atlas:env "prod" ; atlas:graph <{G}> ;
     atlas:kind "provider" ; atlas:status "loaded" ; atlas:provider "CFL" ; atlas:fingerprint "a|b|1" .
  <urn:atlas:prod:setting:d> a atlas:Setting ; atlas:env "prod" ; atlas:key "defs" ; atlas:value {json.dumps(json.dumps(DEFS))} .
  <urn:atlas:prod:setting:v> a atlas:Setting ; atlas:env "prod" ; atlas:key "validity" ;
     atlas:value {json.dumps(json.dumps({"date": "2026-12-24", "version": "x", "not_yet": 2, "no_longer": 1}))} . }}""")
    _update(base, "prod", f"""INSERT DATA {{ GRAPH <{G}> {{
  {_op("A", 6.0)} {_op("B", 6.1)} {_op("C", 6.2)}
  {_sol("S1", "A", "B", 2.5, 6.0, 6.1)} {_sol("S2", "B", "C", 3, 6.1, 6.2)}
  <http://ex/T1> a <{ERA}RunningTrack> ; <{ERA}isPartOf> <http://ex/S1> ; <{ERA}maximumPermittedSpeed> 100 .
  <http://ex/S2> <{ERA}hasPart> <http://ex/T2> .
  <http://ex/A> <{ERA}inCountry> <http://ex/country/LUX> ; <{ERA}infrastructureManager> <http://ex/0082_IM> .
  <http://ex/0082_IM> <http://www.w3.org/2000/01/rdf-schema#label> "CFL" .
  <http://ex/T2> a <{ERA}RunningTrack> ; <{ERA}maximumPermittedSpeed> 80 . }}
  GRAPH <{G}> {{ <http://ex/D> a <{ERA}OperationalPoint> . {_sol("S3", "B", "D", 4, 6.1, 6.3)}
  <http://ex/D> <http://www.w3.org/2000/01/rdf-schema#label> "D (from 2999-01-01)" ; <{ERA}validity> <http://ex/v> .
  <http://ex/v> <http://www.w3.org/2006/time#hasBeginning> [ <http://www.w3.org/2006/time#inXSDDate> "2999-01-01" ] .
  <http://ex/T3> a <{ERA}RunningTrack> ; <{ERA}isPartOf> <http://ex/S1> ; <{ERA}maximumPermittedSpeed> 40 . }}
  GRAPH <urn:atlas:validity> {{ <http://ex/S3> <{ATLAS}validity> <{ATLAS}NotValidYet> .
    <http://ex/D> <{ATLAS}validity> <{ATLAS}NotValidYet> . <http://ex/T3> <{ATLAS}validity> <{ATLAS}NoLongerValid> }}
  GRAPH <urn:atlas:quality:{G}> {{ <http://ex/S2> a <http://www.w3.org/ns/shacl#ValidationResult> }} }}""")
    mp = pytest.MonkeyPatch()
    mp.setenv("ATLAS_TRIPLETRAIL_URL", base)
    mp.setenv("ATLAS_CONFIG", str(REPO / "config" / "environments.yaml"))
    mp.setenv("ATLAS_SHAPES", str(REPO / "shapes"))
    mp.setenv("ATLAS_LAYERS", str(tmp_path_factory.mktemp("cfg") / "none.yaml"))
    mp.setenv("ATLAS_ENVS", "prod")
    import app2.main as m
    from fastapi.testclient import TestClient
    m = importlib.reload(m)
    with TestClient(m.app) as c:
        yield c
    mp.undo()
    p.terminate()
    p.wait(10)


def test_lines(client):
    (line,) = client.get("/api/lines", params={"env": "prod", "q": "l1"}).json()
    assert (line["line"], line["graph_iri"], line["provider"], line["sections"], line["length_km"]) == ("L1", G, "CFL", 2, 5.5)
    assert client.get("/api/lines", params={"env": "prod", "q": "nope"}).json() == []


def test_profile_of_a_line(client):
    r = client.post("/api/profile", json={"env": "prod", "line": "L1", "params": ["maximumPermittedSpeed"]})
    assert r.status_code == 200, r.text
    p = r.json()
    assert (p["mode"], p["length_km"], p["gaps"], p["line"]["provider"]) == ("line", 5.5, 0, "CFL")
    assert [s["iri"] for s in p["sections"]] == ["http://ex/S1", "http://ex/S2"]
    assert [(x["label"], x["km"], x["lon"]) for x in p["points"]] == [("A", 0, 6.0), ("B", 2.5, 6.1), ("C", 5.5, 6.2)]
    # the tracks of each section, by era:isPartOf and by ^era:hasPart
    assert [s["cells"]["maximumPermittedSpeed"] for s in p["sections"]] == [{"min": 100, "max": 100}, {"min": 80, "max": 80}]
    assert [[t["iri"] for t in s["tracks"]] for s in p["sections"]] == [["http://ex/T1"], ["http://ex/T2"]]
    assert p["sections"][0]["geometry"]["type"] == "LineString"


def test_profile_route_and_sections(client):
    r = client.post("/api/profile", json={"env": "prod", "from": "http://ex/C", "to": "http://ex/A"}).json()
    assert ([s["iri"] for s in r["sections"]], r["length_km"]) == (["http://ex/S2", "http://ex/S1"], 5.5)
    assert all(s["reversed"] for s in r["sections"])
    r = client.post("/api/profile", json={"env": "prod", "sections": ["http://ex/S2", "http://ex/none"]}).json()
    assert ([s["iri"] for s in r["sections"]], r["missing"]) == (["http://ex/S2"], ["http://ex/none"])
    # S2 is also typed in a validation report's graph: the section's dataset is still its data graph
    assert r["sections"][0]["graph_iri"] == G
    assert client.post("/api/profile", json={"env": "prod"}).status_code == 400
    assert client.post("/api/profile", json={"env": "prod", "from": "http://ex/A", "to": "http://ex/none"}).status_code == 404


def test_only_what_is_valid_today_unless_asked(client):
    # S3 and D are not valid yet, T3 (a track of S1) no longer is: rinf-atlas#272
    def sections(**kw):
        return [s["iri"][-2:] for s in client.post("/api/profile", json={"env": "prod", "line": "L1", **kw}).json()["sections"]]
    assert sections() == ["S1", "S2"]
    assert sections(validity="not_yet") == ["S3"]
    assert sorted(sections(validity="all")) == ["S1", "S2", "S3"]
    lines = {v: [x["sections"] for x in client.get("/api/lines", params={"env": "prod", "q": "L1", "validity": v}).json()]
             for v in ("today", "not_yet", "no_longer", "all")}
    assert lines == {"today": [2], "not_yet": [1], "no_longer": [], "all": [3]}
    route = {"env": "prod", "from": "http://ex/A", "to": "http://ex/D"}
    r = client.post("/api/profile", json=route)
    assert r.status_code == 404 and "D is not valid yet" in r.json()["detail"]
    assert client.post("/api/profile", json={**route, "validity": "all"}).status_code == 200
    assert client.get("/api/lines", params={"env": "prod", "validity": "nope"}).status_code == 422


def test_the_validity_of_a_feature(client):
    f = client.get("/api/feature", params={"env": "prod", "iri": "http://ex/D"}).json()
    assert f["label"] == "D"
    assert f["validity"] == {"status": "not_yet", "periods": [{"from": "2999-01-01", "until": None}]}
    f = client.get("/api/feature", params={"env": "prod", "iri": "http://ex/A"}).json()
    assert f["validity"] == {"status": "today", "periods": []}


def test_no_extra_layers_configured(client):
    assert client.get("/api/layers").json() == []
    assert client.get("/api/layers/nope/1/0/0").status_code == 404


def test_wkt():
    from app2.profile2 import wkt_geojson
    assert wkt_geojson("<http://www.opengis.net/def/crs/EPSG/0/4326> POINT (6.1 49.6)") == {"type": "Point", "coordinates": [6.1, 49.6]}
    assert wkt_geojson("MULTILINESTRING ((1 2, 3 4), (5 6, 7 8))")["coordinates"] == [[[1, 2], [3, 4]], [[5, 6], [7, 8]]]
    assert wkt_geojson("POLYGON ((1 2, 3 4, 5 6, 1 2))") is None


def test_the_period_is_apart_from_the_name(client):
    p = client.post("/api/profile", json={"env": "prod", "line": "L1", "validity": "all"}).json()
    points = {x["iri"]: (x["label"], x["period"]) for x in p["points"]}
    assert points["http://ex/D"] == ("D", {"from": "2999-01-01", "until": None})
    assert points["http://ex/A"] == ("A", None)
    assert all(s["period"] is None for s in p["sections"])


@pytest.mark.parametrize("label, name, period", [
    ("Y.Melle (from 2019-06-01 until 2078-12-31)", "Y.Melle", {"from": "2019-06-01", "until": "2078-12-31"}),
    ("Lede (from 2027-01-01)", "Lede", {"from": "2027-01-01", "until": None}),
    ("Lede (until 2025-06-30)", "Lede", {"from": None, "until": "2025-06-30"}),
    ("Sbl Wk 1 [BSTS_ID=2475]", "Sbl Wk 1 [BSTS_ID=2475]", None),
    ("Halle (Saale) Hbf", "Halle (Saale) Hbf", None),
    ("Frankfurt (Oder)", "Frankfurt (Oder)", None),
    ("Aalst (from the south)", "Aalst (from the south)", None),
])
def test_only_a_period_is_taken_off(client, label, name, period):
    from app2 import validity2
    assert (validity2.strip_period(label), validity2.period_in(label)) == (name, period)


def test_places(client):
    r = client.post("/api/places", json={"env": "prod", "iris": ["http://ex/A", "http://ex/B"]})
    assert r.json()["features"] == {"http://ex/A": {"country": ["LUX"], "infrastructureManager": ["CFL"]},
                                    "http://ex/B": {"country": [], "infrastructureManager": []}}
    assert client.post("/api/places", json={"env": "prod", "iris": []}).json()["features"] == {}
    assert client.post("/api/places", json={"env": "prod", "iris": ["http://ex/> }"]}).status_code == 400
    assert client.post("/api/places", json={"env": "nope", "iris": []}).status_code == 404
