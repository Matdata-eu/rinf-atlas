"""2.0 exports (api/app2/exports2.py, quick2.py and worker/atlas/exporter2.py) on a small network in a
real TripleTrail with the repo's shapes.

OP1 and OP2 are points; S1 runs between them with its own line; S2 has no geometry at all; the
tunnel X1 is part of S1, so TripleTrail gives it S1's line.
"""
import base64
import csv
import importlib
import io
import json
import re
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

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
ROLE = f"{ERA}organisationRole/"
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
  # The dataset describes the manager's role of one of each class, and only names the other's.
  <http://ex/OP1> era:infrastructureManager <{ROLE}0082_IM> . <http://ex/S1> era:infrastructureManager <{ROLE}0082_IM> .
  <http://ex/OP2> era:infrastructureManager <{ROLE}0099_IM> . <http://ex/S2> era:infrastructureManager <{ROLE}0099_IM> .
  <{ROLE}0082_IM> a era:OrganisationRole ; era:hasOrganisationRole <http://ex/roles/IM> ; era:roleOf <http://ex/body/0082> .
  <http://ex/body/0082> a era:Body ; era:organisationCode "0082" .
}} GRAPH <https://rinf-atlas.matdata.eu/graph/organisation-names> {{  # atlas.orgs
  <{ROLE}0082_IM> rdfs:label "CFL Gestionnaire Infrastructure" . <{ROLE}0099_IM> rdfs:label "Some Manager" .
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
    assert "(GET /tt/prod/tiles/features)" in recipe


def test_the_recipe_has_the_terms_and_a_citation(env, monkeypatch):
    import app2.main as m
    monkeypatch.setattr(m, "VERSION", "2.6.0")
    body = {"state": {"env": "prod", "classes": ["section-of-line"]}, "format": "ttl"}
    link = "https://atlas.example/#env=prod&map=4/50/10&c=section-of-line"
    job = env[0].post("/api/exports", json={**body, "link": link}).json()
    j, _ = finished(env, job)
    recipe = env[0].get(f"/api/exports/{job['id']}/recipe").text
    assert (f"Citation:  European Union Agency for Railways (ERA), Register of Infrastructure (RINF), retrieved through "
            f"RINF Atlas 2.6.0 on {j['finished_at'][:10]}, {link}\n") in recipe
    assert "rinf_terms_of_use_en.pdf" in recipe and "licence" not in recipe.lower()
    for bad in ("javascript:alert(1)", "https://x/#a\nCitation: b"):
        assert env[0].post("/api/exports", json={**body, "link": bad}).status_code == 422
    # without a link, as from a script
    job = env[0].post("/api/exports", json=body).json()
    assert f"RINF Atlas 2.6.0 on {job['created_at'][:10]}\n" in env[0].get(f"/api/exports/{job['id']}/recipe").text


def test_the_recipe_names_the_datasets_own_path(env, monkeypatch):
    import app2.main as m
    job = queue(env[0], "ttl", classes=["section-of-line"])
    finished(env, job)
    monkeypatch.setitem(m._datasets, "prod", "rinf-prod")
    assert "(GET /tt/rinf-prod/tiles/features)" in env[0].get(f"/api/exports/{job['id']}/recipe").text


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


