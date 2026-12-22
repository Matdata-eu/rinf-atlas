"""Data quality helpers shared by atlas.quality2, which validates provider graphs against
ERA's SHACL shapes.

ERA publishes the shapes it validates RINF uploads with in the named graph
`quality.shapes_graph` (config/environments.yaml); a deployer can pin a tag of
ERA's ontology repository instead (`quality.shapes_tag`, see `era_shapes`). Here: the shapes as
Turtle and their fingerprint, the validator engine, run fingerprints, report metadata and
shacl-report's HTML viewer (https://github.com/Matdata-eu/shacl-report).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import tripletrail as ox

from . import shacl, tt_shacl
from .config import Env, Quality, Settings
from .era_shapes import ShapesError, Source

log = logging.getLogger(__name__)

FACET = "quality"
NO_ISSUES = "https://rinf-atlas.matdata.eu/ns#NoIssues"
SEVERITY_IRI = shacl.SEVERITY_IRI
TERM_LABELS = {SEVERITY_IRI[3]: "Violation", SEVERITY_IRI[2]: "Warning", SEVERITY_IRI[1]: "Info",
               NO_ISSUES: "No issues found"}
REPORT_BASE = "https://rinf-atlas.matdata.eu/report/"


def shapes_fingerprint(store: ox.Store, graph: str) -> str | None:
    """Content hash of the mirrored shapes graph (None when it is not mirrored)."""
    g = ox.NamedNode(graph)
    if not store.contains_named_graph(g):
        return None
    lines = sorted(f"{q.subject} {q.predicate} {q.object}" for q in store.quads_for_pattern(None, None, None, g))
    if not lines:
        return None
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


_SKOLEM_NT = re.compile(r"<urn:atlas:bnode:([0-9a-f]+):([^>]+)>")


def shapes_turtle(store: ox.Store, graph: str, src: Source | None = None) -> bytes:
    """The shapes graph as Turtle, with the mirror's skolem IRIs turned back into blank nodes
    (and, with `src`, a comment saying where they came from)."""
    head = b""
    if src:
        lines = [f"SHACL shapes used by RINF Atlas for data quality: {src.label}",
                 f"Source: {src.url or src.graph}"]
        if src.version:
            lines.append(f"Version (owl:versionInfo): {src.version}")
        if src.modified:
            lines.append(f"Last modified (dct:modified): {src.modified}")
        head = ("".join(f"# {x}\n" for x in lines) + "\n").encode()
    return head + _shapes_turtle(store, graph)


def _shapes_turtle(store: ox.Store, graph: str) -> bytes:
    nt_text = store.dump(format=ox.RdfFormat.N_TRIPLES, from_graph=ox.NamedNode(graph)).decode()
    nt_text = _SKOLEM_NT.sub(lambda m: f"_:b{m.group(1)}{re.sub(r'[^A-Za-z0-9]', '', m.group(2))}", nt_text)
    triples = list(ox.parse(nt_text.encode(), format=ox.RdfFormat.N_TRIPLES))
    return ox.serialize(triples, format=ox.RdfFormat.TURTLE, prefixes={
        "sh": shacl.SH, "rdf": shacl.RDF, "rdfs": shacl.RDFS, "xsd": shacl.XSD, "era": "http://data.europa.eu/949/",
        "shapes": "http://data.europa.eu/949/shapes/", "skos": "http://www.w3.org/2004/02/skos/core#",
        "dct": "http://purl.org/dc/terms/", "geo": "http://www.opengis.net/ont/geosparql#"})


def build_html(cfg: Settings, env: Env, turtle: bytes, shapes_ttl: bytes) -> bytes | None:
    """Render the report with shacl-report's self-contained HTML viewer, when its CLI is installed."""
    exe = shutil.which((env.quality or cfg.quality).shacl_report_bin)
    if not exe:
        return None
    with tempfile.TemporaryDirectory(dir=cfg.tmp_dir if cfg.tmp_dir.exists() else None) as d:
        rep, shp, out = Path(d) / "report.ttl", Path(d) / "shapes.ttl", Path(d) / "report.html"
        rep.write_bytes(turtle)
        shp.write_bytes(shapes_ttl)
        try:
            subprocess.run([exe, str(rep), "--shapes", str(shp), "--endpoint", env.sparql, "--html", str(out),
                            "--quiet"], check=True, timeout=600, capture_output=True)
        except (subprocess.SubprocessError, OSError) as e:
            err = getattr(e, "stderr", b"") or b""
            log.warning("%s shacl-report HTML failed: %s %s", env.key, e, err.decode(errors="replace")[:500])
            return None
        return out.read_bytes() if out.exists() else None


