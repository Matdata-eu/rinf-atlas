"""Data quality with TripleTrail's SHACL validator (https://github.com/Matdata-eu/tripletrail).

`atlas.shacl` checks SHACL Core in Python and runs ERA's SHACL-SPARQL constraints one by one
on the mirror. TripleTrail's `tripletrail validate` implements SHACL Core and SHACL-SPARQL
completely and natively: on Infrabel's graph (0088, 676k triples, ERA shapes v3.3.4) it takes
17 s where `atlas.shacl` takes 6 minutes, with the same results, and the two rules
`quality.exclude_shapes` leaves out for their cost add 2 s instead of minutes.

The provider graph and the vocabulary graphs are written to one N-Triples file, the shapes to
Turtle (the mirror's skolem IRIs turned back into blank nodes, except for the shapes
themselves, so a result names a property shape as `atlas.shacl` does), and the report is read
back into a `shacl.Run`: the same dedup, caps and counts, so `quality.store_run` and the rest
of the data quality layer do not change.

Only results whose focus node appears in the provider graph are kept: the vocabularies are
data for lookups (`sh:class`, the SPARQL constraints), not data to validate.

SHACL does not allow `VALUES` in a SPARQL constraint (section 5.2.1), and TripleTrail refuses
the whole shapes graph when one has it (ERA's TsiTractionHarmonicsApplicability, shapes 4.0.2):
a one-variable `VALUES` is rewritten as the `FILTER (?v IN (...))` it stands for. Any other
constraint TripleTrail cannot run is turned off and reported as not checked, so one rule never
costs the whole check; and an error with no report is a failed check, never "conforms".
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from collections import defaultdict
from itertools import chain, groupby
from pathlib import Path

import tripletrail as ox

from .shacl import (
    RDF,
    SEVERITY,
    SH,
    SKOLEM,
    VIOLATION,
    Limits,
    Result,
    Run,
    ShapesGraph,
    Unsupported,
    _default_message,
    _fill,
    nt,
)

# Properties whose objects are shapes: those keep their (skolem) IRI so results name them.
_SHAPE_LINKS = {SH + p for p in ("property", "node", "not", "qualifiedValueShape")}
_SHAPE_LISTS = {SH + p for p in ("and", "or", "xone")}
_TARGETS = {SH + p for p in ("targetClass", "targetNode", "targetSubjectsOf", "targetObjectsOf", "target")}


class TripleTrailError(Exception):
    """`tripletrail validate` failed or ran past the time budget."""


# `VALUES ?v { a b c }` with one variable and plain terms (IRIs, prefixed names, numbers, simple
# literals): `FILTER (?v IN (a, b, c))` gives the same rows where ?v is bound by the query's
# other patterns, as in ERA's constraints. Anything else, and a variable the query uses nowhere
# else, is left for TripleTrail to judge.
_VALUES = re.compile(r"\bVALUES\s+(\?\w+)\s*\{([^{}]*)\}", re.I)
_TERM = re.compile(r'<[^<>\s]*>|[\w-]*:[\w.-]*|[+-]?\d+(?:\.\d+)?|"[^"\\\s]*"')
# The one shape TripleTrail names when it refuses the shapes graph: "shacl: <iri>: why".
_REFUSED = re.compile(r"shacl: <([^<>\s]+)>: (.+)")
MAX_REFUSED = 20  # shapes turned off one by one before the check is given up as failed


def rewrite_values(query: str) -> str:
    """`query` with each one-variable `VALUES` block as a `FILTER ... IN`."""
    def sub(m: re.Match) -> str:
        terms = m.group(2).split()
        if not terms or not all(_TERM.fullmatch(t) for t in terms) or any(t.upper() == "UNDEF" for t in terms):
            return m.group(0)
        # A variable only VALUES binds would be unbound in the FILTER, and the constraint would
        # find nothing without saying so.
        if len(re.findall(r"[?$]" + re.escape(m.group(1)[1:]) + r"\b", query)) < 2:
            return m.group(0)
        return f"FILTER ({m.group(1)} IN ({', '.join(terms)}))"
    return _VALUES.sub(sub, query)


def binary(name: str = "tripletrail") -> str | None:
    """The tripletrail command, when installed."""
    return shutil.which(name)


def _list(g: ShapesGraph, node) -> list:
    try:
        return g.rdf_list(node)
    except Unsupported:
        return []


def shape_nodes(g: ShapesGraph) -> set:
    """Every shape of the shapes graph: node shapes with targets or `sh:property`, property
    shapes (`sh:path`), and the shapes `sh:node`, `sh:not`, `sh:and`... point to."""
    out = set()
    for s, d in g.spo.items():
        if SH + "path" in d or _TARGETS & d.keys() or SH + "property" in d or SH + "sparql" in d:
            out.add(s)
        for p in _SHAPE_LINKS:
            out.update(d.get(p, []))
        for p in _SHAPE_LISTS:
            for lst in d.get(p, []):
                out.update(_list(g, lst))
    return {s for s in out if not isinstance(s, ox.Literal)}


def _excluded(iri: str, exclude: list[str]) -> bool:
    return any(e == iri or (len(e) > 2 and re.search(e, iri)) for e in exclude)


def shapes_triples(triples, exclude: list[str]) -> tuple[list[ox.Triple], set[str]]:
    """The shapes graph of the mirror, ready for TripleTrail: skolem IRIs that are no shape
    (RDF lists, paths, SPARQL constraints) become blank nodes again, as SHACL reads a path or a
    list only from those, and the shapes and named SPARQL constraints `exclude` names are
    turned off (`sh:deactivated`, or the `sh:sparql` link dropped). Returns the triples and
    the IRIs left out."""
    triples = list(triples)
    g = ShapesGraph(triples)
    keep = {s.value for s in shape_nodes(g) if isinstance(s, ox.NamedNode)}
    bnodes: dict[str, ox.BlankNode] = {}

    def term(t):
        if isinstance(t, ox.NamedNode) and t.value.startswith(SKOLEM) and t.value not in keep:
            return bnodes.setdefault(t.value, ox.BlankNode())
        return t

    excluded: set[str] = set()
    out = []
    for t in triples:
        if (t.predicate.value == SH + "sparql" and isinstance(t.object, ox.NamedNode)
                and _excluded(t.object.value, exclude)):
            excluded.add(t.object.value)
            continue
        o = t.object
        if t.predicate.value in (SH + "select", SH + "ask") and isinstance(o, ox.Literal):
            q = rewrite_values(o.value)
            if q != o.value:
                o = ox.Literal(q, datatype=o.datatype) if not o.language else ox.Literal(q, language=o.language)
        out.append(ox.Triple(term(t.subject), t.predicate, term(o)))
    true = ox.Literal("true", datatype=ox.NamedNode("http://www.w3.org/2001/XMLSchema#boolean"))
    for iri in sorted(keep):
        if _excluded(iri, exclude):
            excluded.add(iri)
            out.append(ox.Triple(ox.NamedNode(iri), ox.NamedNode(SH + "deactivated"), true))
    return out, excluded


def _english(g: ShapesGraph, r) -> str | None:
    vals = [o for o in g.objs(r, SH + "resultMessage") if isinstance(o, ox.Literal)]
    for o in vals:
        if o.language in (None, "", "en"):
            return o.value
    return vals[0].value if vals else None


class _Seen:
    """What `read_report` remembers from one part of a report to the next."""

    def __init__(self):
        self.keys: set[tuple] = set()
        self.kept: dict[tuple[str, str], int] = defaultdict(int)
        self.in_graph: dict[str, bool] = {}


def _is_result(objects) -> bool:
    return any(isinstance(o, ox.NamedNode) and o.value == SH + "ValidationResult" for o in objects)


def read_report(report: ShapesGraph, appears, limits: Limits, run: Run, state: _Seen | None = None) -> None:
    """Results of a W3C validation report into `run`, as `atlas.shacl.Validator.add` keeps them:
    one per (focus, shape, component, value, path), counted in full, kept up to the caps.
    TripleTrail gives each row of a SPARQL constraint a result, also rows that repeat another
    (on Infrabel's graph, 3,296 of 125,896): those are counted once, as atlas.shacl does.
    `state` carries the dedup and the caps over when a report is read in parts."""
    state = state or _Seen()
    seen, kept, in_graph = state.keys, state.kept, state.in_graph
    results = [s for s, d in report.spo.items() if _is_result(d.get(RDF + "type", []))]
    for r in results:
        focus = report.one(r, SH + "focusNode")
        shape = report.one(r, SH + "sourceShape")
        comp = report.one(r, SH + "sourceConstraintComponent")
        if focus is None or shape is None or comp is None:
            continue
        f = nt(focus)
        if f not in in_graph:
            in_graph[f] = appears(focus)
        if not in_graph[f]:
            continue
        sev = report.one(r, SH + "resultSeverity")
        severity = SEVERITY.get(sev.value, VIOLATION) if isinstance(sev, ox.NamedNode) else VIOLATION
        shape_id = shape.value if isinstance(shape, ox.NamedNode) else nt(shape)
        path = path_ttl = None
        pnode = report.one(r, SH + "resultPath")
        if pnode is not None:
            try:
                path, path_ttl = report.path(pnode)
            except Unsupported:
                pass
        value = report.one(r, SH + "value")
        v = nt(value) if value is not None else None
        message = _english(report, r)
        if message and "{" in message:
            # TripleTrail (0.1.0 on) fills in a SPARQL constraint's message template; for a
            # placeholder that is left, fill in the focus node and the value, as atlas.shacl does.
            message = _fill(message, {"this": focus, **({"value": value} if value is not None else {})})
        # Two SPARQL constraints of one node shape that bind no ?value both give the focus node
        # as the value: their messages tell them apart.
        key = (f, shape_id, comp.value, v, path, message if comp.value == SH + "SPARQLConstraintComponent" else None)
        if key in seen:
            continue
        seen.add(key)
        run.counts[(shape_id, comp.value, severity)] += 1
        run.totals[severity] += 1
        run.focus_with_results.add(f)
        kk = (shape_id, comp.value)
        if kept[kk] < limits.max_per_constraint and len(run.results) < limits.max_total:
            kept[kk] += 1
            run.results.append(Result(f, severity, shape_id, comp.value, path, path_ttl, v,
                                      message or _default_message(comp.value, path)))


def read_report_file(path: Path, appears, limits: Limits, run: Run, chunk: int = 20000) -> None:
    """`read_report` for a report in an N-Triples file, without holding it in memory: a report
    as Python objects takes about 3.5 GB per million results, and a large dataset can have
    millions. The file is sorted on disk (`sort`), which puts the triples of each result next
    to each other, and the results are then read `chunk` at a time. The nodes that are no
    result (the blank nodes of a complex sh:resultPath) are few and are read first. Without a
    POSIX `sort` the report is read in one go."""
    sort = shutil.which("sort") if os.name == "posix" else None
    if sort is None:
        read_report(ShapesGraph(ox.parse(path=str(path), format=ox.RdfFormat.N_TRIPLES)), appears, limits, run)
        return
    ordered = path.with_name(path.name + ".sorted")
    subprocess.run([sort, "-S", "200M", "-T", str(path.parent), "-o", str(ordered), str(path)],
                   check=True, env={**os.environ, "LC_ALL": "C"})

    def groups():
        triples = ox.parse(path=str(ordered), format=ox.RdfFormat.N_TRIPLES)
        for _, grp in groupby(triples, key=lambda t: t.subject):
            grp = list(grp)
            yield _is_result(t.object for t in grp if t.predicate.value == RDF + "type"), grp

    try:
        # The report node links to every result (sh:result): those links are not needed.
        other = [t for is_result, grp in groups() if not is_result
                 for t in grp if t.predicate.value != SH + "result"]
        state = _Seen()
        part: list = []
        n = 0
        for is_result, grp in groups():
            if not is_result:
                continue
            part.extend(grp)
            n += 1
            if n % chunk == 0:
                read_report(ShapesGraph(chain(other, part)), appears, limits, run, state)
                part = []
        if part:
            read_report(ShapesGraph(chain(other, part)), appears, limits, run, state)
    finally:
        ordered.unlink(missing_ok=True)


def validate_graph(store: ox.Store, graph: str, shapes_graph: str, vocab_graphs: list[str],
                   limits: Limits, scratch: str, exe: str, data_store: ox.Store | None = None) -> Run:
    """Validate one provider graph of the mirror with `tripletrail validate` (in `scratch`, a
    directory this function may fill and the caller removes). The graph is read from
    `data_store` when given (a store of its own that the caller throws away afterwards), the
    shapes and vocabularies from `store`."""
    data_store = store if data_store is None else data_store
    t0 = time.time()
    run = Run(graph=graph)
    work = Path(scratch)
    work.mkdir(parents=True, exist_ok=True)
    g = ox.NamedNode(graph)
    vocab = [v for v in vocab_graphs if v != shapes_graph and store.contains_named_graph(ox.NamedNode(v))]

    data = work / "data.nt"
    with open(data, "wb") as f:
        ox.serialize(chain((q.triple for q in data_store.quads_for_pattern(None, None, None, g)),
                           (q.triple for name in vocab
                            for q in store.quads_for_pattern(None, None, None, ox.NamedNode(name)))),
                     f, format=ox.RdfFormat.N_TRIPLES)
    shapes, run.excluded = shapes_triples(
        (q.triple for q in store.quads_for_pattern(None, None, None, ox.NamedNode(shapes_graph))), limits.exclude)
    sg = ShapesGraph(shapes)
    run.node_shapes = run.node_shapes_checked = sum(
        1 for s, d in sg.spo.items() if _TARGETS & d.keys() and SH + "deactivated" not in d)
    shapes_file = work / "shapes.nt"
    run.timings["(write data and shapes)"] += time.time() - t0

    report_file = work / "report.nt"
    t1 = time.time()
    true = ox.Literal("true", datatype=ox.NamedNode("http://www.w3.org/2001/XMLSchema#boolean"))
    while True:
        with open(shapes_file, "wb") as f:
            ox.serialize(shapes, f, format=ox.RdfFormat.N_TRIPLES)
        report_file.unlink(missing_ok=True)
        left = (limits.deadline - time.time()) if limits.deadline is not None else None
        if left is not None and left <= 0:
            raise TripleTrailError("time budget reached before validation started")
        try:
            # Exit status 0: conforms, 1: does not conform (warnings included) or an error; with
            # an error there is no report, or an empty one.
            p = subprocess.run([exe, "validate", "--data", str(data), "--shapes", str(shapes_file),
                                "--report", str(report_file)], capture_output=True, timeout=left)
        except subprocess.TimeoutExpired as e:
            raise TripleTrailError(f"tripletrail validate ran past the time budget ({left / 60:.0f} min)") from e
        if p.returncode in (0, 1) and report_file.exists() and report_file.stat().st_size > 0:
            break
        err = (p.stderr or b"").decode(errors="replace").strip()
        refused = _REFUSED.search(err)
        if refused and len(run.unsupported) < MAX_REFUSED and refused.group(1) not in run.unsupported:
            # One shape TripleTrail cannot run: check the others, and say this one was not checked.
            iri, why = refused.groups()
            run.unsupported[iri] = why.strip()[:200]
            # A shape is turned off; a SPARQL constraint is unlinked from its shapes, as `exclude` does.
            shapes = [t for t in shapes if not (t.predicate.value == SH + "sparql" and t.object == ox.NamedNode(iri))]
            shapes.append(ox.Triple(ox.NamedNode(iri), ox.NamedNode(SH + "deactivated"), true))
            continue
        raise TripleTrailError(f"tripletrail validate failed ({p.returncode}): {err[-1000:] or 'no report'}")
    run.timings["(tripletrail validate)"] += time.time() - t1
    data.unlink(missing_ok=True)

    t2 = time.time()
    def appears(t) -> bool:
        # A focus node can be a literal (a shape targeting the objects of a property): never a subject.
        if not isinstance(t, ox.Literal) and next(iter(data_store.quads_for_pattern(t, None, None, g)), None) is not None:
            return True
        if isinstance(t, ox.NamedNode) and next(iter(data_store.quads_for_pattern(None, t, None, g)), None) is not None:
            return True
        return next(iter(data_store.quads_for_pattern(None, None, t, g)), None) is not None

    read_report_file(report_file, appears, limits, run)
    run.timings["(read report)"] += time.time() - t2
    run.seconds = time.time() - t0
    return run
