"""A TripleTrail server, over HTTP: readiness, the Graph Store Protocol, SPARQL and the facet shapes.

Every environment is a dataset of the same name on that server, with one named graph per ERA
graph under the same IRI (atlas.ingest writes them). The facet shapes are installed as the
dataset's own shape set (`tripletrail shapes import-atlas`, with TripleTrail's generated layers
hidden from the map), with rinf-describe's shapes beside them for the describe pages.
"""
from __future__ import annotations

import csv
import logging
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import tripletrail as ox

from .shapes import ATLAS, RDF, SH, ClassShape, _Reader, load_shapes

log = logging.getLogger(__name__)

# Hides TripleTrail's generated shapes (NetPointReference, Point, ...) from its map and its OGC API,
# so both have the atlas's classes only (#339); describe pages still have them.
HIDE_GENERATED = """@prefix tts: <http://w3id.org/tripletrail/shapes#> .
<https://rinf-atlas.matdata.eu/ns#ShapeSet> a tts:ShapeSet ; tts:hidesGenerated tts:Reader-Map, tts:Reader-OgcFeatures .
"""
SET_FILE = "_atlas-set.ttl"
SH_TARGET_CLASS = "http://www.w3.org/ns/shacl#targetClass"
TTS = "http://w3id.org/tripletrail/shapes#"
# Part of the installed set's digest: raise it when `atlas_pack` makes something else of the same
# shapes, so that a running instance installs them again.
PACK_VERSION = 5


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

    def select_csv(self, query: str) -> Iterator[list[str]]:
        """The rows of a SPARQL SELECT as lists of strings ("" when unbound), streamed: for results
        of 100,000s of rows, whose kinds of terms the caller knows."""
        with self.http.stream("POST", f"{self.base}/{self.dataset}/query", content=query.encode(),
                              headers={"Content-Type": "application/sparql-query", "Accept": "text/csv"}) as r:
            if r.is_error:
                r.read()
            r.raise_for_status()
            rows = csv.reader(r.iter_lines())
            next(rows, None)
            yield from rows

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


# Up to this many changes go in one SPARQL update, which TripleTrail's map index follows;
# more are written as a new graph.
MAX_UPDATE = 20_000


def change_graph(tt: TripleTrail, graph: str, gone: list[str], new: list[str], whole: list[str], tmp_dir: Path,
                 max_update: int = MAX_UPDATE) -> None:
    """Take the triples `gone` out of a graph and add `new`, or write it again as `whole` when that is
    a lot. The triples are lines of N-Triples."""
    if len(gone) + len(new) <= max_update:
        parts = [f"DELETE DATA {{ GRAPH <{graph}> {{ {' '.join(gone)} }} }}"] if gone else []
        parts.append(f"INSERT DATA {{ GRAPH <{graph}> {{ {' '.join(new)} }} }}")
        tt.update(" ;\n".join(parts))
        return
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"graph-{uuid.uuid4().hex}.nt"
    try:
        tmp.write_text("\n".join(whole) + "\n", encoding="utf-8")
        tt.put_graph(graph, tmp)
    finally:
        tmp.unlink(missing_ok=True)


OTHER_CLASSES_FILE = "_other-classes.ttl"


def shaped_in_data(tt: TripleTrail) -> list[str]:
    """The classes that a SHACL shape in the dataset's own graphs targets: ERA's validation shapes."""
    return sorted(c for (c,) in tt.select_csv(
        f"SELECT DISTINCT ?c WHERE {{ GRAPH ?g {{ ?s <{SH_TARGET_CLASS}> ?c }} FILTER(isIRI(?c)) }}"))


def hidden_classes(classes: list[str]) -> str:
    """Turtle that hides `classes` from TripleTrail's map and OGC API. `tts:hidesGenerated` alone doesn't: a
    class that a shape in the data targets, such as era:NetPointReference in ERA's validation shapes,
    counts as declared. A refining shape changes whatever other shapes the class has."""
    return ("@prefix sh: <http://www.w3.org/ns/shacl#> .\n@prefix tts: <http://w3id.org/tripletrail/shapes#> .\n"
            + "".join(f"<urn:rinf-atlas:hidden:{i}> a sh:NodeShape ; sh:targetClass <{c}> ; tts:refines true ; "
                      "tts:hiddenFrom tts:Reader-Map, tts:Reader-OgcFeatures .\n" for i, c in enumerate(classes)))


DESCRIBE_PREFIX = "describe-"
DESCRIBE_HIDDEN_FILE = "_describe-hidden.ttl"


