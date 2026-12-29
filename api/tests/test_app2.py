"""The 2.0 api (api/app2) against a real TripleTrail server, seeded as the 2.0 worker leaves it.
Skipped when the `tripletrail` command is not installed (CI installs it from the release image)."""
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
                    "unit": None, "position": 2, "color_by": None},
                   {"key": "uopid", "class": "operational-point", "label": "Unique OP ID", "kind": "text",
                    "datatype": None, "unit": None, "position": 3, "color_by": None, "identifier": True,
                    "path": "<http://data.europa.eu/949/uopid>"}],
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
                   <http://www.w3.org/2000/01/rdf-schema#label> "Luxembourg" ; <http://data.europa.eu/949/uopid> "LU00001", "LU00002" ;
                   <http://ex/next> <http://ex/op2> .
                 <http://ex/op2> <http://www.w3.org/2000/01/rdf-schema#label> "Bettembourg" ;
                   <http://ex/near> <http://ex/op3> .
                 <http://ex/op1> <http://ex/near> <http://ex/op3> . }}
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


@pytest.mark.parametrize("built, shown", [("2.3.0", "2.3.0"), ("main-1a2b3c4", "main-1a2b3c4"), ("", "dev")])
def test_the_api_reports_the_version_of_its_image(built, shown):
    code = "import app2.main as m; print(m.app.openapi()['info']['version'])"
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO / "api", env={**os.environ, "APP_VERSION": built},
                         capture_output=True, text=True, check=True).stdout
    assert out.strip() == shown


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


def test_a_report_that_leaves_results_out_says_so(client):
    """rinf-atlas#423: the check found more results than the report keeps, so an element without
    results there can have issues all the same."""
    base = os.environ["ATLAS_TRIPLETRAIL_URL"]
    d = "<urn:atlas:prod:dataset:x>"
    op9 = f"GRAPH <{G}> {{ <http://ex/op9> a <http://data.europa.eu/949/OperationalPoint> }}"

    def answers():
        q = {"env": "prod"}
        features = [client.get("/api/feature", params={**q, "iri": f"http://ex/{x}"}).json()["quality"] for x in ("op1", "op9")]
        return (client.get("/api/meta", params=q).json()["quality"]["incomplete"],
                client.get("/api/datasets", params=q).json()[0]["quality"]["kept"],
                [(len(x["results"]), x["incomplete"]) for x in features])

    def found(n, at):
        _update(base, "atlas", f"""PREFIX atlas: <{ATLAS}> DELETE {{ {d} atlas:qaWarnings ?n ; atlas:qaAt ?t }}
  INSERT {{ {d} atlas:qaWarnings {n} ; atlas:qaAt "{at}" }}
  WHERE {{ {d} atlas:qaWarnings ?n OPTIONAL {{ {d} atlas:qaAt ?t }} }}""")

    _update(base, "prod", f"INSERT DATA {{ {op9} }}")
    try:
        assert answers() == ([], 3, [(1, False), (0, False)])  # 2 violations and 1 warning, all in the report
        found(5, "2026-12-29T01:00:00Z")
        assert answers() == ([G], 3, [(1, True), (0, True)])
        found(1, "2026-12-29T02:00:00Z")
        assert answers() == ([], 3, [(1, False), (0, False)])
    finally:
        _update(base, "prod", f"DELETE DATA {{ {op9} }}")
        found(1, "2026-12-29T02:00:00Z")


