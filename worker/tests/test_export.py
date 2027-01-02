"""Resolved exports from the mirror, no database: `python -m pytest worker/tests/test_export.py`."""
import csv
import gzip
import html
import io
import json
import re
import sqlite3
import zipfile
from pathlib import Path

import pytest
import tripletrail as ox
from atlas import rdfout
from atlas.exporter import (
    LONG_HEADER,
    Job,
    Request,
    _long_rows,
    write_csv,
    write_geojson,
    write_gpkg,
    write_rdf,
    write_xlsx,
)
from atlas.mirror import prepare
from atlas.profiles import Column, cell, generate_profile, load_profiles, values_at, words
from atlas.resolve import Lit, Node, Ref, Resolver, element_classes

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
ERA = "http://data.europa.eu/949/"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
GRAPH = "http://data.europa.eu/949/graph/0082"
SHAPES_GRAPH = "http://data.europa.eu/949/graph/rinf/shacl"
ONTOLOGY_GRAPH = "http://data.europa.eu/949/graph/ontology"
ELEMENT_CLASSES = [ERA + c for c in ("OperationalPoint", "SectionOfLine", "RunningTrack", "Track", "PlatformEdge",
                                     "Tunnel", "KilometricPost", "PrimaryLocation")]


@pytest.fixture(scope="module")
def store(tmp_path_factory) -> ox.Store:
    """The Luxembourg sample as the mirror holds it (blank nodes skolemised), ERA's shapes and class tree."""
    st = ox.Store()
    nt = tmp_path_factory.mktemp("lu") / "lu.nt"
    nt.write_bytes(gzip.open(FIXTURES / "lu-sample.nt.gz").read() + (FIXTURES / "gc-op.nt").read_bytes())
    src = prepare(nt, GRAPH, drop_long=False)
    st.load(path=str(src), format=ox.RdfFormat.N_TRIPLES, to_graph=ox.NamedNode(GRAPH))
    st.load(gzip.open(FIXTURES / "era-shacl.nt.gz").read(), format=ox.RdfFormat.N_TRIPLES, to_graph=ox.NamedNode(SHAPES_GRAPH))
    st.load(path=str(FIXTURES / "era-classes.nt"), format=ox.RdfFormat.N_TRIPLES, to_graph=ox.NamedNode(ONTOLOGY_GRAPH))
    return st


def subjects(store: ox.Store, cls: str) -> list[str]:
    return sorted(q.subject.value for q in store.quads_for_pattern(None, ox.NamedNode(RDF_TYPE), ox.NamedNode(ERA + cls),
                                                                   ox.NamedNode(GRAPH)))


def resolver(store, **kw) -> Resolver:
    return Resolver(store, GRAPH, element_classes(store, ELEMENT_CLASSES),
                    element_labels=lambda iris: {i: "elem " + i.rsplit("/", 1)[-1] for i in iris}, **kw)


def test_components_are_resolved_and_elements_referenced(store):
    sol = subjects(store, "SectionOfLine")[0]
    node = resolver(store).resolve([sol])[sol]
    assert ERA + "SectionOfLine" in node.types
    # net reference -> start point -> LRS coordinate: three hops down, embedded as nodes
    net = node.values(ERA + "netReference")
    assert net and isinstance(net[0], Node) and ERA + "NetLinearReference" in net[0].types
    start = net[0].values(ERA + "startsAt")[0]
    assert isinstance(start, Node) and isinstance(start.values(ERA + "hasLrsCoordinate")[0], Node)
    wkt = values_at(node, [ERA + "netReference", "http://www.opengis.net/ont/geosparql#hasGeometry",
                           "http://www.opengis.net/ont/geosparql#asWKT"])
    assert wkt and isinstance(wkt[0], Lit) and wkt[0].value.startswith("LINESTRING")
    # the tracks and operational points it links to stay references, labelled by the index
    parts = node.values(ERA + "hasPart")
    assert parts and all(isinstance(p, Ref) and p.kind == "element" and p.label.startswith("elem ") for p in parts)
    assert all(isinstance(v, Ref) for v in node.values(ERA + "opStart"))
    # concepts are references too
    nature = node.values(ERA + "solNature")[0]
    assert isinstance(nature, Ref) and nature.kind in ("concept", "external")
    assert sum(1 for _ in node.walk()) > 8