@pytest.mark.parametrize("part", ["a%2Cb", "a%252Cb", "a#b", "plain"])
def test_an_iri_with_a_percent_has_its_geometry(env, part):
    client, _, cfg = env
    run(env)  # publishes the export profiles
    iri = f"http://ex/{part}"
    triples = f'''GRAPH <{G}> {{ <{iri}> a <{ERA}Tunnel> ; <http://www.w3.org/2000/01/rdf-schema#label> "Percent" ;
        <{GSP}hasGeometry> <http://ex/geo/percent> .
        <http://ex/geo/percent> a <{GSP}Geometry> ; <{GSP}asWKT> "POINT(6.12 49.62)"^^<{GSP}wktLiteral> . }}'''
    _update(cfg.tripletrail_url, "prod", f"INSERT DATA {{ {triples} }}")
    try:
        point = {"type": "Point", "coordinates": [6.12, 49.62]}
        assert client.get("/api/feature", params={"env": "prod", "iri": iri}).json()["geometry"] == point
        j, body = finished(env, queue(client, "geojson", classes=["tunnel"], q="Percent"))
        assert [(f["id"], f["geometry"]) for f in json.loads(body)["features"]] == [(iri, point)]
        assert not j["warning"]
    finally:
        _update(cfg.tripletrail_url, "prod", f"DELETE DATA {{ {triples} }}")


def test_the_box_of_a_selection_has_its_geometry(env, monkeypatch):
    """rinf-atlas#393: a small part of a class is read in its box, here of a class of two."""
    from atlas import exporter2
    monkeypatch.setattr(exporter2, "OGC_PAGE", 1)
    monkeypatch.setattr(exporter2, "BOX_PAGE_COST", 1)
    asked = []
    get = exporter2.Job2._get
    monkeypatch.setattr(exporter2.Job2, "_get", lambda self, path, params: asked.append((path, dict(params))) or get(self, path, params))
    j, body = finished(env, queue(env[0], "geojson", classes=["operational-point"], q="Beta"))
    assert [(f["id"], f["geometry"]) for f in json.loads(body)["features"]] == [
        ("http://ex/OP2", {"type": "Point", "coordinates": [6.2, 49.7]})]
    pages = [p for path, p in asked if path.startswith("ogc/")]
    assert len(pages) == 1 and "bbox" in pages[0] and j["warning"] is None


def test_gpkg_layers(env, tmp_path):
    import sqlite3
    _, body = finished(env, queue(env[0], "gpkg", classes=["operational-point", "section-of-line"]))
    (tmp_path / "x.gpkg").write_bytes(body)
    con = sqlite3.connect(tmp_path / "x.gpkg")
    layers = dict(con.execute("SELECT table_name, min_x FROM gpkg_contents").fetchall())
    assert layers == {"operational_point": 6.1, "section_of_line": 6.1}
    assert con.execute("SELECT count(*), count(geom) FROM operational_point").fetchone() == (2, 2)


MANAGERS = {"http://ex/OP1": "0082_IM", "http://ex/OP2": "0099_IM", "http://ex/S1": "0082_IM", "http://ex/S2": "0099_IM"}
NAMES = {"0082_IM": "CFL Gestionnaire Infrastructure", "0099_IM": "Some Manager"}


