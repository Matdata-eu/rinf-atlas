"""Data quality under other versions of ERA's SHACL shapes (issue #262).

The main check (atlas.quality2) validates every provider graph against one set of shapes (ERA's
shapes graph by default) and feeds the map's data quality facet. This comparison pass validates
the same graphs against a few more versions, by default the newest patch of each of ERA's last
three minor versions (`quality.compare_tags: auto`, e.g. v3.2.2, v3.3.4 and v4.0.2), so the
Datasets window can show how a dataset fares under each of them.

Load on the server comes first:

- the results are files in `report_dir/{env}/versions/` (the volume the api reads): one
  `index.json` with the versions and the counts per graph and version, and per graph and
  version the report (gzipped Turtle), its rules and counts (`.summary.json`) and, when small
  enough, shacl-report's HTML viewer. Nothing is written to the environment's TripleTrail
  dataset, so this pass never clears TripleTrail's dataset profile (tripletrail#1539) nor
  changes what the map shows; it only reads graphs from TripleTrail;
- each graph is read once and checked against every version it is pending for;
- a pass stops starting graphs after `quality.compare_minutes_per_pass` and the next sync goes
  on from there, so new data never waits behind it;
- a version whose shapes say the same `owl:versionInfo` as the shapes the main check uses is not
  run again: the api shows the main results for it.

A graph is checked again for a version when its data or that version's run fingerprint
(shapes, rules left out, vocabularies, validator) changed, as for the main check.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import shutil
import tempfile
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import tripletrail as ox

from . import era_shapes, shacl, tt_shacl
from .config import Env, Quality, Settings
from .era_shapes import ShapesError
from .quality import (
    REPORT_BASE,
    build_html,
    report_meta,
    run_fingerprint,
    shapes_fingerprint,
    shapes_turtle,
    too_large_note,
)
from .quality2 import _engine, _load, _status, vocab_fingerprint
from .state import State

log = logging.getLogger(__name__)

INDEX = "index.json"


def root(cfg: Settings, env: str) -> Path:
    """Where an environment's comparison results go (api/app2/main.py reads them there)."""
    return cfg.report_dir / env / "versions"


def tag_dir(base: Path, tag: str) -> Path:
    return base / era_shapes._safe(tag)


def graph_key(graph: str) -> str:
    """The file name stem of a graph's results (the same hash as quality2.html_path)."""
    return hashlib.sha256(graph.encode()).hexdigest()[:32]


def load_index(base: Path) -> dict:
    try:
        idx = json.loads((base / INDEX).read_text())
    except (OSError, ValueError):
        idx = {}
    idx.setdefault("versions", [])
    idx.setdefault("datasets", {})
    return idx


