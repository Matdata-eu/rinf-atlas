"""Which elements of a class exist, for the classes with `atlas:presentWhen` (rinf-atlas#276).

RINF has elements that only say that there is nothing: nearly all of its hot axle box detectors hold
no more than `era:notApplicable` or `era:notYetAvailable` statements about their properties. The class
shape names the properties that do say something about a real one, and the worker writes a class of
its own on every element with a value for one of them, in the graph `urn:atlas:presence`:

    <element> a atlas:Present-hot-axle-box-detector .

In the shapes that go to TripleTrail this class takes the place of the shape's `sh:targetClass`
(`atlas.tt_store.atlas_pack`), so its counts, map, results, search and OGC API, and the exports made
from them, all leave the placeholders out. They stay in the data and open by their link.

The graph is worked out again when a provider graph or the rules changed. A class only gets its
marker as target once its elements were written: before that, and when it never worked, the class shows
all its elements.
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from .shapes import ATLAS, ShapeSet
from .state import State
from .tt_store import TripleTrail, change_graph
from .validity import loaded_data

log = logging.getLogger(__name__)

GRAPH = "urn:atlas:presence"
KEY = "presence"  # setting of the environment: {"mark", "classes": {class key: elements}} (JSON)
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"


def marker(key: str) -> str:
    """The class that the elements of the class shape `key` get when they exist."""
    return f"{ATLAS}Present-{key}"


def find(tt: TripleTrail, class_iri: str, paths: list[str]) -> set[str]:
    """The elements of the class with a value for one of the paths."""
    q = f"SELECT DISTINCT ?f WHERE {{ ?f a <{class_iri}> ; {'|'.join(f'({p})' for p in paths)} ?v FILTER(isIRI(?f)) }}"
    return {f for (f,) in tt.select_csv(q)}


def refresh(tt: TripleTrail, state: State, env: str, shapes: ShapeSet, tmp_dir: Path) -> bool:
    """Work the graph out again when the provider graphs or the rules changed. True when it did."""
    ruled = [c for c in shapes.classes if c.present_when]
    last = json.loads(state.setting(env, KEY) or "{}")
    if not ruled and not last.get("classes"):
        return False
    rules = [[c.key, c.label, c.class_iri, c.present_when] for c in ruled]
    mark = hashlib.sha256(json.dumps([rules, loaded_data(state, env)]).encode()).hexdigest()[:16]
    if last.get("mark") == mark:
        return False
    found = {c.key: find(tt, c.class_iri, c.present_when) for c in ruled}
    old = {(f, t) for f, t in tt.select_csv(f"SELECT ?f ?t WHERE {{ GRAPH <{GRAPH}> {{ ?f a ?t }} }}")}
    new = {(f, marker(k)) for k, fs in found.items() for f in fs}

    def nt(pairs: set[tuple[str, str]]) -> list[str]:
        return [f"<{f}> <{RDF_TYPE}> <{t}> ." for f, t in sorted(pairs)]
    if old != new:  # describe pages show the class by its label
        labels = [f'<{marker(c.key)}> <{RDFS_LABEL}> {json.dumps(c.label + " with data in RINF")}@en .' for c in ruled]
        change_graph(tt, GRAPH, nt(old - new), labels + nt(new - old), labels + nt(new), tmp_dir)
    counts = {k: len(fs) for k, fs in found.items()}
    state.set_setting(env, KEY, json.dumps({"mark": mark, "classes": counts}))
    log.info("%s elements that exist, of the classes with placeholders: %s", env, counts)
    return True


def markers(state: State, env: str, shapes: ShapeSet) -> dict[str, str]:
    """{class key: marker class} of the classes whose elements were marked in this environment."""
    done = json.loads(state.setting(env, KEY) or "{}").get("classes") or {}
    return {c.key: marker(c.key) for c in shapes.classes if c.present_when and c.key in done}
