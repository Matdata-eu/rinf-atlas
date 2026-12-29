"""The results of a SHACL validation, and the report Atlas makes of them.

`tripletrail validate` is the validator (atlas.tt_shacl, planning/decisions/0007). Here is what
Atlas does with its outcome: the limits of a run, the results kept and counted, a reader for
shapes and reports as triples, and the standard `sh:ValidationReport` that people download.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

import tripletrail as ox

SH = "http://www.w3.org/ns/shacl#"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
XSD = "http://www.w3.org/2001/XMLSchema#"
SKOLEM = "urn:atlas:bnode:"  # blank nodes are rewritten to these IRIs when mirrored

VIOLATION, WARNING, INFO = 3, 2, 1
SEVERITY = {SH + "Violation": VIOLATION, SH + "Warning": WARNING, SH + "Info": INFO}
SEVERITY_IRI = {v: k for k, v in SEVERITY.items()}


class Unsupported(Exception):
    """A path or a list that cannot be read."""


@dataclass
class Result:
    focus: str               # N-Triples form of the focus node
    severity: int
    shape: str               # source shape IRI (or N-Triples blank node)
    component: str           # sh:...ConstraintComponent IRI
    path: str | None = None  # SPARQL property path, for display
    path_ttl: str | None = None  # the same path as Turtle, for the report
    value: str | None = None     # N-Triples form of the offending value
    message: str | None = None


@dataclass
class Run:
    graph: str
    results: list[Result] = field(default_factory=list)
    # (shape, component, severity) -> results found (all of them, also those not kept)
    counts: dict[tuple[str, str, int], int] = field(default_factory=lambda: defaultdict(int))
    totals: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    worst: dict[str, int] = field(default_factory=dict)  # focus -> its worst severity, of all results found
    left_out: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # focus -> results not kept
    unsupported: dict[str, str] = field(default_factory=dict)  # shape -> why
    excluded: set[str] = field(default_factory=set)  # shapes / SPARQL constraints skipped by configuration
    seconds: float = 0.0

    @property
    def conforms(self) -> bool:
        return not self.totals

    def kept(self) -> int:
        return len(self.results)

    def note(self) -> str:
        parts = []
        if self.unsupported:
            parts.append(f"{len(self.unsupported)} constraint(s) not checked (unsupported)")
        if self.excluded:
            parts.append(f"{len(self.excluded)} rule(s) left out by configuration: "
                         + ", ".join(sorted(_local(x) for x in self.excluded)))
        stored = self.kept()
        total = sum(self.totals.values())
        if stored < total:
            parts.append(f"{stored} of {total} results kept")
        return "; ".join(parts)


@dataclass
class Limits:
    deadline: float | None = None          # time.time() after which the run fails
    max_per_constraint: int = 10000        # results kept per (shape, component)
    max_total: int = 200000                # results kept per graph
    # IRIs (or regexes) of node shapes, property shapes or named sh:sparql constraints to skip
    exclude: list[str] = field(default_factory=list)


def nt(term) -> str:
    """N-Triples form of a term (blank nodes rewritten by the mirror stay IRIs)."""
    return str(term)


def _local(iri: str) -> str:
    return re.split(r"[#/]", iri.rstrip("/"))[-1]


class ShapesGraph:
    """Read-only index of the shapes graph."""

    def __init__(self, triples):
        self.spo: dict = defaultdict(lambda: defaultdict(list))
        for t in triples:
            self.spo[t.subject][t.predicate.value].append(t.object)

    def objs(self, s, p: str) -> list:
        d = self.spo.get(s)
        return d.get(p, []) if d else []

    def one(self, s, p: str):
        o = self.objs(s, p)
        return o[0] if o else None

    def lit(self, s, p: str) -> str | None:
        o = self.one(s, p)
        return o.value if isinstance(o, ox.Literal) else None

    def rdf_list(self, node) -> list:
        out, seen = [], set()
        while node is not None and not (isinstance(node, ox.NamedNode) and node.value == RDF + "nil"):
            if node in seen:
                raise Unsupported("cyclic RDF list")
            seen.add(node)
            first = self.one(node, RDF + "first")
            if first is None:
                raise Unsupported("malformed RDF list")
            out.append(first)
            node = self.one(node, RDF + "rest")
        return out

    def path(self, node) -> tuple[str, str]:
        """SHACL path node -> (SPARQL property path, Turtle)."""
        if isinstance(node, ox.NamedNode) and not node.value.startswith(SKOLEM):
            return f"<{node.value}>", f"<{node.value}>"
        if isinstance(node, ox.Literal):
            raise Unsupported("literal used as a path")
        if self.one(node, RDF + "first") is not None:
            items = [self.path(n) for n in self.rdf_list(node)]
            return "(" + "/".join(i[0] for i in items) + ")", "( " + " ".join(i[1] for i in items) + " )"
        for pred, fmt in (("inversePath", "^{}"), ("zeroOrMorePath", "{}*"), ("oneOrMorePath", "{}+"),
                          ("zeroOrOnePath", "{}?")):
            inner = self.one(node, SH + pred)
            if inner is not None:
                sp, tt = self.path(inner)
                if not sp.startswith("(") and not sp.startswith("<"):
                    sp = f"({sp})"
                return fmt.format(sp), f"[ sh:{pred} {tt} ]"
        alt = self.one(node, SH + "alternativePath")
        if alt is not None:
            items = [self.path(n) for n in self.rdf_list(alt)]
            return "(" + "|".join(i[0] for i in items) + ")", "[ sh:alternativePath ( " + " ".join(i[1] for i in items) + " ) ]"
        raise Unsupported("unknown SHACL path")


_TEMPLATE = re.compile(r"\{[?$]([A-Za-z_][A-Za-z0-9_]*)\}")


def _fill(tmpl: str, row: dict) -> str:
    def sub(m):
        v = row.get(m.group(1))
        return m.group(0) if v is None else v.value
    return _TEMPLATE.sub(sub, tmpl)


def _default_message(component: str, path: str | None) -> str:
    c = component[len(SH):].replace("ConstraintComponent", "") if component.startswith(SH) else component
    where = f" for {path}" if path else ""
    return f"{c} constraint not satisfied{where}"


# ---------------------------------------------------------------- report

REPORT_PREFIXES = {
    "sh": SH, "rdf": RDF, "rdfs": RDFS, "xsd": XSD, "era": "http://data.europa.eu/949/",
    "dct": "http://purl.org/dc/terms/", "atlas": "https://rinf-atlas.matdata.eu/ns#",
}


def report_turtle(run: Run, *, report_iri: str, created: str, about: str = "",
                  meta: list[tuple[str, str]] | None = None) -> str:
    """The run as a standard sh:ValidationReport in Turtle (readable by shacl-report, pyshacl & co.)."""
    out = [f"@prefix {p}: <{n}> ." for p, n in REPORT_PREFIXES.items()]
    out.append("")
    if about:
        out += [f"# {line}" for line in about.splitlines()]
        out.append("")
    conforms = "true" if run.conforms else "false"
    out.append(f"<{report_iri}> a sh:ValidationReport ;")
    out.append(f"    sh:conforms {conforms} ;")
    out.append(f"    dct:created {nt(ox.Literal(created, datatype=ox.NamedNode(XSD + 'dateTime')))} ;")
    out.append(f"    atlas:dataset <{run.graph}> ;")
    for p, o in meta or []:  # e.g. where the shapes came from
        out.append(f"    {p} {o} ;")
    note = run.note()
    if note:
        out.append(f"    rdfs:comment {nt(ox.Literal(note))} ;")
    out.append(f"    atlas:resultCount {sum(run.totals.values())} .")
    out.append("")
    for r in run.results:
        parts = ["a sh:ValidationResult", f"sh:focusNode {r.focus}", f"sh:resultSeverity sh:{_local(SEVERITY_IRI[r.severity])}",
                 f"sh:sourceShape {r.shape if r.shape.startswith('_:') else '<' + r.shape + '>'}",
                 f"sh:sourceConstraintComponent sh:{r.component[len(SH):]}" if r.component.startswith(SH)
                 else f"sh:sourceConstraintComponent <{r.component}>"]
        if r.path_ttl:
            parts.append(f"sh:resultPath {r.path_ttl}")
        if r.value is not None:
            parts.append(f"sh:value {r.value}")
        if r.message:
            parts.append(f"sh:resultMessage {nt(ox.Literal(r.message))}")
        out.append(f"<{report_iri}> sh:result [ " + " ;\n    ".join(parts) + " ] .")
    out.append("")
    return "\n".join(out)