def save_index(base: Path, idx: dict) -> None:
    base.mkdir(parents=True, exist_ok=True)
    idx["updated"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmp = base / (INDEX + ".part")
    tmp.write_text(json.dumps(idx, indent=1, sort_keys=True))
    tmp.replace(base / INDEX)


def _write(path: Path, data: bytes | None, gz: bool = True) -> None:
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(gzip.compress(data) if gz else data)
    tmp.replace(path)


def _remove_graph(base: Path, tag: str, graph: str) -> None:
    k = graph_key(graph)
    d = tag_dir(base, tag)
    for suffix in (".ttl.gz", ".html.gz", ".summary.json"):
        (d / f"{k}{suffix}").unlink(missing_ok=True)


def summary(run: shacl.Run) -> list[dict]:
    """Results per shape, constraint and severity, most severe and most frequent first, with a
    sample message (what /api/quality/summary answers for the main check)."""
    sample: dict[tuple[str, str, int], str] = {}
    for r in run.results:
        sample.setdefault((r.shape, r.component, r.severity), r.message or "")
    names = {3: "violation", 2: "warning", 1: "info"}
    rows = [{"shape": None if s.startswith("_:") else s, "component": c, "severity": names.get(sev, "info"),
             "count": n, "message": sample.get((s, c, sev)) or None}
            for (s, c, sev), n in run.counts.items() if n]
    rows.sort(key=lambda x: ({"violation": 0, "warning": 1, "info": 2}[x["severity"]], -x["count"], x["shape"] or ""))
    return rows


def _primary(cfg: Settings, q: Quality, store: ox.Store, tt, loaded: dict, scratch: Path):
    """The shapes the main check uses (to know which version not to run twice), or None."""
    if not q.shapes_tag:
        if loaded.get(q.shapes_graph, {}).get("status") != "loaded":
            return None
        _load(tt, store, q.shapes_graph, scratch)
    try:
        return era_shapes.resolve(cfg, q, store)
    except ShapesError as e:
        log.warning("main shapes: %s", e)
        return None


def compare_pending(cfg: Settings, state: State, tt, env: Env, force: bool = False,
                    should_stop=lambda: False, budget_minutes: float | None = None) -> int:
    """Validate what is pending against the comparison versions. Returns how many graphs were checked."""
    q = env.quality or cfg.quality
    base = root(cfg, env.key)
    if not q.enabled:
        return 0
    try:
        tags = era_shapes.compare_tags(q)
    except ShapesError as e:
        log.error("%s shapes versions to compare: %s", env.key, e)
        return 0
    if not tags:
        if base.exists():
            shutil.rmtree(base, ignore_errors=True)
        return 0
    _, exe = _engine(q)
    budget = q.compare_minutes_per_pass if budget_minutes is None else budget_minutes
    deadline = time.time() + budget * 60 if budget and budget > 0 else None
    cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=f"versions-{env.key}-", dir=cfg.tmp_dir))
    store = None
    done = 0
    try:
        store = ox.Store(str(scratch / "store"))
        loaded = state.datasets(env.key)
        main = _primary(cfg, q, store, tt, loaded, scratch)
        idx = load_index(base)
        versions, run_with = [], {}
        for tag in tags:
            qt = replace(q, shapes_tag=tag)
            try:
                src = era_shapes.resolve(cfg, qt, store)
            except ShapesError as e:
                log.error("%s shapes %s: %s", env.key, tag, e)
                versions.append({"tag": tag, "label": f"era-ontology {tag}", "error": str(e)[:500]})
                continue
            current = main is not None and (q.shapes_tag == tag or bool(main.version and main.version == src.version))
            fp = run_fingerprint(qt, shapes_fingerprint(store, src.graph), vocab_fingerprint(state, env, src.graph))
            versions.append({"tag": tag, "label": src.label, "version": src.version or era_shapes.version_of_tag(tag),
                             "url": src.url, "file": src.file, "current": current})
            if not current:
                run_with[tag] = (src, fp, qt)
        idx["versions"] = versions
        idx["current"] = {"label": main.label, "version": main.version} if main else None

        # Graphs and versions that are gone take their results with them.
        providers = {g: r for g, r in loaded.items() if r["kind"] == "provider" and r["status"] == "loaded"}
        for g in list(idx["datasets"]):
            if g not in providers:
                for t in idx["datasets"].pop(g):
                    _remove_graph(base, t, g)
                continue
            for t in [t for t in idx["datasets"][g] if t not in run_with]:
                idx["datasets"][g].pop(t)
                _remove_graph(base, t, g)
        keep = {era_shapes._safe(t) for t in run_with}
        if base.exists():
            for d in base.iterdir():
                if d.is_dir() and d.name not in keep:
                    shutil.rmtree(d, ignore_errors=True)
        save_index(base, idx)

        todo = []
        for g, rec in sorted(providers.items()):
            have = idx["datasets"].get(g, {})
            tg = [t for t, (_, fp, _) in run_with.items()
                  if force or have.get(t, {}).get("fingerprint") != fp or have.get(t, {}).get("data") != rec["fingerprint"]]
            if tg:
                todo.append((rec, tg))
        if not todo:
            return 0
        log.info("%s shapes versions: %d graph(s) to check against %s", env.key, len(todo), ", ".join(run_with))
        for v in env.vocab_graphs:
            if loaded.get(v, {}).get("status") == "loaded" and not store.contains_named_graph(ox.NamedNode(v)):
                _load(tt, store, v, scratch)
        for rec, tg in todo:
            if should_stop():
                break
            if done and deadline is not None and time.time() > deadline:  # at least one graph per pass
                log.info("%s shapes versions: time for this pass is up, %d graph(s) left for the next one",
                         env.key, len(todo) - done)
                break
            check_graph(cfg, tt, env, store, rec, [(t, *run_with[t]) for t in tg], exe, scratch, base, idx)
            save_index(base, idx)
            done += 1
        return done
    finally:
        store = None  # closes the scratch store before its folder goes
        shutil.rmtree(scratch, ignore_errors=True)


