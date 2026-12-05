"""RINF Routing's rule file as RINF Atlas's vehicle compatibility rules (rinf-atlas#176).

RINF Atlas and RINF Routing check compatibility with the same rules. The rules live in
RINF Routing's ``rules/rules.ttl`` (compat: rules with rr: annotations), vendored pinned in
``third_party/rinf-routing/`` (see its VERSION and scripts/sync-rules.sh). This module turns
them into the sh:property nodes of the compatibility shape that ``shapes.load_shapes`` reads,
so the SQL compiler, the API and the web keep working unchanged.

- A rule's compat:edgePath becomes the atlas:compareTo facet whose sh:path is the same path
  (the branches of an sh:alternativePath each their own facet). A path no indexed facet has is
  a ShapeError.
- What only Atlas needs (facet keys of record fields, the speed facets that cap a selected
  speed, the units it shows, the option values its saved profiles use) comes from an overlay:
  the compatibility shape itself, with atlas:sharedRules and one sh:property per characteristic
  holding only those predicates. An overlay predicate replaces the generated one.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import tripletrail as ox

from .shapes import ATLAS, RDF, RDFS, SH, XSD, ShapeError, _Reader

RR = "http://w3id.org/rinf-routing/ns#"
COMPAT = "http://w3id.org/tripletrail/compat#"

# rr:scope -> atlas:combineOver
_SCOPE = {
    RR + "AllVehicles": ATLAS + "AllVehicles",
    RR + "RaisedPantographs": ATLAS + "RaisedPantographs",
    RR + "LeadingCab": ATLAS + "LeadingCab",
    RR + "TailVehicle": ATLAS + "TailVehicle",
    RR + "WholeTrain": ATLAS + "Train",
}
_RR_ATLAS = {RR + n: ATLAS + n for n in ("Sum", "Max", "Min", "Intersection", "Union", "All", "PantographSpacing")}
# rr:unit (as the vehicle editor shows it) -> Atlas's unit codes (QUDT)
_UNITS = {"m": "M", "mm": "MilliM", "t": "TONNE", "t/m": "TONNE-PER-M", "km/h": "KiloM-PER-HR", "m/s²": "M-PER-SEC2",
          "A": "A", "s": "SEC"}


def _lit(value, datatype: str | None = None, lang: str | None = None) -> str:
    s = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")
    if lang:
        return f'"{s}"@{lang}'
    return f'"{s}"^^<{datatype}>' if datatype else f'"{s}"'


def _t(term) -> str:
    """An RDF term as Turtle (IRIs in full)."""
    if isinstance(term, ox.NamedNode):
        return f"<{term.value}>"
    if isinstance(term, ox.Literal):
        dt = term.datatype.value if term.datatype else None
        if term.language:
            return _lit(term.value, lang=term.language)
        return _lit(term.value, None if dt in (None, XSD + "string") else dt)
    raise ShapeError("blank node where a value is expected")


class _Rules:
    """rules.ttl, read with the shapes reader."""

    def __init__(self, rules_ttl: str):
        self.st = ox.Store()
        self.st.load(rules_ttl.encode(), format=ox.RdfFormat.TURTLE, rename_blank_nodes=True)
        self.r = _Reader(self.st)

    def rules(self) -> list:
        """compat:Rule and rr:Input nodes with an rr:key, in rr:order."""
        out = []
        for cls in (COMPAT + "Rule", RR + "Input"):
            for q in self.st.quads_for_pattern(None, ox.NamedNode(RDF + "type"), ox.NamedNode(cls)):
                if self.r.lit(q.subject, RR + "key"):
                    out.append(q.subject)
        return sorted(out, key=lambda n: (int(self.r.lit(n, RR + "order", "100")), self.r.lit(n, RR + "key")))

    def key_of(self, node) -> str | None:
        return self.r.lit(node, RR + "key")


class _Facets:
    """The indexed facets of a set of classes, by SPARQL path."""

    def __init__(self, shapes, classes: list[str]):
        by_key = {c.key: c for c in shapes.classes}
        self.by_path: dict[str, str] = {}
        self.by_key: dict = {}
        for c in classes:
            for f in shapes.all_facets(by_key[c]):
                self.by_path.setdefault(f.path, f.key)
                self.by_key.setdefault(f.key, f)

    def key(self, path: str, what: str) -> str:
        if path not in self.by_path:
            raise ShapeError(f"{what}: no indexed facet has the path {path}")
        return self.by_path[path]


def _overlay(text: str):
    """The overlay's compatibility node, its own predicates, and per characteristic the
    predicates it sets (as Turtle terms; blank nodes as nested Turtle)."""
    st = ox.Store()
    st.load(text.encode(), format=ox.RdfFormat.TURTLE, rename_blank_nodes=True)
    r = _Reader(st)
    nodes = [q.subject for q in st.quads_for_pattern(None, ox.NamedNode(ATLAS + "compatibility"), None)]
    if len(nodes) != 1:
        raise ShapeError("compatibility overlay: one shape with atlas:compatibility true")
    node = nodes[0]
    per: dict[str, dict[str, list[str]]] = {}
    for prop in r.objs(node, SH + "property"):
        key = r.lit(prop, ATLAS + "characteristic")
        if not key:
            raise ShapeError("compatibility overlay: every sh:property names its atlas:characteristic")
        preds: dict[str, list[str]] = {}
        for q in st.quads_for_pattern(prop, None, None):
            if q.predicate.value != ATLAS + "characteristic":
                preds.setdefault(q.predicate.value, []).append(_nested(st, r, q.object))
        per[key] = preds
    head: dict[str, list[str]] = {}
    for q in st.quads_for_pattern(node, None, None):
        if q.predicate.value != SH + "property":
            head.setdefault(q.predicate.value, []).append(_nested(st, r, q.object))
    return node, head, per


def _same_iris(text: str) -> dict[str, str]:
    """The overlay's atlas:sameIri [ atlas:value <rules.ttl IRI> ; atlas:sameAs <Atlas IRI> ]:
    vehicle paths and option values that Atlas's saved profiles and vehicle data already hold
    under another IRI (atlas:maximumDeceleration for rr:maximumDeceleration)."""
    st = ox.Store()
    st.load(text.encode(), format=ox.RdfFormat.TURTLE, rename_blank_nodes=True)
    r = _Reader(st)
    out = {}
    for q in st.quads_for_pattern(None, ox.NamedNode(ATLAS + "sameIri"), None):
        a, b = r.one(q.object, ATLAS + "value"), r.one(q.object, ATLAS + "sameAs")
        if not isinstance(a, ox.NamedNode) or not isinstance(b, ox.NamedNode):
            raise ShapeError("compatibility overlay: atlas:sameIri needs atlas:value and atlas:sameAs IRIs")
        out[f"<{a.value}>"] = f"<{b.value}>"
    return out


def _renamed(turtle: str, same: dict[str, str]) -> str:
    for a, b in same.items():
        turtle = turtle.replace(a, b)
    return turtle


def _nested(st, r: _Reader, term) -> str:
    """A term as Turtle, a blank node as [ ... ] (an RDF list as ( ... ))."""
    if isinstance(term, (ox.NamedNode, ox.Literal)):
        return _t(term)
    if r.one(term, RDF + "first") is not None:
        return "( " + " ".join(_nested(st, r, x) for x in r.rdf_list(term)) + " )"
    parts = [f"<{q.predicate.value}> {_nested(st, r, q.object)}" for q in st.quads_for_pattern(term, None, None)]
    return "[ " + " ; ".join(sorted(parts)) + " ]"


# rr: terms of rules.ttl that Atlas's evaluator has no counterpart for yet. compat_turtle leaves
# them out, and gaps() names them per rule, so the parity test lists each one (rinf-atlas#176).
_NOT_YET = {
    RR + "notApplicableWhen": "the rule does not concern a train with this input value (rinf-atlas#161)",
    RR + "notApplicableReason": "the reason given with rr:notApplicableWhen (rinf-atlas#161)",
    RR + "whenMissing": "a track without a value makes the rule not applicable (rinf-atlas#161)",
    RR + "gradientPath": "the steepest gradient lowers the braking deceleration (rinf-atlas#164)",
    RR + "estimateWithout": "the rule's result is an estimate without the other rule's value (rinf-atlas#166)",
    RR + "estimateNote": "what rr:estimateWithout says (rinf-atlas#166)",
}


def _input_with_choices(rr: _Rules, n) -> bool:
    """An rr:Input with rr:option (the train's service): Atlas's inputs are numbers or booleans."""
    is_input = any(True for _ in rr.st.quads_for_pattern(n, ox.NamedNode(RDF + "type"), ox.NamedNode(RR + "Input")))
    return is_input and rr.r.one(n, RR + "option") is not None


def gaps(rules_ttl: str) -> dict[str, list[str]]:
    """Per rule key, the rr: terms Atlas leaves out (_NOT_YET, also on the rule's braking node),
    and "input with choices" for an input Atlas cannot take at all."""
    rr = _Rules(rules_ttl)
    out: dict[str, list[str]] = {}
    for n in rr.rules():
        nodes = [n, *rr.r.objs(n, RR + "brakingDistance")]
        found = sorted({q.predicate.value.removeprefix(RR) for x in nodes
                        for q in rr.st.quads_for_pattern(x, None, None) if q.predicate.value in _NOT_YET})
        if _input_with_choices(rr, n):
            found.append("input with choices")
        if found:
            out[rr.key_of(n)] = found
    return out


def compat_turtle(rules_ttl: str, shapes, overlay_ttl: str) -> str:
    """The compatibility shape as Turtle: the overlay's shape with one sh:property per rule of
    ``rules_ttl``. ``shapes`` gives the indexed facets (classes and their paths)."""
    rr = _Rules(rules_ttl)
    r = rr.r
    node, head, over = _overlay(overlay_ttl)
    lit = lambda p: [x.strip('"') for x in head.get(p, [])]  # noqa: E731
    track_classes = [x.split('"')[0] for x in lit(ATLAS + "trackClass")]
    tracks = _Facets(shapes, track_classes)
    same = _same_iris(overlay_ttl)
    head.pop(ATLAS + "sameIri", None)
    class_of = {c.class_iri: c.key for c in shapes.classes if c.class_iri}
    by_node = {n.value if isinstance(n, ox.NamedNode) else n: rr.key_of(n) for n in rr.rules()}

    props = []
    for n in rr.rules():
        if _input_with_choices(rr, n):
            continue  # see gaps()
        key = rr.key_of(n)
        what = f"rules.ttl {key}"
        p: dict[str, list[str]] = {}

        def put(pred: str, *vals: str, _p=p) -> None:
            _p.setdefault(pred, []).extend(vals)

        put(ATLAS + "characteristic", _lit(key))
        for pred, src in ((RDFS + "label", RDFS + "label"), (RDFS + "comment", RDFS + "comment")):
            text = r.label(n, src)
            if text:
                put(pred, _lit(text))
        if (o := r.lit(n, RR + "order")) is not None:
            put(SH + "order", o)
        if (g := r.label(n, RR + "paramGroup")) is not None:
            put(ATLAS + "group", _lit(g))
        if (u := r.lit(n, RR + "unit")) is not None:
            put(ATLAS + "unit", _lit(_UNITS.get(u, u)))
        if (dt := r.one(n, RR + "datatype")) is not None:
            put(SH + "datatype", _t(dt))

        is_input = any(True for _ in rr.st.quads_for_pattern(n, ox.NamedNode(RDF + "type"), ox.NamedNode(RR + "Input")))
        fields = r.objs(n, COMPAT + "field")
        own = [f for f in fields if r.one(f, RR + "key") is None]
        vpath = r.one(n, COMPAT + "vehiclePath") or (r.one(own[0], COMPAT + "vehiclePath") if len(own) == 1 else None)
        if vpath is not None:
            put(SH + "path", _nested(rr.st, r, vpath))
        if is_input:
            put(ATLAS + "input", "true")
        elif not fields:
            _compared(rr, n, put, tracks, shapes, class_of, what)
        else:
            _record(rr, n, own, fields, put, tracks, what)

        # a specific check: a track value there turns a pass into "unknown" (rinf-atlas#183)
        for cp in r.objs(n, RR + "checkPath"):
            put(ATLAS + "checkFacet", _lit(tracks.key(r.path(cp), what)))
        for ci in r.objs(n, RR + "checkIgnore"):
            put(ATLAS + "checkIgnore", _t(ci))
        if (cm := r.label(n, RR + "checkMessage")) is not None:
            put(ATLAS + "checkMessage", _lit(cm))

        if (sc := r.one(n, RR + "scope")) is not None and _SCOPE.get(sc.value) not in (None, ATLAS + "AllVehicles"):
            put(ATLAS + "combineOver", f"<{_SCOPE[sc.value]}>")
        if (cb := r.one(n, RR + "combineBy")) is not None and cb.value in _RR_ATLAS and not _default_combine(p, cb.value):
            put(ATLAS + "combineBy", f"<{_RR_ATLAS[cb.value]}>")
        if SH + "datatype" not in p and _numeric(p):
            put(SH + "datatype", f"<{XSD}double>")  # Atlas reads a number without one as a double
        for src, dst in ((RR + "vehicleDefault", ATLAS + "vehicleDefault"), (RR + "lengthFrom", ATLAS + "lengthFrom")):
            if (v := r.one(n, src)) is not None:
                put(dst, _t(v))
        for src, dst in ((RR + "anyOf", ATLAS + "anyOf"), (RR + "allOf", ATLAS + "allOf")):
            if (v := r.lit(n, src)) is not None:
                put(dst, _lit(v))
        # what a failure means (rinf-atlas#163): operational, or derogable; technical is the default
        if (cat := r.one(n, RR + "category")) is not None and cat.value == RR + "Operational":
            put(ATLAS + "category", f"<{ATLAS}Operational>")
        if r.lit(n, RR + "derogable") == "true":
            put(ATLAS + "derogable", "true")
        if (tu := r.one(n, RR + "technicalUnless")) is not None:
            put(ATLAS + "technicalUnless", _lit(by_node.get(tu.value) or ""))
        if (nf := r.one(n, RR + "noneFrom")) is not None:
            put(ATLAS + "noneFrom", _lit(by_node.get(nf.value) or ""))
        if (mr := r.label(n, RR + "missingReason")) is not None:
            put(ATLAS + "missingReason", _lit(mr))
        if r.one(n, COMPAT + "whenMissing") is not None and r.one(n, COMPAT + "whenMissing").value == COMPAT + "Fail":
            put(ATLAS + "whenMissing", f"<{ATLAS}Incompatible>")

        for pred in (SH + "path", ATLAS + "option"):  # the vehicle paths and values Atlas stores
            if pred in p:
                p[pred] = [_renamed(v, same) for v in p[pred]]
        p.update(over.get(key, {}))  # Atlas's own: replaces what the shared rule says
        props.append(p)

    head_lines = [f"<{k}> {', '.join(v)}" for k, v in head.items()]
    body = []
    for p in props:
        inner = " ;\n        ".join(f"<{k}> {', '.join(v)}" for k, v in p.items())
        body.append(f"[\n        {inner} ;\n    ]")
    subject = f"<{node.value}>" if isinstance(node, ox.NamedNode) else "[]"
    return (
        f"{subject}\n    "
        + " ;\n    ".join(head_lines)
        + " ;\n    <"
        + SH
        + "property> "
        + " ,\n    ".join(body)
        + " .\n"
    )


def _constraint_of(p: dict) -> str:
    return (p.get(ATLAS + "constraint") or ["<input>"])[0].strip("<>")


def _numeric(p: dict) -> bool:
    c = _constraint_of(p)
    return (ATLAS + "input" in p or c in (ATLAS + "brakingDistance", ATLAS + "record")
            or c.startswith(SH) and c[len(SH):] in ("minInclusive", "maxInclusive", "minExclusive", "maxExclusive"))


def _default_combine(p: dict, combine: str) -> bool:
    """rr:combineBy as Atlas would combine anyway (api compat.combine_by): left out."""
    c = _constraint_of(p)
    if ATLAS + "option" in p:
        return combine == RR + "Union"
    if c == ATLAS + "requires":
        return combine == RR + "All"
    if ATLAS + "input" in p or c in (ATLAS + "brakingDistance", SH + "maxInclusive", SH + "maxExclusive"):
        return combine == RR + "Min"
    if c in (SH + "minInclusive", SH + "minExclusive", ATLAS + "record"):
        return combine == RR + "Max"
    return combine == RR + "Intersection"


def _compared(rr: _Rules, n, put, tracks: _Facets, shapes, class_of: dict, what: str) -> None:
    """A rule compared by value or number: its facets, constraint and value annotations."""
    r = rr.r
    link = r.one(n, RR + "linked")
    facets = tracks
    if link is not None:
        cls = r.one(link, RR + "featureClass")
        lc = class_of.get(cls.value if cls is not None else "")
        if lc is None:
            raise ShapeError(f"{what}: rr:featureClass has no indexed class")
        put(ATLAS + "linkedClass", _lit(lc))
        facets = _Facets(shapes, [lc])
        paths = r.alternatives(r.one(link, RR + "valuePath"))
    else:
        paths = r.alternatives(r.one(n, COMPAT + "edgePath"))
    put(ATLAS + "compareTo", *(_lit(facets.key(x, what)) for x in paths))

    constraint = r.one(n, COMPAT + "constraint")
    braking = r.one(n, RR + "brakingDistance")
    if braking is not None:
        put(ATLAS + "constraint", f"<{ATLAS}brakingDistance>")
        put(ATLAS + "speedFacet", _lit(tracks.key(r.path(r.one(braking, RR + "speedPath")), what)))
        if (src := r.one(braking, RR + "speedFrom")) is not None:
            put(ATLAS + "speedFrom", _lit(r.lit(src, RR + "key")))
        if (cav := r.one(braking, RR + "caveatPath")) is not None:
            put(ATLAS + "caveatFacet", _lit(tracks.key(r.path(cav), what)))
        if (src := r.one(braking, RR + "responseFrom")) is not None:
            put(ATLAS + "responseFrom", _lit(r.lit(src, RR + "key")))
        if (rd := r.one(braking, RR + "responseDefault")) is not None:
            put(ATLAS + "responseDefault", _t(rd))
    elif r.lit(n, RR + "requires") == "true":
        put(ATLAS + "constraint", f"<{ATLAS}requires>")
    else:
        put(ATLAS + "constraint", f"<{constraint.value}>")

    for nv in r.objs(n, COMPAT + "noneValue"):
        put(ATLAS + "noneValue", _t(nv))
    if (wv := r.one(n, RR + "withoutValue")) is not None:
        put(ATLAS + "withoutValue", _t(wv))
        put(ATLAS + "withoutMatches", *(_t(x) for x in r.objs(n, RR + "withoutMatches")))
        if (wl := r.label(n, RR + "withoutLabel")) is not None:
            put(ATLAS + "withoutLabel", _lit(wl))
    for uv in r.objs(n, RR + "unknownValue"):
        put(ATLAS + "unknownValue", _t(uv))
    for iv in r.objs(n, RR + "impliedValue"):
        fk = facets.key(r.path(r.one(iv, RR + "path")), what)
        put(
            ATLAS + "impliedValue",
            f"[ <{ATLAS}facet> {_lit(fk)} ; <{ATLAS}when> {_t(r.one(iv, RR + 'when'))} ; "
            f"<{ATLAS}value> {_t(r.one(iv, RR + 'value'))} ]",
        )
    for va in r.objs(n, RR + "valueAlias"):
        put(
            ATLAS + "valueAlias",
            f"[ <{ATLAS}value> {_t(r.one(va, RR + 'value'))} ; <{ATLAS}sameAs> {_t(r.one(va, RR + 'sameAs'))} ]",
        )
    for af in r.objs(n, RR + "alsoFits"):
        put(
            ATLAS + "alsoFits",
            f"[ <{ATLAS}value> {_t(r.one(af, RR + 'value'))} ; <{ATLAS}fits> {_t(r.one(af, RR + 'fits'))} ]",
        )
    for on in r.objs(n, RR + "option"):
        parts = [f"<{ATLAS}value> {_t(r.one(on, RR + 'choice'))}", f"<{RDFS}label> {_lit(r.label(on, RDFS + 'label'))}"]
        if (o := r.lit(on, SH + "order")) is not None:
            parts.append(f"<{SH}order> {o}")
        parts += [f"<{ATLAS}matches> {_t(x)}" for x in r.objs(on, RR + "matches")]
        parts += [f"<{ATLAS}maybe> {_t(x)}" for x in r.objs(on, RR + "maybe")]
        if r.lit(on, RR + "anyTrack") == "true":
            parts.append(f"<{ATLAS}anyTrack> true")
        if (pv := r.one(on, RR + "pathValue")) is not None:
            parts.append(f"<{ATLAS}pathValue> {_t(pv)}")
        put(ATLAS + "option", "[ " + " ; ".join(parts) + " ]")


def _record(rr: _Rules, n, own: list, fields: list, put, tracks: _Facets, what: str) -> None:
    """A rule over record nodes (compat:field / compat:selectBy on one edgePath): raised
    pantographs (several numeric fields: atlas:record), or the load capabilities (one field of
    concepts, ranked by numbers: atlas:recordFilter, with atlas:termValue)."""
    r = rr.r
    rec_path = r.path(r.one(n, COMPAT + "edgePath"))
    rec_key = tracks.key(rec_path, what)
    rec = tracks.by_key[rec_key]
    names = {x["path"]: x["name"] for x in rec.fields}
    sels = r.objs(n, COMPAT + "selectBy")

    def field_name(node) -> str:
        p = r.path(r.one(node, COMPAT + "edgePath"))
        if p not in names:
            raise ShapeError(f"{what}: record {rec_key!r} has no field with the path {p}")
        return names[p]

    def select() -> str | None:
        if not sels:
            return None
        s = sels[0]
        parts = [f"<{ATLAS}name> {_lit(field_name(s))}", f"<{ATLAS}characteristic> {_lit(r.lit(s, RR + 'key'))}"]
        # rr:capPath: the track's value there caps the selecting speed (atlas:speedFacet)
        parts += [f"<{ATLAS}speedFacet> {_lit(tracks.key(r.path(c), what))}" for c in r.objs(s, RR + "capPath")]
        return "[ " + " ; ".join(parts) + " ]"

    ranks = r.objs(own[0], COMPAT + "rank") if own else []
    if ranks or (own and r.one(own[0], COMPAT + "constraint").value == SH + "hasValue"):
        # one field of concepts: compared with the facet of that field, the rows filtered by speed
        fpath = f"({rec_path}/{r.path(r.one(own[0], COMPAT + 'edgePath'))})"
        put(ATLAS + "compareTo", _lit(tracks.key(fpath, what)))
        c = r.one(own[0], COMPAT + "constraint").value
        put(ATLAS + "constraint", f"<{c if not ranks or len(ranks) == 1 else SH + 'hasValue'}>")
        if len(ranks) == 1:
            for q in rr.st.quads_for_pattern(None, ox.NamedNode(ranks[0].value), None):
                put(ATLAS + "termValue", f"[ <{ATLAS}term> <{q.subject.value}> ; <{ATLAS}value> {q.object.value} ]")
        if (factor := r.lit(own[0], COMPAT + "factor")) is not None:
            put(ATLAS + "pathFactor", repr(1 / float(factor)))
        if (sel := select()) is not None:
            put(
                ATLAS + "recordFilter",
                f"[ <{ATLAS}facet> {_lit(rec_key)} ; <{ATLAS}field> {_lit(field_name(own[0]))} ; <{ATLAS}selectBy> {sel} ]",
            )
        return
    put(ATLAS + "compareTo", _lit(rec_key))
    put(ATLAS + "constraint", f"<{ATLAS}record>")
    for f in fields:
        k = r.lit(f, RR + "key")
        parts = [f"<{ATLAS}name> {_lit(field_name(f))}", f"<{ATLAS}constraint> <{r.one(f, COMPAT + 'constraint').value}>"]
        if k:
            parts.append(f"<{ATLAS}characteristic> {_lit(k)}")
        put(ATLAS + "recordField", "[ " + " ; ".join(parts) + " ]")
    if (sel := select()) is not None:
        put(ATLAS + "selectBy", sel)


def shapes_with_shared_rules(shapes_dir: Path, vendor_dir: Path, work_dir: Path) -> Path:
    """A copy of ``shapes_dir`` whose compatibility.ttl is generated from the vendored rules.ttl
    and its overlay in ``vendor_dir`` (ATLAS_SHARED_RULES, rinf-atlas#176). The copy lives under
    ``work_dir``, named by a digest of its inputs, so an unchanged input reuses it. Rules or terms
    Atlas cannot evaluate yet are left out (``gaps``). Raises ShapeError if a rule does not fit
    Atlas's facets, before anything is installed."""
    from .shapes import load_shapes

    rules = (vendor_dir / "rules.ttl").read_text(encoding="utf-8")
    overlay = (vendor_dir / "compatibility-overlay.ttl").read_text(encoding="utf-8")
    h = hashlib.sha256()
    for f in sorted(shapes_dir.rglob("*.ttl")):
        h.update(f.relative_to(shapes_dir).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    h.update(rules.encode() + b"\0" + overlay.encode())
    out = work_dir / f"shapes-shared-{h.hexdigest()[:16]}"
    if (out / "compatibility.ttl").exists():
        return out
    ttl = compat_turtle(rules, load_shapes(shapes_dir), overlay)
    tmp = work_dir / f".{out.name}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(shapes_dir, tmp)
    (tmp / "compatibility.ttl").write_text(ttl, encoding="utf-8")
    load_shapes(tmp)  # the generated rules must load before they are used
    shutil.rmtree(out, ignore_errors=True)
    tmp.rename(out)
    for old in work_dir.glob("shapes-shared-*"):  # copies for earlier inputs
        if old != out:
            shutil.rmtree(old, ignore_errors=True)
    return out
