"""Data quality under other versions of ERA's shapes (atlas.quality_versions, issue #262), against a
real in-memory TripleTrail server and a fake GitLab. Skipped when `tripletrail` is not installed."""
import gzip
import json

import httpx
import pytest
from atlas import era_shapes, ingest, quality_versions
from atlas.config import Quality
from atlas.tt_store import TripleTrail
from test_ingest2 import G1, G2, RDF, SHAPES_G, SHP, Cfg, Env, Era, needs_tt, server, st  # noqa: F401

OWL = "http://www.w3.org/2002/07/owl#versionInfo"


def _shapes(datatype: str, version: str | None) -> str:
    """Every value of ex:p must have `datatype` (the fake data's values are strings)."""
    v = f'<http://ex/shapes> <{OWL}> "{version}" .\n' if version else ""
    return (v + f"<http://ex/S> <{RDF}type> <{SHP}NodeShape> .\n<http://ex/S> <{SHP}targetSubjectsOf> <http://ex/p> .\n"
            f"<http://ex/S> <{SHP}property> _:p .\n_:p <{SHP}path> <http://ex/p> .\n"
            f"_:p <{SHP}datatype> <http://www.w3.org/2001/XMLSchema#{datatype}> .\n")


class MainEra(Era):
    """ERA whose shapes graph says it is version 3.0.0 (as ERA's says 4.0.2)."""

    def download(self, env, g, dest):
        if g == SHAPES_G:
            dest.write_text(_shapes("integer", "3.0.0"))
            return dest.stat().st_size
        return super().download(env, g, dest)


def _tag_file(datatype: str, version: str) -> str:
    """The same shapes as a release's file writes them: Turtle with an anonymous `[ ... ]` property
    shape, whose blank node gets another label on every parse (#264)."""
    return (f'<http://ex/shapes> <{OWL}> "{version}" .\n<http://ex/S> a <{SHP}NodeShape> ;\n'
            f"  <{SHP}targetSubjectsOf> <http://ex/p> ;\n  <{SHP}property> [ <{SHP}path> <http://ex/p> ;\n"
            f"    <{SHP}datatype> <http://www.w3.org/2001/XMLSchema#{datatype}> ] .\n")


@pytest.fixture
def gitlab(monkeypatch):
    """The tags' shapes files: v1.0.0 wants integers (violations), v2.0.0 strings (conforms), v3.0.0
    is the version of ERA's shapes graph (not run again)."""
    files = {"v1.0.0": _tag_file("integer", "1.0.0"), "v2.0.0": _tag_file("string", "2.0.0"),
             "v3.0.0": _tag_file("integer", "3.0.0")}
    calls = []

    def get(url):
        calls.append(url)
        for tag, body in files.items():
            if f"/-/raw/{tag}/era-shacl/ERA-RINF-shapes.ttl" in url:
                return httpx.Response(200, content=body.encode(), request=httpx.Request("GET", url))
        return httpx.Response(404, content=b"", request=httpx.Request("GET", url))

    monkeypatch.setattr(era_shapes, "_get", get)
    return calls


class ReadOnly(TripleTrail):
    """The environment's dataset as the comparison pass may use it: reading only."""

    def _no(self, *a, **kw):
        raise AssertionError("the comparison pass wrote to the environment's dataset")

    put_graph = update = delete_graph = _no