def test_the_worst_severity_of_results_that_the_report_leaves_out(client):
    """rinf-atlas#424: once urn:atlas:quality has every element, nothing is unknown any more."""
    import app2.main as m
    base = os.environ["ATLAS_TRIPLETRAIL_URL"]
    d, setting = "<urn:atlas:prod:dataset:x>", "<urn:atlas:prod:setting:elements>"
    elements = f"""GRAPH <{G}> {{ <http://ex/op9> a <http://data.europa.eu/949/OperationalPoint> }}
  GRAPH <urn:atlas:quality> {{ """ + " ".join(
        f"<urn:e:{x}> <{m.SH}focusNode> <http://ex/{x}> ; <{m.SH}resultSeverity> <{m.SH}Violation> ;"
        f" <{ATLAS}resultsLeftOut> {n} ; <{ATLAS}dataset> <{G}> ." for x, n in (("op1", 1), ("op9", 9))) + " }"

    def answers():
        m._cache.clear()
        q = {"env": "prod"}
        features = [client.get("/api/feature", params={**q, "iri": f"http://ex/{x}"}).json()["quality"] for x in ("op1", "op9")]
        return (client.get("/api/meta", params=q).json()["quality"]["incomplete"],
                [(len(x["results"]), x["incomplete"], x["worst"], x["left_out"]) for x in features])

    def noted(at):
        _update(base, "atlas", f"""PREFIX atlas: <{ATLAS}> DELETE WHERE {{ {setting} ?p ?o }} ;
  INSERT DATA {{ {setting} a atlas:Setting ; atlas:env "prod" ; atlas:key "quality-elements" ;
    atlas:value {json.dumps(json.dumps({"digest": "x", "at": at}))} }}""")

    def checked(n, at):
        _update(base, "atlas", f"""PREFIX atlas: <{ATLAS}> DELETE {{ {d} atlas:qaWarnings ?n ; atlas:qaAt ?t }}
  INSERT {{ {d} atlas:qaWarnings {n} ; atlas:qaAt "{at}" }}
  WHERE {{ {d} atlas:qaWarnings ?n OPTIONAL {{ {d} atlas:qaAt ?t }} }}""")

    _update(base, "prod", f"INSERT DATA {{ {elements} }}")
    try:
        checked(11, "2026-12-29T01:00:00+00:00")
        unsure = ([G], [(1, True, "violation", 1), (0, True, "violation", 9)])
        assert answers() == unsure  # the worker has not noted yet that every element is there
        noted("2026-12-29T00:59:00+00:00")
        assert answers() == unsure  # checked after that: the graph can have the elements of the check before
        noted("2026-12-29T01:05:00+00:00")
        assert answers() == ([], [(1, False, "violation", 1), (0, False, "violation", 9)])
        assert client.get("/api/datasets", params={"env": "prod"}).json()[0]["quality"]["kept"] == 3  # the report is as it was
        status = f"PREFIX atlas: <{ATLAS}> DELETE {{ {d} atlas:qaStatus ?s }} INSERT {{ {d} atlas:qaStatus '%s' }} WHERE {{ {d} atlas:qaStatus ?s }}"
        _update(base, "atlas", status % "failed")  # its severities can come from the stored report
        assert answers()[0] == [G]
        _update(base, "atlas", status % "violations")
    finally:
        _update(base, "prod", f"DELETE DATA {{ {elements} }}")
        _update(base, "atlas", f"DELETE WHERE {{ {setting} ?p ?o }}")
        checked(1, "2026-12-29T02:00:00Z")
        m._cache.clear()