def test_follow_resolves_parts_one_level(store):
    sol = subjects(store, "SectionOfLine")[0]
    node = resolver(store, follow=[ERA + "hasPart"]).resolve([sol])[sol]
    parts = node.values(ERA + "hasPart")
    assert parts and all(isinstance(p, Node) and ERA + "RunningTrack" in p.types for p in parts)
    # ...but the parts' own element links (platforms) are references again
    for track in parts:
        for v in track.values(ERA + "hasPart"):
            assert isinstance(v, Ref)


def test_roots_of_one_batch_are_never_embedded_in_each_other(store):
    sols = subjects(store, "SectionOfLine")
    ops = subjects(store, "OperationalPoint")
    nodes = resolver(store).resolve(sols + ops)
    assert set(nodes) == set(sols + ops)
    for s in sols:
        for v in nodes[s].values(ERA + "opStart") + nodes[s].values(ERA + "hasPart"):
            assert isinstance(v, Ref), "another root must stay a reference"


def test_rdf_outputs_parse_and_cover_the_source(store):
    tracks = subjects(store, "RunningTrack")[:5]
    nodes = resolver(store).resolve(tracks)
    roots = [nodes[t] for t in tracks]
    ttl = b"".join(rdfout.turtle(roots, {tracks[0]: "a comment"}))
    assert ttl.startswith(b"# a comment")
    parsed = ox.Store()
    parsed.load(rdfout.header(["x"]).encode() + ttl, format=ox.RdfFormat.TURTLE)
    nt = ox.Store()
    nt.load(b"".join(rdfout.ntriples(roots)), format=ox.RdfFormat.N_TRIPLES)
    assert len(parsed) == len(nt) > 100
    # every source triple of a root is in the export
    for t in tracks:
        for q in store.quads_for_pattern(ox.NamedNode(t), None, None, ox.NamedNode(GRAPH)):
            assert ox.Quad(q.subject, q.predicate, q.object, ox.DefaultGraph()) in nt, q
    doc = json.loads(b"".join(rdfout.jsonld(roots, meta={"n": 5}, extra={tracks[0]: {"atlas:class": "running-track"}})))
    assert doc["atlas:export"] == {"n": 5} and len(doc["@graph"]) == 5
    first = doc["@graph"][0]
    assert first["@id"] == tracks[0] and first["atlas:class"] == "running-track"
    assert "era:RunningTrack" in first["@type"] and isinstance(first["era:validity"], dict)


def test_blank_nodes_round_trip(tmp_path):
    nt = tmp_path / "b.nt"
    nt.write_text(f"<http://ex/a> <{RDF_TYPE}> <{ERA}OperationalPoint> .\n<http://ex/a> <http://ex/p> _:x .\n"
                  '_:x <http://ex/q> "v" .\n')
    st = ox.Store()
    st.load(path=str(prepare(nt, GRAPH, drop_long=False)), format=ox.RdfFormat.N_TRIPLES, to_graph=ox.NamedNode(GRAPH))
    node = Resolver(st, GRAPH, {ERA + "OperationalPoint"}).resolve(["http://ex/a"])["http://ex/a"]
    comp = node.values("http://ex/p")[0]
    assert isinstance(comp, Node) and comp.bnode
    out = b"".join(rdfout.ntriples([node])).decode()
    assert "_:b" in out and "urn:atlas:bnode" not in out
    assert "<http://ex/a> <http://ex/p> _:b" in out


