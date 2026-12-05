"""RINF Atlas 2.0 ingest: ERA's named graphs straight into TripleTrail (docs/tripletrail-migration.md).

Each environment is the TripleTrail dataset of its key (`prod`, `uat`): one named graph per ERA
graph, under the same IRI, and the facet shapes as its shape set. There is no mirror and no
index: TripleTrail's map, facets, search and OGC API answer from the graphs themselves.

One sync of an environment:
1. the vocabulary graphs (ontology, SKOS, countries) and ERA's SHACL shapes graph: written again
   when their size changed;
2. the provider graphs: written again when their fingerprint (dataset id, publication date and
   triples) changed. A graph is downloaded to a file and written with one Graph Store `PUT`, so
   TripleTrail swaps it in one step;
3. graphs that are gone from ERA, or are now excluded by the config: `DELETE`d;
4. the facet shapes, when `tripletrail shapes import-atlas` gives files other than the ones installed.

What was written is kept in the `atlas` dataset (`atlas.state`): a `dcat:Dataset` per graph
with its fingerprint and status, an `atlas:IngestRun` per sync, and the digest of the shapes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from . import defs, era, quality2, shared_rules
from .config import Env, Settings
from .shapes import load_shapes
from .state import State, now
from .tt_store import TripleTrail, atlas_pack

log = logging.getLogger(__name__)

SHAPES_KEY = "facet-shapes"
DEFS_KEY = "defs"  # the compiled shapes for the api (atlas.defs)
QUALITY_SET_FILE = "_atlas-quality.ttl"
QUALITY_SET = f"""@prefix tts: <http://w3id.org/tripletrail/shapes#> .
<https://rinf-atlas.matdata.eu/ns#QualitySet> a tts:ShapeSet ; tts:qualityReport <{quality2.COMBINED}> .
"""


def fingerprint(pub: era.Published | None, size: int, previous: str | None = None) -> str:
    """dataset id|publication date|triples. Without explorer data (`previous` given: the explorer is down),
    keep the dataset part of the previous fingerprint so only a size change counts as a change."""
    if previous is not None:
        return f"{previous.rsplit('|', 1)[0]}|{size}" if previous.count("|") >= 2 else f"||{size}"
    return f"{pub.dataset_id if pub else ''}|{pub.published.isoformat() if pub and pub.published else ''}|{size}"


def shapes_digest(shapes_dir: Path, tripletrail_bin: str) -> str:
    """What the installed shape set is made from: the shape files and the TripleTrail version that converts them.
    (Not the converted files: `import-atlas` does not write them in the same order every time.)"""
    try:
        version = subprocess.run([tripletrail_bin, "--version"], capture_output=True, text=True,
                                 timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        version = ""
    files = {str(f.relative_to(shapes_dir)): f.read_text(encoding="utf-8")
             for f in sorted(shapes_dir.rglob("*.ttl"))}
    return hashlib.sha256(json.dumps([version, files], sort_keys=True).encode()).hexdigest()


class Ingest:
    """Syncs environments into their TripleTrail datasets, keeping track in `state`."""

    def __init__(self, cfg: Settings, state: State, client_for=None):
        self.cfg = cfg
        self.state = state
        self._client_for = client_for or (lambda env: TripleTrail(cfg.tripletrail_url, env.key,
                                                                   token=cfg.tripletrail_token or None))

    def tt(self, env: Env) -> TripleTrail:
        return self._client_for(env)

    def _write(self, tt: TripleTrail, env: Env, graph: str) -> int:
        """Download one graph from ERA and PUT it into the dataset. Returns the bytes written."""
        self.cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.cfg.tmp_dir / f"{env.key}-{uuid.uuid4().hex}.nt"
        try:
            t0 = time.time()
            n = era.download_graph(env, graph, tmp)
            t1 = time.time()
            tt.put_graph(graph, tmp)
            log.info("%s %s: downloaded %.1f MB in %.1fs, written in %.1fs", env.key, graph, n / 1e6,
                     t1 - t0, time.time() - t1)
            return n
        finally:
            tmp.unlink(missing_ok=True)

    def sync(self, env: Env, force: bool = False, should_stop=lambda: False) -> dict:
        """One poll of one environment. Returns the counts."""
        tt = self.tt(env)
        if not tt.ready():
            raise RuntimeError(f"TripleTrail at {tt.base} has no dataset {env.key!r} or is not ready")
        run = self.state.start_run(env.key)
        try:
            res = self._sync(tt, env, force, should_stop)
        except Exception as e:  # ERA's graph list, TripleTrail or the shapes failed: close the run anyway
            self.state.finish_run(run, 0, 0, 0, 1, f"failed: {e}"[:2000])
            raise
        msg = (f"new={res['new']} changed={res['changed']} removed={res['removed']} failed={res['failed']} "
               f"shapes={'installed' if res['shapes'] else 'same'} validated={res['validated']}")
        self.state.finish_run(run, res["new"], res["changed"], res["removed"], res["failed"], msg)
        log.info("%s sync done: %s", env.key, msg)
        return res

    def _sync(self, tt: TripleTrail, env: Env, force: bool, should_stop) -> dict:
        graphs = era.list_graphs(env)
        explorer_ok = True
        try:
            published = era.published_datasets(env)
        except Exception as e:  # explorer down: graph sizes alone still tell what changed
            log.warning("%s dataset explorer unavailable, comparing graph sizes only: %s", env.key, e)
            published, explorer_ok = {}, False
        known = self.state.datasets(env.key)
        new = changed = removed = failed = 0

        # 1. Vocabularies and ERA's SHACL shapes graph: labels and validation, no features.
        q = env.quality or self.cfg.quality
        vocab = env.vocab_graphs + ([q.shapes_graph] if q.enabled and q.shapes_graph not in env.vocab_graphs else [])
        for g in vocab:
            if should_stop():
                break
            if g not in graphs:
                log.warning("%s vocabulary graph %s not found", env.key, g)
                continue
            size = era.graph_size(env, g)
            fp = f"|{size}"
            old = known.get(g)
            if not force and old and old["fingerprint"] == fp and old["status"] == "loaded":
                continue
            try:
                self._write(tt, env, g)
                self.state.set_dataset(env.key, g, kind="vocab", title=g.rsplit("/", 1)[-1], fingerprint=fp,
                                       triples=size, status="loaded", error=None, ingested_at=now())
            except Exception as e:
                failed += 1
                log.exception("%s vocabulary %s failed", env.key, g)
                self.state.set_dataset(env.key, g, kind="vocab", status="failed", error=str(e)[:2000])

        # 2. Provider graphs.
        provider = [g for g in graphs if self.cfg.is_provider_graph(env, g)]
        for g in provider:
            if should_stop():
                break
            code = g.rstrip("/").rsplit("/", 1)[-1]
            pub = published.get(code)
            old = known.get(g)
            try:
                size = era.graph_size(env, g)
                fp = fingerprint(pub, size, (old["fingerprint"] or "") if old and not explorer_ok else None)
                meta = {"triples": size}
                if explorer_ok or not old:  # else keep the explorer metadata already there
                    meta.update(title=(pub.file_name if pub else None) or code, provider=pub.provider if pub else None,
                                country=pub.country if pub else None, modified=pub.published if pub else None,
                                dataset_id=pub.dataset_id if pub else None, file_name=pub.file_name if pub else None)
                if not force and old and old["fingerprint"] == fp and old["status"] == "loaded":
                    self.state.set_dataset(env.key, g, **meta)
                    continue
                self.state.set_dataset(env.key, g, kind="provider", status="loading", **meta)
                self._write(tt, env, g)
                self.state.set_dataset(env.key, g, fingerprint=fp, status="loaded", error=None, ingested_at=now())
                if old is None or old["status"] == "removed" or not old["fingerprint"]:
                    new += 1
                else:
                    changed += 1
            except Exception as e:
                failed += 1
                log.exception("%s %s failed", env.key, g)
                self.state.set_dataset(env.key, g, kind="provider", status="failed", error=str(e)[:2000])

        # 3. Graphs that disappeared (or are now excluded by the config).
        if not should_stop():
            for g, rec in known.items():
                if rec["kind"] == "provider" and g not in provider and rec["status"] != "removed":
                    try:
                        tt.delete_graph(g)
                        quality2.remove(tt, g, self.cfg, env.key)
                        self.state.set_dataset(env.key, g, status="removed", error=None)
                        removed += 1
                        log.info("%s %s removed", env.key, g)
                    except Exception as e:
                        failed += 1
                        log.warning("%s removing %s failed: %s", env.key, g, e)

        # 4. The facet shapes.
        shapes = self.install_shapes(env, tt)

        # 5. Data quality: new or changed graphs, and every graph again when the shapes changed.
        validated = 0
        if not should_stop():
            try:
                validated = quality2.validate_pending(self.cfg, self.state, tt, env, force=False,
                                                      should_stop=should_stop)
                if removed and not validated:
                    quality2.refresh_combined(tt)
            except Exception:
                log.exception("%s data quality pass failed", env.key)
        return {"new": new, "changed": changed, "removed": removed, "failed": failed, "shapes": shapes,
                "validated": validated}

    def load_file(self, env: Env, graph: str, path: Path, vocab: bool = False, validate: bool = True) -> dict:
        """Offline testing and the browser tests: one N-Triples file as `graph`, recorded like a synced
        graph, then the shapes and a data quality pass (as after a sync)."""
        tt = self.tt(env)
        if not tt.ready():
            raise RuntimeError(f"TripleTrail at {tt.base} has no dataset {env.key!r} or is not ready")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        triples = sum(1 for line in path.open(encoding="utf-8") if line.strip() and not line.startswith("#"))
        tt.put_graph(graph, path)
        title = path.name if vocab else graph.rstrip("/").rsplit("/", 1)[-1]
        self.state.set_dataset(env.key, graph, kind="vocab" if vocab else "provider", title=title,
                               fingerprint=f"file:{digest}|{triples}", triples=triples, status="loaded",
                               error=None, ingested_at=now())
        shapes = self.install_shapes(env, tt)
        validated = 0
        if validate and (env.quality or self.cfg.quality).enabled:
            validated = quality2.validate_pending(self.cfg, self.state, tt, env, force=False)
        log.info("%s %s: loaded %d triples from %s", env.key, graph, triples, path)
        return {"triples": triples, "shapes": shapes, "validated": validated}

    def shapes_dir(self) -> Path:
        """The facet shapes to install: shapes/, with compatibility.ttl generated from the
        vendored RINF Routing rules when ATLAS_SHARED_RULES is set (rinf-atlas#176)."""
        vendor = getattr(self.cfg, "shared_rules", None)
        if vendor is None:
            return self.cfg.shapes_dir
        self.cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
        return shared_rules.shapes_with_shared_rules(self.cfg.shapes_dir, vendor, self.cfg.tmp_dir)

    def install_shapes(self, env: Env, tt: TripleTrail | None = None, force: bool = False) -> bool:
        """Install the facet shapes as the dataset's shape set when they changed. True when installed."""
        tt = tt or self.tt(env)
        binary = shutil.which(self.cfg.quality.tripletrail_bin) or self.cfg.quality.tripletrail_bin
        quality = (env.quality or self.cfg.quality).enabled
        shapes_dir = self.shapes_dir()
        digest = shapes_digest(shapes_dir, binary) + ("+quality" if quality else "")
        if not force and self.state.setting(env.key, SHAPES_KEY) == digest:
            if self.state.setting(env.key, DEFS_KEY) is None:  # installed by a worker from before defs
                self.state.set_setting(env.key, DEFS_KEY, defs.dumps(load_shapes(shapes_dir), quality))
                log.info("%s published the compiled shapes for the api", env.key)
            return False
        files = atlas_pack(shapes_dir, binary)
        if quality:  # the map's data quality facet, from the validation reports (atlas.quality2)
            files[QUALITY_SET_FILE] = QUALITY_SET
        compiled = defs.dumps(load_shapes(shapes_dir), quality)  # fails on invalid shapes, before installing
        tt.put_shapes(files, {"name": "rinf-atlas shapes", "digest": digest})
        self.state.set_setting(env.key, DEFS_KEY, compiled)
        self.state.set_setting(env.key, SHAPES_KEY, digest)
        log.info("%s installed the facet shapes (%d files, %s)", env.key, len(files), digest[:12])
        return True