def check_graph(cfg: Settings, tt, env: Env, store: ox.Store, rec: dict, versions: list, exe: str,
                scratch: Path, base: Path, idx: dict) -> None:
    """Read one provider graph once and validate it against each of `versions` ((tag, src, fp, q))."""
    graph = rec["graph"]
    entry = idx["datasets"].setdefault(graph, {})
    triples = rec["triples"] or 0
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    q0 = versions[0][3]
    if triples > q0.max_triples:
        for tag, _, fp, q in versions:
            _remove_graph(base, tag, graph)
            entry[tag] = {"status": "skipped", "note": too_large_note(triples, q.max_triples), "fingerprint": fp,
                          "data": rec["fingerprint"], "at": now}
        return
    graph_dir = scratch / "graph"
    gstore = None
    try:
        gstore = ox.Store(str(graph_dir))
        _load(tt, gstore, graph, scratch)
        for tag, src, fp, q in versions:
            entry[tag] = _check(cfg, env, store, gstore, rec, tag, src, fp, q, exe, scratch, base)
    except Exception as e:  # reading the graph failed: every version of it failed
        log.exception("%s %s: comparison failed", env.key, graph)
        for tag, _, fp, _ in versions:
            if tag not in entry or entry[tag].get("data") != rec["fingerprint"] or entry[tag].get("fingerprint") != fp:
                entry[tag] = {"status": "failed", "note": str(e)[:2000], "fingerprint": fp,
                              "data": rec["fingerprint"], "at": now}
    finally:
        gstore = None
        shutil.rmtree(graph_dir, ignore_errors=True)


def _check(cfg: Settings, env: Env, store: ox.Store, gstore: ox.Store, rec: dict, tag: str,
           src: era_shapes.Source, fp: str, q: Quality, exe: str, scratch: Path, base: Path) -> dict:
    graph = rec["graph"]
    out = {"fingerprint": fp, "data": rec["fingerprint"], "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    k, d = graph_key(graph), tag_dir(base, tag)
    limits = shacl.Limits(deadline=time.time() + q.time_budget_minutes * 60,
                          max_per_constraint=q.max_results_per_constraint, max_total=q.max_results_per_graph,
                          exclude=q.exclude_shapes)
    work = scratch / "run"
    try:
        log.info("%s validating %s against %s (comparison)", env.key, graph, src.label)
        run = tt_shacl.validate_graph(store, graph, src.graph, env.vocab_graphs, limits, str(work), exe,
                                      data_store=gstore)
        created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        code = graph.rstrip("/").rsplit("/", 1)[-1]
        about = (f"RINF Atlas validation of {graph} ({env.key}) against {src.label}"
                 f"{f', version {src.version}' if src.version else ''}: {src.url or src.graph}\n"
                 f"A comparison with another version of ERA's shapes than the main check.\n"
                 f"Open it with shacl-report (https://github.com/Matdata-eu/shacl-report) together with the shapes.")
        turtle = shacl.report_turtle(run, report_iri=f"{REPORT_BASE}{env.key}/{era_shapes._safe(tag)}/{code}",
                                     created=created, about=about, meta=report_meta(src))
        _write(d / f"{k}.ttl.gz", turtle.encode())
        _write(d / f"{k}.summary.json", json.dumps(summary(run)).encode(), gz=False)
        html = None
        if q.html_max_results and run.kept() <= q.html_max_results:
            html = build_html(cfg, env, turtle.encode(), shapes_turtle(store, src.graph, src))
        _write(d / f"{k}.html.gz", html)
    except Exception as e:  # one version failing never stops the others
        log.exception("%s %s: validation against %s failed", env.key, graph, src.label)
        _remove_graph(base, tag, graph)
        return {**out, "status": "failed", "note": str(e)[:2000]}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    log.info("%s %s against %s: %s violations, %s warnings, %s info in %.0fs", env.key, graph, tag,
             run.totals.get(3, 0), run.totals.get(2, 0), run.totals.get(1, 0), run.seconds)
    return {**out, "status": _status(run), "note": run.note() or None, "violations": run.totals.get(3, 0),
            "warnings": run.totals.get(2, 0), "infos": run.totals.get(1, 0), "report": True, "html": html is not None}