def test_generated_profile_loads_and_flattens(store, tmp_path):
    text = generate_profile(store, SHAPES_GRAPH, [ONTOLOGY_GRAPH], version="test")
    (tmp_path / "full.ttl").write_text(text, encoding="utf-8")
    profiles = load_profiles(tmp_path)
    assert [p.key for p in profiles] == ["full"]
    full = profiles[0]
    assert ERA + "OperationalPoint" in full.classes and ERA + "RunningTrack" in full.classes
    op = full.classes[ERA + "OperationalPoint"]
    keys = {c.key for c in op.leaves()}
    assert {"opName", "uopid", "opType"} <= keys
    assert "inCountry" in keys, "properties of the era:InfrastructureElement shape are inherited"
    assert {"validity.hasBeginning.inXSDDate", "validity.hasEnd.inXSDDate"} <= keys and "validity" not in keys
    name = next(c for c in op.leaves() if c.key == "opName")
    assert name.rinf == "1.2.0.0.0.1" and name.path == [ERA + "opName"]
    track = full.classes[ERA + "RunningTrack"]
    nested = next(c for c in track.columns if c.key == "contactLineSystem")
    assert nested.children and all(c.key.startswith("contactLineSystem.") for c in nested.children)
    energy = next(c for c in nested.children if c.key.endswith("energySupplySystem"))
    assert energy.label.startswith("Contact line system / ") and energy.rinf == "1.1.1.2.2.1.2"
    # a huge component class (common characteristics subset) is one column, not hundreds
    belongs = next(c for c in track.columns if c.key == "belongsTo")
    assert not belongs.children
    # selecting a parent key selects its sub-columns
    sel = track.select({"contactLineSystem", "trackId"})
    assert {c.key for c in sel} == {"trackId"} | {c.key for c in nested.leaves()}
    # cells from the resolved description
    t = subjects(store, "RunningTrack")[0]
    node = resolver(store).resolve([t])[t]
    assert cell(node, next(c for c in track.leaves() if c.key == "trackId")) == node.values(ERA + "trackId")[0].value
    rows = list(_long_rows(node, {"iri": t, "class": "running-track", "title": None, "graph_iri": GRAPH}, "label"))
    assert rows and len(rows[0]) == len(LONG_HEADER)
    assert any(r[3].startswith("validity.") for r in rows), "long rows carry nested paths"


def test_a_manager_is_named_and_the_label_is_not_repeated(tmp_path):
    (tmp_path / "p.ttl").write_text("""PREFIX atlas: <https://rinf-atlas.matdata.eu/ns#> PREFIX xp: <http://ex/>
PREFIX sh: <http://www.w3.org/ns/shacl#> PREFIX era: <http://data.europa.eu/949/> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
xp:p a atlas:ExportProfile ; atlas:key "p" .
xp:Tunnel a sh:NodeShape ; atlas:profile xp:p ; sh:targetClass era:Tunnel ; sh:property
  [ sh:path rdfs:label ; rdfs:label "Label" ],
  [ sh:path era:infrastructureManager ; rdfs:label "Infrastructure manager" ; sh:node xp:Role ] .
xp:Role a sh:NodeShape ; sh:property [ sh:path era:roleOf ; rdfs:label "Role of" ], [ sh:path rdfs:label ; rdfs:label "Label" ] .
""", encoding="utf-8")
    cols = load_profiles(tmp_path)[0].classes[ERA + "Tunnel"].leaves()
    assert [c.label for c in cols] == ["Infrastructure manager", "Infrastructure manager / Label", "Infrastructure manager / Role of"]
    role = Node(id="http://ex/role", props={ERA + "roleOf": [Lit("0082")]}, label="CFL")
    n = Node(id="http://ex/t", props={ERA + "infrastructureManager": [role]})
    assert [cell(n, c) for c in cols] == ["CFL", "", "0082"]
    assert cell(n, cols[0], values="iri") == "http://ex/role"
    assert cell(n, cols[0], values="both") == "CFL (http://ex/role)"
    role.label = None  # no name known: its address, not the component as text
    assert cell(n, cols[0]) == "http://ex/role"


def test_column_helpers():
    assert words("maxPermittedTrainLength") == "Max permitted train length"
    c = Column(key="a.b", label="A / B", path=["http://ex/a", "http://ex/b"])
    n = Node(id="http://ex/r", props={"http://ex/a": [Node(id="_:1", props={"http://ex/b": [Lit("1"), Lit("2"), Ref("http://ex/c", "concept", "C")]})]})
    assert cell(n, c) == "1; 2; C"
    assert cell(n, c, values="iri") == "1; 2; http://ex/c"
    assert cell(n, c, values="both") == "1; 2; C (http://ex/c)"


CONCEPTS = ERA + "concepts/"


class _Job(Job):
    """An export of one tunnel in a store, without TripleTrail's map API."""

    def __init__(self, st: ox.Store, profiles: list, fmt: str, **options):
        self.store, self.profiles, self.req = st, {p.key: p for p in profiles}, Request(env="prod", format=fmt, **options)
        self._resolvers, self._supers, self.graphs, self.done = {}, None, set(), 0

    def rows(self):
        yield [{"iri": "http://ex/t", "label": "T", "class": "tunnel", "class_iri": ERA + "Tunnel", "graph_iri": GRAPH,
                "title": "Test", "provider": None, "lon": None, "lat": None, "wkt": None, "geojson": None, "wkb": None}]

    def class_defs(self):
        return {"tunnel": {"class_iri": ERA + "Tunnel", "label": "Tunnel"}}

    def present_classes(self):
        return [("tunnel", ERA + "Tunnel")]

    def element_labels(self, iris):
        return {}

    def extent(self, class_key):
        return None

    def progress(self, force=False):
        pass


