"""Which value of its tracks a section of line is coloured by (atlas:rollUp, rinf-atlas#449)."""
import re
import shutil
import struct

import httpx
import pytest
import tripletrail as ox
from atlas import ingest
from atlas.defs import defs
from atlas.shapes import ShapeError, load_shapes
from atlas.tt_store import TripleTrail
from test_ingest2 import G1, REPO, Cfg, Env, needs_tt, server, st  # noqa: F401  (fixtures)

RADIUS, WIRE, SPEED = "minimumHorizontalRadius", "contactLineSystem.minimumContactWireHeight", "maximumPermittedSpeed"
WGS = 'gsp:hasGeometry [ gsp:asWKT "LINESTRING(6.1 49.6, 6.2 49.7)"^^gsp:wktLiteral ]'
SECTIONS = {
    "both": ["era:minimumHorizontalRadius 250 ; era:maximumPermittedSpeed 80 ; era:contactLineSystem [ era:minimumContactWireHeight 5.5e0 ]",
             "era:minimumHorizontalRadius 800 ; era:maximumPermittedSpeed 160 ; era:contactLineSystem [ era:minimumContactWireHeight 4.9e0 ]"],
    "unknown": ["era:minimumHorizontalRadius 0", "era:minimumHorizontalRadius 800"],
    "nothing": ["era:minimumHorizontalRadius 0"],
}


def _data():
    out = []
    for name, tracks in SECTIONS.items():
        out.append(f"<http://ex/{name}> a era:SectionOfLine ; {WGS} .")
        for i, values in enumerate(tracks):
            # the two ways in which RINF says that a track is part of a section
            link = f"<http://ex/{name}{i}> era:isPartOf <http://ex/{name}>" if i else f"<http://ex/{name}> era:hasPart <http://ex/{name}{i}>"
            out.append(f"{link} . <http://ex/{name}{i}> a era:{'RunningTrack' if i else 'Track'} ; {values} .")
    return ("PREFIX era: <http://data.europa.eu/949/> PREFIX gsp: <http://www.opengis.net/ont/geosparql#> "
            f"INSERT DATA {{ GRAPH <{G1}> {{ {' '.join(out)} }} }}")


def _fields(b: bytes):
    """(field number, value) of a protobuf message."""
    i = 0

    def varint():
        nonlocal i
        n = shift = 0
        while True:
            n |= (b[i] & 127) << shift
            shift += 7
            i += 1
            if not b[i - 1] & 128:
                return n
    while i < len(b):
        tag = varint()
        if tag & 7 == 0:
            yield tag >> 3, varint()
        else:
            size = {1: 8, 5: 4}.get(tag & 7) or varint()
            i += size
            yield tag >> 3, b[i - size:i]


def _packed(b: bytes) -> list[int]:
    return [v for _, v in _fields(b"".join(b"\x08" + n for n in re.findall(rb"[\x80-\xff]*[\x00-\x7f]", b, re.S)))]


def _value(b: bytes):
    n, v = next(_fields(b))
    return {1: lambda: v.decode(), 2: lambda: struct.unpack("<f", v)[0], 3: lambda: struct.unpack("<d", v)[0],
            6: lambda: (v >> 1) ^ -(v & 1)}.get(n, lambda: v)()


def _install(server, st, tmp_path, data, shapes=None):  # noqa: F811
    tt = TripleTrail(server, "prod")
    tt.update("DROP ALL")
    tt.update(data)
    st.set_dataset("prod", G1, kind="provider", status="loaded", fingerprint="1")
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    if shapes:
        ing.shapes_dir = lambda: shapes
    assert ing.install_shapes(Env(), force=True)


def _found(server, collection, **q):  # noqa: F811
    r = httpx.get(f"{server}/prod/tiles/features", params={"collection": collection, **q})
    assert r.status_code == 200, r.text
    return sorted(f["iri"].rsplit("/", 1)[-1] for f in r.json()["features"])


