"""Copying the mirror to TripleTrail (atlas.tt_store), against a fake TripleTrail server."""
import json
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pyoxigraph as ox
from atlas import tt_store

G1 = "http://data.europa.eu/949/graph/0082"
G2 = "http://data.europa.eu/949/graph/0088"
GONE = "http://data.europa.eu/949/graph/0084"


class FakeServer:
    def __init__(self, ready=True, fail_put=()):
        self.ready, self.fail_put = ready, set(fail_put)
        self.graphs: dict[str, bytes] = {}
        self.deleted: list[str] = []
        self.shapes = None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path, g = req.url.path, req.url.params.get("graph")
        if path == "/$/ready":
            return httpx.Response(200, json={"ready": True, "datasets": {"prod": {}} if self.ready else {}})
        if path == "/prod/data" and req.method == "PUT":
            if g in self.fail_put:
                return httpx.Response(500)
            self.graphs[g] = req.read()
            return httpx.Response(201)
        if path == "/prod/data" and req.method == "DELETE":
            self.deleted.append(g)
            return httpx.Response(204) if self.graphs.pop(g, None) is not None else httpx.Response(404)
        if path == "/$/datasets/prod/shapes/files" and req.method == "PUT":
            self.shapes = json.loads(req.read())
            return httpx.Response(200, json={"version": 1})
        return httpx.Response(404)


class Cur:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        assert "status='loaded'" in sql and params == ("prod",)

    def fetchall(self):
        return self.rows


class Conn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        return Cur(self.rows)

    def rollback(self):
        pass


@dataclass
class Q:
    tripletrail_bin: str = "tripletrail"


@dataclass
class Cfg:
    mirror_dir: Path
    tmp_dir: Path
    shapes_dir: Path = Path("shapes")
    tripletrail_url: str = "http://tt"
    tripletrail_token: str = ""
    quality: Q = field(default_factory=Q)


@dataclass
class Env:
    key: str = "prod"


class Shapes:
    def __init__(self, digest="d1"):
        self._d = digest

    def digest(self):
        return self._d


def _store():
    s = ox.Store()
    for g, n in ((G1, 2), (G2, 3)):
        for i in range(n):
            s.add(ox.Quad(ox.NamedNode(f"http://ex/{i}"), ox.NamedNode("http://ex/p"), ox.Literal(str(i)), ox.NamedNode(g)))
    return s


def _run(tmp_path, server, rows, shapes=None, monkeypatch=None):
    tt = tt_store.TripleTrail("http://tt", "prod", client=httpx.Client(transport=httpx.MockTransport(server)))
    cfg = Cfg(mirror_dir=tmp_path, tmp_dir=tmp_path / "tmp")
    return tt_store.reconcile(cfg, Conn(rows), _store(), Env(), shapes or Shapes(), tt=tt), cfg


def test_writes_new_graphs_shapes_and_keeps_state(tmp_path, monkeypatch):
    monkeypatch.setattr(tt_store, "atlas_pack", lambda d, b: {"op.ttl": "x"} | {tt_store.SET_FILE: tt_store.HIDE_GENERATED})
    server = FakeServer()
    done, cfg = _run(tmp_path, server, [(G1, "a"), (G2, "b"), ("http://not/in/mirror", "c")])
    assert done == {"put": 2, "deleted": 0, "shapes": True, "failed": 0}
    assert server.graphs[G1].count(b"\n") == 2 and server.graphs[G2].count(b"\n") == 3
    assert "hidesGenerated" in server.shapes["files"][tt_store.SET_FILE]
    state = json.loads(tt_store.state_path(cfg.mirror_dir, "prod").read_text())
    assert state == {"server": "http://tt/prod", "graphs": {G1: "a", G2: "b"}, "shapes": "d1"}
    assert not list((tmp_path / "tmp").iterdir())  # dumps are removed

    # Unchanged: nothing is written again.
    server.graphs.clear()
    done, _ = _run(tmp_path, server, [(G1, "a"), (G2, "b")])
    assert done == {"put": 0, "deleted": 0, "shapes": False, "failed": 0} and not server.graphs

    # A changed fingerprint and a removed graph.
    done, _ = _run(tmp_path, server, [(G1, "a2")])
    assert done["put"] == 1 and done["deleted"] == 1 and list(server.graphs) == [G1] and server.deleted == [G2]


def test_failures_are_retried_next_time(tmp_path, monkeypatch):
    monkeypatch.setattr(tt_store, "atlas_pack", lambda d, b: {})
    server = FakeServer(fail_put={G2})
    done, cfg = _run(tmp_path, server, [(G1, "a"), (G2, "b")])
    assert done["put"] == 1 and done["failed"] == 1
    state = json.loads(tt_store.state_path(cfg.mirror_dir, "prod").read_text())
    assert G2 not in state["graphs"]
    server.fail_put.clear()
    done, _ = _run(tmp_path, server, [(G1, "a"), (G2, "b")])
    assert done["put"] == 1 and G2 in server.graphs


def test_server_not_ready_does_nothing(tmp_path):
    server = FakeServer(ready=False)
    done, cfg = _run(tmp_path, server, [(G1, "a")])
    assert done == {"put": 0, "deleted": 0, "shapes": False, "failed": 0}
    assert not tt_store.state_path(cfg.mirror_dir, "prod").exists()


def test_state_survives_a_removed_graph_already_gone(tmp_path, monkeypatch):
    monkeypatch.setattr(tt_store, "atlas_pack", lambda d, b: {})
    tt_store.state_path(tmp_path, "prod").write_text(json.dumps({"graphs": {GONE: "x"}, "shapes": "d1"}))
    server = FakeServer()
    done, _ = _run(tmp_path, server, [])
    assert done["deleted"] == 1 and server.deleted == [GONE]


def test_another_server_or_forgotten_state_gets_everything_again(tmp_path, monkeypatch):
    monkeypatch.setattr(tt_store, "atlas_pack", lambda d, b: {})
    rows = [(G1, "a"), (G2, "b")]
    done, cfg = _run(tmp_path, FakeServer(), rows)
    assert done["put"] == 2
    # the same state file, another server: nothing there yet
    other = FakeServer()
    tt = tt_store.TripleTrail("http://tt2", "prod", client=httpx.Client(transport=httpx.MockTransport(other)))
    done = tt_store.reconcile(cfg, Conn(rows), _store(), Env(), Shapes(), tt=tt)
    assert done["put"] == 2 and done["shapes"] and set(other.graphs) == {G1, G2}
    # a state file from before the server was recorded is taken as this server's
    path = tt_store.state_path(tmp_path, "prod")
    path.write_text(json.dumps({"graphs": {G1: "a", G2: "b"}, "shapes": "d1"}))
    assert _run(tmp_path, FakeServer(), rows)[0]["put"] == 0
    # --force
    tt_store.forget(tmp_path, "prod")
    fresh = FakeServer()
    assert _run(tmp_path, fresh, rows)[0]["put"] == 2 and set(fresh.graphs) == {G1, G2}
