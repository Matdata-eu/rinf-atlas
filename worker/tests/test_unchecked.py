"""Elements of a dataset that was not checked are "Not checked", not "ok" (rinf-atlas#428, decision record 0010)."""
import json
import re
import time
from dataclasses import replace

import httpx
import pytest
from atlas import ingest, quality2
from atlas.config import Quality
from atlas.shapes import load_shapes
from atlas.tt_store import TripleTrail
from test_ingest2 import G1, G2, REPO, SHAPES_G, SHP, Cfg, Env, Era, needs_tt, server, st  # noqa: F401  (fixtures)

G3 = "http://data.europa.eu/949/graph/0099"
TRACK = "running-track"
ROW = ('<{0}> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> <http://data.europa.eu/949/RunningTrack> .\n'
       '<{0}> <http://www.opengis.net/ont/geosparql#hasGeometry> <{0}/geo> .\n'
       '<{0}/geo> <http://www.opengis.net/ont/geosparql#asWKT> '
       '"POINT(6.1 49.6)"^^<http://www.opengis.net/ont/geosparql#wktLiteral> .\n')
FOUND = '<{0}> <http://ex/p> "no integer" .\n'  # a violation of the shape in test_ingest2.Era


class Tracks(Era):
    """ERA with running tracks: {graph: its triples}."""

    def __init__(self, data):
        super().__init__()
        self.data = data
        self.resize()

    def resize(self):
        self.graphs = {SHAPES_G: 5, **{g: text.count("\n") for g, text in self.data.items()}}

    def download(self, env, g, dest):
        if g == SHAPES_G:
            return super().download(env, g, dest)
        self.downloads.append(g)
        dest.write_text(self.data[g])
        return dest.stat().st_size


def _facet(base):
    r = httpx.get(f"{base}/prod/tiles/facets", params={"collection": TRACK})
    facets = {f["key"]: f for c in r.json()["collections"] for f in c["facets"]} if r.status_code == 200 else {}
    return {v["value"]: v["count"] for v in facets["quality"]["values"]} if "quality" in facets else None


def _until(base, wanted):
    """TripleTrail answers with the values from before until it has read the facet again."""
    for _ in range(150):
        got = _facet(base)
        if got == wanted:
            return
        time.sleep(0.2)
    raise AssertionError(f"{got} is not {wanted}")


def _of(base, value):
    r = httpx.get(f"{base}/prod/tiles/features", params={"collection": TRACK, f"{TRACK}.quality": value}).json()
    return {f["iri"].rsplit("/", 1)[-1] for f in r["features"]}


def _marks(tt):
    return {r["g"]["value"] for r in tt.select(f"SELECT ?g WHERE {{ GRAPH <{quality2.UNCHECKED}> "
                                               f"{{ ?g a <{quality2.UNCHECKED_DATASET}> }} }}")}


@pytest.fixture
def setup(server, st, tmp_path, monkeypatch):  # noqa: F811
    tt = TripleTrail(server, "prod")
    tt.update("DROP ALL")
    q = Quality(shapes_graph=SHAPES_G, exclude_shapes=[], compare_tags=[], html_max_results=0)

    def make(data, **quality):
        fake = Tracks(data)
        fake.install(monkeypatch)
        env = Env(quality=replace(q, **quality), vocab_graphs=[])
        cfg = Cfg(tmp_dir=tmp_path, quality=env.quality)
        return fake, env, cfg, ingest.Ingest(cfg, st, client_for=lambda env: TripleTrail(server, env.key))
    return tt, make


def _fails_for(monkeypatch, graph):
    check = quality2.tt_shacl.validate_graph

    def validate(store, g, *a, **k):
        if g == graph:
            raise RuntimeError("no memory")
        return check(store, g, *a, **k)
    monkeypatch.setattr(quality2.tt_shacl, "validate_graph", validate)


def test_the_facet_is_on_every_class():
    import tripletrail as ox
    keys = [c.key for c in load_shapes(REPO / "shapes").classes]
    g = ox.Store()
    g.load(ingest.quality_facet(keys).encode(), ox.RdfFormat.TURTLE)
    rows = list(g.query(f"SELECT ?s ?q WHERE {{ ?s <{SHP}property> [ <http://w3id.org/tripletrail/shapes#key> \"quality\" ; "
                        "<http://w3id.org/tripletrail/shapes#select> ?q ] }"))
    assert {r["s"].value.rsplit("/", 1)[-1] for r in rows} == set(keys)
    assert re.findall(r'"(\w+)"', rows[0]["q"].value) == ["violation", "warning", "info", "unchecked", "ok"]


