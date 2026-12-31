"""RINF Atlas 2.0 data quality: validate the provider graphs in TripleTrail against ERA's SHACL shapes.

The checks are 1.x's (`tt_shacl.validate_graph` with `tripletrail validate`, the same limits,
rules left out and report). What changes is where things are:

- the graphs come from TripleTrail (Graph Store `GET`), into a scratch store that the pass
  removes when it ends: the vocabularies and ERA's shapes once, then one provider graph at a
  time;
- each report is written back to the environment's dataset as the named graph
  `urn:atlas:quality:{graph}` (Turtle, a standard `sh:ValidationReport`), for download;
- one graph, `urn:atlas:quality`, has the worst severity of every element with a result, also of
  results that a report leaves out (planning/decisions/0009), and how many those are. The facet
  that the worker adds to every class shape reads it (`atlas.ingest.quality_facet`): `quality` is
  violation, warning, info, unchecked or ok. Each dataset's part is a file, `elements_path`, beside the
  viewer; the graph is all files together, written when every checked dataset has its file and
  something in them changed;
- another, `urn:atlas:quality-unchecked`, names the datasets whose severities are not in it, so that
  their elements are "Not checked" and not ok (`mark_unchecked`, planning/decisions/0010);
- shacl-report's HTML viewer of a report (when the report has at most `html_max_results` results
  and the `shacl-report` command is installed, as in the worker image) is a gzipped file in
  `report_dir` (a volume the api reads), named after the graph;
- the results per rule, counted over all results (the report keeps at most
  `max_results_per_constraint` per rule), are `summary_path` beside the viewer, for the api;
- the outcome is on the graph's `dcat:Dataset` record in `atlas`: `qa_status` (conforms,
  violations, warnings, info, skipped, failed), counts, note, the run fingerprint and when.

A graph is validated again when its data changed (its `fingerprint` differs from the one it was
validated at), when the run fingerprint (shapes, rules left out, vocabularies, validator) did, or
when its elements file is missing.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import shutil
import tempfile
import time
import uuid
from collections.abc import Iterator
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
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
ATLAS = "https://rinf-atlas.matdata.eu/ns#"
SEVERITY = {3: "violations", 2: "warnings", 1: "info"}
CHECKED = {"conforms", *SEVERITY.values()}
# setting of the environment: {"digest", "at", "graphs"} (JSON), see refresh_combined
ELEMENTS_KEY = "quality-elements"
UNCHECKED = "urn:atlas:quality-unchecked"
UNCHECKED_DATASET = ATLAS + "UncheckedDataset"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RESULTS_LEFT_OUT = ATLAS + "resultsLeftOut"
DATASET = ATLAS + "dataset"
# "Full describe" shows this graph too (planning/decisions/0008)
LABELS = {RESULTS_LEFT_OUT: "data quality results left out of the report", DATASET: "dataset"}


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


def refresh_combined(cfg: Settings, state: State, tt: TripleTrail, env: str) -> bool:
    """Write `urn:atlas:quality` again from the elements files of all datasets, when they changed.
    It stays as it is while a checked dataset has no file: the graph would call its elements ok.
    The setting `quality-elements` says when the graph last had every file (`at`): the elements of a
    dataset checked after that can still have an older severity. It also names the datasets whose files
    are in the graph (`graphs`); the others are marked as not checked, before their severities go and
    after they came. Returns whether it was written."""
    at = now().isoformat()  # before the files are read
    files, graphs = [], []
    for g, r in sorted(state.datasets(env).items()):
        if r["kind"] != "provider" or r["status"] == "removed":
            continue
        f = elements_path(cfg.report_dir, env, g)
        if not f.exists() and r["status"] == "loaded" and r["qa_status"] == "failed":
            _elements_of_report(cfg, tt, env, g)
        if f.exists():  # also when the last load or check failed: its data and report stay as well
            files.append(f)
            graphs.append(g)
        elif r["status"] == "loaded" and r["qa_status"] in CHECKED:
            log.info("%s %s has no elements file: %s stays as it is", env, g, COMBINED)
            mark_unchecked(state, tt, env)
            return False
    digest = hashlib.sha256()
    for f in files:
        digest.update(f.name.encode() + hashlib.sha256(f.read_bytes()).digest())
    last = json.loads(state.setting(env, ELEMENTS_KEY) or "{}")
    changed = last.get("digest") != digest.hexdigest()
    if changed:
        _write_marks(tt, _unchecked(state, env, set(graphs)), remove=False)
        cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp = cfg.tmp_dir / f"quality-elements-{uuid.uuid4().hex}.nt"
        try:
            with tmp.open("wb") as out:
                out.writelines(f'<{p}> <{RDFS_LABEL}> "{text}"@en .\n'.encode() for p, text in LABELS.items())
                for f in files:
                    with gzip.open(f) as part:
                        shutil.copyfileobj(part, out)
            tt.put_graph(COMBINED, tmp)
        finally:
            tmp.unlink(missing_ok=True)
        log.info("%s %s written from %d datasets", env, COMBINED, len(files))
    state.set_setting(env, ELEMENTS_KEY, json.dumps({"digest": digest.hexdigest(), "at": at, "graphs": graphs}))
    mark_unchecked(state, tt, env)
    return changed


def _unchecked(state: State, env: str, graphs: set[str] | None) -> set[str]:
    """The provider graphs whose severities are not in `urn:atlas:quality`, which has those of `graphs`
    (None: not known, on an instance from before the setting named them; then the records tell)."""
    return {g for g, r in state.datasets(env).items() if r["kind"] == "provider" and r["status"] != "removed"
            and (r["qa_status"] not in CHECKED if graphs is None else g not in graphs)}


def _write_marks(tt: TripleTrail, wanted: set[str], remove: bool = True) -> None:
    """Make `urn:atlas:quality-unchecked` name these datasets (without `remove`: these too). Only the
    difference is written: after any change TripleTrail reads the facet of every element again."""
    marked = {g for (g,) in tt.select_csv(f"SELECT ?g WHERE {{ GRAPH <{UNCHECKED}> {{ ?g a <{UNCHECKED_DATASET}> }} }}")}
    new, gone = wanted - marked, marked - wanted if remove else set()

    def triples(graphs: set[str]) -> str:
        return " ".join(f"<{g}> <{RDF_TYPE}> <{UNCHECKED_DATASET}> ." for g in sorted(graphs))
    parts = []
    if gone:
        parts.append(f"DELETE DATA {{ GRAPH <{UNCHECKED}> {{ {triples(gone)} }} }}")
    if new:  # "Full describe" shows the class by its label (planning/decisions/0008)
        label = f'<{UNCHECKED_DATASET}> <{RDFS_LABEL}> "dataset without a data quality check"@en .'
        parts.append(f"INSERT DATA {{ GRAPH <{UNCHECKED}> {{ {label} {triples(new)} }} }}")
    if parts:
        tt.update(" ;\n".join(parts))
        log.info("%s: %d datasets not checked (%d new, %d checked or gone)", UNCHECKED,
                 len(marked - gone | new), len(new), len(gone))


def mark_unchecked(state: State, tt: TripleTrail, env: str, loading: str | None = None) -> None:
    """Mark the provider graphs whose elements have no severity in `urn:atlas:quality` because nothing
    checked them, so that the facet doesn't call them ok (planning/decisions/0010). `loading`: a graph
    that is about to be written, and may have no record yet."""
    last = json.loads(state.setting(env, ELEMENTS_KEY) or "{}")
    graphs = set(last["graphs"]) if "graphs" in last else None
    wanted = _unchecked(state, env, graphs)
    if loading:
        rec = state.datasets(env).get(loading) or {}
        if loading not in graphs if graphs is not None else rec.get("qa_status") not in CHECKED:
            wanted.add(loading)
    _write_marks(tt, wanted)


def _elements_of_report(cfg: Settings, tt: TripleTrail, env: str, graph: str) -> None:
    """The elements file of a dataset whose check failed before one ever made it (the first pass after the
    upgrade to 2.6): from the stored report, so without the results that it leaves out. The check is not
    tried again until the data or the shapes change."""
    worst: dict[str, int] = {}
    for f, s in tt.select_csv(f"""SELECT ?f ?s WHERE {{ GRAPH <{report_graph(graph)}> {{
  ?r <{SH}focusNode> ?f ; <{SH}resultSeverity> ?s }} FILTER(isIRI(?f)) }}"""):
        worst[f"<{f}>"] = max(shacl.SEVERITY.get(s, shacl.VIOLATION), worst.get(f"<{f}>", 0))
    if worst:
        write_elements(cfg, env, graph, shacl.Run(graph=graph, worst=worst))


def limit_passed(status: str | None, triples: int | None, q: Quality) -> bool:
    """Whether `max_triples` changed to the other side of a dataset since its last check: it was left out
    and is within the limit now, or the other way round. Not part of the fingerprint, which would check
    every dataset again (rinf-atlas#451)."""
    return (status == "skipped") != ((triples or 0) > q.max_triples)


def pending(cfg: Settings, state: State, env: Env, fp: str, force: bool = False) -> list[dict]:
    """The loaded provider graphs whose last check is not of their current data with `fp`, is on the
    other side of the size limit, or did not leave the elements file."""
    q = env.quality or cfg.quality
    out = []
    for r in state.datasets(env.key).values():
        if r["kind"] != "provider" or r["status"] != "loaded":
            continue
        if (force or r["qa_fingerprint"] != fp or r["qa_data"] != r["fingerprint"]
                or limit_passed(r["qa_status"], r["triples"], q)
                or r["qa_status"] in CHECKED and not elements_path(cfg.report_dir, env.key, r["graph"]).exists()):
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
        todo = pending(cfg, state, env, fp, force)
        if not todo:
            refresh_combined(cfg, state, tt, env.key)  # a dataset is gone, or the last pass stopped halfway
            return 0
        for v in env.vocab_graphs:
            if v != src.graph and loaded.get(v, {}).get("status") == "loaded":
                _load(tt, store, v, scratch)
        for rec in todo:
            if should_stop():
                break
            validate_one(cfg, state, tt, env, store, rec, src, fp, exe, scratch)
            done += 1
        refresh_combined(cfg, state, tt, env.key)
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
        write_elements(cfg, env.key, graph, None)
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
        write_elements(cfg, env.key, graph, run)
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


def elements_path(report_dir: Path, env: str, graph: str) -> Path:
    """Where the worst severity of each element of a graph goes: its part of `urn:atlas:quality`."""
    return report_dir / env / f"{hashlib.sha256(graph.encode()).hexdigest()[:32]}.elements.nt.gz"


def elements_lines(run: shacl.Run) -> Iterator[str]:
    """N-Triples: a node for each element with a result, in the form of `sh:ValidationResult` that
    TripleTrail makes its facet from. The same results give the same lines."""
    node = hashlib.sha256(run.graph.encode()).hexdigest()[:12]  # apart from the other datasets' nodes
    n = 0
    for focus in sorted(run.worst):
        if not focus.startswith("<") or focus.startswith(f"<{shacl.SKOLEM}"):
            continue  # a literal or a blank node: nothing that Atlas shows
        n += 1
        b = f"_:q{node}n{n}"
        yield f"{b} <{SH}focusNode> {focus} .\n"
        yield f"{b} <{SH}resultSeverity> <{shacl.SEVERITY_IRI[run.worst[focus]]}> .\n"
        if left_out := run.left_out.get(focus):
            yield f'{b} <{RESULTS_LEFT_OUT}> "{left_out}"^^<{shacl.XSD}integer> .\n'
            yield f"{b} <{DATASET}> <{run.graph}> .\n"


def write_elements(cfg: Settings, env: str, graph: str, run: shacl.Run | None) -> None:
    """Keep (or, with None, remove) the worst severity of each element of a graph. A failed check
    keeps the file of the one before, as it keeps the report."""
    path = elements_path(cfg.report_dir, env, graph)
    if run is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    # no name and time in the header: the same results give the same file
    with tmp.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as f:
        f.writelines(line.encode() for line in elements_lines(run))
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
    """A provider graph is gone: so are its report and files (the combined graph follows on the next refresh)."""
    tt.delete_graph(report_graph(graph))
    if cfg is not None and env:
        write_html(cfg, env, graph, None)
        write_elements(cfg, env, graph, None)
