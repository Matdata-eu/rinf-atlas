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


def _sol2(*a):
    """A section without a national line."""
    return _sol(*a).replace(f'<{ERA}nationalLine> [ <{ERA}lineId> "L1" ] ;', "")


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
  GRAPH <{G}> {{ <http://ex/C> <{ERA}uopid> "EU00001" . <http://ex/B> <{ERA}uopid> "LU00002" .
    <http://ex/A> <{ERA}referenceBorderPoint> <http://ex/border/7> .
    {_op("C2", 6.2)} <http://ex/C2> <{ERA}uopid> "EU00001" . {_op("Z", 6.9)} {_sol2("S9", "C2", "Z", 9, 6.2, 6.9)} }}
  GRAPH <{ERA}graph/0076> {{ {_op("N1", 6.2)} {_op("N2", 6.3)} {_op("N3", 6.4)} {_op("N4", 6.1)} {_op("N5", 5.9)} {_op("N6", 5.8)}
    <http://ex/N1> <{ERA}uopid> "EU00001" . <http://ex/N3> <{ERA}uopid> "EU00009" . <http://ex/N4> <{ERA}uopid> "LU00002" .
    <http://ex/N5> <{ERA}referenceBorderPoint> <http://ex/border/7> .
    {_sol2("X1", "N1", "N2", 1.5, 6.2, 6.3)} {_sol2("X2", "N3", "N4", 1, 6.4, 6.1)} {_sol2("X3", "N5", "N6", 2, 5.9, 5.8)} }}
  # stations of two editions (#462): P and Q have a successor, R has none, U has two, V only in another dataset
  GRAPH <{G}> {{ {_op("P1", 1.0)} {_op("P2", 1.0)} {_op("Q1", 1.1)} {_op("Q2", 1.1)} {_op("M1", 1.2)} {_op("M2", 1.2)}
    {_op("R1", 1.3)} {_op("U1", 1.4)} {_op("U2", 1.4)} {_op("U3", 1.4)} {_op("V1", 1.5)}
    {"".join(f'<http://ex/{n}> <{ERA}uopid> "DE{n[0]}" . ' for n in "P1 P2 Q1 Q2 M1 M2 R1 U1 U2 U3 V1".split())}
    {_sol2("E1", "P1", "M1", 10, 1.0, 1.2)} {_sol2("E2", "M1", "Q1", 11, 1.2, 1.1)}
    {_sol2("E3", "P2", "M2", 12, 1.0, 1.2)} {_sol2("E4", "M2", "Q2", 13, 1.2, 1.1)} }}
  GRAPH <{ERA}graph/0076> {{ {_op("V2", 1.5)} <http://ex/V2> <{ERA}uopid> "DEV" . }}
  # the same by their canonical address (#469); E3 has P's too, but is another class
  GRAPH <{G}> {{ {"".join(f'<http://ex/{n}> <{ERA}canonicalURI> <http://ex/canonical/{c}> . ' for n, c in
                         {"P1": "P", "P2": "P", "E3": "P", "E1": "E", "E4": "E", "R1": "R", "V1": "V", "D": "D", "A": "D",
                          "U1": "U", "U2": "U", "U3": "U"}.items())} }}
  GRAPH <{ERA}graph/0076> {{ <http://ex/V2> <{ERA}canonicalURI> <http://ex/canonical/V> }}
  GRAPH <urn:atlas:validity> {{ {"".join(f"<http://ex/{n}> <{ATLAS}validity> <{ATLAS}NoLongerValid> . "
                                         for n in "P1 Q1 M1 R1 U1 V1 E1 E2".split())} }}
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


def _route(client, a, b, **kw):
    return client.post("/api/profile", json={"env": "prod", "from": f"http://ex/{a}", "to": f"http://ex/{b}", **kw})


def test_a_route_goes_on_across_a_border(client):
    """rinf-atlas#277: C and N1 have the same EU code, A and N5 the same reference border point."""
    p = _route(client, "A", "N2").json()
    assert ([s["iri"][-2:] for s in p["sections"]], p["length_km"], p["gaps"]) == (["S1", "S2", "X1"], 7.0, 0)
    assert [(x["label"], x["km"]) for x in p["points"]] == [("A", 0), ("B", 2.5), ("C", 5.5), ("N2", 7.0)]
    assert [x.get("same_as") for x in p["points"]] == [None, None, {"iri": "http://ex/N1", "label": "N1", "period": None}, None]
    assert not any(s["gap_before"] for s in p["sections"])
    back = _route(client, "A", "N2", reverse=True).json()
    assert [(x["label"], x["same_as"]["label"]) for x in back["points"] if "same_as" in x] == [("N1", "C")]
    # over the reference border point, and over two borders
    assert _route(client, "B", "N6").json()["length_km"] == 4.5
    assert _route(client, "N6", "N2").json()["length_km"] == 9.0


def test_a_route_to_the_same_point(client):
    """rinf-atlas#353: not an empty profile, also when the end is the same border point in the other country."""
    for b, says in (("A", "the same operational point"), ("N5", "the same border point")):
        r = _route(client, "A", b)
        assert r.status_code == 404 and says in r.json()["detail"], r.text
    assert _route(client, "A", "A", via=["http://ex/C"]).status_code == 200  # there and back


def test_a_route_names_the_points_that_do_not_exist(client):
    """rinf-atlas#378: an outdated link is not a gap in the network."""
    def says(a, b, **kw):
        r = _route(client, a, b, **kw)
        assert r.status_code == 404, r.text
        return r.json()["detail"]
    one = "RINF Atlas has no operational point with the address of the {}. It may have been removed or renamed in RINF."
    assert says("gone", "A") == one.format("start, http://ex/gone")
    assert says("A", "gone") == one.format("end, http://ex/gone")
    assert says("A", "C", via=["http://ex/gone"]) == one.format("via point, http://ex/gone")
    assert says("A", "C", via=["http://ex/B", "http://ex/gone"]) == one.format("via point 2, http://ex/gone")
    assert says("gone", "S1") == ("RINF Atlas has no operational points with these addresses: http://ex/gone (start), "
                                  "http://ex/S1 (end). They may have been removed or renamed in RINF.")
    assert "http://ex/gone (start), http://ex/gone (end)" in says("gone", "gone")
    # a point that is not valid today does exist, and so do two points that nothing connects
    assert "D is not valid yet" in says("A", "D")
    assert "no connected sections" in says("A", "N4")


def test_a_route_uses_the_same_station_in_its_scope(client):
    """rinf-atlas#462: a station of last year's edition is replaced by this year's."""
    def asked(a, b, **kw):
        r = _route(client, a, b, **kw)
        assert r.status_code == 200, r.text
        p = r.json()
        return [s["iri"][-2:] for s in p["sections"]], {x["iri"][-2:]: x["by"]["iri"][-2:] for x in p["replaced"]}
    new, old = ["E3", "E4"], ["E1", "E2"]
    assert asked("P2", "Q2") == (new, {})
    assert asked("P1", "Q2") == (new, {"P1": "P2"})
    assert asked("P2", "Q1") == (new, {"Q1": "Q2"})
    assert asked("P1", "Q1", via=["http://ex/M1"]) == (new, {"P1": "P2", "M1": "M2", "Q1": "Q2"})
    assert asked("P1", "Q1", validity="all") == (old, {})
    assert asked("P2", "Q1", validity="no_longer") == (old, {"P2": "P1"})
    (x,) = _route(client, "P1", "Q2").json()["replaced"]
    assert x == {"iri": "http://ex/P1", "label": "P1", "period": None, "status": "no_longer",
                 "by": {"iri": "http://ex/P2", "label": "P2", "period": None}}


def test_a_route_from_a_station_without_one_successor(client):
    """None, two, or only in another dataset: nothing is guessed, and the message says what to do."""
    for a in ("R1", "U1", "V1"):
        r = _route(client, a, "Q2")
        assert (r.status_code, r.json()["detail"]) == (404, f"no route: {a} is no longer valid. "
                                                       "Choose another operational point, or show everything.")
    # last year's and this year's address of one station
    r = _route(client, "P1", "P2")
    assert (r.status_code, r.json()["detail"]) == (404, "start and end are the same operational point")


def _code(iri, uopid, graph=G):
    return {"iri": f"http://ex/{iri}", "uopid": uopid, "graph": graph}


def test_a_route_finds_a_station_that_left_the_data_by_its_code(client):
    """rinf-atlas#468: the address is gone, the UOPID and dataset in the link are not."""
    def asked(a, b, *codes, **kw):
        r = _route(client, a, b, codes=list(codes), **kw)
        assert r.status_code == 200, r.text
        p = r.json()
        return [s["iri"][-2:] for s in p["sections"]], {x["iri"][10:]: (x["by"]["iri"][10:], x["status"]) for x in p["replaced"]}, p
    new, old = ["E3", "E4"], ["E1", "E2"]
    x, y, v = _code("gone1", "DEP"), _code("gone2", "DEQ"), _code("gone3", "DEM")
    assert asked("gone1", "Q2", x)[:2] == (new, {"gone1": ("P2", "gone")})
    sections, replaced, p = asked("gone1", "gone2", x, v, y, via=["http://ex/gone3"])
    assert (sections, replaced) == (new, {"gone1": ("P2", "gone"), "gone2": ("Q2", "gone"), "gone3": ("M2", "gone")})
    assert p["codes"] == [x, v, y]  # as they came, in the order of the route
    assert next(r for r in p["replaced"] if r["iri"] == "http://ex/gone1")["period"] is None
    # without a dataset, and with one that no longer has it
    assert asked("gone1", "Q2", _code("gone1", "DEP", None))[1] == {"gone1": ("P2", "gone")}
    assert asked("gone1", "Q2", _code("gone1", "DEP", f"{ERA}graph/0076"))[1] == {"gone1": ("P2", "gone")}
    # next to a station that is there, but of last year
    assert asked("gone1", "Q1", x)[:2] == (new, {"gone1": ("P2", "gone"), "Q1": ("Q2", "no_longer")})
    # in the scope that was asked for
    assert asked("gone1", "Q1", x, validity="no_longer")[:2] == (old, {"gone1": ("P1", "gone")})
    # one of two datasets: the border code EU00001 is C and C2 in one, N1 in the other
    assert asked("gone1", "N2", _code("gone1", "EU00001", f"{ERA}graph/0076"))[1] == {"gone1": ("N1", "gone")}


def test_a_code_that_finds_nothing_or_several(client):
    def says(a, b, *codes, **kw):
        r = _route(client, a, b, codes=list(codes), **kw)
        assert r.status_code == 404, r.text
        return r.json()["detail"]
    plain = says("gone", "Q2")
    assert plain == ("RINF Atlas has no operational point with the address of the start, http://ex/gone. "
                     "It may have been removed or renamed in RINF.")
    assert says("gone", "Q2", _code("gone", "DEX")) == f"{plain} No operational point with its UOPID DEX is valid today."
    assert says("gone", "Q2", _code("gone", "DER")).endswith("No operational point with its UOPID DER is valid today.")
    assert says("gone", "Q2", _code("gone", "DER"), validity="not_yet").endswith("UOPID DER will be valid later.")
    assert says("gone", "Q2", _code("gone", "DEP"), validity="all").endswith(
        "Its UOPID DEP fits several operational points. Choose one.")
    assert says("gone", "Q2", _code("gone", "DEU")).endswith("Its UOPID DEU fits several operational points. Choose one.")
    # several in different datasets, and none of them in the link's
    assert says("gone", "Q2", _code("gone", "LU00002", None)).endswith("Its UOPID LU00002 fits several operational points. Choose one.")
    # a code from a link can hold anything
    assert says("gone", "Q2", _code("gone", 'DE" } #\\ö😀')).endswith('No operational point with its UOPID DE" } #\\ö😀 is valid today.')
    # two that are gone, of which one is found: only the other is named
    assert says("gone", "gone2", _code("gone", "DEU"), _code("gone2", "DEQ")).startswith(plain)
    both = says("gone", "gone2", _code("gone", "DEU"), _code("gone2", "DEX"))
    assert both.endswith("The UOPID DEU (start) fits several operational points. Choose one. "
                         "No operational point with the UOPID DEX (end) is valid today.")
    assert client.post("/api/profile", json={"env": "prod", "from": "http://ex/A", "to": "http://ex/C",
                                             "codes": [_code("A", "x" * 201)]}).status_code == 422


def test_the_codes_of_a_route(client):
    """For its link: also of a point that the route replaced, and none where RINF has none."""
    assert _route(client, "P1", "Q2").json()["codes"] == [_code("P1", "DEP"), _code("Q2", "DEQ")]
    assert _route(client, "A", "C").json()["codes"] == [_code("C", "EU00001")]
    # the code of the data counts, not the one of the link
    assert _route(client, "P2", "Q2", codes=[_code("P2", "other")]).json()["codes"][0] == _code("P2", "DEP")
    assert client.post("/api/profile", json={"env": "prod", "line": "L1"}).json()["codes"] == []


def test_a_border_is_joined_by_its_code_only(client):
    # N4 has B's code, which is not an EU one; N3's EU code is nobody else's
    r = _route(client, "A", "N4")
    assert r.status_code == 404 and "At a border" in r.json()["detail"]
    # C2 has C's code in the same dataset, but N1 of the other one is the same place as both
    assert _route(client, "A", "C").json()["length_km"] == 5.5
    from app2 import profile2
    joins = {(e.a[-2:], e.b[-2:]) for e in profile2.border_joins("prod")}
    assert ("/C", "C2") not in joins and joins == {("/C", "N1"), ("C2", "N1"), ("/A", "N5")}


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
    assert f["validity"] == {"status": "not_yet", "periods": [{"from": "2999-01-01", "until": None}], "successor": None}
    f = client.get("/api/feature", params={"env": "prod", "iri": "http://ex/A"}).json()
    assert f["validity"] == {"status": "today", "periods": [], "successor": None}


def test_the_element_of_today_for_one_that_ended(client, monkeypatch):
    """rinf-atlas#469: by era:canonicalURI in the same dataset, only when exactly one is valid today."""
    from app2 import validity2

    def successor(name):
        return client.get("/api/feature", params={"env": "prod", "iri": f"http://ex/{name}"}).json()["validity"]["successor"]
    assert successor("P1") == {"iri": "http://ex/P2", "label": "P2", "period": None}
    assert successor("E1")["iri"] == "http://ex/E4"
    # none, two, and one in another dataset only
    assert [successor(x) for x in ("R1", "U1", "V1")] == [None] * 3
    # valid today and not valid yet: not even asked
    monkeypatch.setattr(validity2, "successor", lambda *_: pytest.fail("asked"))
    assert [successor(x) for x in ("P2", "D")] == [None] * 2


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


def test_labels_of_filter_values(client):
    r = client.post("/api/labels", json={"env": "prod", "iris": ["http://ex/A", "http://ex/nothing"]})
    assert r.json() == {"env": "prod", "labels": {"http://ex/A": "A"}}
    assert client.post("/api/labels", json={"env": "prod", "iris": []}).json()["labels"] == {}
    assert client.post("/api/labels", json={"env": "prod", "iris": ["http://ex/> }"]}).status_code == 400
    assert client.post("/api/labels", json={"env": "nope", "iris": []}).status_code == 404
