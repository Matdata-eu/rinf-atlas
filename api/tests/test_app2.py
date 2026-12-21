"""The 2.0 api (api/app2) against a real TripleTrail server, seeded as the 2.0 worker leaves it.
Skipped when the `tripletrail` command is not installed (CI installs it from the release image)."""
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
G = "http://data.europa.eu/949/graph/0082"
SH = "http://www.w3.org/ns/shacl#"
DEFS = {"classes": [{"class": "operational-point", "class_iri": "http://data.europa.eu/949/OperationalPoint",
                     "label": "Operational Point", "color": "#d62728", "geometry": "point", "min_zoom": 0,
                     "draw_order": 15, "shape_file": "operational-point.ttl", "position": 1}],
        "facets": [{"key": "country", "class": "*", "label": "Country", "kind": "terms", "datatype": None,
                    "unit": None, "position": 1, "color_by": None},
                   {"key": "name", "class": "operational-point", "label": "Name", "kind": "text", "datatype": None,
                    "unit": None, "position": 2, "color_by": None}],
        "views": [], "compat": None, "files": {"operational-point.ttl": 10}}


def _update(base, ds, q):
    r = httpx.post(f"{base}/{ds}/update", content=q.encode(), headers={"Content-Type": "application/sparql-update"})
    r.raise_for_status()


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
    d = "<urn:atlas:prod:dataset:x>"
    _update(base, "atlas", f"""PREFIX atlas: <{ATLAS}> INSERT DATA {{
  {d} a <http://www.w3.org/ns/dcat#Dataset> ; atlas:env "prod" ; atlas:graph <{G}> ; atlas:kind "provider" ;
     atlas:status "loaded" ; atlas:triples 3 ; atlas:features 2 ; <http://purl.org/dc/terms/title> "LU" ;
     <http://purl.org/dc/terms/modified> "2026-11-10T15:34:23Z"^^<http://www.w3.org/2001/XMLSchema#dateTime> ;
     atlas:qaStatus "violations" ; atlas:qaViolations 2 ; atlas:qaWarnings 1 ; atlas:qaInfos 0 .
  <urn:atlas:prod:setting:d> a atlas:Setting ; atlas:env "prod" ; atlas:key "defs" ; atlas:value {json.dumps(json.dumps(DEFS))} .
  <urn:atlas:prod:run:1> a atlas:IngestRun ; atlas:env "prod" ;
     atlas:finishedAt "2026-11-29T22:00:00Z"^^<http://www.w3.org/2001/XMLSchema#dateTime> . }}""")
    _update(base, "prod", f"""INSERT DATA {{
  GRAPH <{G}> {{ <http://ex/op1> a <http://data.europa.eu/949/OperationalPoint> ;
                   <http://www.w3.org/2000/01/rdf-schema#label> "Luxembourg" ; <http://ex/next> <http://ex/op2> .
                 <http://ex/op2> <http://www.w3.org/2000/01/rdf-schema#label> "Bettembourg" . }}
  GRAPH <urn:atlas:quality:{G}> {{
    _:r1 a <{SH}ValidationResult> ; <{SH}focusNode> <http://ex/op1> ; <{SH}resultSeverity> <{SH}Violation> ;
         <{SH}sourceShape> <http://ex/S> ; <{SH}sourceConstraintComponent> <{SH}MinCountConstraintComponent> ;
         <{SH}resultMessage> "missing" .
    _:r2 a <{SH}ValidationResult> ; <{SH}focusNode> <http://ex/op2> ; <{SH}resultSeverity> <{SH}Violation> ;
         <{SH}sourceShape> <http://ex/S> ; <{SH}sourceConstraintComponent> <{SH}MinCountConstraintComponent> .
    _:r3 a <{SH}ValidationResult> ; <{SH}focusNode> <http://ex/op2> ; <{SH}resultSeverity> <{SH}Warning> ;
         <{SH}sourceShape> <http://ex/T> ; <{SH}sourceConstraintComponent> <{SH}DatatypeConstraintComponent> . }} }}""")
    mp = pytest.MonkeyPatch()
    mp.setenv("ATLAS_TRIPLETRAIL_URL", base)
    mp.setenv("ATLAS_CONFIG", str(REPO / "config" / "environments.yaml"))
    mp.setenv("ATLAS_SHAPES", str(REPO / "shapes"))
    mp.setenv("ATLAS_ENVS", "prod")
    mp.setenv("ATLAS_REPORTS", str(tmp_path_factory.mktemp("reports")))
    import app2.main as m
    from fastapi.testclient import TestClient
    m = importlib.reload(m)
    with TestClient(m.app) as c:
        yield c
    mp.undo()
    p.terminate()
    p.wait(10)


