"""RINF Routing's rule file as RINF Atlas's vehicle compatibility rules (rinf-atlas#176).

RINF Atlas and RINF Routing check compatibility with the same rules. The rules live in
RINF Routing's ``rules/rules.ttl`` (compat: rules with rr: annotations), vendored pinned in
``third_party/rinf-routing/`` (see its VERSION and scripts/sync-rules.sh). This module turns
them into the sh:property nodes of the compatibility shape that ``shapes.load_shapes`` reads,
so the SQL compiler, the API and the web keep working unchanged.

- A rule's compat:edgePath becomes the atlas:compareTo facet whose sh:path is the same path
  (the branches of an sh:alternativePath each their own facet). A path no indexed facet has is
  a ShapeError.
- What Atlas does not take over is in NOT_TAKEN: whole rules, and single terms of a rule. A test
  compares it with gaps(), so that nothing is left out without a word (rinf-atlas#278).
- What only Atlas needs (facet keys of record fields, the speed facets that cap a selected
  speed, the units it shows, the option values its saved profiles use) comes from an overlay:
  the compatibility shape itself, with atlas:sharedRules and one sh:property per characteristic
  holding only those predicates. An overlay predicate replaces the generated one.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import tripletrail as ox

from .shapes import ATLAS, RDF, RDFS, SH, XSD, ShapeError, _Reader

RR = "http://w3id.org/rinf-routing/ns#"
COMPAT = "http://w3id.org/tripletrail/compat#"
IN_COUNTRY = "<http://data.europa.eu/949/inCountry>"  # the track's country, for rr:fitsInCountry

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


# What Atlas does not take over from rules.ttl, with the reason (rinf-atlas#278, decision 0002): a
# whole rule (key -> reason), or terms of a rule (key -> {place: reason}, a place as in gaps()). A
# term may only be left out when the result without it is the same or stricter: leaving it out must
# never make a track compatible that is not, or that is unknown. Otherwise leave out the whole rule.
NOT_TAKEN: dict[str, str | dict[str, str]] = {
    "snowIceHail": "a rule of its own, which comes next (rinf-atlas#213)",
    "trafficCode": "freight on high-speed lines: not asked for in Atlas yet",
    "wheelSetGauge": {
        "whenNotApplicable": "the same: a track without a value is unknown, whatever it says is not applicable",
    },
    "energySupplySystem": {
        "whenNotApplicable": "the same: a track without a value is unknown, whatever it says is not applicable",
        "impliedValue/over": "the same: Atlas always counts an implied value, next to what the track states",
        "noneReason": "text only: Atlas says \"Compatible in ... mode\"",
    },
    "contactLineSystemType": {"noneReason": "text only: Atlas says \"Compatible in ... mode\""},
}


# terms of rules.ttl that only RINF Routing's planner reads (its finding categories, mitigations
# and messages): Atlas has its own, so leaving them out is no gap.
_PLANNER_ONLY = {"mitigation", "group", "messageWhenMissing", "selectBy/messageWhenMissing"}

# every place this adapter reads: the terms on the path from the rule. A term rules.ttl gains
# later, or uses in another place, is a gap (rinf-atlas#197, #278).
_READ = {place for under, terms in {
    "": "allOf alsoFits anyOf brakingDistance category checkIgnore checkMessage checkOnly checkPath checkWhere combineBy constraint "
        "datatype derogable edgePath estimateNote estimateWithout field fitsInCountry impliedValue key lengthFrom "
        "linked mayMatch messageWhenMaybe missingReason noneFrom noneValue notApplicableReason notApplicableWhen option order paramGroup requires "
        "scope selectBy technicalUnless trackNoneReason unit unknownValue valueAlias vehicleDefault vehiclePath "
        "whenMissing withoutLabel withoutMatches withoutValue",
    "alsoFits/": "fits value",
    "checkWhere/": "path value",
    "brakingDistance/": "caveatPath declaredFrom gradientPath responseDefault responseFrom speedFrom speedPath "
                        "stoppingDistanceFrom stoppingSpeedFrom",
    "field/": "constraint edgePath factor key noLimitFor rank vehiclePath",
    "fitsInCountry/": "fits inCountry value",
    "impliedValue/": "path value when",
    "linked/": "featureClass path valuePath",
    "mayMatch/": "maybe value",
    "notApplicableWhen/": "key rule value",
    "option/": "anyTrack choice matches maybe noCheck pathValue",
    "selectBy/": "capPath constraint edgePath key unknownValue vehiclePath",
    "valueAlias/": "sameAs value",
}.items() for place in (under + t for t in terms.split())}


def gaps(rules_ttl: str) -> dict[str, list[str]]:
    """Per rule key, the rr: and compat: terms the adapter does not read, each by its place in the
    rule (`impliedValue/over`), nested nodes included. NOT_TAKEN says why for each."""
    rr = _Rules(rules_ttl)
    out: dict[str, set[str]] = {}

    def look(node, under: str, found: set[str]) -> None:
        for q in rr.st.quads_for_pattern(node, None, None):
            term = q.predicate.value
            if not term.startswith((RR, COMPAT)):
                continue
            place = under + term.removeprefix(RR).removeprefix(COMPAT)
            if place in _PLANNER_ONLY:
                continue
            if place not in _READ:
                found.add(place)  # what is below it is left out with it
            elif isinstance(q.object, ox.BlankNode) and not place.endswith(("Path", "/path")):
                look(q.object, place + "/", found)

    for rr_node in rr.rules():
        found: set[str] = set()
        look(rr_node, "", found)
        if found:
            out[rr.key_of(rr_node)] = found
    return {k: sorted(v) for k, v in out.items()}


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
        key = rr.key_of(n)
        if isinstance(NOT_TAKEN.get(key), str):
            continue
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
            _options(r, n, put)  # an input with choices (the train's service)
        elif not fields:
            _compared(rr, n, put, tracks, shapes, class_of, what)
        else:
            _record(rr, n, own, fields, put, tracks, what)

        # a specific check: a track value there turns a pass into "unknown" (rinf-atlas#183)
        where = r.one(n, RR + "checkWhere")  # only where what the check path leads to has this value (a detector)
        for cp in r.objs(n, RR + "checkPath"):
            path = r.path(cp) if where is None else f"({r.path(cp)}/{r.path(r.one(where, RR + 'path'))})"
            put(ATLAS + "checkFacet", _lit(tracks.key(path, what)))
        if where is not None:
            put(ATLAS + "checkValue", _t(r.one(where, RR + "value")))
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
        if (ew := r.one(n, RR + "estimateWithout")) is not None:
            put(ATLAS + "estimateWithout", _lit(by_node.get(ew.value) or ""))
        if (en := r.label(n, RR + "estimateNote")) is not None:
            put(ATLAS + "estimateNote", _lit(en))
        if (tu := r.one(n, RR + "technicalUnless")) is not None:
            put(ATLAS + "technicalUnless", _lit(by_node.get(tu.value) or ""))
        if (nf := r.one(n, RR + "noneFrom")) is not None:
            put(ATLAS + "noneFrom", _lit(by_node.get(nf.value) or ""))
        if (mr := r.label(n, RR + "missingReason")) is not None:
            put(ATLAS + "missingReason", _lit(mr))
        if r.one(n, COMPAT + "whenMissing") is not None and r.one(n, COMPAT + "whenMissing").value == COMPAT + "Fail":
            put(ATLAS + "whenMissing", f"<{ATLAS}Incompatible>")
        if (wm := r.one(n, RR + "whenMissing")) is not None and wm.value == RR + "NotApplicable":
            put(ATLAS + "whenMissing", f"<{ATLAS}NotApplicable>")
        for na in r.objs(n, RR + "notApplicableWhen"):
            if (other := r.one(na, RR + "rule")) is not None:  # where that rule gives a result, it is checked instead
                put(ATLAS + "notApplicableWhen", f"[ <{ATLAS}rule> {_lit(by_node.get(other.value) or '')} ]")
                continue
            put(ATLAS + "notApplicableWhen", f"[ <{ATLAS}characteristic> {_lit(r.lit(na, RR + 'key'))} ; "
                                             f"<{ATLAS}value> {_t(r.one(na, RR + 'value'))} ]")
        if ATLAS + "notApplicableWhen" in p and (nr := r.label(n, RR + "notApplicableReason")) is not None:
            put(ATLAS + "notApplicableReason", _lit(nr))

        for pred in (SH + "path", ATLAS + "option", ATLAS + "notApplicableWhen"):  # vehicle paths and values Atlas stores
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
    return (ATLAS + "input" in p and ATLAS + "option" not in p or c in (ATLAS + "brakingDistance", ATLAS + "record", ATLAS + "checkOnly")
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
        if (gp := r.one(braking, RR + "gradientPath")) is not None:
            put(ATLAS + "gradientFacet", _lit(tracks.key(r.path(gp), what)))
        if (src := r.one(braking, RR + "responseFrom")) is not None:
            put(ATLAS + "responseFrom", _lit(r.lit(src, RR + "key")))
        if (src := r.one(braking, RR + "declaredFrom")) is not None:
            put(ATLAS + "declaredFrom", _lit(r.lit(src, RR + "key")))
        # the operator's own stopping distance and the speed it is from (rinf-routing#349)
        if (src := r.one(braking, RR + "stoppingDistanceFrom")) is not None:
            put(ATLAS + "stoppingDistanceFrom", _lit(r.lit(src, RR + "key")))
        if (src := r.one(braking, RR + "stoppingSpeedFrom")) is not None:
            put(ATLAS + "stoppingSpeedFrom", _lit(r.lit(src, RR + "key")))
        if (rd := r.one(braking, RR + "responseDefault")) is not None:
            put(ATLAS + "responseDefault", _t(rd))
    elif r.lit(n, RR + "requires") == "true":
        put(ATLAS + "constraint", f"<{ATLAS}requires>")
    elif r.lit(n, RR + "checkOnly") == "true":
        put(ATLAS + "constraint", f"<{ATLAS}checkOnly>")
    else:
        put(ATLAS + "constraint", f"<{constraint.value}>")

    # with rr:trackNoneReason the "none" values are about the track, which then asks for nothing
    track_none = r.label(n, RR + "trackNoneReason")
    for nv in r.objs(n, COMPAT + "noneValue"):
        put(ATLAS + ("noneValue" if track_none is None else "trackNoneValue"), _t(nv))
    if track_none is not None:
        put(ATLAS + "trackNoneReason", _lit(track_none))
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
            *(f"[ <{ATLAS}value> {_t(r.one(af, RR + 'value'))} ; <{ATLAS}fits> {_t(x)} ]"
              for x in r.objs(af, RR + "fits")),
        )
    values = lambda node, p: ", ".join(sorted(_t(x) for x in r.objs(node, p)))  # noqa: E731
    for fc in r.objs(n, RR + "fitsInCountry"):
        put(
            ATLAS + "fitsInCountry",
            f"[ <{ATLAS}value> {_t(r.one(fc, RR + 'value'))} ; <{ATLAS}fits> {values(fc, RR + 'fits')} ; "
            f"<{ATLAS}facet> {_lit(tracks.key(IN_COUNTRY, what))} ; "
            f"<{ATLAS}inCountry> {values(fc, RR + 'inCountry')} ]",
        )
    for mm in r.objs(n, RR + "mayMatch"):
        put(ATLAS + "mayMatch", f"[ <{ATLAS}value> {_t(r.one(mm, RR + 'value'))} ; <{ATLAS}maybe> {values(mm, RR + 'maybe')} ]")
    if (text := r.label(n, RR + "messageWhenMaybe")) is not None:
        put(ATLAS + "messageWhenMaybe", _lit(text))
    _options(r, n, put)


def _options(r: _Reader, n, put) -> None:
    """rr:option as atlas:option (a rule's vehicle choices, or an input's such as the service)."""
    for on in r.objs(n, RR + "option"):
        parts = [f"<{ATLAS}value> {_t(r.one(on, RR + 'choice'))}", f"<{RDFS}label> {_lit(r.label(on, RDFS + 'label'))}"]
        if (o := r.lit(on, SH + "order")) is not None:
            parts.append(f"<{SH}order> {o}")
        parts += [f"<{ATLAS}matches> {_t(x)}" for x in r.objs(on, RR + "matches")]
        parts += [f"<{ATLAS}maybe> {_t(x)}" for x in r.objs(on, RR + "maybe")]
        if r.lit(on, RR + "anyTrack") == "true":
            parts.append(f"<{ATLAS}anyTrack> true")
        if r.lit(on, RR + "noCheck") == "true":
            parts.append(f"<{ATLAS}noCheck> true")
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
        parts += [f"<{ATLAS}unknownValue> {_t(v)}" for v in r.objs(s, RR + "unknownValue")]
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
        if len(ranks) > 1:
            # concepts ordered by several numbers (an EN 15528 line category by its axle load and its mass
            # per metre): a value also fits every one that is at least as high in each of them
            if r.one(own[0], COMPAT + "constraint").value != SH + "minInclusive":
                raise ShapeError(f"{what}: several ranks need sh:minInclusive")
            limits = [{q.subject.value: float(q.object.value) for q in rr.st.quads_for_pattern(None, k, None)} for k in ranks]
            known = sorted(set.intersection(*map(set, limits)))
            for a in known:
                put(ATLAS + "alsoFits", *(f"[ <{ATLAS}value> <{a}> ; <{ATLAS}fits> <{b}> ]" for b in known
                                          if a != b and all(at[b] >= at[a] for at in limits)))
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
        if (alone := r.one(f, RR + "noLimitFor")) is not None:
            parts.append(f"<{ATLAS}noLimitFor> {_t(alone)}")
        put(ATLAS + "recordField", "[ " + " ; ".join(parts) + " ]")
    if (sel := select()) is not None:
        put(ATLAS + "selectBy", sel)


GENERATED = """# GENERATED from third_party/rinf-routing/rules.ttl and compatibility-overlay.ttl by
# `python -m atlas.shared_rules` (scripts/sync-rules.sh runs it): do not edit. RINF Atlas checks
# vehicles with RINF Routing's shared rules (rinf-atlas#176); Atlas's own part (track classes,
# vehicle IRIs it already stores, aliases) is the overlay, which also documents the annotations.
"""


def generate(shapes_dir: Path, vendor_dir: Path) -> str:
    """shapes/compatibility.ttl as generated from the vendored rules.ttl and its overlay, checked
    against the facet shapes of ``shapes_dir`` (its compatibility.ttl is not read). Raises
    ShapeError if a rule does not fit Atlas's facets or the result does not load."""
    import tempfile

    from .shapes import load_shapes

    rules = (vendor_dir / "rules.ttl").read_text(encoding="utf-8")
    overlay = (vendor_dir / "compatibility-overlay.ttl").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        facets = Path(tmp) / "shapes"
        shutil.copytree(shapes_dir, facets, ignore=shutil.ignore_patterns("compatibility.ttl"))
        ttl = GENERATED + "\n" + compat_turtle(rules, load_shapes(facets), overlay)
        (facets / "compatibility.ttl").write_text(ttl, encoding="utf-8")
        load_shapes(facets)  # the generated rules must load
    return ttl


def main(argv: list[str] | None = None) -> int:
    import argparse

    root = Path.cwd()  # the repository
    ap = argparse.ArgumentParser(description="Generate shapes/compatibility.ttl from the shared rules.")
    ap.add_argument("--shapes", type=Path, default=root / "shapes")
    ap.add_argument("--vendor", type=Path, default=root / "third_party" / "rinf-routing")
    ap.add_argument("--check", action="store_true", help="fail if the file is not up to date")
    a = ap.parse_args(argv)
    ttl = generate(a.shapes, a.vendor)
    target = a.shapes / "compatibility.ttl"
    if a.check:
        if not target.exists() or target.read_text(encoding="utf-8") != ttl:
            print(f"{target} is not up to date: run python -m atlas.shared_rules")
            return 1
        return 0
    target.write_text(ttl, encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