def hidden_from_layers(files: dict[str, str]) -> str:
    """Turtle that hides the node shapes of `files` that target a class from TripleTrail's map and OGC API.

    Since TripleTrail 0.7.0 a plain SHACL shape counts as declaring its class in a set that hides
    the generated shapes (tripletrail#1481), so rinf-describe's shapes would each add a map layer and a
    collection, era:InfrastructureElement's with every feature again."""
    shapes = sorted({t.subject.value for text in files.values()
                     for t in ox.parse(text.encode(), format=ox.RdfFormat.TURTLE)
                     if t.predicate.value == SH_TARGET_CLASS and isinstance(t.subject, ox.NamedNode)})
    return "@prefix tts: <http://w3id.org/tripletrail/shapes#> .\n" + "".join(
        f"<{s}> tts:hiddenFrom tts:Reader-Map, tts:Reader-OgcFeatures .\n" for s in shapes)


def describe_files(describe_dir: Path | None) -> dict[str, str]:
    """rinf-describe's shapes (https://github.com/Matdata-eu/rinf-describe, `shapes/`), as they are:
    TripleTrail's describe pages read their rows, tabs, summaries and widgets. Named `describe-*.ttl`
    to keep them apart from the facet shapes' files. Empty when there is no such folder."""
    if describe_dir is None or not describe_dir.is_dir():
        return {}
    return {DESCRIBE_PREFIX + f.name: f.read_text(encoding="utf-8") for f in sorted(describe_dir.glob("*.ttl"))}


def retarget(shapes_dir: Path, targets: dict[str, tuple[str, str, str]], dest: Path) -> Path:
    """A copy of the facet shapes in `dest` with another `sh:targetClass` for some class shapes:
    {class key: (its file, the class, the class instead)}."""
    shutil.copytree(shapes_dir, dest)
    for key, (name, old, new) in targets.items():
        g = ox.Store()
        g.load(path=str(dest / name), format=ox.RdfFormat.TURTLE)
        node = next(q.subject for q in g.quads_for_pattern(None, ox.NamedNode(ATLAS + "key"), ox.Literal(key)))
        p = ox.NamedNode(SH_TARGET_CLASS)
        g.remove(ox.Quad(node, p, ox.NamedNode(old)))
        g.add(ox.Quad(node, p, ox.NamedNode(new)))
        (dest / name).write_bytes(g.dump(format=ox.RdfFormat.TURTLE, from_graph=ox.DefaultGraph()))
    return dest


def own_geometry_first(turtle: str, classes: dict[str, ClassShape]) -> str:
    """`import-atlas` writes a class's `atlas:geometryPath` and the first round of its
    `atlas:geometryFrom` as one `tts:geometry`, so an element with both gets both: Paris-Nord was in
    Paris and, through its primary location, off Somalia (#285). This makes two of it, the element's
    own paths first: TripleTrail takes a next `tts:geometry` only for elements without one so far,
    which is what `atlas:geometryFrom` means."""
    st = ox.Store()
    st.load(turtle.encode(), format=ox.RdfFormat.TURTLE)
    r = _Reader(st)
    order, geometry = ox.NamedNode(SH + "order"), ox.NamedNode(TTS + "geometry")
    path, alternatives = ox.NamedNode(SH + "path"), ox.NamedNode(SH + "alternativePath")
    integer = ox.NamedNode("http://www.w3.org/2001/XMLSchema#integer")

    def rdf_list(nodes: list):
        head = ox.NamedNode(RDF + "nil")
        for n in reversed(nodes):
            cell = ox.BlankNode()
            st.add(ox.Quad(cell, ox.NamedNode(RDF + "first"), n))
            st.add(ox.Quad(cell, ox.NamedNode(RDF + "rest"), head))
            head = cell
        return head

    changed = False
    for q in list(st.quads_for_pattern(None, ox.NamedNode(TTS + "key"), None)):
        c = classes.get(q.object.value)
        ways = sorted(r.objs(q.subject, geometry.value), key=lambda w: int(r.one(w, order.value).value))
        if c is None or not c.geometry_from or not ways:
            continue
        first = r.one(ways[0], path.value)
        several = r.one(first, alternatives.value) if isinstance(first, ox.BlankNode) else None
        if several is None:
            continue
        branches = r.rdf_list(several)
        own = [b for b in branches if r.path(b) in c.geometry_paths]
        other = [b for b in branches if r.path(b) not in c.geometry_paths]
        if not own or not other:
            continue
        for w in ways[1:]:  # one place further back
            old = r.one(w, order.value)
            st.remove(ox.Quad(w, order, old))
            st.add(ox.Quad(w, order, ox.Literal(str(int(old.value) + 1), datatype=integer)))
        st.remove(ox.Quad(ways[0], path, first))
        second = ox.BlankNode()
        st.add(ox.Quad(q.subject, geometry, second))
        st.add(ox.Quad(second, order, ox.Literal(str(int(r.one(ways[0], order.value).value) + 1), datatype=integer)))
        for way, nodes in ((ways[0], own), (second, other)):
            alt = ox.BlankNode()
            st.add(ox.Quad(way, path, alt))
            st.add(ox.Quad(alt, alternatives, rdf_list(nodes)))
        changed = True
    if not changed:
        return turtle
    return st.dump(format=ox.RdfFormat.TURTLE, from_graph=ox.DefaultGraph()).decode()


