"""2.0 exports (api/app2/exports2.py, quick2.py and worker/atlas/exporter2.py) on a small network in a
real TripleTrail with the repo's shapes.

OP1 and OP2 are points; S1 runs between them with its own line; S2 has no geometry at all; the
tunnel X1 is part of S1, so TripleTrail gives it S1's line.
"""
import base64
import csv
import importlib
import json
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
import tripletrail as ox

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
BIN = shutil.which("tripletrail")
pytestmark = pytest.mark.skipif(BIN is None, reason="the tripletrail command is not installed")
REPO = Path(__file__).resolve().parents[2]
ATLAS = "https://rinf-atlas.matdata.eu/ns#"
ERA = "http://data.europa.eu/949/"
GSP = "http://www.opengis.net/ont/geosparql#"
G = f"{ERA}graph/0082"
S1_LINE = "LINESTRING(6.1 49.6,6.2 49.7)"

DATA = f"""PREFIX era: <{ERA}> PREFIX gsp: <{GSP}> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
INSERT DATA {{ GRAPH <{G}> {{
  <http://ex/OP1> a era:OperationalPoint ; rdfs:label "Alpha" ; era:opName "Alpha" ; gsp:hasGeometry <http://ex/geo/OP1> .
  <http://ex/geo/OP1> a gsp:Geometry ; gsp:asWKT "POINT(6.1 49.6)"^^gsp:wktLiteral .
  <http://ex/OP2> a era:OperationalPoint ; rdfs:label "Beta" ; era:opName "Beta" ; gsp:hasGeometry <http://ex/geo/OP2> .
  <http://ex/geo/OP2> a gsp:Geometry ; gsp:asWKT "POINT(6.2 49.7)"^^gsp:wktLiteral .
  <http://ex/S1> a era:SectionOfLine ; rdfs:label "Alpha - Beta" ; era:opStart <http://ex/OP1> ; era:opEnd <http://ex/OP2> ;
     era:lengthOfSectionOfLine 12.5 ; gsp:hasGeometry <http://ex/geo/S1> .
  <http://ex/geo/S1> a gsp:Geometry ; gsp:asWKT "{S1_LINE}"^^gsp:wktLiteral .
  <http://ex/S2> a era:SectionOfLine ; rdfs:label "Nowhere" .
  <http://ex/X1> a era:Tunnel ; rdfs:label "Tunnel" ; era:isPartOf <http://ex/S1> ; era:lengthOfTunnel 413.0 .
}} }}"""


def _update(base, ds, q):
    httpx.post(f"{base}/{ds}/update", content=q.encode(),
               headers={"Content-Type": "application/sparql-update"}).raise_for_status()


@dataclass
class Cfg:
    """What atlas.exporter2 reads of the worker's Settings."""
    tripletrail_url: str
    export_dir: Path
    shapes_dir: Path = REPO / "shapes"
    export_batch: int = 2
    export_retention_hours: float = 1
    envs: dict = field(default_factory=lambda: {"prod": None})

    def dataset(self, key: str) -> str:
        return key


@pytest.fixture(scope="module")
def env(tmp_path_factory):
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
    from atlas import defs
    from atlas.shapes import load_shapes
    from atlas.state import State
    from atlas.tt_store import TripleTrail, atlas_pack
    TripleTrail(base, "prod").put_shapes(atlas_pack(REPO / "shapes", BIN), {"name": "test"})
    state = State(TripleTrail(base, "atlas"))
    state.set_setting("prod", "defs", defs.dumps(load_shapes(REPO / "shapes"), False))
    state.set_dataset("prod", G, kind="provider", status="loaded", provider="CFL", title="CFL RINF", fingerprint="a|b|1")
    _update(base, "prod", DATA)
    exports = tmp_path_factory.mktemp("exports")
    mp = pytest.MonkeyPatch()
    mp.setenv("ATLAS_TRIPLETRAIL_URL", base)
    mp.setenv("ATLAS_CONFIG", str(REPO / "config" / "environments.yaml"))
    mp.setenv("ATLAS_SHAPES", str(REPO / "shapes"))
    mp.setenv("ATLAS_LAYERS", str(tmp_path_factory.mktemp("cfg") / "none.yaml"))
    mp.setenv("ATLAS_ENVS", "prod")
    mp.setenv("ATLAS_EXPORTS", str(exports))
    import app2.main as m
    from fastapi.testclient import TestClient
    m = importlib.reload(m)
    from app2 import exports2
    mp.setattr(exports2, "EXPORT_DIR", exports)
    with TestClient(m.app) as c:
        yield c, state, Cfg(base, exports)
    mp.undo()
    p.terminate()
    p.wait(10)


