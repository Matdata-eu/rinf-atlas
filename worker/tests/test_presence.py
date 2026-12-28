"""Elements that only say there is nothing are no features (atlas.presence, rinf-atlas#276)."""
import time

import httpx
from atlas import ingest, presence
from atlas.shapes import load_shapes
from atlas.tt_store import TripleTrail
from test_ingest2 import G1, REPO, SHAPES_G, SHP, Cfg, Env, needs_tt, server, st  # noqa: F401  (fixtures)

ERA = "http://data.europa.eu/949/"
KEY = "hot-axle-box-detector"
MARKER = presence.marker(KEY)
PREFIXES = f"PREFIX era: <{ERA}> PREFIX gsp: <http://www.opengis.net/ont/geosparql#> PREFIX sh: <{SHP}> "
# ERA's validation shapes target era:HABD, which would give it a map layer of its own.
DATA = PREFIXES + f"""INSERT DATA {{ GRAPH <{G1}> {{
  <http://ex/track> a era:RunningTrack ; gsp:hasGeometry <http://ex/geo> ; era:tracksideHabd <http://ex/none>, <http://ex/real> .
  <http://ex/geo> gsp:asWKT "POINT(6.1 49.6)"^^gsp:wktLiteral .
  <http://ex/none> a era:HABD ; <http://www.w3.org/2000/01/rdf-schema#label> "None" ;
    era:notApplicable era:hotAxleBoxDetectorLocation ; era:notYetAvailable era:hotAxleBoxDetectorGeneration .
  <http://ex/real> a era:HABD ; <http://www.w3.org/2000/01/rdf-schema#label> "None" ;
    era:hotAxleBoxDetectorTSICompliant false ; era:notApplicable era:hotAxleBoxDetectorLocation }}
  GRAPH <{SHAPES_G}> {{ <http://ex/S> a sh:NodeShape ; sh:targetClass era:HABD }} }}"""


def _ingest(server, st, tmp_path):  # noqa: F811
    st.set_dataset("prod", G1, kind="provider", status="loaded", fingerprint="1")
    return ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))


def _shown(server):  # noqa: F811
    """The detectors in the counts, in the results and in the OGC API."""
    get = lambda path, **q: httpx.get(f"{server}/prod/{path}", params=q, headers={"Accept": "application/json"}).json()  # noqa: E731
    results = get("tiles/features", collection=KEY)
    assert results["total"] == len(results["features"])
    # The OGC API works out anew after a write which elements take their track's position.
    for _ in range(50):
        ogc = [f["id"] for f in get(f"ogc/collections/{KEY}/items")["features"]]
        if sorted(ogc) == sorted(f["iri"] for f in results["features"]):
            break
        time.sleep(0.1)
    assert sorted(ogc) == sorted(f["iri"] for f in results["features"])
    assert not [c for c in get("ogc/collections")["collections"] if "HABD" in c["id"]]
    return sorted(ogc)


def test_only_the_detectors_have_a_rule():
    assert [c.key for c in load_shapes(REPO / "shapes").classes if c.present_when] == [KEY]


@needs_tt
def test_placeholders_are_no_features(server, st, tmp_path):  # noqa: F811
    tt = TripleTrail(server, "prod")
    tt.update("DROP ALL")
    tt.update(DATA)
    ing = _ingest(server, st, tmp_path)
    assert ing.install_shapes(Env())
    assert _shown(server) == ["http://ex/real"]
    ing.count_features(tt, Env())
    assert st.datasets("prod")[G1]["features"] == 2  # the track and the real detector
    assert not ing.install_shapes(Env())  # nothing changed

    # The next version of the dataset knows the other one too, and no longer the first: same shapes.
    tt.update(PREFIXES + f"""DELETE DATA {{ GRAPH <{G1}> {{ <http://ex/real> era:hotAxleBoxDetectorTSICompliant false }} }} ;
INSERT DATA {{ GRAPH <{G1}> {{ <http://ex/none> era:hotAxleBoxDetectorIdentification "HABD 1" }} }}""")
    st.set_dataset("prod", G1, fingerprint="2")
    assert not ing.install_shapes(Env())
    assert _shown(server) == ["http://ex/none"]


@needs_tt
def test_without_the_markers_every_element_is_shown(server, st, tmp_path, monkeypatch):  # noqa: F811
    tt = TripleTrail(server, "prod")
    tt.update("DROP ALL")
    tt.update(DATA)
    ing = _ingest(server, st, tmp_path)
    find = presence.find
    monkeypatch.setattr(presence, "find", lambda *a: 1 / 0)
    assert ing.install_shapes(Env())
    assert _shown(server) == ["http://ex/none", "http://ex/real"]
    ing.count_features(tt, Env())
    assert st.datasets("prod")[G1]["features"] == 3
    monkeypatch.setattr(presence, "find", find)
    assert ing.install_shapes(Env())  # it works again: the shapes change
    assert _shown(server) == ["http://ex/real"]
    ing.count_features(tt, Env())
    assert st.datasets("prod")[G1]["features"] == 2
    # a later failure keeps what was found
    st.set_dataset("prod", G1, fingerprint="2")
    monkeypatch.setattr(presence, "find", lambda *a: 1 / 0)
    assert not ing.install_shapes(Env())
    assert _shown(server) == ["http://ex/real"]