def test_health_and_envs(client):
    assert client.get("/api/health").json() == {"ok": True}
    env = client.get("/api/envs").json()[0]
    assert (env["key"], env["describe_url"], env["tripletrail"]) == ("prod", "/tt/{env}/describe?iri={iri}", "/tt/prod")
    assert env["routing_url"] is None  # no "Open in RINF Routing" link until ATLAS_ROUTING_URL is set


def test_routing_url(monkeypatch):
    import app2.main as m

    monkeypatch.setattr(m, "ROUTING_URL", "https://routing.example.org/")
    assert m.routing_url({}) == "https://routing.example.org/"
    assert m.routing_url({"routing_url": ""}) is None  # hidden for this environment only
    assert m.routing_url({"routing_url": "https://uat.routing.example.org"}) == "https://uat.routing.example.org"
    assert m.routing_url({"routing_url": "javascript:alert(1)"}) is None


def test_dataset_names(monkeypatch):
    import app2.main as m

    raw = {"environments": {"prod": {}, "uat": {"dataset": "uat-x"}}}
    monkeypatch.delenv("ATLAS_TRIPLETRAIL_DATASETS", raising=False)
    assert m.dataset_names(raw) == {"prod": "prod", "uat": "uat-x"}
    monkeypatch.setenv("ATLAS_TRIPLETRAIL_DATASETS", "prod=rinf-prod, uat=rinf-uat")
    names = m.dataset_names(raw)
    assert names == {"prod": "rinf-prod", "uat": "rinf-uat"}
    monkeypatch.setattr(m, "_datasets", names)
    assert m.ds("prod") == "rinf-prod" and m.ds("atlas") == "atlas"
    assert m.tt("uat") == f"{m.TT_URL}/rinf-uat"
    # TripleTrail's own describe page is on the dataset; another template keeps {env} for the browser.
    assert m.describe_url({}, "prod") == "/tt/rinf-prod/describe?iri={iri}"
    monkeypatch.setenv("ATLAS_TRIPLETRAIL_DATASETS", "prod=../x")
    with pytest.raises(RuntimeError):
        m.dataset_names(raw)


def test_meta_from_the_published_defs_and_tripletrail(client):
    r = client.get("/api/meta", params={"env": "prod"})
    assert r.status_code == 200, r.text
    m = r.json()
    assert [c["class"] for c in m["classes"]] == ["operational-point"]
    assert [f["key"] for f in m["facets"]] == ["country"]  # text facets are not offered as filters
    assert (m["datasets"]["loaded"], m["datasets"]["last_check"]) == (1, "2026-11-29T22:00:00Z")
    assert (m["quality"]["violations"], m["quality"]["warnings"], m["quality"]["validated"]) == (2, 1, 1)


def test_datasets(client):
    (d,) = client.get("/api/datasets", params={"env": "prod"}).json()
    assert (d["graph_iri"], d["title"], d["triples"], d["features"], d["status"]) == (G, "LU", 3, 2, "loaded")
    assert (d["quality"]["status"], d["quality"]["violations"], d["quality"]["report"]) == ("violations", 2, True)