def _colours(server, key):  # noqa: F811
    """The value that each section has on the map."""
    x, y = 264, 174  # zoom 9
    r = httpx.get(f"{server}/prod/tiles/all/9/{x}/{y}.mvt", params={"collection": "section-of-line", "color.section-of-line": key})
    assert r.status_code == 200, r.text
    out = {}
    for n, layer in _fields(r.content):
        parts = list(_fields(layer)) if n == 3 else []
        keys, values = [v.decode() for k, v in parts if k == 3], [_value(v) for k, v in parts if k == 4]
        for k, feature in parts:
            if k == 2:
                tags = _packed(next((v for f, v in _fields(feature) if f == 2), b""))
                p = {keys[a]: values[b] for a, b in zip(tags[::2], tags[1::2], strict=True)}
                if "iri" in p:
                    out[p["iri"].rsplit("/", 1)[-1]] = float(p["value"]) if "value" in p else None
    return out


@needs_tt
def test_a_section_takes_the_lowest_known_radius_and_the_highest_speed(server, st, tmp_path):  # noqa: F811
    _install(server, st, tmp_path, _data())
    assert _colours(server, RADIUS) == {"both": 250, "unknown": 800, "nothing": None}
    assert _colours(server, WIRE) == {"both": 4.9, "unknown": None, "nothing": None}
    assert _colours(server, SPEED) == {"both": 160, "unknown": None, "nothing": None}

    # The filter without its class, which the sections take too, agrees with the colour.
    assert _found(server, "section-of-line", **{f"{RADIUS}.max": 300}) == ["both"]
    assert _found(server, "section-of-line", **{f"{RADIUS}.min": 300}) == ["unknown"]
    # The section has the colour classes of the track, for the legend.
    r = httpx.get(f"{server}/prod/tiles/facets", params={"collection": ["section-of-line", "running-track"]}).json()
    [sections, tracks] = [next(f for f in c["facets"] if f["key"] == RADIUS) for c in sorted(r["collections"], key=lambda c: c["collection"], reverse=True)]
    assert [c["upTo"] for c in sections["classes"]] == [c["upTo"] for c in tracks["classes"]]
    assert (sections["title"], sections["unit"]) == (tracks["title"], tracks["unit"])


TRACKS = {"zero": "era:minimumHorizontalRadius 0", "tight": "era:minimumHorizontalRadius 100",
          "wide": "era:minimumHorizontalRadius 800", "none": "era:trackId \"4\""}


@needs_tt
@pytest.mark.parametrize("cls, key", [("RunningTrack", "running-track"), ("Track", "track"), ("Siding", "siding")])
def test_a_radius_of_0_is_no_value_on_the_map(server, st, tmp_path, cls, key):  # noqa: F811
    """rinf-atlas#455, planning/decisions/0012"""
    _install(server, st, tmp_path, "PREFIX era: <http://data.europa.eu/949/> PREFIX gsp: <http://www.opengis.net/ont/geosparql#> "
             f"INSERT DATA {{ GRAPH <{G1}> {{ " + " ".join(f"<http://ex/{n}> a era:{cls} ; {WGS} ; {v} ." for n, v in TRACKS.items()) + " } }")
    assert _found(server, key, **{f"{RADIUS}.max": 150}) == ["tight"]
    assert _found(server, key, **{f"{RADIUS}.missing": "true"}) == ["none", "zero"]
    [c] = httpx.get(f"{server}/prod/tiles/facets", params={"collection": key, "missing": "true"}).json()["collections"]
    [f] = [f for f in c["facets"] if f["key"] == RADIUS]
    assert (f["missing"]["count"], f["withValue"], f["min"], f["classes"][0]["count"], len(f["classes"])) == (2, 2, 100, 1, 8)

    # The OGC API has what is published, and what the app's links ask it for.
    def items(**q):
        r = httpx.get(f"{server}/prod/ogc/collections/{key}/items", params=q, headers={"Accept": "application/geo+json"})
        assert r.status_code == 200, r.text
        return {f["id"].rsplit("/", 1)[-1].rsplit("%2F", 1)[-1]: f["properties"].get(RADIUS) for f in r.json()["features"]}
    assert items() == {"zero": 0, "tight": 100, "wide": 800, "none": None}
    assert set(items(filter=f"{RADIUS} <= 150 AND {RADIUS} <> 0")) == {"tight"}
    assert set(items(filter=f"({RADIUS} IS NULL OR {RADIUS} = 0)")) == {"none", "zero"}


