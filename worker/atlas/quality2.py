"""RINF Atlas 2.0 data quality: validate the provider graphs in TripleTrail against ERA's SHACL shapes.

The checks are 1.x's (`tt_shacl.validate_graph` with `tripletrail validate`, the same limits,
rules left out and report). What changes is where things are:

- the graphs come from TripleTrail (Graph Store `GET`), into a scratch store that the pass
  removes when it ends: the vocabularies and ERA's shapes once, then one provider graph at a
  time;
- each report is written back to the environment's dataset as the named graph
  `urn:atlas:quality:{graph}` (Turtle, a standard `sh:ValidationReport`), for download;
- the results about features (`sh:focusNode`, `sh:resultSeverity`) of every report are copied
  into one graph, `urn:atlas:quality`, which the facet shapes name with `tts:qualityReport`:
  TripleTrail's map then has a `quality` facet on every class (violation, warning, info, ok).
  (TripleTrail reads one report graph only, tripletrail#562);
- shacl-report's HTML viewer of a report (when the report has at most `html_max_results` results
  and the `shacl-report` command is installed, as in the worker image) is a gzipped file in
  `report_dir` (a volume the api reads), named after the graph;
- the results per rule, counted over all results (the report keeps at most
  `max_results_per_constraint` per rule), are `summary_path` beside the viewer, for the api;
- the outcome is on the graph's `dcat:Dataset` record in `atlas`: `qa_status` (conforms,
  violations, warnings, info, skipped, failed), counts, note, the run fingerprint and when.

A graph is validated again when its data changed (its `fingerprint` differs from the one it was
validated at) or when the run fingerprint (shapes, rules left out, vocabularies, validator) did.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import tripletrail as ox

from . import era_shapes, mirror, shacl, tt_shacl
from .config import Env, Quality, Settings
from .era_shapes import ShapesError
from .quality import (
    REPORT_BASE,
    build_html,
    report_meta,
    run_fingerprint,
    shapes_fingerprint,
    shapes_turtle,
    summary,
    too_large_note,
)
from .state import State, now
from .tt_store import TripleTrail

log = logging.getLogger(__name__)

REPORT_PREFIX = "urn:atlas:quality:"
COMBINED = "urn:atlas:quality"
SH = "http://www.w3.org/ns/shacl#"
SEVERITY = {3: "violations", 2: "warnings", 1: "info"}


def report_graph(graph: str) -> str:
    return REPORT_PREFIX + graph


def vocab_fingerprint(state: State, env: Env, shapes_graph: str) -> str:
    ds = state.datasets(env.key)
    return "\n".join(sorted(f"{g} {ds[g]['fingerprint']}" for g in env.vocab_graphs
                            if g in ds and ds[g]["status"] == "loaded" and g != shapes_graph))


def _status(run: shacl.Run) -> str:
    for sev in (3, 2, 1):
        if run.totals.get(sev):
            return SEVERITY[sev]
    return "conforms"


def _load(tt: TripleTrail, store: ox.Store, graph: str, scratch: Path) -> None:
    f = scratch / f"get-{hashlib.sha1(graph.encode()).hexdigest()[:12]}.nt"
    try:
        tt.get_graph(graph, f)
        mirror.replace_graph(store, graph, f)
    finally:
        f.unlink(missing_ok=True)


def refresh_combined(tt: TripleTrail) -> None:
    """`urn:atlas:quality`: the results about features of every report graph, for the map's facet."""
    tt.update(f"""DROP SILENT GRAPH <{COMBINED}> ;
INSERT {{ GRAPH <{COMBINED}> {{ ?r <{SH}focusNode> ?f ; <{SH}resultSeverity> ?s }} }}
WHERE {{ GRAPH ?g {{ ?r <{SH}focusNode> ?f ; <{SH}resultSeverity> ?s }}
        FILTER(STRSTARTS(STR(?g), "{REPORT_PREFIX}")) }}""")


