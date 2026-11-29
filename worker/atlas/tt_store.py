"""Keep a TripleTrail server in step with the mirror (docs/tripletrail-migration.md: for comparing while 2.0 is built).

When `ATLAS_TRIPLETRAIL_URL` is set, every environment has a dataset of the same name on that
TripleTrail server (`tripletrail serve --dataset prod --dataset uat --union-default-graph '*'`),
with one named graph per graph of the mirror, under the same IRI. PostGIS stays what the atlas
serves from. TripleTrail gets a copy that its own map, facets, search and OGC API answer from,
so the two can be compared on the same data before the UI moves over.

`reconcile` runs at the end of each sync and reindex, and from `atlas tripletrail-sync`. It
compares what the mirror holds (the `dataset` rows that are loaded, with their fingerprints)
with what was last written to TripleTrail (`{mirror_dir}/{env}.tripletrail.json`):
- a graph that is new or whose fingerprint changed is dumped from the mirror and written with
  one Graph Store Protocol `PUT`;
- a graph that is gone is `DELETE`d;
- after a shape change, the facet shapes are installed as the dataset's own shape set
  (`tripletrail shapes import-atlas`, with TripleTrail's generated layers hidden from the map).

The state file is written after each step that succeeded. A failure is logged and is retried
on the next cycle. It never fails the sync. The file names the server it describes: with another
`ATLAS_TRIPLETRAIL_URL` everything is copied again. A server whose data was removed (a new
volume) cannot be told from one that is in step: `atlas tripletrail-sync --force` forgets the
state and copies everything again.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
import pyoxigraph as ox

log = logging.getLogger(__name__)

# Hides TripleTrail's generated shapes (NetPointReference, Point, ...) from its map, so the map
# has the atlas's classes only; the OGC API and describe pages still have them.
HIDE_GENERATED = """@prefix tts: <http://w3id.org/tripletrail/shapes#> .
<https://rinf-atlas.matdata.eu/ns#ShapeSet> a tts:ShapeSet ; tts:hidesGenerated tts:Reader-Map .
"""
SET_FILE = "_atlas-set.ttl"


class TripleTrail:
    """The Graph Store Protocol and shapes API of one TripleTrail dataset."""

    def __init__(self, base_url: str, dataset: str, client: httpx.Client | None = None,
                 token: str | None = None):
        self.base = base_url.rstrip("/")
        self.dataset = dataset
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = client or httpx.Client(timeout=httpx.Timeout(30, read=3600, write=3600), headers=headers)

    def ready(self) -> bool:
        try:
            r = self.http.get(f"{self.base}/$/ready")
            return r.status_code == 200 and self.dataset in (r.json().get("datasets") or {})
        except (httpx.HTTPError, ValueError):
            return False

    def put_graph(self, graph: str, ntriples: Path, content_type: str = "application/n-triples") -> None:
        def chunks():
            with ntriples.open("rb") as f:
                while block := f.read(1 << 20):
                    yield block
        r = self.http.put(f"{self.base}/{self.dataset}/data", params={"graph": graph}, content=chunks(),
                          headers={"Content-Type": content_type})
        r.raise_for_status()

    def get_graph(self, graph: str, dest: Path) -> int:
        """One named graph as N-Triples into `dest`. Returns the bytes written."""
        n = 0
        with self.http.stream("GET", f"{self.base}/{self.dataset}/data", params={"graph": graph},
                              headers={"Accept": "application/n-triples"}) as r:
            r.raise_for_status()
            with dest.open("wb") as f:
                for block in r.iter_bytes(1 << 20):
                    f.write(block)
                    n += len(block)
        return n

    def delete_graph(self, graph: str) -> None:
        r = self.http.delete(f"{self.base}/{self.dataset}/data", params={"graph": graph})
        if r.status_code != 404:  # already gone is fine
            r.raise_for_status()

    def select(self, query: str) -> list[dict]:
        """A SPARQL SELECT on the dataset: the JSON result bindings."""
        r = self.http.post(f"{self.base}/{self.dataset}/query", content=query.encode(),
                           headers={"Content-Type": "application/sparql-query",
                                    "Accept": "application/sparql-results+json"})
        r.raise_for_status()
        return r.json()["results"]["bindings"]

    def update(self, update: str) -> None:
        """A SPARQL update on the dataset."""
        r = self.http.post(f"{self.base}/{self.dataset}/update", content=update.encode(),
                           headers={"Content-Type": "application/sparql-update"})
        r.raise_for_status()

    def put_shapes(self, files: dict[str, str], source: dict | None = None) -> None:
        """The dataset's own shape set, as its next version (checked as one set)."""
        r = self.http.put(f"{self.base}/$/datasets/{self.dataset}/shapes/files",
                          json={"files": files, "source": source or {}})
        r.raise_for_status()