@needs_tt
def test_only_a_checked_dataset_has_no_issues(server, st, setup, monkeypatch):  # noqa: F811
    """One dataset is too large, one fails without an earlier check, one is checked. `both` is in the
    checked and the large one, `bad` too, with a result in the checked one."""
    tt, make = setup
    fake, env, cfg, ing = make({
        G1: ROW.format("http://ex/good") + ROW.format("http://ex/both") + ROW.format("http://ex/bad") + FOUND.format("http://ex/bad"),
        G2: "".join(ROW.format(f"http://ex/{n}") for n in ("large1", "large2", "both", "bad")),
        G3: ROW.format("http://ex/failed")}, max_triples=11)
    with monkeypatch.context() as mp:
        _fails_for(mp, G3)
        ing.sync(env)
    assert [st.datasets("prod")[g]["qa_status"] for g in (G1, G2, G3)] == ["violations", "skipped", "failed"]
    assert _marks(tt) == {G2, G3}
    _until(server, {"unchecked": 4, "ok": 1, "violation": 1})
    assert (_of(server, "ok"), _of(server, "violation")) == ({"good"}, {"bad"})
    assert _of(server, "unchecked") == {"large1", "large2", "both", "failed"}

    # a second pass writes nothing
    updates = []
    update = TripleTrail.update
    monkeypatch.setattr(TripleTrail, "update", lambda self, u: (updates.append((self.dataset, u)), update(self, u))[1])
    ing.sync(env)
    assert not [u for d, u in updates if d == "prod" and quality2.UNCHECKED in u]

    # with a higher limit, and memory for the other: both are checked, and the marks go
    env.quality.max_triples = 100
    quality2.validate_pending(cfg, st, tt, env, force=True)  # one that failed is not tried again without
    assert _marks(tt) == set()
    _until(server, {"ok": 5, "violation": 1})

    # a check that fails keeps the results of the one before: no mark
    fake.data[G3] += ROW.format("http://ex/failed2")
    fake.resize()
    with monkeypatch.context() as mp:
        _fails_for(mp, G3)
        ing.sync(env)
        ing.sync(env)
    assert st.datasets("prod")[G3]["qa_status"] == "failed" and _marks(tt) == set()

    # and back above the limit: marked before its severities go
    order = []
    put = TripleTrail.put_graph
    monkeypatch.setattr(TripleTrail, "put_graph",
                        lambda self, g, *a, **k: (order.append((g, _marks(tt))), put(self, g, *a, **k))[1])
    env.quality.max_triples = 5
    quality2.validate_pending(cfg, st, tt, env)
    assert [m for g, m in order if g == quality2.COMBINED] == [{G1, G2, G3}]
    del fake.data[G1], fake.data[G3]
    fake.resize()
    ing.sync(env)
    assert _marks(tt) == {G2}


@needs_tt
def test_a_new_dataset_is_marked_before_it_is_loaded(server, st, setup, monkeypatch, caplog):  # noqa: F811
    tt, make = setup
    fake, env, cfg, ing = make({G1: ROW.format("http://ex/a")})
    ing.sync(env)
    _until(server, {"ok": 1})
    marks = {}
    put = TripleTrail.put_graph
    monkeypatch.setattr(TripleTrail, "put_graph",
                        lambda self, g, *a, **k: (marks.setdefault(g, _marks(tt)), put(self, g, *a, **k))[1])
    fake.data[G2] = ROW.format("http://ex/b")
    fake.resize()
    with monkeypatch.context() as mp:
        mp.setattr(quality2, "validate_pending", lambda *a, **k: 0)  # its check has not started
        ing.sync(env)
        assert marks[G2] == {G2} == _marks(tt)
        _until(server, {"ok": 1, "unchecked": 1})
        # a changed dataset keeps the results of its check
        fake.data[G1] += ROW.format("http://ex/d")
        fake.resize()
        ing.sync(env)
        ing.sync(env)
        assert _marks(tt) == {G2}
        path = cfg.tmp_dir / "c.nt"
        path.write_text(ROW.format("http://ex/c"))
        ing.load_file(env, G3, path)
        assert marks[G3] == {G2, G3} == _marks(tt)
    # marking fails: the graph is loaded anyway, and the next refresh marks it
    st.set_dataset("prod", G3, status="removed")
    tt.update(f"DROP SILENT GRAPH <{G3}>")
    fake.data[G3] = ROW.format("http://ex/c")
    fake.resize()
    with monkeypatch.context() as mp:
        mp.setattr(quality2, "mark_unchecked", lambda *a: 1 / 0)
        mp.setattr(quality2, "validate_pending", lambda *a, **k: 0)
        ing.sync(env)
    assert st.datasets("prod")[G3]["status"] == "loaded" and "not checked failed" in caplog.text
    ing.sync(env)
    assert _marks(tt) == set()
    _until(server, {"ok": 4})