def test_the_data_quality_of_every_dataset_with_the_element(client):
    """rinf-atlas#425: the quality facet counts the results of all of them, so the details show them too."""
    import app2.main as m
    base = os.environ["ATLAS_TRIPLETRAIL_URL"]
    g2, g3, d2, d3 = "http://ex/graph/2", "http://ex/graph/3", "<urn:atlas:prod:dataset:2>", "<urn:atlas:prod:dataset:3>"
    op = "a <http://data.europa.eu/949/OperationalPoint>"
    data = f"""GRAPH <{g2}> {{ <http://ex/op1> {op} . <http://ex/op8> {op} }} GRAPH <{g3}> {{ <http://ex/op8> {op} }}
  GRAPH <urn:atlas:quality:{g2}> {{ <urn:r:21> <{m.SH}focusNode> <http://ex/op1> ; <{m.SH}resultSeverity> <{m.SH}Warning> .
    <urn:r:22> <{m.SH}focusNode> <http://ex/op8> ; <{m.SH}resultSeverity> <{m.SH}Violation> }}
  GRAPH <urn:atlas:quality> {{ <urn:e:21> <{m.SH}focusNode> <http://ex/op1> ; <{m.SH}resultSeverity> <{m.SH}Violation> ;
    <{ATLAS}resultsLeftOut> 4 ; <{ATLAS}dataset> <{g2}> }}"""

    def record(d, g, name, status):
        return f"""{d} a <http://www.w3.org/ns/dcat#Dataset> ; atlas:env "prod" ; atlas:graph <{g}> ; atlas:kind "provider" ;
    atlas:provider "{name}" ; atlas:status "loaded" {status} ."""
    records = record(d2, g2, "Two", '; atlas:qaStatus "violations" ; atlas:qaWarnings 1 ; atlas:qaViolations 1') + record(d3, g3, "Three", "")
    _update(base, "prod", f"INSERT DATA {{ {data} }}")
    _update(base, "atlas", f"PREFIX atlas: <{ATLAS}> INSERT DATA {{ {records} }}")
    m._cache.clear()

    def quality(x):
        q = client.get("/api/feature", params={"env": "prod", "iri": f"http://ex/{x}"}).json()
        main = {**q["quality"], "graph_iri": q["graph_iri"], "provider": q["provider"]}
        return {o["graph_iri"]: (o["provider"], o["status"], len(o["results"]), o["worst"], o["left_out"]) for o in [main, *main["others"]]}
    try:
        both = quality("op1")
        assert both[g2] == ("Two", "ok", 1, "violation", 4) and both[G][1:] == ("ok", 1, "violation", 0) and len(both) == 2
        assert quality("op8") == {g2: ("Two", "ok", 1, "violation", 0), g3: ("Three", None, 0, None, 0)}  # not checked: said so
    finally:
        _update(base, "prod", f"DELETE DATA {{ {data} }}")
        _update(base, "atlas", f"DELETE WHERE {{ {d2} ?p ?o }} ; DELETE WHERE {{ {d3} ?p ?o }}")
        m._cache.clear()
    assert client.get("/api/feature", params={"env": "prod", "iri": "http://ex/op1"}).json()["quality"]["others"] == []


def test_reports_are_counted_one_at_a_time(monkeypatch):
    """What was counted stays when TripleTrail stops answering or the time is up: the next call asks for the rest."""
    import app2.main as m
    ds = [{"graph": g, "status": "loaded", "qa_at": "x", "qa_violations": 2, "qa_warnings": None, "qa_infos": None, "qa_status": "violations"}
          for g in ("g1", "g2", "g3")]
    asked, down, wait = [], set(), 0

    def count(env, q, timeout):
        g = q.split(m.QA_PREFIX)[1][:2]
        asked.append(g)
        time.sleep(wait)
        if g in down:
            raise m.HTTPException(502, "TripleTrail: down")
        return [{"n": {"value": "1"}}]
    monkeypatch.setattr(m, "select", count)
    monkeypatch.setattr(m, "_cache", {})

    def now_known():
        asked.clear()
        kept = m.kept_results("prod", ds)
        return [kept[r["graph"]] for r in ds], list(asked)

    down = {"g2"}
    kept = m.kept_results("prod", ds)
    assert kept == {"g1": 1, "g2": None, "g3": None}
    monkeypatch.setattr(m, "setting", lambda env, key: None)
    assert m.incomplete("prod", [ds[0]]) == {"g1": True} and m.incomplete("prod", [ds[1]]) == {"g2": None}
    assert m.incomplete("prod", [{**ds[1], "qa_violations": 0}]) == {"g2": False}  # nothing found: nothing left out
    m._cache.pop(("kept-results-pause", "prod"), None)
    assert now_known() == ([1, None, None], ["g2"])  # its first question fails: a pause
    assert now_known() == ([1, None, None], [])
    monkeypatch.setattr(m, "COUNTS_RETRY", 0)
    down = set()
    assert now_known() == ([1, 1, 1], ["g2", "g3"])
    assert now_known() == ([1, 1, 1], [])
    ds[0]["qa_at"] = "y"  # checked again
    assert now_known() == ([1, 1, 1], ["g1"])

    m._cache.clear()
    wait = 0.05
    monkeypatch.setattr(m, "COUNTS_TIMEOUT", 0.04)  # time for one count per call
    assert [now_known() for _ in range(4)] == [
        ([1, None, None], ["g1"]), ([1, 1, None], ["g2"]), ([1, 1, 1], ["g3"]), ([1, 1, 1], [])]