def atlas_pack(shapes_dir: Path, tripletrail_bin: str) -> dict[str, str]:
    """The facet shapes in TripleTrail's terms: `tripletrail shapes import-atlas`, plus the set file."""
    with tempfile.TemporaryDirectory(prefix="atlas-pack-") as tmp:
        out = Path(tmp) / "pack"
        p = subprocess.run([tripletrail_bin, "shapes", "import-atlas", str(shapes_dir), "--out", str(out)],
                           capture_output=True, text=True, timeout=300)
        if p.returncode != 0:
            raise RuntimeError(f"tripletrail shapes import-atlas failed: {p.stderr.strip()[:2000]}")
        for line in p.stderr.splitlines():
            if line.startswith("left out"):
                log.info("tripletrail import-atlas %s", line)
        files = {f.name: f.read_text(encoding="utf-8") for f in sorted(out.glob("*.ttl"))}
    if "_set.ttl" not in files:  # TripleTrail 0.3.0 and later write it themselves
        files[SET_FILE] = HIDE_GENERATED
    return files


def _load_state(path: Path, server: str) -> dict:
    """What was last written to `server`; nothing when the file is about another server."""
    empty = {"server": server, "graphs": {}, "shapes": None}
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        return empty
    if not isinstance(state, dict) or state.get("server", server) != server:
        return empty
    return {"server": server, "graphs": dict(state.get("graphs") or {}), "shapes": state.get("shapes")}


def forget(mirror_dir: Path, env: str) -> None:
    """Forget what was written to TripleTrail, so the next `reconcile` copies everything again."""
    state_path(mirror_dir, env).unlink(missing_ok=True)


def _save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    tmp.replace(path)


def state_path(mirror_dir: Path, env: str) -> Path:
    return mirror_dir / f"{env}.tripletrail.json"


def dump_graph(store: ox.Store, graph: str, out: Path) -> None:
    with out.open("wb") as f:
        store.dump(f, ox.RdfFormat.N_TRIPLES, from_graph=ox.NamedNode(graph))


def reconcile(cfg, conn, store: ox.Store, env, shapes, tt: TripleTrail | None = None,
              should_stop=lambda: False) -> dict:
    """Bring the environment's TripleTrail dataset in step with the mirror. Returns counts."""
    tt = tt or TripleTrail(cfg.tripletrail_url, env.key, token=cfg.tripletrail_token or None)
    done = {"put": 0, "deleted": 0, "shapes": False, "failed": 0}
    if not tt.ready():
        log.warning("%s TripleTrail at %s is not ready (dataset %s); trying again next cycle",
                    env.key, tt.base, env.key)
        return done
    path = state_path(cfg.mirror_dir, env.key)
    state = _load_state(path, f"{tt.base}/{tt.dataset}")
    with conn.cursor() as cur:
        cur.execute("SELECT graph_iri, coalesce(fingerprint, '') FROM dataset WHERE env=%s AND status='loaded'",
                    (env.key,))
        want = {g: fp for g, fp in cur.fetchall() if store.contains_named_graph(ox.NamedNode(g))}
    conn.rollback()  # no open transaction on the index while the graphs are copied (can take hours)

    for g in sorted(set(state["graphs"]) - set(want)):
        try:
            tt.delete_graph(g)
            state["graphs"].pop(g, None)
            _save_state(path, state)
            done["deleted"] += 1
            log.info("%s TripleTrail: removed %s", env.key, g)
        except httpx.HTTPError as e:
            done["failed"] += 1
            log.warning("%s TripleTrail: removing %s failed: %s", env.key, g, e)

    cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
    for g, fp in sorted(want.items()):
        if should_stop():
            break
        if state["graphs"].get(g) == fp:
            continue
        tmp = cfg.tmp_dir / f"{env.key}-tt-{abs(hash(g))}.nt"
        try:
            t0 = time.time()
            dump_graph(store, g, tmp)
            tt.put_graph(g, tmp)
            state["graphs"][g] = fp
            _save_state(path, state)
            done["put"] += 1
            log.info("%s TripleTrail: wrote %s (%.1f MB) in %.1fs", env.key, g, tmp.stat().st_size / 1e6,
                     time.time() - t0)
        except (httpx.HTTPError, OSError) as e:
            done["failed"] += 1
            log.warning("%s TripleTrail: writing %s failed: %s", env.key, g, e)
        finally:
            tmp.unlink(missing_ok=True)

    digest = shapes.digest()
    if state.get("shapes") != digest:
        binary = shutil.which(cfg.quality.tripletrail_bin) or cfg.quality.tripletrail_bin
        try:
            tt.put_shapes(atlas_pack(cfg.shapes_dir, binary),
                          {"name": "rinf-atlas shapes", "digest": digest})
            state["shapes"] = digest
            _save_state(path, state)
            done["shapes"] = True
            log.info("%s TripleTrail: installed the facet shapes (%s)", env.key, digest[:12])
        except (httpx.HTTPError, OSError, RuntimeError, subprocess.SubprocessError) as e:
            done["failed"] += 1
            log.warning("%s TripleTrail: installing the shapes failed: %s", env.key, e)
    return done