@needs_tt
def test_an_upgrade_checks_nothing_again(server, st, setup):  # noqa: F811
    """The setting of an instance from before the marks does not say which datasets the severities are of."""
    tt, make = setup
    _, env, _, ing = make({G1: ROW.format("http://ex/a"), G2: ROW.format("http://ex/b") + ROW.format("http://ex/c")},
                          max_triples=5)
    ing.sync(env)
    old = json.loads(st.setting("prod", quality2.ELEMENTS_KEY))
    assert old.pop("graphs") == [G1]
    st.set_setting("prod", quality2.ELEMENTS_KEY, json.dumps(old))
    st.set_setting("prod", ingest.SHAPES_KEY, "before")
    tt.update(f"DROP GRAPH <{quality2.UNCHECKED}>")
    marks = []
    put = TripleTrail.put_shapes
    try:
        TripleTrail.put_shapes = lambda self, *a, **k: (marks.append(_marks(tt)), put(self, *a, **k))[1]
        res = ing.sync(env)
    finally:
        TripleTrail.put_shapes = put
    assert (res["shapes"], res["validated"]) == (True, 0)
    assert marks == [{G2}]  # there when the facet comes
    assert json.loads(st.setting("prod", quality2.ELEMENTS_KEY))["graphs"] == [G1]


@needs_tt
def test_without_quality_checks_nothing_is_marked(server, setup):  # noqa: F811
    tt, make = setup
    _, env, _, ing = make({G1: ROW.format("http://ex/a")}, enabled=False)
    ing.sync(env)
    assert _marks(tt) == set() and _facet(server) is None


@needs_tt
@pytest.mark.parametrize("own", [True, False], ids=["of the environment", "of every environment"])
def test_a_changed_size_limit_concerns_only_the_datasets_it_passes(server, st, setup, monkeypatch, own):  # noqa: F811
    """rinf-atlas#451: without new data or shapes, and without force."""
    tt, make = setup
    sizes = {G1: 1, G2: 3, G3: 2}  # tracks
    _, env, cfg, ing = make({g: "".join(ROW.format(f"http://ex/{g[-1]}{i}") for i in range(n)) + FOUND.format(f"http://ex/{g[-1]}0")
                             for g, n in sizes.items()}, max_triples=1)
    if not own:
        env.quality = None
    q = env.quality or cfg.quality
    checked = []
    one = quality2.validate_one
    monkeypatch.setattr(quality2, "validate_one", lambda *a: (checked.append(a[5]["graph"]), one(*a))[1])

    def cycle(limit):
        q.max_triples = limit
        checked.clear()
        n = ing.sync(env)["validated"]
        assert n == len(checked)
        return set(checked), {g: r["qa_status"] for g, r in st.datasets("prod").items() if g in sizes}

    ing.sync(env)
    n = {g: st.datasets("prod")[g]["triples"] for g in sizes}
    assert n[G1] < n[G3] < n[G2]
    assert cycle(1) == (set(), dict.fromkeys(sizes, "skipped"))
    # higher: the one within it now, also when it is exactly as large
    assert cycle(n[G1]) == ({G1}, {G1: "violations", G2: "skipped", G3: "skipped"})
    assert cycle(n[G2] - 1) == ({G3}, {G1: "violations", G2: "skipped", G3: "violations"})
    assert _marks(tt) == {G2}
    # one that fails is not tried again, also not after another change of the limit
    with monkeypatch.context() as mp:
        _fails_for(mp, G2)
        failed = {G1: "violations", G2: "failed", G3: "violations"}
        assert cycle(n[G2]) == ({G2}, failed)
        assert cycle(n[G2]) == (set(), failed)
        assert cycle(n[G2] + 1) == (set(), failed)
    # lower: no counts, report or severities any more, for the failed one too
    assert cycle(n[G1]) == ({G2, G3}, {G1: "violations", G2: "skipped", G3: "skipped"})
    rec = st.datasets("prod")[G3]
    assert (rec["qa_violations"], rec["qa_warnings"], rec["qa_infos"]) == (None, None, None)
    assert f"limit {n[G1]}" in rec["qa_note"]
    assert not list(tt.select_csv(f"SELECT ?s WHERE {{ GRAPH <{quality2.report_graph(G3)}> {{ ?s ?p ?o }} }} LIMIT 1"))
    assert _marks(tt) == {G2, G3}
    _until(server, {"unchecked": 5, "violation": 1})
    assert cycle(n[G1]) == (set(), {G1: "violations", G2: "skipped", G3: "skipped"})