@pytest.mark.parametrize("values", ["label", "iri"])
def test_every_format_names_the_infrastructure_manager(env, tmp_path, values):
    import sqlite3
    want = {i: NAMES[r] if values == "label" else ROLE + r for i, r in MANAGERS.items()}

    def export(fmt: str) -> bytes:
        r = env[0].post("/api/exports", json={"state": {"env": "prod", "classes": ["operational-point", "section-of-line"]},
                                              "format": fmt, "values": values})
        return finished(env, r.json())[1]

    head, *rows = csv.reader(export("csv").decode("utf-8-sig").splitlines())
    table = {r[0]: dict(zip(head, r, strict=True)) for r in rows}
    assert {i: r["Infrastructure manager"] for i, r in table.items()} == want
    assert len({h.lower() for h in head}) == len(head)
    code = "Infrastructure manager / Role of / Organisation code"  # the sub-columns are still there
    assert table["http://ex/OP1"][code] == "0082" and table["http://ex/OP2"][code] == ""

    with zipfile.ZipFile(io.BytesIO(export("xlsx"))) as z:
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        texts = ["".join(t.text or "" for t in si.iter(f"{ns}t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml"))] \
            if "xl/sharedStrings.xml" in z.namelist() else []
        got = {}
        for name in ("xl/worksheets/sheet2.xml", "xl/worksheets/sheet3.xml"):  # the first sheet is about the export
            sheet = []
            for row in ET.fromstring(z.read(name)).iter(f"{ns}row"):
                cells = {}
                for c in row.iter(f"{ns}c"):
                    text = "".join(t.text or "" for t in c.iter() if t.tag in (f"{ns}t", f"{ns}v"))
                    cells[re.sub(r"\d", "", c.get("r"))] = texts[int(text)] if c.get("t") == "s" else text
                sheet.append(cells)
            heads = list(sheet[0].values())
            assert len({h.lower() for h in heads}) == len(heads)
            col = next(k for k, h in sheet[0].items() if h == "Infrastructure manager")
            got |= {r["A"]: r.get(col) for r in sheet[1:]}
        assert got == want

    assert {f["id"]: f["properties"]["infrastructureManager"] for f in json.loads(export("geojson"))["features"]} == want

    (tmp_path / "x.gpkg").write_bytes(export("gpkg"))
    con = sqlite3.connect(tmp_path / "x.gpkg")
    got = {}
    for layer in ("operational_point", "section_of_line"):
        assert "label_" not in {r[1] for r in con.execute(f"PRAGMA table_info({layer})")}
        got |= dict(con.execute(f"SELECT iri, infrastructureManager FROM {layer}").fetchall())
    assert got == want


def test_a_choice_of_columns_with_the_manager(env):
    def heads(*include: str) -> list[str]:
        r = env[0].post("/api/exports", json={"state": {"env": "prod", "classes": ["operational-point"]}, "format": "csv",
                                              "include": list(include)})
        return next(csv.reader(finished(env, r.json())[1].decode("utf-8-sig").splitlines()))[8:]

    assert heads("infrastructureManager")[0] == "Infrastructure manager"
    assert heads("infrastructureManager.roleOf.organisationCode") == ["Infrastructure manager / Role of / Organisation code"]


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


def test_the_quick_export_says_that_a_dataset_was_not_checked(env, monkeypatch):
    """rinf-atlas#428"""
    from app2 import quick2

    def get(env, path, params):
        if path == "tiles/facets":
            return {"collections": [{"collection": "tunnel", "facets": [{"key": "quality", "values": [{"value": "unchecked"}]}]}]}
        return {"total": 1, "features": [{"iri": "http://ex/1"}]}

    monkeypatch.setattr(quick2, "_get", get)
    out, labels = quick2._computed("prod", [("collection", "tunnel")], {"quality"})
    assert [labels[v] for v in out[("tunnel", "http://ex/1")]["quality"]] == ["Not checked"]


def test_the_quick_export_says_when_results_were_left_out(env, monkeypatch):
    """rinf-atlas#423: not "No issues found" when the dataset's report keeps fewer results than its check found."""
    from app2 import main as m
    from app2 import quick2
    client, state, cfg = env
    d = m.defs("prod")
    facet = {"key": "quality", "class": "*", "label": "Data quality", "kind": "terms", "datatype": "iri", "unit": None,
             "position": 900}
    monkeypatch.setattr(m, "defs", lambda env: {**d, "facets": [*d["facets"], facet]})
    monkeypatch.setattr(quick2, "_computed", lambda *a: ({
        ("section-of-line", "http://ex/S1"): {"quality": [quick2.QA_IN["ok"]]},
        ("section-of-line", "http://ex/S2"): {"quality": [quick2.QA_IN["warning"]]}}, dict(quick2.FIXED_LABELS)))
    report = f"GRAPH <urn:atlas:quality:{G}> {{ <urn:r1> <{m.SH}focusNode> <http://ex/S2> }}"
    _update(cfg.tripletrail_url, "prod", f"INSERT DATA {{ {report} }}")

    def quality(warnings, at, values="label"):
        state.set_dataset("prod", G, qa_status="warnings", qa_violations=0, qa_warnings=warnings, qa_infos=0, qa_at=at)
        r = client.get("/api/export", params={"state": _state(classes=["section-of-line"]), "format": "csv", "values": values})
        rows = list(csv.DictReader(r.content.decode("utf-8-sig").splitlines()))
        return {x["IRI"].rsplit("/", 1)[1]: x["Data quality"] for x in rows}

    try:
        assert quality(1, "2026-12-29T01:00:00Z") == {"S1": "No issues found", "S2": "Warning"}
        assert quality(4, "2026-12-29T02:00:00Z") == {"S1": "Not known: the report leaves results out", "S2": "Warning"}
        assert quality(4, "2026-12-29T02:00:00Z", "iri")["S1"] == quick2.LEFT_OUT
    finally:
        _update(cfg.tripletrail_url, "prod", f"DELETE DATA {{ {report} }}")
        state.set_dataset("prod", G, qa_status=None, qa_violations=None, qa_warnings=None, qa_infos=None, qa_at=None)