@needs_tt
def test_a_section_keeps_a_colour_when_only_the_unknown_value_is_said(server, st, tmp_path):  # noqa: F811
    shapes = tmp_path / "shapes"
    shutil.copytree(REPO / "shapes", shapes)
    for name in ("running-track.ttl", "track.ttl"):
        f = shapes / name
        f.write_text(f.read_text().replace('atlas:rollUp "lowest" ;', ""))
    _install(server, st, tmp_path, _data(), shapes)
    assert _colours(server, RADIUS) == {"both": 800, "unknown": 800, "nothing": None}


def test_the_shapes_that_ship():
    s = load_shapes(REPO / "shapes")
    rolled = {(f["class"], f["key"]) for f in defs(s)["facets"] if f.get("roll_up") == "lowest"}
    assert rolled == {(c, k) for c in ("running-track", "track") for k in (RADIUS, WIRE)}
    unknown = {(f["class"], f["key"]) for f in defs(s)["facets"] if f.get("unknown_values") == [0]}
    assert unknown == {(c, RADIUS) for c in ("running-track", "track", "siding")}
    # The app colours a section by its tracks only where it has no facet of its own.
    assert not {RADIUS, WIRE} & {f.key for c in s.classes if c.key == "section-of-line" for f in c.facets}
    g = ox.Store()
    g.load(ingest.roll_up_facets(s).encode(), ox.RdfFormat.TURTLE)
    selects = [q.object.value for q in g.quads_for_pattern(None, ox.NamedNode("http://w3id.org/tripletrail/shapes#select"), None)]
    assert len(selects) == 2 and sum("FILTER(?v != 0)" in q for q in selects) == 1


SHAPES = """
PREFIX atlas: <https://rinf-atlas.matdata.eu/ns#>
PREFIX sh: <http://www.w3.org/ns/shacl#>
PREFIX ex: <http://ex/>
ex:s a sh:NodeShape ; atlas:key "section-of-line" ; sh:targetClass ex:S .
ex:a a sh:NodeShape ; atlas:key "running-track" ; sh:targetClass ex:A ; atlas:geometryFrom ex:part ;
  sh:property [ sh:path ex:r ; atlas:facet "r" ; %s ] .
ex:b a sh:NodeShape ; atlas:key "%s" ; sh:targetClass ex:B ; atlas:geometryFrom ex:part ;
  sh:property [ sh:path ex:r ; atlas:facet "r" ; %s ] .
"""
LOWEST = 'atlas:kind "range" ; atlas:rollUp "lowest"'


@pytest.mark.parametrize("a, key, b, error", [
    (LOWEST, "track", LOWEST, None),
    (LOWEST, "siding", 'atlas:kind "range"', None),  # part of a station
    (LOWEST.replace("lowest", "average"), "track", LOWEST, 'must be "lowest"'),
    (LOWEST.replace("range", "terms"), "track", LOWEST, "needs a range facet"),
    (LOWEST, "track", 'atlas:kind "range"', "same section of line"),
    (LOWEST, "track", LOWEST + " ; atlas:unknownValue 0", "same section of line"),
    (LOWEST, "siding", LOWEST, "parts of a section of line"),
    (LOWEST + ' ; atlas:unknownValue "none"', "track", LOWEST, "needs a range facet and numbers"),
    (LOWEST.replace('atlas:kind "range"', 'atlas:kind "terms"').split(" ; ")[0] + " ; atlas:unknownValue 0", "track", LOWEST, "needs a range facet and numbers"),
    ('atlas:kind "range" ; atlas:unknownValue 0', "track", 'atlas:kind "range" ; atlas:unknownValue 0', None),
])
def test_what_the_shapes_can_say(tmp_path, a, key, b, error):
    (tmp_path / "x.ttl").write_text(SHAPES % (a, key, b))
    if error:
        with pytest.raises(ShapeError, match=error):
            load_shapes(tmp_path)
    else:
        assert ingest.roll_up_facets(load_shapes(tmp_path)).count("tts:select") == 1