def engine(q: Quality) -> tuple[str, str | None]:
    """The validator `q` asks for: ("tripletrail", its command) or ("builtin", None)."""
    want = getattr(q, "engine", "auto")
    if want == "builtin":
        return "builtin", None
    name = getattr(q, "tripletrail_bin", "tripletrail")
    exe = tt_shacl.binary(name)
    if exe:
        return "tripletrail", exe
    if want == "tripletrail":
        raise ShapesError(f"quality.engine is tripletrail, but {name!r} is not installed")
    return "builtin", None


# Raised when the way TripleTrail's checks are run changes their results, so every graph is
# validated again: 2 = ERA's shapes 4.0.2 had made `tripletrail validate` fail without a report,
# which was read as "conforms" (atlas.tt_shacl); 3 = the results per rule are counted in full
# (atlas.quality2 summary_path), not from the capped report.
TT_CHECK_VERSION = 3


def run_fingerprint(q: Quality, shapes_fp: str | None, vocab_fp: str = "") -> str | None:
    """What a graph was validated with: the shapes, plus the rules left out by configuration
    (so changing `quality.exclude_shapes` validates every graph again), the vocabularies and
    the validator (TripleTrail checks constraints atlas.shacl reports as unsupported)."""
    excl = sorted(q.exclude_shapes)
    try:
        name = engine(q)[0]
    except ShapesError:
        name = "tripletrail"
    tag = "" if name == "builtin" else f"\nengine:{name}" + (f"/{TT_CHECK_VERSION}" if name == "tripletrail" else "")
    if shapes_fp is None or not (excl or vocab_fp or tag):
        return shapes_fp
    extra = "\n".join(excl) + (f"\nvocab:\n{vocab_fp}" if vocab_fp else "") + tag
    return hashlib.sha256((shapes_fp + "\n" + extra).encode()).hexdigest()


def too_large_note(triples: int, limit: int) -> str:
    return f"not validated: too large ({triples:,} triples > limit {limit:,})"


ATLAS = "https://rinf-atlas.matdata.eu/ns#"


def report_meta(src: Source) -> list[tuple[str, str]]:
    """Where the shapes came from, as triples on the report node (predicate, object in Turtle)."""
    lit = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731  (a JSON string is a valid Turtle string)
    out = [("atlas:shapesSource", lit(src.label)), ("atlas:shapesKind", lit(src.kind))]
    if src.url:
        out.append(("dct:source", f"<{src.url}>"))
    if src.kind == "graph":
        out.append(("atlas:shapesGraph", f"<{src.graph}>"))
    if src.tag:
        out.append(("atlas:shapesTag", lit(src.tag)))
    if src.repo:
        out.append(("atlas:shapesRepository", lit(src.repo)))
    if src.file:
        out.append(("atlas:shapesFile", lit(src.file)))
    if src.version:
        out.append(("atlas:shapesVersion", lit(src.version)))
    if src.modified:
        out.append(("atlas:shapesModified", lit(src.modified)))
    return out


def summary(run: shacl.Run) -> list[dict]:
    """Results per shape, constraint and severity, most severe and most frequent first, with a
    sample message (what /api/quality/summary answers). Counted over every result, also those
    the caps left out of the stored report."""
    sample: dict[tuple[str, str, int], str] = {}
    for r in run.results:
        sample.setdefault((r.shape, r.component, r.severity), r.message or "")
    names = {3: "violation", 2: "warning", 1: "info"}
    rows = [{"shape": None if s.startswith("_:") else s, "component": c, "severity": names.get(sev, "info"),
             "count": n, "message": sample.get((s, c, sev)) or None}
            for (s, c, sev), n in run.counts.items() if n]
    rows.sort(key=lambda x: ({"violation": 0, "warning": 1, "info": 2}[x["severity"]], -x["count"], x["shape"] or ""))
    return rows