def test_the_datasets_of_a_manager(monkeypatch):
    """rinf-atlas#352: those with a tenth of the elements naming the manager, of the loaded ones."""
    import app2.main as m
    rows = [("im1", "g1", 90), ("im1", "g2", 9), ("im1", "g3", 11), ("im2", "g1", 5), ("im1", "report", 500)]
    monkeypatch.setattr(m, "select", lambda env, q: [
        {"im": {"type": "uri", "value": im}, "g": {"type": "uri", "value": g}, "n": {"value": str(n)}} for im, g, n in rows])
    m._cache.clear()
    assert m.manager_datasets("prod", {"g1", "g2", "g3"}) == {"im1": ["g1", "g3"], "im2": ["g1"]}

    def fails(env, q):
        raise m.HTTPException(502, "TripleTrail")
    m._cache.clear()
    monkeypatch.setattr(m, "select", fails)
    assert m.manager_datasets("prod", {"g1"}) is None
    m._cache.clear()


def test_meta_does_not_wait_for_the_datasets_of_the_managers(client, monkeypatch):
    """TripleTrail can take long over them after a start: only their own endpoint waits, and it says so."""
    import app2.main as m
    real, asked = m.select, []

    def slow(env, q, **kw):
        if "infrastructureManager" in q:
            asked.append(q)
            time.sleep(2)
            raise m.HTTPException(502, "TripleTrail: timeout")
        return real(env, q, **kw)
    m._cache.clear()
    monkeypatch.setattr(m, "select", slow)
    monkeypatch.setattr(m, "COUNTS_RETRY", 0.1)
    t = time.time()
    assert client.get("/api/meta", params={"env": "prod"}).status_code == 200
    assert time.time() - t < 1.5 and not asked
    assert client.get("/api/manager-datasets", params={"env": "prod"}).status_code == 503
    time.sleep(0.2)
    monkeypatch.setattr(m, "select", real)
    r = client.get("/api/manager-datasets", params={"env": "prod"})
    assert (r.status_code, r.json()) == (200, {})  # and it is asked again soon after
    m._cache.clear()


@pytest.mark.parametrize("answer", ["slow", "503"])
def test_meta_does_not_wait_for_the_class_counts(client, monkeypatch, answer):
    """While TripleTrail makes its indexes: the classes without counts, at once, and the counts soon after."""
    import app2.main as m

    ready = threading.Event()

    class Counts(BaseHTTPRequestHandler):
        def do_GET(self):
            if not ready.is_set() and answer == "slow":
                time.sleep(2)
            self.send_response(200 if ready.is_set() else 503)
            self.end_headers()
            if ready.is_set():
                self.wfile.write(b'{"collections": [{"collection": "operational-point", "features": 2, "unlocated": 1}]}')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Counts)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = m._http.get
    monkeypatch.setattr(m._http, "get", lambda url, **kw: real(
        f"http://127.0.0.1:{server.server_port}/" if url.endswith("/tiles/facets") else url, **kw))
    monkeypatch.setattr(m, "COUNTS_TIMEOUT", 0.3)
    monkeypatch.setattr(m, "COUNTS_RETRY", 0.5)
    m._cache.pop(("counts", "prod"), None)
    m._last_counts.clear()

    def count():
        r = client.get("/api/meta", params={"env": "prod"})
        assert r.status_code == 200, r.text
        (c,) = r.json()["classes"]
        return c["count"]

    t = time.time()
    assert count() is None and time.time() - t < 1.5
    ready.set()
    assert count() is None  # kept, but only for a short time
    time.sleep(0.6)
    assert count() == 3
    ready.clear()
    time.sleep(0.6)
    assert count() == 3  # a good answer stays
    m._cache.pop(("counts", "prod"), None)
    assert count() == 3  # and is the last known one when TripleTrail is busy later on
    m._last_counts["prod"] = (["another-class"], {"another-class": 1})
    m._cache.pop(("counts", "prod"), None)
    assert count() is None  # unless the classes are others by now
    server.shutdown()
    server.server_close()
    m._cache.pop(("counts", "prod"), None)
    m._last_counts.clear()