@pytest.fixture(scope="module")
def described(tmp_path_factory) -> tuple[ox.Store, list]:
    """A dataset that describes its own codes (rinf-atlas#482): one with a label in the vocabulary, one
    without any, and next to them a contact line system, which is a component."""
    st = ox.Store()
    st.load(f"""PREFIX era: <{ERA}> PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
<http://ex/t> a era:Tunnel ; era:inCountry <{CONCEPTS}DEU> ; era:tunnelType <{CONCEPTS}unnamed> ;
  era:contactLineSystem <http://ex/cls> ; era:document <http://ex/doc> .
<{CONCEPTS}DEU> a skos:Concept ; skos:inScheme <{CONCEPTS}countries> .
<{CONCEPTS}unnamed> a skos:Concept ; skos:inScheme <{CONCEPTS}types> .
<{CONCEPTS}AC> a skos:Concept ; skos:inScheme <{CONCEPTS}energy> .
<http://ex/cls> a era:ContactLineSystem ; era:energySupplySystem <{CONCEPTS}AC> ; era:maxTrainCurrent 600 .
<http://ex/doc> a era:Document .""".encode(), format=ox.RdfFormat.TURTLE, to_graph=ox.NamedNode(GRAPH))
    st.load(f"""PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
<{CONCEPTS}DEU> skos:prefLabel "Germany"@en , "Deutschland"@de . <{CONCEPTS}countries> skos:prefLabel "Country"@en .
<{CONCEPTS}types> skos:prefLabel "Tunnel types"@en . <{CONCEPTS}AC> skos:prefLabel "AC 15 kV"@en .""".encode(),
            format=ox.RdfFormat.TURTLE, to_graph=ox.NamedNode(ERA + "graph/vocabulary"))
    folder = tmp_path_factory.mktemp("profile")
    (folder / "p.ttl").write_text("""PREFIX atlas: <https://rinf-atlas.matdata.eu/ns#> PREFIX xp: <http://ex/>
PREFIX sh: <http://www.w3.org/ns/shacl#> PREFIX era: <http://data.europa.eu/949/> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
xp:p a atlas:ExportProfile ; atlas:key "full" .
xp:Tunnel a sh:NodeShape ; atlas:profile xp:p ; sh:targetClass era:Tunnel ; sh:property
  [ sh:path era:inCountry ], [ sh:path era:tunnelType ], [ sh:path era:document ],
  [ sh:path era:contactLineSystem ; sh:node xp:Line ] .
xp:Line a sh:NodeShape ; sh:property [ sh:path era:energySupplySystem ], [ sh:path era:maxTrainCurrent ] .
""", encoding="utf-8")
    return st, load_profiles(folder)


def _table(job: _Job, tmp_path: Path) -> dict[str, str]:
    """{column: value} of the one element in the file of a table or GIS format."""
    keys = [c.key for c in job.columns(job.profile(), ERA + "Tunnel")]
    path = tmp_path / f"{job.req.values}.{job.req.format}"
    if job.req.format == "csv":
        with open(path, "wb") as f:
            write_csv(job, f, 1)
        rows = list(csv.reader(path.read_text("utf-8-sig").splitlines()))
        return dict(zip(keys, rows[1][-len(keys):], strict=True))
    if job.req.format == "xlsx":
        write_xlsx(job, path, 1)
        with zipfile.ZipFile(path) as z:
            text = z.read("xl/worksheets/sheet2.xml").decode()
        cells = [html.unescape("".join(re.findall(r"<t[^>]*>(.*?)</t>", c)) or "".join(re.findall(r"<v>(.*?)</v>", c)))
                 for c in re.findall(r"<c (.*?)(?:</c>|/>)", text.split("</row>")[1])]
        return dict(zip(keys, cells[-len(keys):], strict=True))
    if job.req.format == "geojson":
        with open(path, "wb") as f:
            write_geojson(job, f, 1)
        props = json.loads(path.read_text())["features"][0]["properties"]
        return {k: props.get(k, "") for k in keys}
    write_gpkg(job, path, 1)
    con = sqlite3.connect(path)
    row = con.execute("SELECT * FROM tunnel").fetchone()
    con.close()
    return dict(zip(keys, row[-len(keys):], strict=True))