def test_quality_summary_and_report(client):
    s = client.get("/api/quality/summary", params={"env": "prod", "graph": G}).json()
    assert [(x["shape"], x["severity"], x["count"]) for x in s] == [("http://ex/S", "violation", 2),
                                                                     ("http://ex/T", "warning", 1)]
    r = client.get("/api/quality/report", params={"env": "prod", "graph": G})
    assert r.status_code == 200 and b"ValidationResult" in r.content
    assert client.get("/api/quality/report", params={"env": "prod", "graph": "http://ex/none"}).status_code == 404
    assert client.get("/api/quality/report", params={"env": "prod", "graph": "http://ex/<x>"}).status_code == 400


def test_html_report_from_the_workers_volume(client):
    import gzip

    import app2.main as m
    q = {"env": "prod", "graph": G, "format": "html"}
    assert client.get("/api/quality/report", params=q).status_code == 404
    assert client.get("/api/datasets", params={"env": "prod"}).json()[0]["quality"]["html"] is False
    path = m.html_report("prod", G)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(b"<!doctype html><html><head></head><body>report</body></html>"))
    r = client.get("/api/quality/report", params=q)
    assert r.status_code == 200 and b"report" in r.content and b"localStorage" in r.content  # the storage shim
    assert r.headers["content-security-policy"].startswith("sandbox allow-scripts")
    assert "content-disposition" not in r.headers
    r = client.get("/api/quality/report", params={**q, "download": "true"})
    assert r.headers["content-disposition"].endswith('shacl-report.html"')
    assert client.get("/api/datasets", params={"env": "prod"}).json()[0]["quality"]["html"] is True
    assert client.get("/api/feature", params={"env": "prod", "iri": "http://ex/op1"}).json()["quality"]["html"] is True
    path.unlink()


def test_describe_from_tripletrail(client):
    out = client.get("/api/describe", params={"env": "prod", "iri": "http://ex/op1"}).json()
    assert {(t["p"], t["o"]["value"]) for t in out["triples"]} >= {("http://ex/next", "http://ex/op2")}
    assert out["labels"]["http://ex/op2"] == "Bettembourg"
    back = client.get("/api/describe", params={"env": "prod", "iri": "http://ex/op2", "direction": "in"}).json()
    assert [t["s"] for t in back["triples"]] == ["http://ex/op1"]


def test_shape_files_stay_in_the_shapes_folder(client):
    assert client.get("/api/shapes/file", params={"name": "bridge.ttl"}).status_code == 200
    assert client.get("/api/shapes/file", params={"name": "../config/environments.yaml"}).status_code == 404
    assert client.get("/api/shapes", params={"env": "prod"}).json()[0]["classes"][0]["class"] == "operational-point"


def test_a_limit_out_of_range_is_refused(client):
    for path, params in (("/api/describe", {"iri": "http://ex/op1"}), ("/api/quality/summary", {"graph": G})):
        for limit in (-1, 0):
            assert client.get(path, params={"env": "prod", "limit": limit, **params}).status_code == 422


def test_feature_from_sparql(client):
    r = client.get("/api/feature", params={"env": "prod", "iri": "http://ex/op1"})
    assert r.status_code == 200, r.text
    f = r.json()
    assert (f["label"], f["classes"], f["graph_iri"], f["dataset"]) == ("Luxembourg", ["operational-point"], G, "LU")
    assert [(x["severity"], x["message"]) for x in f["quality"]["results"]] == [("violation", "missing")]
    assert f["quality"]["status"] == "ok" and f["quality"]["report"] is True
    assert client.get("/api/feature", params={"env": "prod", "iri": "http://ex/none"}).status_code == 404
    assert client.get("/api/feature", params={"env": "prod"}).status_code == 400
    # the class of a low-zoom id goes into TripleTrail's path: only the environment's own classes
    assert client.get("/api/feature", params={"env": "prod", "id": 1, "class": "../../atlas/query"}).status_code == 404