def read_xlsx(body: bytes) -> dict[str, list[list[str]]]:
    """The rows of each data sheet, without empty cells (the writer keeps its text inline)."""
    ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    out = {}
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        names = [s.get("name") for s in ET.fromstring(z.read("xl/workbook.xml")).findall(".//x:sheet", ns)]
        for i, name in enumerate(names, 1):
            rows = ET.fromstring(z.read(f"xl/worksheets/sheet{i}.xml")).findall(".//x:row", ns)
            out[name] = [["".join(t.text or "" for t in c.iter() if t.tag.endswith(("}t", "}v"))) for c in r] for r in rows]
    del out["Export"]
    return out


def quick(env, fmt: str, view: str | None = None, **state) -> dict[str, list[list]]:
    """The tables of a quick export by sheet name ("" for CSV)."""
    s = base64.urlsafe_b64encode(json.dumps({"env": "prod", **state}).encode()).decode().rstrip("=")
    r = env[0].get("/api/export", params={"state": s, "format": fmt, **({"view": view} if view else {})})
    assert r.status_code == 200, r.text
    if fmt == "csv":
        return {"": list(csv.reader(r.content.decode("utf-8-sig").splitlines()))}
    return read_xlsx(r.content)


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
def test_the_quick_export_has_no_geometry_column(env, fmt):
    for rows in quick(env, fmt, classes=["section-of-line"]).values():
        assert rows[0][:8] == ["IRI", "Label", "Class", "Dataset", "Provider", "Longitude", "Latitude", "Country"]
        assert not any("WKT" in h for h in rows[0])
        assert {r[0] for r in rows[1:]} == {"http://ex/S1", "http://ex/S2"}


def _defs():
    from atlas import defs
    from atlas.shapes import load_shapes
    return json.loads(defs.dumps(load_shapes(REPO / "shapes")))


def test_the_columns_of_a_quick_export_have_their_own_names():
    from app import export as xp
    d = _defs()
    classes = [c["class"] for c in d["classes"]]
    views = [[*v["params"], *([v["summary_key"]] if v["summary_key"] else []), *(c["key"] for c in v["checks"])]
             for v in d["views"]]
    for only in [None, *views]:
        for some in [classes, *([c] for c in classes)]:
            heads = [c.header for c in xp.columns_for(some, d, only)]
            assert len(heads) == len(set(heads)), [h for h in heads if heads.count(h) > 1]
    heads = {c.key: c.header for c in xp.columns_for(classes, d)}
    assert heads["corridor"] == "European transport corridor"
    assert heads["europeanTransportCorridor"] == "European transport corridor (Running track)"
    assert heads["electrification.electrified"] == "Electrified (Electrification)"
    assert heads["tent.electrification"] == "Electrified (European transport corridors)"
    assert heads["maximumPermittedSpeed"] == "Maximum permitted speed [km/h]"