def test_check_results_are_named_as_in_the_worker(client):
    from atlas.shapes import CHECK_LABELS
    m = client.get("/api/meta", params={"env": "prod"}).json()
    assert {m["check_results"][k]: v for k, v in m["check_labels"].items()} == CHECK_LABELS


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


def test_summary_from_the_workers_volume_wins(client):
    # the worker counts every result; the report holds at most a cap per rule
    import app2.main as m
    path = m.summary_file("prod", G)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"shape": "http://ex/S", "component": "c", "severity": "violation", "count": 25000,
                                 "message": "m"}]))
    try:
        s = client.get("/api/quality/summary", params={"env": "prod", "graph": G}).json()
        assert [(x["shape"], x["count"]) for x in s] == [("http://ex/S", 25000)]
    finally:
        path.unlink()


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


def test_quality_under_other_shapes_versions(client):
    """The worker's comparison files (worker/atlas/quality_versions.py, #262) through the api."""
    import gzip

    import app2.main as m
    assert client.get("/api/meta", params={"env": "prod"}).json()["quality"]["versions"] == []
    assert "quality_versions" not in client.get("/api/datasets", params={"env": "prod"}).json()[0]
    base = m.REPORT_DIR / "prod" / "versions"
    key = m.hashlib.sha256(G.encode()).hexdigest()[:32]
    (base / "v3.3.4").mkdir(parents=True)
    (base / "v3.3.4" / f"{key}.ttl.gz").write_bytes(gzip.compress(b"# report 3.3.4\n"))
    (base / "v3.3.4" / f"{key}.summary.json").write_text(json.dumps(
        [{"shape": "http://ex/S", "component": SH + "DatatypeConstraintComponent", "severity": "warning",
          "count": 4, "message": "m"}, {"shape": "http://ex/U", "component": "c", "severity": "info", "count": 1}]))
    (base / "index.json").write_text(json.dumps({
        "versions": [{"tag": "v4.0.2", "label": "era-ontology v4.0.2", "version": "4.0.2", "current": True},
                     {"tag": "v3.3.4", "label": "era-ontology v3.3.4", "version": "3.3.4", "current": False,
                      "url": "https://gitlab.example/v3.3.4.ttl"},
                     {"tag": "v3.2.2", "label": "era-ontology v3.2.2", "error": "cannot download"}],
        "datasets": {G: {"v3.3.4": {"status": "warnings", "violations": 0, "warnings": 4, "infos": 1,
                                    "at": "2026-12-22T15:00:00Z", "report": True, "html": False}}}}))
    try:
        vs = {v["tag"]: v for v in client.get("/api/meta", params={"env": "prod"}).json()["quality"]["versions"]}
        assert (vs["v4.0.2"]["current"], vs["v4.0.2"]["violations"], vs["v4.0.2"]["warnings"]) == (True, 2, 1)
        assert (vs["v3.3.4"]["violations"], vs["v3.3.4"]["warnings"], vs["v3.3.4"]["validated"]) == (0, 4, 1)
        assert vs["v3.3.4"]["url"] == "https://gitlab.example/v3.3.4.ttl"
        assert vs["v3.2.2"]["error"] == "cannot download" and vs["v3.2.2"]["validated"] == 0
        (d,) = client.get("/api/datasets", params={"env": "prod"}).json()
        qv = d["quality_versions"]
        assert set(qv) == {"v4.0.2", "v3.3.4"}
        assert qv["v4.0.2"]["violations"] == 2 and qv["v4.0.2"]["status"] == "violations"  # the main check
        assert (qv["v3.3.4"]["status"], qv["v3.3.4"]["warnings"], qv["v3.3.4"]["report"]) == ("warnings", 4, True)

        s = client.get("/api/quality/summary", params={"env": "prod", "graph": G, "version": "v3.3.4", "limit": 1}).json()
        assert [(x["shape"], x["severity"], x["count"]) for x in s] == [("http://ex/S", "warning", 4)]
        s = client.get("/api/quality/summary", params={"env": "prod", "graph": G, "version": "v4.0.2"}).json()
        assert s[0]["count"] == 2  # the current version is the main check's report
        r = client.get("/api/quality/report", params={"env": "prod", "graph": G, "version": "v3.3.4"})
        assert r.status_code == 200 and r.content == b"# report 3.3.4\n"
        assert r.headers["content-disposition"].endswith('-0082-v3.3.4-shacl-report.ttl"')
        q = {"env": "prod", "graph": G, "format": "html", "version": "v3.3.4"}
        assert client.get("/api/quality/report", params=q).status_code == 404
        assert client.get("/api/quality/report", params={**q, "version": "v9"}).status_code == 404
        assert client.get("/api/quality/summary", params={"env": "prod", "graph": "http://ex/x", "version": "v3.3.4"}
                          ).status_code == 404
    finally:
        import shutil as sh
        sh.rmtree(base)


