"""RINF Atlas 2.0: the state in the `atlas` dataset (atlas.state) and the ingest straight into
TripleTrail (atlas.ingest), against a real in-memory TripleTrail server. Skipped when the
`tripletrail` command is not installed (CI installs it from the release image)."""
import gzip
import json
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import tripletrail as ox
from atlas import era, ingest
from atlas import state as state_mod
from atlas.shapes import load_shapes
from atlas.state import State, now
from atlas.tt_store import TripleTrail

BIN = shutil.which("tripletrail")
needs_tt = pytest.mark.skipif(BIN is None, reason="the tripletrail command is not installed")
G1 = "http://data.europa.eu/949/graph/0082"
G2 = "http://data.europa.eu/949/graph/0076"
ONT = "http://data.europa.eu/949/graph/rinf/ontology"
SHAPES_G = "http://data.europa.eu/949/graph/rinf/shacl"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
SHP = "http://www.w3.org/ns/shacl#"
REPO = Path(__file__).resolve().parents[2]


def test_state_shapes_parse_and_cover_every_record():
    g = ox.Store()
    g.load(state_mod.SHAPES.encode(), ox.RdfFormat.TURTLE)
    keys = {r[0].value for r in g.query('SELECT ?k WHERE { ?s a <http://www.w3.org/ns/shacl#NodeShape> ; '
                                        '<http://w3id.org/tripletrail/shapes#key> ?k }')}
    assert keys == {"datasets", "ingest-runs", "jobs", "exports", "eratv-types", "eratv-requests", "settings"}


def test_literals_are_escaped():
    assert state_mod.lit('a "b"\n\\', "str") == '"a \\"b\\"\\n\\\\"'
    assert state_mod.lit(3, "int") == '"3"^^xsd:integer'
    assert state_mod.lit(datetime(2026, 1, 2, 3, 4, 5), "dt") == '"2026-01-02T03:04:05+00:00"^^xsd:dateTime'