def known_values(turtle: str, classes: dict[str, ClassShape]) -> str:
    """Take the `atlas:unknownValue`s of a facet from the map (planning/decisions/0012): the property gets a
    copy that computes the other values, for the map only, and is itself hidden there. The OGC API keeps the
    property as published, under the same name."""
    st = ox.Store()
    st.load(turtle.encode(), format=ox.RdfFormat.TURTLE)
    r = _Reader(st)
    key, path, prop = ox.NamedNode(TTS + "key"), ox.NamedNode(SH + "path"), ox.NamedNode(SH + "property")
    reader = ox.NamedNode(TTS + "Reader-Map")
    changed = False
    for q in list(st.quads_for_pattern(None, key, None)):
        c = classes.get(q.object.value)
        facets = {f.key: f for f in c.facets if f.unknown_values} if c else {}
        for p in r.objs(q.subject, prop.value) if facets else []:
            f = facets.get(r.lit(p, key.value))
            if f is None:
                continue
            known = ox.BlankNode()
            for x in list(st.quads_for_pattern(p, None, None)):
                if x.predicate != path:
                    st.add(ox.Quad(known, x.predicate, x.object))
            select = f"$this {f.path} ?value" + "".join(f" FILTER(?value != {v})" for v in f.unknown_values)
            st.add(ox.Quad(known, path, ox.NamedNode(f"urn:atlas:known:{f.key}")))
            st.add(ox.Quad(known, ox.NamedNode(TTS + "onlyFor"), reader))
            st.add(ox.Quad(known, ox.NamedNode(TTS + "select"), ox.Literal(select)))
            st.add(ox.Quad(q.subject, prop, known))
            st.remove(ox.Quad(p, key, ox.Literal(f.key)))
            st.add(ox.Quad(p, ox.NamedNode(TTS + "hiddenFrom"), reader))
            changed = True
    return st.dump(format=ox.RdfFormat.TURTLE, from_graph=ox.DefaultGraph()).decode() if changed else turtle


def atlas_pack(shapes_dir: Path, tripletrail_bin: str, describe_dir: Path | None = None,
               targets: dict[str, tuple[str, str, str]] | None = None) -> dict[str, str]:
    """The facet shapes in TripleTrail's terms: `tripletrail shapes import-atlas`, plus the set file.
    With rinf-describe's shapes (`describe_dir`), the facet shapes are hidden from the describe pages
    (`--hidden-from describe`), which then show the rows and widgets of rinf-describe instead, and
    rinf-describe's shapes are hidden from the map and the OGC API. `targets`: see `retarget`."""
    describe = describe_files(describe_dir)
    with tempfile.TemporaryDirectory(prefix="atlas-pack-") as tmp:
        out = Path(tmp) / "pack"
        if targets:
            shapes_dir = retarget(shapes_dir, targets, Path(tmp) / "shapes")
        cmd = [tripletrail_bin, "shapes", "import-atlas", str(shapes_dir), "--out", str(out)]
        if describe:
            cmd += ["--hidden-from", "describe"]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if p.returncode != 0:
            raise RuntimeError(f"tripletrail shapes import-atlas failed: {p.stderr.strip()[:2000]}")
        for line in p.stderr.splitlines():
            if line.startswith("left out"):
                log.info("tripletrail import-atlas %s", line)
        classes = {c.key: c for c in load_shapes(shapes_dir).classes}
        files = {f.name: known_values(own_geometry_first(f.read_text(encoding="utf-8"), classes), classes) for f in sorted(out.glob("*.ttl"))}
    files[SET_FILE] = HIDE_GENERATED  # import-atlas's own _set.ttl hides them from the map only
    if describe:
        files.update(describe)
        files[DESCRIBE_HIDDEN_FILE] = hidden_from_layers(describe)
    return files