def run(env) -> int:
    from atlas import exporter2
    _, state, cfg = env
    return exporter2.run_queued(cfg, state)


def queue(client, fmt: str, **state) -> dict:
    r = client.post("/api/exports", json={"state": {"env": "prod", **state}, "format": fmt})
    assert r.status_code == 202, r.text
    return r.json()


def finished(env, job: dict) -> tuple[dict, bytes]:
    client = env[0]
    run(env)
    j = client.get(f"/api/exports/{job['id']}").json()
    assert j["status"] == "done", j
    r = client.get(j["download"])
    assert r.status_code == 200
    return j, r.content


def test_profiles_are_published(env):
    run(env)  # publishes the export profiles, like the worker's loop
    p = env[0].get("/api/exports/profiles", params={"env": "prod"}).json()
    assert [x["key"] for x in p["profiles"]] == ["full"]
    assert "section-of-line" in p["profiles"][0]["classes"]
    assert {f["key"] for f in p["formats"]} == {"ttl", "nt", "jsonld", "csv", "xlsx", "geojson", "gpkg"}


def test_turtle_resolves_components(env):
    job = queue(env[0], "ttl", classes=["section-of-line"])
    assert job["total"] == 2 and job["status"] == "queued"
    j, body = finished(env, job)
    g = {(str(q.subject), str(q.predicate), str(q.object)) for q in ox.parse(body, format=ox.RdfFormat.TURTLE)}
    assert ("<http://ex/S1>", f"<{GSP}hasGeometry>", "<http://ex/geo/S1>") in g
    assert any(s == "<http://ex/geo/S1>" and p == f"<{GSP}asWKT>" for s, p, _ in g)  # a component: resolved
    assert ("<http://ex/S1>", f"<{ERA}opStart>", "<http://ex/OP1>") in g  # an element: referenced only
    assert not any(s == "<http://ex/OP1>" for s, _, _ in g)
    assert j["done"] == 2 and j["filename"].endswith(".ttl")
    recipe = env[0].get(f"/api/exports/{job['id']}/recipe").text
    assert "collection=section-of-line" in recipe and G in recipe


def test_csv_has_the_maps_geometry(env):
    _, body = finished(env, queue(env[0], "csv", classes=["section-of-line"]))
    rows = list(csv.reader(body.decode("utf-8-sig").splitlines()))
    head = rows[0]
    by = {r[0]: dict(zip(head, r)) for r in rows[1:]}
    assert set(by) == {"http://ex/S1", "http://ex/S2"}
    s1 = by["http://ex/S1"]
    assert (s1["Label"], s1["Dataset"], s1["Provider"], s1["Geometry (WKT)"]) == ("Alpha - Beta", "CFL RINF", "CFL", S1_LINE)
    assert by["http://ex/S2"]["Geometry (WKT)"] == ""  # no geometry: still exported


def test_geojson_derived_geometry(env):
    _, body = finished(env, queue(env[0], "geojson", classes=["tunnel"]))
    fc = json.loads(body)
    [f] = fc["features"]
    assert f["id"] == "http://ex/X1" and f["geometry"]["type"] == "LineString"  # S1's line
    assert f["properties"]["label"] == "Tunnel"