def test_units_are_written_as_on_screen():
    from app.export import UNITS
    ts = (REPO / "web/src/state.ts").read_text(encoding="utf-8")
    body = re.search(r"const UNITS[^{]*\{(.*?)\};", ts, re.S)[1]
    assert UNITS == {a or b: s for a, b, s in re.findall(r"(?:'([^']+)'|(\w+)): '([^']+)'", body)}
    assert {f["unit"] for f in _defs()["facets"] if f["unit"]} <= set(UNITS)


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
@pytest.mark.parametrize("view", [None, "corridors", "freight-corridors", "ertms", "electrification"])
def test_the_file_of_a_quick_export_has_unique_headers(env, fmt, view):
    for rows in quick(env, fmt, view).values():
        assert len(rows) > 1 and len(rows[0]) == len(set(rows[0]))
        assert not any("KiloM" in h or "MilliM" in h for h in rows[0])


# As RINF has it -> as both CSV exports write it (#388)
TEXTS = {"+0.0(15.109),+0.8(16.174)": "+0.0(15.109),+0.8(16.174)", "-5": "-5", "=1+1": "'=1+1", "@SUM(A1)": "'@SUM(A1)",
         "+cmd|x": "'+cmd|x", "\t=1": "'\t=1", "a=1": "a=1"}


@pytest.fixture
def tracks(env):
    """A track per text, with it as its gradient profile."""
    base = env[2].tripletrail_url
    data = " ".join(f'<http://ex/T{i}> a era:RunningTrack ; era:gradientProfile {json.dumps(t)} .' for i, t in enumerate(TEXTS))
    _update(base, "prod", f"PREFIX era: <{ERA}> INSERT DATA {{ GRAPH <{G}> {{ {data} }} }}")
    yield {f"http://ex/T{i}": t for i, t in enumerate(TEXTS.values())}
    _update(base, "prod", f"PREFIX era: <{ERA}> DELETE WHERE {{ GRAPH <{G}> {{ ?t a era:RunningTrack ; era:gradientProfile ?v }} }}")


def _table(body: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(body.decode("utf-8-sig"), newline="")))


def test_the_quick_csv_keeps_a_gradient_profile_and_guards_formulas(env, tracks):
    r = env[0].get("/api/export", params={"state": _state(classes=["running-track"]), "format": "csv"})
    head, *rows = _table(r.content)
    assert {x[0]: x[head.index("Gradient profile")] for x in rows} == tracks


@pytest.mark.parametrize("shape", ["wide", "long"])
def test_the_full_csv_keeps_a_gradient_profile_and_guards_formulas(env, tracks, shape):
    r = env[0].post("/api/exports", json={"state": {"env": "prod", "classes": ["running-track"]}, "format": "csv", "shape": shape})
    head, *rows = _table(finished(env, r.json())[1])
    if shape == "long":
        rows = [x for x in rows if x[head.index("Property path")] == "gradientProfile"]
    col = head.index("Value" if shape == "long" else "Gradient profile")
    assert {x[0]: x[col] for x in rows} == tracks


def test_both_csv_exports_have_the_same_rule():
    from app.export import _csv_safe
    from atlas.exporter import csv_safe
    more = ["+(23.150)", "-", "+1.0 (4.5)", "+0.0(1.5); +0.8(2.5)", "-5; 3", "-5; =1+1", "-Bahn_1", "+49 A1", "-1e5", "\r=1", "=(1)", ""]
    assert [_csv_safe(t) for t in [*TEXTS, *more]] == [csv_safe(t) for t in [*TEXTS, *more]]
    assert [csv_safe(t) for t in more] == ["+(23.150)", "-", "+1.0 (4.5)", "+0.0(1.5); +0.8(2.5)", "-5; 3", "'-5; =1+1",
                                          "'-Bahn_1", "'+49 A1", "-1e5", "'\r=1", "'=(1)", ""]