def pending(state: State, env: Env, fp: str, force: bool = False) -> list[dict]:
    """The loaded provider graphs whose last check is not of their current data with `fp`."""
    out = []
    for r in state.datasets(env.key).values():
        if r["kind"] != "provider" or r["status"] != "loaded":
            continue
        if force or r["qa_fingerprint"] != fp or r["qa_data"] != r["fingerprint"]:
            out.append(r)
    return sorted(out, key=lambda r: r["graph"])


def validate_pending(cfg: Settings, state: State, tt: TripleTrail, env: Env, force: bool = False,
                     should_stop=lambda: False) -> int:
    """Validate what is pending in one environment. Returns how many graphs were checked."""
    q = env.quality or cfg.quality
    if not q.enabled:
        return 0
    exe = _validator(q)
    cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=f"quality-{env.key}-", dir=cfg.tmp_dir))
    done, store = 0, None
    try:
        store = ox.Store(str(scratch / "store"))
        loaded = state.datasets(env.key)
        if not q.shapes_tag:
            if loaded.get(q.shapes_graph, {}).get("status") != "loaded":
                log.info("%s ERA's shapes graph is not loaded yet: nothing validated", env.key)
                return 0
            _load(tt, store, q.shapes_graph, scratch)
        try:
            src = era_shapes.resolve(cfg, q, store)
        except ShapesError as e:
            log.error("%s shapes: %s", env.key, e)
            return 0
        if src is None:
            return 0
        shapes_fp = era_shapes.tag_fingerprint(cfg, q, q.shapes_tag) if q.shapes_tag else shapes_fingerprint(store, src.graph)
        fp = run_fingerprint(q, shapes_fp, vocab_fingerprint(state, env, src.graph))
        todo = pending(state, env, fp, force)
        if not todo:
            return 0
        for v in env.vocab_graphs:
            if v != src.graph and loaded.get(v, {}).get("status") == "loaded":
                _load(tt, store, v, scratch)
        for rec in todo:
            if should_stop():
                break
            validate_one(cfg, state, tt, env, store, rec, src, fp, exe, scratch)
            done += 1
        if done:
            refresh_combined(tt)
        return done
    finally:
        store = None  # closes the scratch store before its folder goes
        shutil.rmtree(scratch, ignore_errors=True)


def _validator(q: Quality) -> str:
    """The command that validates."""
    exe = tt_shacl.binary(q.tripletrail_bin)
    if not exe:
        raise ShapesError(f"{q.tripletrail_bin!r} is not installed: 2.0 validates with TripleTrail")
    return exe