def test_fingerprint_keeps_the_dataset_part_when_the_explorer_is_down():
    pub = era.Published("d1", "0082", "CFL", "LU", "f.ttl", datetime(2026, 1, 1, tzinfo=timezone.utc), "", "")
    fp = ingest.fingerprint(pub, 10)
    assert fp == "d1|2026-01-01T00:00:00+00:00|10"
    assert ingest.fingerprint(None, 12, previous=fp) == "d1|2026-01-01T00:00:00+00:00|12"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([BIN, "serve", "--bind", f"127.0.0.1:{port}", "--location", str(tmp_path_factory.mktemp("tt")),
                          "--dataset", "prod", "--dataset", "atlas",
                          "--union-default-graph", "prod"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/$/ready").json().get("ready"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    yield base
    p.terminate()
    p.wait(10)


@pytest.fixture
def st(server):
    tt = TripleTrail(server, "atlas")
    tt.update("DROP ALL")
    return State(tt)


@needs_tt
def test_dataset_records_round_trip(st):
    st.set_dataset("prod", G1, kind="provider", title="LU", triples=5, status="loading")
    st.set_dataset("prod", G1, status="loaded", fingerprint="a|b|5", error=None)
    st.set_dataset("uat", G1, kind="provider", status="failed", error='bad "file"')
    rec = st.datasets("prod")[G1]
    assert (rec["kind"], rec["title"], rec["triples"], rec["status"], rec["fingerprint"]) == \
        ("provider", "LU", 5, "loaded", "a|b|5")
    assert st.datasets("uat")[G1]["error"] == 'bad "file"'
    st.set_dataset("prod", G1, title=None)
    assert st.datasets("prod")[G1]["title"] is None


@needs_tt
def test_jobs_are_claimed_once_oldest_first(st):
    a = st.enqueue("sync", "prod")
    b = st.enqueue("resync")
    first, second = st.claim("w1"), st.claim("w2")
    assert (first["iri"], first["kind"], first["env"]) == (a, "sync", "prod")
    assert (second["iri"], second["env"]) == (b, None)
    assert st.claim("w3") is None
    st.finish_job(a, "failed", "boom")
    assert {(j["iri"], j["status"], j["error"]) for j in st.jobs()} == {(a, "failed", "boom"), (b, "running", None)}


@needs_tt
def test_settings(st):
    assert st.setting("prod", "k") is None
    st.set_setting("prod", "k", "v1")
    st.set_setting("prod", "k", "v2")
    assert st.setting("prod", "k") == "v2"
    assert st.setting("uat", "k") is None


@needs_tt
def test_rest_api_serves_the_records(st):
    st.install_shapes()
    st.set_dataset("prod", G1, kind="provider", status="loaded", triples=5)
    r = httpx.get(f"{st.tt.base}/atlas/api/v1/datasets", params={"f": "json"}).json()
    assert [(x["graph"], x["status"], x["triples"]) for x in r["records"]] == [(G1, "loaded", 5)]


# --- ingest ------------------------------------------------------------------------------------
@dataclass
class Q:
    enabled: bool = False
    shapes_graph: str = ""
    tripletrail_bin: str = "tripletrail"


@dataclass
class Env:
    key: str = "prod"
    vocab_graphs: list = field(default_factory=lambda: [ONT])
    quality: Q = field(default_factory=Q)


@dataclass
class Cfg:
    tmp_dir: Path
    shapes_dir: Path = REPO / "shapes"
    quality: Q = field(default_factory=Q)
    report_dir: Path | None = None
    org_register_url: str | None = None
    org_register_cache: Path | None = None
    max_shrink_percent: float = 30

    def __post_init__(self):
        if self.report_dir is None:
            self.report_dir = self.tmp_dir / "reports"

    def is_provider_graph(self, env, g):
        return "/graph/0" in g


class Era:
    """ERA as the ingest sees it: graphs with their triples, and the explorer."""

    def __init__(self):
        self.graphs = {ONT: 1, G1: 2, G2: 3}
        self.explorer_down = False
        self.published_on = {}  # graph -> publication date, when not 1 November
        self.downloads = []

    def install(self, monkeypatch):
        monkeypatch.setattr(era, "list_graphs", lambda env: list(self.graphs))
        monkeypatch.setattr(era, "graph_size", lambda env, g: self.graphs[g])
        monkeypatch.setattr(era, "published_datasets", self.published)
        monkeypatch.setattr(era, "download_graph", self.download)
        monkeypatch.setattr(era, "select", lambda env, q: [])

    def published(self, env):
        if self.explorer_down:
            raise httpx.ConnectError("down")
        return {g.rsplit("/", 1)[-1]: era.Published(f"id-{g[-4:]}", g[-4:], f"IM {g[-4:]}", "LU", f"{g[-4:]}.ttl",
                                                    self.published_on.get(g, datetime(2026, 11, 1, tzinfo=timezone.utc)), "", "")
                for g in self.graphs if "/graph/0" in g}

    def download(self, env, g, dest):
        self.downloads.append(g)
        if g == SHAPES_G:  # every value of ex:p must be an integer: each string is a violation
            dest.write_text(
                f"<http://ex/S> <{RDF}type> <{SHP}NodeShape> .\n<http://ex/S> <{SHP}targetSubjectsOf> <http://ex/p> .\n"
                f"<http://ex/S> <{SHP}property> _:p .\n_:p <{SHP}path> <http://ex/p> .\n"
                f"_:p <{SHP}datatype> <http://www.w3.org/2001/XMLSchema#integer> .\n")
            return dest.stat().st_size
        dest.write_text("".join(f"<http://ex/{g[-4:]}/{i}> <http://ex/p> \"{i}\" .\n" for i in range(self.graphs[g])))
        return dest.stat().st_size


def _count(base, graph):
    rows = TripleTrail(base, "prod").select(f"SELECT (COUNT(*) AS ?n) WHERE {{ GRAPH <{graph}> {{ ?s ?p ?o }} }}")
    return int(rows[0]["n"]["value"])


@needs_tt
def test_a_vocabulary_graph_under_its_other_name_is_logged_once(server, st, tmp_path, monkeypatch, caplog):
    TripleTrail(server, "prod").update("DROP ALL")
    fake = Era()
    base = "http://data.europa.eu/949/graph"
    fake.graphs[f"{base}/borders"] = 1
    fake.install(monkeypatch)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    env = Env(vocab_graphs=[f"{base}/rinf/borders", f"{base}/borders", f"{base}/nuts"])
    with caplog.at_level("INFO", logger=ingest.log.name):
        ing.sync(env)
        ing.sync(env)
    lines = [(r.levelname, r.getMessage()) for r in caplog.records if "vocabulary graph" in r.getMessage()]
    assert lines.count(("INFO", f"prod vocabulary graph {base}/rinf/borders is not at ERA, {base}/borders is used")) == 1
    assert lines.count(("WARNING", f"prod vocabulary graph {base}/nuts not found")) == 2
    assert len(lines) == 3


@needs_tt
def test_sync_writes_new_graphs_once(server, st, tmp_path, monkeypatch):
    TripleTrail(server, "prod").update("DROP ALL")
    fake = Era()
    fake.install(monkeypatch)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))

    assert ing.sync(Env()) == {"new": 2, "changed": 0, "removed": 0, "failed": 0, "shapes": True,
                                 "validated": 0, "compared": 0}
    assert (_count(server, G1), _count(server, G2), _count(server, ONT)) == (2, 3, 1)
    compiled = json.loads(st.setting("prod", ingest.DEFS_KEY))  # for the api (atlas.defs)
    assert "operational-point" in {c["class"] for c in compiled["classes"]}
    rec = st.datasets("prod")[G1]
    assert (rec["status"], rec["provider"], rec["fingerprint"]) == ("loaded", "IM 0082", "id-0082|2026-11-01T00:00:00+00:00|2")

    fake.downloads.clear()  # nothing changed: nothing downloaded, shapes not installed again
    assert ing.sync(Env()) == {"new": 0, "changed": 0, "removed": 0, "failed": 0, "shapes": False,
                                 "validated": 0, "compared": 0}
    assert fake.downloads == []

    st.set_setting("prod", ingest.DEFS_KEY, None)  # shapes installed by a worker from before defs
    assert ing.sync(Env())["shapes"] is False
    assert st.setting("prod", ingest.DEFS_KEY) is not None