@needs_tt
def test_versions_are_compared_into_files_only(server, st, tmp_path, monkeypatch, gitlab):  # noqa: F811
    prod = TripleTrail(server, "prod")
    prod.update("DROP ALL")
    fake = MainEra()
    fake.graphs[SHAPES_G] = 6
    fake.install(monkeypatch)
    q = Quality(shapes_graph=SHAPES_G, exclude_shapes=[], compare_tags=[])
    env = Env(quality=q)
    cfg = Cfg(tmp_dir=tmp_path, quality=q)
    cfg.shapes_cache = tmp_path / "shapes-cache"
    monkeypatch.setattr(quality_versions, "build_html", lambda cfg, env, turtle, shapes: b"<html>" + turtle[:20])
    ing = ingest.Ingest(cfg, st, client_for=lambda env: TripleTrail(server, env.key))
    assert ing.sync(env)["validated"] == 2  # the main check, as before

    q.compare_tags = ["v3.0.0", "v2.0.0", "v1.0.0"]
    n_graphs = len(prod.select("SELECT DISTINCT ?g WHERE { GRAPH ?g { ?s ?p ?o } }"))
    ro = ReadOnly(server, "prod")
    assert quality_versions.compare_pending(cfg, st, ro, env) == 2
    assert len(prod.select("SELECT DISTINCT ?g WHERE { GRAPH ?g { ?s ?p ?o } }")) == n_graphs

    base = quality_versions.root(cfg, "prod")
    idx = quality_versions.load_index(base)
    assert [(v["tag"], v["version"], v["current"]) for v in idx["versions"]] == \
        [("v3.0.0", "3.0.0", True), ("v2.0.0", "2.0.0", False), ("v1.0.0", "1.0.0", False)]
    assert idx["current"]["version"] == "3.0.0"
    g1 = idx["datasets"][G1]
    assert set(g1) == {"v2.0.0", "v1.0.0"}  # the current version is the main check's
    assert (g1["v1.0.0"]["status"], g1["v1.0.0"]["violations"]) == ("violations", 2)
    assert (g1["v2.0.0"]["status"], g1["v2.0.0"]["violations"]) == ("conforms", 0)
    assert [g1[v]["kept"] for v in ("v1.0.0", "v2.0.0")] == [2, 0]
    k = quality_versions.graph_key(G2)
    d = quality_versions.tag_dir(base, "v1.0.0")
    assert b"sh:ValidationReport" in gzip.decompress((d / f"{k}.ttl.gz").read_bytes())
    assert gzip.decompress((d / f"{k}.html.gz").read_bytes()).startswith(b"<html>")
    rows = json.loads((d / f"{k}.summary.json").read_text())
    assert [(r["severity"], r["count"]) for r in rows] == [("violation", 3)]
    assert not list(base.rglob("*.part"))

    # Nothing changed: nothing checked again, and the sync runs the comparison after the main check.
    assert ing.sync(env)["compared"] == 0
    # A graph that goes takes its results along; a version no longer compared too.
    del fake.graphs[G2]
    q.compare_tags = ["v3.0.0", "v1.0.0"]
    assert ing.sync(env)["removed"] == 1
    idx = quality_versions.load_index(base)
    assert list(idx["datasets"]) == [G1] and set(idx["datasets"][G1]) == {"v1.0.0"}
    assert not (d / f"{k}.ttl.gz").exists()
    assert not quality_versions.tag_dir(base, "v2.0.0").exists()
    # Turned off: the results go.
    q.compare_tags = []
    assert quality_versions.compare_pending(cfg, st, ro, env) == 0
    assert not base.exists()


@needs_tt
def test_a_pass_stops_after_its_time_and_goes_on_next_time(server, st, tmp_path, monkeypatch, gitlab):  # noqa: F811
    TripleTrail(server, "prod").update("DROP ALL")
    fake = MainEra()
    fake.graphs[SHAPES_G] = 6
    fake.install(monkeypatch)
    q = Quality(shapes_graph=SHAPES_G, exclude_shapes=[], compare_tags=[], html_max_results=0)
    env = Env(quality=q)
    cfg = Cfg(tmp_dir=tmp_path, quality=q)
    cfg.shapes_cache = tmp_path / "shapes-cache"
    ing = ingest.Ingest(cfg, st, client_for=lambda env: TripleTrail(server, env.key))
    ing.sync(env)
    q.compare_tags = ["v1.0.0"]
    tt = TripleTrail(server, "prod")
    # A budget already spent still checks one graph, so every pass gets on.
    assert quality_versions.compare_pending(cfg, st, tt, env, budget_minutes=1e-9) == 1
    assert quality_versions.compare_pending(cfg, st, tt, env, budget_minutes=1e-9) == 1
    assert quality_versions.compare_pending(cfg, st, tt, env, budget_minutes=1e-9) == 0
    assert quality_versions.compare_pending(cfg, st, tt, env, force=True, budget_minutes=0) == 2
    # Too large for the size limit: skipped, like the main check.
    q.max_triples = 2
    assert quality_versions.compare_pending(cfg, st, tt, env, budget_minutes=0) == 1
    assert quality_versions.compare_pending(cfg, st, tt, env, budget_minutes=0) == 0
    idx = quality_versions.load_index(quality_versions.root(cfg, "prod"))
    assert idx["datasets"][G1]["v1.0.0"]["status"] == "violations"
    assert idx["datasets"][G2]["v1.0.0"]["status"] == "skipped"
    q.max_triples = 100
    assert quality_versions.compare_pending(cfg, st, tt, env, budget_minutes=0) == 1
    idx = quality_versions.load_index(quality_versions.root(cfg, "prod"))
    assert idx["datasets"][G2]["v1.0.0"]["status"] == "violations"
    # A dataset that cannot be read once it is within the limit has failed: it is not tried every time.
    q.max_triples = 2
    assert quality_versions.compare_pending(cfg, st, tt, env, budget_minutes=0) == 1
    q.max_triples = 100
    load = quality_versions._load

    def unreadable(tt, store, graph, scratch):
        if graph == G2:
            raise RuntimeError("no answer")
        load(tt, store, graph, scratch)
    monkeypatch.setattr(quality_versions, "_load", unreadable)
    assert quality_versions.compare_pending(cfg, st, tt, env, budget_minutes=0) == 1
    idx = quality_versions.load_index(quality_versions.root(cfg, "prod"))
    assert idx["datasets"][G2]["v1.0.0"]["status"] == "failed"
    assert quality_versions.compare_pending(cfg, st, tt, env, budget_minutes=0) == 0