def validate_one(cfg: Settings, state: State, tt: TripleTrail, env: Env, store: ox.Store, rec: dict,
                 src: era_shapes.Source, fp: str, exe: str, scratch: Path) -> str:
    """Validate one provider graph and store its report and outcome. Returns the qa status."""
    q = env.quality or cfg.quality
    graph = rec["graph"]
    outcome = {"qa_fingerprint": fp, "qa_data": rec["fingerprint"], "qa_at": now(), "qa_shapes": src.label}
    triples = rec["triples"] or 0
    if triples > q.max_triples:
        tt.delete_graph(report_graph(graph))
        write_html(cfg, env.key, graph, None)
        state.set_dataset(env.key, graph, qa_status="skipped", qa_note=too_large_note(triples, q.max_triples),
                          qa_violations=None, qa_warnings=None, qa_infos=None, **outcome)
        return "skipped"
    limits = shacl.Limits(deadline=time.time() + q.time_budget_minutes * 60,
                          max_per_constraint=q.max_results_per_constraint, max_total=q.max_results_per_graph,
                          exclude=q.exclude_shapes)
    work = scratch / "run"
    # The graph goes into a store of its own that is thrown away afterwards: deleting it from the
    # shared scratch store took one transaction per triple (183 s for 1.6M triples, and a disk sync
    # each on the server, so hours), many times the validation itself.
    graph_dir = scratch / "graph"
    gstore = None
    try:
        gstore = ox.Store(str(graph_dir))
        _load(tt, gstore, graph, scratch)
        log.info("%s validating %s (%s triples) against %s", env.key, graph, f"{triples:,}", src.label)
        run = tt_shacl.validate_graph(store, graph, src.graph, env.vocab_graphs, limits, str(work), exe,
                                      data_store=gstore)
        created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        code = graph.rstrip("/").rsplit("/", 1)[-1]
        about = (f"RINF Atlas validation of {graph} ({env.key}) against {src.label}"
                 f"{f', version {src.version}' if src.version else ''}: {src.url or src.graph}\n"
                 f"Open it with shacl-report (https://github.com/Matdata-eu/shacl-report) together with the shapes.")
        turtle = shacl.report_turtle(run, report_iri=f"{REPORT_BASE}{env.key}/{code}", created=created,
                                     about=about, meta=report_meta(src))
        report = scratch / "report.ttl"
        report.write_text(turtle, encoding="utf-8")
        tt.put_graph(report_graph(graph), report, content_type="text/turtle")
        report.unlink(missing_ok=True)
        html = None
        if q.html_max_results and run.kept() <= q.html_max_results:
            html = build_html(cfg, env, turtle.encode(), shapes_turtle(store, src.graph, src))
        write_html(cfg, env.key, graph, html)
        write_summary(cfg, env.key, graph, summary(run))
    except Exception as e:  # never let validation break the sync
        log.exception("%s %s validation failed", env.key, graph)
        write_html(cfg, env.key, graph, None)
        state.set_dataset(env.key, graph, qa_status="failed", qa_note=str(e)[:2000], **outcome)
        return "failed"
    finally:
        gstore = None  # closes it before its folder goes
        shutil.rmtree(graph_dir, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)
    status = _status(run)
    state.set_dataset(env.key, graph, qa_status=status, qa_note=run.note() or None,
                      qa_violations=run.totals.get(3, 0), qa_warnings=run.totals.get(2, 0),
                      qa_infos=run.totals.get(1, 0), **outcome)
    log.info("%s %s: %s violations, %s warnings, %s info in %.0fs", env.key, graph, run.totals.get(3, 0),
             run.totals.get(2, 0), run.totals.get(1, 0), run.seconds)
    return status


def html_path(report_dir: Path, env: str, graph: str) -> Path:
    """Where the HTML viewer of a graph's report goes (api/app2/main.py reads it there)."""
    return report_dir / env / f"{hashlib.sha256(graph.encode()).hexdigest()[:32]}.html.gz"


def summary_path(report_dir: Path, env: str, graph: str) -> Path:
    """Where a graph's results per rule go (api/app2/main.py quality_summary reads them there)."""
    return report_dir / env / f"{hashlib.sha256(graph.encode()).hexdigest()[:32]}.summary.json"


def write_summary(cfg: Settings, env: str, graph: str, rows: list[dict] | None) -> None:
    """Keep (or, with None, remove) a graph's results per rule."""
    path = summary_path(cfg.report_dir, env, graph)
    if rows is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(rows), encoding="utf-8")
    tmp.replace(path)


def write_html(cfg: Settings, env: str, graph: str, html: bytes | None) -> None:
    """Keep (or, with None, remove) the HTML viewer of a graph's report, and with None its
    results per rule as well (the graph is skipped, failed or gone)."""
    path = html_path(cfg.report_dir, env, graph)
    if html is None:
        path.unlink(missing_ok=True)
        write_summary(cfg, env, graph, None)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(gzip.compress(html))
    tmp.replace(path)


def remove(tt: TripleTrail, graph: str, cfg: Settings | None = None, env: str | None = None) -> None:
    """A provider graph is gone: so is its report (the combined graph follows on the next refresh)."""
    tt.delete_graph(report_graph(graph))
    if cfg is not None and env:
        write_html(cfg, env, graph, None)