@needs_tt
def test_sync_change_removal_and_explorer_down(server, st, tmp_path, monkeypatch):
    TripleTrail(server, "prod").update("DROP ALL")
    fake = Era()
    fake.install(monkeypatch)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    ing.sync(Env())

    fake.graphs[G1] = 4
    del fake.graphs[G2]
    fake.explorer_down = True
    fake.downloads.clear()
    res = ing.sync(Env())  # G1's change is seen, and waits for the next poll to show it settled
    assert (res["new"], res["changed"], res["removed"], res["failed"]) == (0, 0, 1, 0)
    assert fake.downloads == []
    assert (_count(server, G1), st.datasets("prod")[G1]["seen"]) == (2, "id-0082|2026-11-01T00:00:00+00:00|4")
    res = ing.sync(Env())
    assert (res["new"], res["changed"], res["removed"], res["failed"]) == (0, 1, 0, 0)
    assert fake.downloads == [G1]
    assert st.datasets("prod")[G1]["seen"] is None
    assert (_count(server, G1), _count(server, G2)) == (4, 0)
    ds = st.datasets("prod")
    assert ds[G2]["status"] == "removed"
    # the explorer's metadata is kept, only the size part of the fingerprint moves
    assert (ds[G1]["provider"], ds[G1]["fingerprint"]) == ("IM 0082", "id-0082|2026-11-01T00:00:00+00:00|4")


@needs_tt
def test_a_graph_still_growing_at_era_is_loaded_once_it_settles(server, st, tmp_path, monkeypatch):
    TripleTrail(server, "prod").update("DROP ALL")
    fake = Era()
    fake.install(monkeypatch)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    ing.sync(Env())
    fake.downloads.clear()
    for n in (5, 7, 9):  # ERA loading the graph in chunks: another count at every poll
        fake.graphs[G2] = n
        assert ing.sync(Env())["changed"] == 0
    assert (fake.downloads, _count(server, G2)) == ([], 3)
    assert ing.sync(Env())["changed"] == 1  # the same count twice: loaded
    assert (fake.downloads, _count(server, G2)) == ([G2], 9)
    fake.graphs[G2] = 11
    fake.downloads.clear()
    ing.sync(Env(), force=True)  # a forced sync does not wait
    assert G2 in fake.downloads and _count(server, G2) == 11