def test_gpkg_layers(env, tmp_path):
    import sqlite3
    _, body = finished(env, queue(env[0], "gpkg", classes=["operational-point", "section-of-line"]))
    (tmp_path / "x.gpkg").write_bytes(body)
    con = sqlite3.connect(tmp_path / "x.gpkg")
    layers = dict(con.execute("SELECT table_name, min_x FROM gpkg_contents").fetchall())
    assert layers == {"operational_point": 6.1, "section_of_line": 6.1}
    assert con.execute("SELECT count(*), count(geom) FROM operational_point").fetchone() == (2, 2)


def test_cancel_and_nothing_selected(env):
    client = env[0]
    job = queue(client, "nt", classes=["operational-point"])
    assert client.delete(f"/api/exports/{job['id']}").status_code == 204
    run(env)
    j = client.get(f"/api/exports/{job['id']}").json()
    assert j["status"] == "cancelled" and j["download"] is None
    assert client.post("/api/exports", json={"state": {"env": "prod", "q": "zzzz"}, "format": "ttl"}).status_code == 400
    assert client.get("/api/exports/not-an-id!").status_code == 404


def _state(**st) -> str:
    return base64.urlsafe_b64encode(json.dumps({"env": "prod", **st}).encode()).decode().rstrip("=")


def test_quick_export(env):
    client = env[0]
    r = client.get("/api/export", params={"state": _state(classes=["section-of-line"]), "format": "csv"})
    assert r.status_code == 200, r.text
    rows = list(csv.reader(r.content.decode("utf-8-sig").splitlines()))
    head, by = rows[0], {x[0]: x for x in rows[1:]}
    assert set(by) == {"http://ex/S1", "http://ex/S2"}
    s1 = dict(zip(head, by["http://ex/S1"]))
    assert s1["Dataset"] == "CFL RINF" and s1["Start operational point"] == "Alpha"
    r = client.get("/api/export", params={"state": _state(classes=["operational-point"]), "format": "xlsx"})
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_computed_values_leave_out_the_states_own_filter(env, monkeypatch):
    # TripleTrail reads two values of one key as alternatives: a selection filtered on a check
    # must not be asked for another value with its own filter still on (#122 review).
    from app2 import quick2
    asked = []

    def get(env, path, params):
        if path == "tiles/facets":
            return {"collections": [{"collection": "tunnel", "facets": [
                {"key": "check", "values": [{"value": "fails"}, {"value": "meets"}]}]}]}
        asked.append(params)
        val = dict(params)["tunnel.check"]
        return {"total": 1, "features": [{"iri": f"http://ex/{val}"}]}

    monkeypatch.setattr(quick2, "_get", get)
    params = [("collection", "tunnel"), ("check", "fails"), ("tunnel.check", "fails"), ("q", "x")]
    out, _ = quick2._computed("prod", params, {"check"})
    assert all([k for k, _ in p].count("tunnel.check") == 1 and ("check", "fails") not in p and ("q", "x") in p
               for p in asked)
    assert out[("tunnel", "http://ex/fails")] == {"check": ["fails"]}
    assert out[("tunnel", "http://ex/meets")] == {"check": ["meets"]}


def test_computed_quality_asks_only_the_filtered_values(env, monkeypatch):
    # One quality per feature: a selection filtered on "violation" has no "ok" features, and
    # asking for them pages the whole class (full PROD: 168 s for 3,904 sections).
    from app2 import quick2
    asked = []

    def get(env, path, params):
        if path == "tiles/facets":
            return {"collections": [{"collection": "tunnel", "facets": [
                {"key": "quality", "values": [{"value": "violation"}, {"value": "warning"}, {"value": "ok"}]}]}]}
        asked.append(dict(params)["tunnel.quality"])
        return {"total": 1, "features": [{"iri": "http://ex/1"}]}

    monkeypatch.setattr(quick2, "_get", get)
    out, _ = quick2._computed("prod", [("collection", "tunnel"), ("quality", "violation")], {"quality"})
    assert asked == ["violation"]
    assert out[("tunnel", "http://ex/1")] == {"quality": [quick2.QA_IN["violation"]]}