@pytest.mark.parametrize("fmt", ["csv", "xlsx", "geojson", "gpkg"])
def test_a_table_has_the_codes_that_the_dataset_describes(described, tmp_path, fmt):
    st, profiles = described
    rest = {"tunnelType": CONCEPTS + "unnamed", "document": "http://ex/doc", "contactLineSystem.maxTrainCurrent": "600"}
    assert _table(_Job(st, profiles, fmt), tmp_path) == {
        "inCountry": "Germany", "contactLineSystem.energySupplySystem": "AC 15 kV", **rest}
    assert _table(_Job(st, profiles, fmt, values="iri"), tmp_path) == {
        "inCountry": CONCEPTS + "DEU", "contactLineSystem.energySupplySystem": CONCEPTS + "AC", **rest}


def test_rows_per_value_and_rdf_have_the_codes_that_the_dataset_describes(described):
    st, profiles = described
    out = io.BytesIO()
    write_csv(_Job(st, profiles, "csv", shape="long"), out, 1)
    rows = {r[3]: (r[4], r[5]) for r in csv.reader(out.getvalue().decode("utf-8-sig").splitlines())}
    assert rows["inCountry"] == ("Germany", CONCEPTS + "DEU")
    assert rows["tunnelType"] == ("", CONCEPTS + "unnamed")
    assert rows["contactLineSystem.energySupplySystem"] == ("AC 15 kV", CONCEPTS + "AC")
    assert rows["contactLineSystem.maxTrainCurrent"] == ("600", "")
    assert not [p for p in rows if "inScheme" in p]
    for fmt in ("ttl", "nt", "jsonld"):
        out = io.BytesIO()
        write_rdf(_Job(st, profiles, fmt), out, 1)
        assert all(c in out.getvalue().decode() for c in ("concepts/DEU", "concepts/unnamed", "concepts/AC")), fmt


TIME = "http://www.w3.org/2006/time#"


@pytest.fixture(scope="module")
def periods(tmp_path_factory) -> list:
    """The bundled profile's columns of a period and the net reference."""
    (folder := tmp_path_factory.mktemp("days")).joinpath("p.ttl").write_text(f"""PREFIX atlas: <https://rinf-atlas.matdata.eu/ns#>
PREFIX xp: <http://ex/> PREFIX sh: <http://www.w3.org/ns/shacl#> PREFIX era: <{ERA}> PREFIX time: <{TIME}>
PREFIX gsp: <http://www.opengis.net/ont/geosparql#> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
xp:p a atlas:ExportProfile ; atlas:key "full" .
xp:Tunnel a sh:NodeShape ; atlas:profile xp:p ; sh:targetClass era:Tunnel ; sh:property
  [ sh:path era:netReference ; sh:order 1 ], [ sh:path ( era:netReference gsp:hasGeometry gsp:asWKT ) ; sh:order 2 ],
  [ sh:path ( era:validity time:hasBeginning time:inXSDDate ) ; rdfs:label "Valid from" ; sh:order 3 ],
  [ sh:path ( era:validity time:hasEnd time:inXSDDate ) ; rdfs:label "Valid until" ; sh:order 4 ] .
""", encoding="utf-8")
    return load_profiles(folder)


def _tunnel(rest: str) -> ox.Store:
    st = ox.Store()
    st.load(f"""PREFIX era: <{ERA}> PREFIX time: <{TIME}> PREFIX gsp: <http://www.opengis.net/ont/geosparql#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#> <http://ex/t> a era:Tunnel . {rest}""".encode(),
            format=ox.RdfFormat.TURTLE, to_graph=ox.NamedNode(GRAPH))
    return st


def _period(begin: str = "", end: str = "") -> ox.Store:
    return _tunnel("<http://ex/t> era:validity <http://ex/v> . <http://ex/v> a time:Interval ."
                   + (f"<http://ex/v> time:hasBeginning <http://ex/b> . <http://ex/b> a time:Instant ; {begin} ." if begin else "")
                   + (f"<http://ex/v> time:hasEnd <http://ex/e> . <http://ex/e> a time:Instant ; {end} ." if end else ""))