@pytest.fixture
def shrinking(server, st, tmp_path, monkeypatch):
    """A loaded graph G2 of 10 triples, and a clock to move."""
    TripleTrail(server, "prod").update("DROP ALL")
    fake = Era()
    fake.graphs[G2] = 10
    fake.install(monkeypatch)
    fake.clock = datetime(2026, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(ingest, "now", lambda: fake.clock)
    fake.cfg = Cfg(tmp_dir=tmp_path)
    ing = ingest.Ingest(fake.cfg, st, client_for=lambda env: TripleTrail(server, env.key))

    def poll(hours=0.5, **kw):
        fake.clock += timedelta(hours=hours)
        fake.downloads.clear()
        res = ing.sync(Env(), **kw)
        assert res["failed"] == 0
        return _count(server, G2), st.datasets("prod")[G2]
    fake.poll = poll
    assert poll()[0] == 10  # a first load is never held back
    return fake


@needs_tt
def test_a_graph_that_shrinks_without_a_newer_dataset_is_held_back(shrinking, caplog):
    shrinking.graphs[G2] = 6
    n, rec = shrinking.poll()
    since = shrinking.clock
    assert (n, rec["status"], rec["triples"], rec["held_triples"], rec["held_since"]) == (10, "loaded", 10, 6, since)
    assert f"{G2} held back since 2026-12-01T01:00+00:00: ERA has 6 triples, 10 are loaded" in caplog.text
    shrinking.graphs[G2] = 5
    n, rec = shrinking.poll(48)  # another count, still the same hold
    assert (n, rec["held_triples"], rec["held_since"]) == (10, 5, since)
    assert shrinking.poll(48)[0] == 10 and shrinking.downloads == []  # however long it takes
    shrinking.explorer_down = True
    assert shrinking.poll(48)[0] == 10
    shrinking.explorer_down = False

    shrinking.graphs[G2] = 10  # ERA has the whole graph again
    n, rec = shrinking.poll()
    assert (n, rec["held_since"], rec["held_triples"], rec["seen"], shrinking.downloads) == (10, None, None, None, [])


@needs_tt
def test_a_held_back_graph_that_recovers_with_more_triples_settles_first(shrinking):
    shrinking.graphs[G2] = 6
    shrinking.poll()
    shrinking.graphs[G2] = 12
    n, rec = shrinking.poll()
    assert (n, rec["held_since"]) == (10, None)
    assert shrinking.poll()[0] == 12


@needs_tt
def test_a_smaller_newer_dataset_is_taken_after_a_day_with_the_same_count(shrinking):
    shrinking.graphs[G2] = 5
    shrinking.poll()
    shrinking.poll(30)
    shrinking.published_on[G2] = datetime(2026, 12, 2, tzinfo=timezone.utc)
    assert shrinking.poll()[0] == 10  # the day counts from the new dataset
    shrinking.graphs[G2] = 6
    assert shrinking.poll(23)[0] == 10  # and again from another count
    assert shrinking.poll(23)[0] == 10
    shrinking.explorer_down = True  # an outage of the explorer does not start it again
    assert shrinking.poll(0.5)[0] == 10
    shrinking.explorer_down = False
    n, rec = shrinking.poll(0.5)
    assert (n, rec["triples"], rec["held_since"], rec["held_triples"]) == (6, 6, None, None)
    assert rec["modified"] == datetime(2026, 12, 2, tzinfo=timezone.utc)


@needs_tt
def test_a_small_loss_a_forced_sync_and_no_threshold_are_not_held_back(shrinking):
    shrinking.graphs[G2] = 7  # 30 % less, not more than 30 %
    shrinking.poll()
    assert shrinking.poll()[0] == 7
    shrinking.graphs[G2] = 4
    assert shrinking.poll()[1]["held_triples"] == 4
    n, rec = shrinking.poll(force=True)
    assert (n, rec["held_since"]) == (4, None)
    shrinking.cfg.max_shrink_percent = 0
    shrinking.graphs[G2] = 1
    shrinking.poll()
    assert shrinking.poll()[0] == 1


def test_newer_dataset():
    pub = era.Published("d2", "0082", "CFL", "LU", "f.ttl", datetime(2026, 12, 1, tzinfo=timezone.utc), "", "")
    assert ingest.newer_dataset("d1|2026-11-01T00:00:00+00:00|10", pub)
    assert ingest.newer_dataset("||10", pub)  # loaded while the explorer was down
    assert not ingest.newer_dataset("d2|2026-12-01T00:00:00+00:00|10", pub)
    assert not ingest.newer_dataset("d3|2026-12-05T00:00:00+00:00|10", pub)
    assert not ingest.newer_dataset("d1|2026-11-01T00:00:00+00:00|10", None)


def test_settled():
    loaded = {"status": "loaded", "fingerprint": "a||1", "seen": None}
    assert ingest.settled(None, "a||2")
    assert ingest.settled({**loaded, "status": "failed"}, "a||2")
    assert ingest.settled({**loaded, "fingerprint": None}, "a||2")
    assert not ingest.settled(loaded, "a||2")
    assert not ingest.settled({**loaded, "seen": "a||3"}, "a||2")
    assert ingest.settled({**loaded, "seen": "a||2"}, "a||2")


@needs_tt
def test_a_failed_graph_is_marked_and_retried(server, st, tmp_path, monkeypatch):
    TripleTrail(server, "prod").update("DROP ALL")
    fake = Era()
    fake.install(monkeypatch)
    ok = fake.download

    def broken(env, g, dest):
        if g == G2:
            raise httpx.ReadTimeout("slow")
        return ok(env, g, dest)
    monkeypatch.setattr(era, "download_graph", broken)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    assert ing.sync(Env())["failed"] == 1
    assert (st.datasets("prod")[G2]["status"], st.datasets("prod")[G2]["error"]) == ("failed", "slow")
    monkeypatch.setattr(era, "download_graph", ok)
    assert ing.sync(Env())["new"] == 1
    assert st.datasets("prod")[G2]["status"] == "loaded"


@needs_tt
def test_features_are_counted_per_graph_once_per_data(server, st, tmp_path, monkeypatch):
    prod = TripleTrail(server, "prod")
    prod.update("DROP ALL")
    Era().install(monkeypatch)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    ing.sync(Env())
    assert {g: r["features"] for g, r in st.datasets("prod").items() if r["kind"] == "provider"} == {G1: 0, G2: 0}
    era_ = "http://data.europa.eu/949/"
    # a station is an operational point too: one feature; a resource of no facet class is none
    prod.update(f"""INSERT DATA {{ GRAPH <{G1}> {{ <http://ex/a> a <{era_}OperationalPoint>, <{era_}Station> .
  <http://ex/b> a <{era_}Track> . <http://ex/c> a <http://ex/Other> }} }}""")
    assert ing.count_features(prod, Env()) == 0  # same data as counted: not counted again
    st.set_dataset("prod", G1, fingerprint="changed")
    assert ing.count_features(prod, Env()) == 1
    assert (st.datasets("prod")[G1]["features"], st.datasets("prod")[G2]["features"]) == (2, 0)


@needs_tt
def test_jobs_left_running_by_a_killed_worker_are_queued_again(st):
    a = st.enqueue("sync", "prod")
    b = st.enqueue("sync", "uat")
    assert st.claim("host1:11")["iri"] == a
    assert st.claim("host2:12")["iri"] == b
    assert st.requeue("host1:") == 1
    again = st.claim("host1:13")
    assert (again["iri"], again["claimed_by"].startswith("host1:13:")) == (a, True)
    assert {j["iri"]: j["status"] for j in st.jobs()} == {a: "running", b: "running"}


@needs_tt
def test_a_run_is_closed_when_eras_graph_list_fails(server, st, tmp_path, monkeypatch):
    def down(env):
        raise httpx.ConnectError("ERA down")
    monkeypatch.setattr(era, "list_graphs", down)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    with pytest.raises(httpx.ConnectError):
        ing.sync(Env())
    run = st.runs("prod", limit=1)[0]
    assert (run["finished_at"] is not None, run["failed"], run["message"]) == (True, 1, "failed: ERA down")


@needs_tt
def test_sync_validates_new_graphs_and_feeds_the_quality_facet(server, st, tmp_path, monkeypatch):
    from atlas import quality2
    from atlas.config import Quality
    prod = TripleTrail(server, "prod")
    prod.update("DROP ALL")
    fake = Era()
    fake.graphs[SHAPES_G] = 5
    fake.install(monkeypatch)
    q = Quality(shapes_graph=SHAPES_G, exclude_shapes=[], compare_tags=[])
    env = Env(quality=q)
    cfg = Cfg(tmp_dir=tmp_path, quality=q)
    ing = ingest.Ingest(cfg, st, client_for=lambda env: TripleTrail(server, env.key))
    # shacl-report's viewer, without the CLI: one page per report, gzipped beside the api
    monkeypatch.setattr(quality2, "build_html", lambda cfg, env, turtle, shapes: b"<html>" + turtle[:20])
    html = quality2.html_path(cfg.report_dir, "prod", G2)

    assert ing.sync(env)["validated"] == 2
    assert gzip.decompress(html.read_bytes()).startswith(b"<html>")
    assert not list(html.parent.glob("*.part"))
    rec = st.datasets("prod")[G1]
    assert (rec["qa_status"], rec["qa_violations"], rec["qa_warnings"], rec["qa_data"]) == \
        ("violations", 2, 0, rec["fingerprint"])
    assert _count(server, quality2.report_graph(G2)) > 0
    rows = prod.select(f"SELECT (COUNT(DISTINCT ?f) AS ?n) WHERE {{ GRAPH <{quality2.COMBINED}> {{ ?r <{SHP}focusNode> ?f }} }}")
    assert rows[0]["n"]["value"] == "5"  # 2 + 3 features with a violation

    # results per rule, counted by the worker (in full, also where the report keeps fewer)
    rows = json.loads(quality2.summary_path(cfg.report_dir, "prod", G2).read_text())
    assert [(r["severity"], r["count"]) for r in rows] == [("violation", 3)]

    # its elements, for the facet: all in one graph, written again only when something in it changed
    elements = quality2.elements_path(cfg.report_dir, "prod", G2)
    assert gzip.decompress(elements.read_bytes()).count(b"resultSeverity> <" + SHP.encode() + b"Violation>") == 3
    assert _count(server, quality2.COMBINED) == 2 * 5 + len(quality2.LABELS)
    written = []
    real_put = TripleTrail.put_graph
    monkeypatch.setattr(TripleTrail, "put_graph", lambda self, g, *a, **k: (written.append(g), real_put(self, g, *a, **k))[1])
    at = json.loads(st.setting("prod", quality2.ELEMENTS_KEY))["at"]

    assert ing.sync(env)["validated"] == 0  # nothing changed: nothing checked again
    assert quality2.COMBINED not in written
    assert json.loads(st.setting("prod", quality2.ELEMENTS_KEY))["at"] > at  # the graph is complete as of now

    # a lost file is made again, once; the same results give the same file, so the graph stays
    before = elements.read_bytes()
    elements.unlink()
    assert not quality2.refresh_combined(cfg, st, prod, "prod")  # not without a checked dataset's elements
    assert [ing.sync(env)["validated"] for _ in range(2)] == [1, 0]
    assert elements.read_bytes() == before and quality2.COMBINED not in written

    # a check that fails keeps what the previous one found, and is not tried again for the same data
    fake.graphs[G2] = 4
    with monkeypatch.context() as mp:
        def fails(*a, **k):
            raise RuntimeError("no memory")
        mp.setattr(quality2.tt_shacl, "validate_graph", fails)
        assert [ing.sync(env)["validated"] for _ in range(3)] == [0, 1, 0]  # the first waits for ERA's copy to settle
    assert st.datasets("prod")[G2]["qa_status"] == "failed" and elements.read_bytes() == before

    # without a file of an earlier check (the first pass after the upgrade), its stored report gives them
    elements.unlink()
    TripleTrail(server, "prod").update(f"""INSERT DATA {{ GRAPH <{quality2.report_graph(G2)}> {{
  <urn:r> <{SHP}focusNode> <http://ex/0076/0> ; <{SHP}resultSeverity> <{SHP}Warning> }} }}""")  # and a violation
    assert ing.sync(env)["validated"] == 0  # the failed check is not repeated
    assert elements.read_bytes() == before and quality2.COMBINED not in written
    st.set_dataset("prod", G2, status="failed")  # nor does a load that fails take them away
    assert not quality2.refresh_combined(cfg, st, prod, "prod") and quality2.COMBINED not in written
    st.set_dataset("prod", G2, status="loaded")
    assert quality2.validate_pending(cfg, st, prod, env, force=True) == 2
    assert written.count(quality2.COMBINED) == 1 and elements.read_bytes() != before
    del fake.graphs[G2]
    assert ing.sync(env)["removed"] == 1
    assert _count(server, quality2.report_graph(G2)) == 0
    assert not html.exists() and quality2.html_path(cfg.report_dir, "prod", G1).exists()
    assert not quality2.summary_path(cfg.report_dir, "prod", G2).exists() and not elements.exists()
    rows = prod.select(f"SELECT (COUNT(DISTINCT ?f) AS ?n) WHERE {{ GRAPH <{quality2.COMBINED}> {{ ?r <{SHP}focusNode> ?f }} }}")
    assert rows[0]["n"]["value"] == "2"


def test_the_elements_of_a_run(tmp_path):
    """#424: one node per element with its worst severity, and what the report leaves out of it."""
    from atlas import quality2, shacl
    run = shacl.Run(graph=G1, worst={"<http://ex/b>": 2, "<http://ex/a>": 3, '"abc"': 3, "<urn:atlas:bnode:1>": 3})
    run.left_out["<http://ex/a>"] = 9
    lines = list(quality2.elements_lines(run))
    a, b = lines[0].split()[0], lines[-1].split()[0]
    assert lines == [f"{a} <{SHP}focusNode> <http://ex/a> .\n", f"{a} <{SHP}resultSeverity> <{SHP}Violation> .\n",
                     f'{a} <{quality2.RESULTS_LEFT_OUT}> "9"^^<http://www.w3.org/2001/XMLSchema#integer> .\n',
                     f"{a} <{quality2.DATASET}> <{G1}> .\n",
                     f"{b} <{SHP}focusNode> <http://ex/b> .\n", f"{b} <{SHP}resultSeverity> <{SHP}Warning> .\n"]
    other = next(quality2.elements_lines(shacl.Run(graph=G2, worst=run.worst)))
    assert other.split()[0] not in (a, b)  # the files of two datasets are joined
    cfg = Cfg(tmp_dir=tmp_path)
    quality2.write_elements(cfg, "prod", G1, shacl.Run(graph=G1))  # conforms: an empty file, not a missing one
    assert gzip.decompress(quality2.elements_path(cfg.report_dir, "prod", G1).read_bytes()) == b""


@needs_tt
def test_a_skipped_dataset_has_no_elements(server, st, tmp_path, monkeypatch):
    from dataclasses import replace

    from atlas import quality2
    from atlas.config import Quality
    prod = TripleTrail(server, "prod")
    prod.update("DROP ALL")
    fake = Era()
    fake.graphs[SHAPES_G] = 5
    fake.install(monkeypatch)
    q = Quality(shapes_graph=SHAPES_G, exclude_shapes=[], compare_tags=[], html_max_results=0)
    cfg = Cfg(tmp_dir=tmp_path, quality=q)
    ing = ingest.Ingest(cfg, st, client_for=lambda env: TripleTrail(server, env.key))
    assert ing.sync(Env(quality=q))["validated"] == 2
    smaller = Env(quality=replace(q, max_triples=2))
    assert quality2.validate_pending(cfg, st, prod, smaller, force=True) == 2
    assert [st.datasets("prod")[g]["qa_status"] for g in (G1, G2)] == ["violations", "skipped"]
    assert not quality2.elements_path(cfg.report_dir, "prod", G2).exists()
    assert _count(server, quality2.COMBINED) == 2 * 2 + len(quality2.LABELS)


@needs_tt
def test_load_file_writes_records_and_validates(server, st, tmp_path, monkeypatch):
    from atlas.config import Quality
    TripleTrail(server, "prod").update("DROP ALL")
    q = Quality(shapes_graph=SHAPES_G, exclude_shapes=[])
    env = Env(quality=q)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path, quality=q), st, client_for=lambda env: TripleTrail(server, env.key))
    shapes, data = tmp_path / "shapes.nt", tmp_path / "data.nt"
    Era().download(env, SHAPES_G, shapes)
    data.write_text("".join(f"<http://ex/f/{i}> <http://ex/p> \"{i}\" .\n" for i in range(3)))

    assert ing.load_file(env, SHAPES_G, shapes, vocab=True, validate=False)["triples"] == 5
    out = ing.load_file(env, G1, data)
    assert (out["triples"], out["validated"]) == (3, 1)
    rec = st.datasets("prod")[G1]
    assert (rec["kind"], rec["status"], rec["triples"], rec["qa_violations"]) == ("provider", "loaded", 3, 3)
    assert st.datasets("prod")[SHAPES_G]["kind"] == "vocab"
    assert _count(server, G1) == 3