def test_describe_from_tripletrail(client):
    out = client.get("/api/describe", params={"env": "prod", "iri": "http://ex/op1"}).json()
    assert {(t["p"], t["o"]["value"]) for t in out["triples"]} >= {("http://ex/next", "http://ex/op2")}
    assert out["labels"]["http://ex/op2"] == "Bettembourg"
    back = client.get("/api/describe", params={"env": "prod", "iri": "http://ex/op2", "direction": "in"}).json()
    assert [t["s"] for t in back["triples"]] == ["http://ex/op1"]


def test_describe_says_that_its_list_is_cut_only_when_there_is_more(client):
    def ask(iri, direction, limit):
        q = {"env": "prod", "iri": iri, "direction": direction, "limit": limit}
        r = client.get("/api/describe", params=q).json()
        return len(r["triples"]), r["truncated"]

    n = ask("http://ex/op1", "out", 1000)[0]
    assert n > 1
    assert ask("http://ex/op1", "out", n) == (n, False)
    assert ask("http://ex/op1", "out", n - 1) == (n - 1, True)
    n = ask("http://ex/op3", "in", 1000)[0]
    assert n > 1
    assert ask("http://ex/op3", "in", n) == (n, False)
    assert ask("http://ex/op3", "in", n - 1) == (n - 1, True)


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
    # the codes that identify it come apart from its other values, which leave search text out
    ids = [{**i, "values": sorted(i["values"])} for i in f["identifiers"]]
    assert ids == [{"key": "uopid", "label": "Unique OP ID", "values": ["LU00001", "LU00002"]}]
    assert "uopid" not in f["facets"]
    assert [(x["severity"], x["message"]) for x in f["quality"]["results"]] == [("violation", "missing")]
    assert f["quality"]["status"] == "ok" and f["quality"]["report"] is True
    assert client.get("/api/feature", params={"env": "prod", "iri": "http://ex/none"}).status_code == 404
    assert client.get("/api/feature", params={"env": "prod"}).status_code == 400
    # the class of a low-zoom id goes into TripleTrail's path: only the environment's own classes
    assert client.get("/api/feature", params={"env": "prod", "id": 1, "class": "../../atlas/query"}).status_code == 404