DATE, STAMP = 'time:inXSDDate "{}"^^xsd:date', 'time:inXSDDateTimeStamp "{}"^^xsd:dateTimeStamp'


@pytest.mark.parametrize(("st", "days"), [
    (_period(DATE.format("2017-11-17"), DATE.format("2078-12-31")), ("2017-11-17", "2078-12-31")),
    (_period(DATE.format("2024-04-26-00:00"), DATE.format("2099-12-31-00:00")), ("2024-04-26", "2099-12-31")),
    # local midnight in UTC is the evening before the day it stands for, also next to a date
    (_period(STAMP.format("1999-12-31T22:00:00+00:00")), ("2000-01-01", "")),
    (_period(DATE.format("2027-01-01") + " ; " + STAMP.format("2026-12-31T23:00:00+00:00")), ("2027-01-01", "")),
    (_period(), ("", "")),
    (_tunnel(""), ("", "")),
], ids=["both", "with a time zone", "only a date-time", "a date and a date-time", "without days", "without a period"])
@pytest.mark.parametrize("fmt", ["csv", "geojson", "gpkg"])
def test_a_period_is_two_days(periods, tmp_path, st, days, fmt):
    row = _table(_Job(st, periods, fmt), tmp_path)
    assert (row["validity.hasBeginning.inXSDDate"] or "", row["validity.hasEnd.inXSDDate"] or "") == days
    assert not any(v and "{" in v for v in row.values())


def test_the_days_are_dates_in_excel_and_geopackage(periods, tmp_path):
    st = _period(DATE.format("2017-11-17"), DATE.format("1899-12-31"))
    write_xlsx(_Job(st, periods, "xlsx"), tmp_path / "x.xlsx", 1)
    with zipfile.ZipFile(tmp_path / "x.xlsx") as z:
        row = z.read("xl/worksheets/sheet2.xml").decode().split("</row>")[1]
        assert 'formatCode="yyyy\\-mm\\-dd"' in z.read("xl/styles.xml").decode().replace("yyyy-mm-dd", "yyyy\\-mm\\-dd")
    assert "<v>43056</v>" in row  # days since 1899-12-30
    assert "1899-12-31" in row    # Excel has no such date: text
    write_gpkg(_Job(st, periods, "gpkg"), tmp_path / "x.gpkg", 1)
    con = sqlite3.connect(tmp_path / "x.gpkg")
    types = {r[1]: r[2] for r in con.execute("PRAGMA table_info(tunnel)")}
    con.close()
    assert types["validity_hasBeginning_inXSDDate"] == types["validity_hasEnd_inXSDDate"] == "DATE"


def test_a_net_reference_does_not_repeat_the_geometry(periods, tmp_path):
    geo = '<http://ex/t> era:netReference <http://ex/n> . <http://ex/n> a era:NetPointReference ; gsp:hasGeometry <http://ex/g> . ' \
          '<http://ex/g> a gsp:Geometry ; gsp:asWKT "POINT (1 2)"^^gsp:wktLiteral . '
    row = _table(_Job(_tunnel(geo), periods, "csv"), tmp_path)
    assert (row["netReference"], row["netReference.hasGeometry.asWKT"]) == ("", "POINT (1 2)")
    # what no other column has, such as the position in kilometres, stays
    st = _tunnel(geo + "<http://ex/n> era:hasLrsCoordinate <http://ex/c> . <http://ex/c> a era:C ; era:offsetFromKilometricPost 85 .")
    row = _table(_Job(st, periods, "csv"), tmp_path)
    assert row["netReference"] == "{hasLrsCoordinate: {offsetFromKilometricPost: 85}}"


def test_rdf_keeps_the_whole_period(periods):
    st = _period(DATE.format("2024-04-26-00:00"), DATE.format("2099-12-31-00:00"))
    out = io.BytesIO()
    write_rdf(_Job(st, periods, "nt"), out, 1)
    assert "2024-04-26-00:00" in out.getvalue().decode() and "hasEnd" in out.getvalue().decode()


def test_every_class_of_the_bundled_profile_has_the_days():
    full = next(p for p in load_profiles(Path(__file__).resolve().parents[2] / "shapes" / "export") if p.key == "full")
    for c in full.classes.values():
        found = [(x.label, x.datatype) for x in c.leaves() if x.path[0] == ERA + "validity"]
        assert found == [(label, "http://www.w3.org/2001/XMLSchema#date") for label in ("Valid from", "Valid until")], c.label