@needs_tt
def test_export_records_are_claimed_once(st):
    st.set_export("a1", env="prod", request='{"format": "ttl"}', status="queued", created_at=now())
    st.set_export("b2", env="prod", request='{"format": "csv"}', status="queued", created_at=now())
    first, second = st.claim_export("w1"), st.claim_export("w2")
    assert first["iri"] == State.export_iri("a1") and second["iri"] == State.export_iri("b2")
    assert st.claim_export("w3") is None
    st.set_export("a1", done=5, total=10)
    rec = st.export("a1")
    assert (rec["status"], rec["done"], rec["total"], rec["claimed_by"].startswith("w1:")) == ("running", 5, 10, True)
    st.forget_export("a1")
    assert st.export("a1") is None and [r["iri"] for r in st.exports()] == [State.export_iri("b2")]


@needs_tt
def test_the_ogc_api_leaves_out_classes_that_only_eras_shapes_know(server, st, tmp_path):
    """#339: era:NetPointReference has a geometry and a shape in ERA's validation shapes, but no facet shape."""
    era_ns = "http://data.europa.eu/949/"
    tt = TripleTrail(server, "prod")
    tt.update("DROP ALL")
    tt.update(f"""PREFIX era: <{era_ns}> PREFIX gsp: <http://www.opengis.net/ont/geosparql#> PREFIX sh: <{SHP}>
INSERT DATA {{
  GRAPH <{G1}> {{ <http://ex/net/1> a era:NetPointReference ; gsp:hasGeometry <http://ex/geo/1> .
    <http://ex/op/1> a era:OperationalPoint ; gsp:hasGeometry <http://ex/geo/1> .
    <http://ex/geo/1> gsp:asWKT "POINT(6.1 49.6)"^^gsp:wktLiteral }}
  GRAPH <{SHAPES_G}> {{ <http://ex/NetShape> a sh:NodeShape ; sh:targetClass era:NetPointReference .
    <http://ex/OpShape> a sh:NodeShape ; sh:targetClass era:OperationalPoint }} }}""")
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    assert ing.install_shapes(Env())
    found = httpx.get(f"{server}/prod/ogc/collections", headers={"Accept": "application/json"}).json()["collections"]
    assert sorted(c["id"] for c in found) == sorted(c.key for c in load_shapes(REPO / "shapes").classes)
    layers = httpx.get(f"{server}/prod/tiles/style.json").json()["layers"]
    assert {x["source-layer"] for x in layers if "source-layer" in x} <= {c["id"] for c in found}
    assert len(httpx.get(f"{server}/prod/ogc/collections/operational-point/items").json()["features"]) == 1
    assert not ing.install_shapes(Env())  # nothing changed

    # a new release of ERA's shapes knows another class
    tt.update(f"INSERT DATA {{ GRAPH <{SHAPES_G}> {{ <http://ex/New> a <{SHP}NodeShape> ; <{SHP}targetClass> <{era_ns}New> }} }}")
    assert ing.install_shapes(Env())
