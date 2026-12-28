"""Data quality: what `tripletrail validate` finds with every kind of constraint, the run's
fingerprint and the report (no database, no network)."""
import os
import shutil
from dataclasses import replace

import pytest
import tripletrail as ox
from atlas import config, mirror, quality, shacl, tt_shacl

SH = shacl.SH
G = "http://ex/graph/data"
ONTO = "http://ex/graph/ontology"
SHAPES = "http://ex/graph/shapes"
EXE = shutil.which(os.environ.get("ATLAS_TRIPLETRAIL_BIN", "tripletrail"))
needs_tt = pytest.mark.skipif(EXE is None, reason="the tripletrail command is not installed")

ONTOLOGY = """
@prefix ex: <http://ex/> . @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:Station rdfs:subClassOf ex:Point .
ex:Point rdfs:subClassOf ex:Element .
ex:Concept1 a ex:OpType . ex:Concept2 a ex:OpType .
"""

SHAPES_TTL = """
@prefix ex: <http://ex/> . @prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> . @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

ex:PointShape a sh:NodeShape ; sh:targetClass ex:Point ;
  sh:property ex:Name, ex:Length, ex:Kind, ex:Code, ex:Label, ex:Prev, ex:Next, ex:Parts ;
  sh:sparql ex:NoSelfLink, ex:NeedsComment .
ex:Name a sh:PropertyShape ; sh:path ex:name ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:string ;
  sh:message "A point needs exactly one name." .
ex:Length a sh:PropertyShape ; sh:path ex:length ; sh:datatype xsd:double ; sh:minInclusive 0 ; sh:maxInclusive 1000 ;
  sh:severity sh:Warning .
ex:Kind a sh:PropertyShape ; sh:path ex:kind ; sh:class ex:OpType ; sh:nodeKind sh:IRI .
ex:Code a sh:PropertyShape ; sh:path ex:code ; sh:pattern "^[A-Z]{2}[0-9]+$" ; sh:maxLength 6 ;
  sh:or ( [ sh:datatype xsd:string ] [ sh:datatype xsd:token ] ) .
ex:Label a sh:PropertyShape ; sh:path rdfs:label ; sh:uniqueLang true ; sh:severity sh:Info .
ex:Prev a sh:PropertyShape ; sh:path ex:prev ; sh:disjoint ex:next .
ex:Next a sh:PropertyShape ; sh:path [ sh:inversePath ex:prev ] ; sh:maxCount 1 .
ex:Parts a sh:PropertyShape ; sh:path ex:hasPart ;
  sh:qualifiedValueShape [ sh:class ex:Station ] ; sh:qualifiedMaxCount 1 .
ex:NoSelfLink a sh:SPARQLConstraint ; sh:message "{$this} links to itself" ;
  sh:prefixes ex:prefixes ;
  sh:select "SELECT $this ?value WHERE { $this ex:prev ?value . FILTER(?value = $this) }" .
ex:NeedsComment a sh:SPARQLConstraint ; sh:message "No comment" ;
  sh:prefixes ex:prefixes ;
  sh:select "SELECT $this WHERE { FILTER NOT EXISTS { $this rdfs:comment ?c } }" .
ex:prefixes sh:declare [ sh:prefix "ex" ; sh:namespace "http://ex/"^^xsd:anyURI ] ,
                       [ sh:prefix "rdfs" ; sh:namespace "http://www.w3.org/2000/01/rdf-schema#"^^xsd:anyURI ] .

ex:UntypedShape a sh:NodeShape ;
  sh:target [ a sh:SPARQLTarget ; sh:prefixes ex:prefixes ;
              sh:select "SELECT ?this WHERE { ?this ex:prev ?x . FILTER NOT EXISTS { ?this a ?t } }" ] ;
  sh:nodeKind sh:BlankNode ; sh:message "Untyped resource" .

ex:ClosedShape a sh:NodeShape ; sh:targetClass ex:Closed ; sh:closed true ;
  sh:ignoredProperties ( <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> ) ;
  sh:property [ sh:path ex:name ] .
"""

DATA = """
@prefix ex: <http://ex/> . @prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:good a ex:Station ; ex:name "Good" ; ex:length "12.5"^^xsd:double ; ex:kind ex:Concept1 ; ex:code "BE123" ;
  rdfs:label "Good"@en, "Goed"@nl ; rdfs:comment "ok" ; ex:hasPart ex:good .
ex:bad a ex:Point ; ex:name "A", "B" ; ex:length "12"^^xsd:integer, 5000.0 ; ex:kind ex:Nope, "x" ;
  ex:code "be1234567" ; rdfs:label "x"@en, "y"@en ; ex:prev ex:bad, ex:good ; ex:next ex:good ;
  ex:hasPart ex:good, ex:s2 .
ex:s2 a ex:Station ; ex:name "S2" ; rdfs:comment "c" .
ex:other ex:prev ex:good .
ex:c1 a ex:Closed ; ex:name "n" ; ex:extra 1 .
ex:noname a ex:Point .
"""


def _store(tmp_path, skolem_shapes: bool = False) -> ox.Store:
    st = ox.Store()
    st.load(ONTOLOGY.encode(), format=ox.RdfFormat.TURTLE, to_graph=ox.NamedNode(ONTO))
    st.load(DATA.encode(), format=ox.RdfFormat.TURTLE, to_graph=ox.NamedNode(G))
    if skolem_shapes:  # as the worker mirrors it: blank nodes rewritten to urn:atlas:bnode: IRIs
        nt = tmp_path / "shapes.nt"
        nt.write_bytes(ox.serialize(ox.parse(SHAPES_TTL.encode(), format=ox.RdfFormat.TURTLE),
                                    format=ox.RdfFormat.N_TRIPLES))
        mirror.replace_graph(st, SHAPES, nt)
    else:
        st.load(SHAPES_TTL.encode(), format=ox.RdfFormat.TURTLE, to_graph=ox.NamedNode(SHAPES))
    return st


def _results(run):
    return {(r.focus, r.shape.rsplit("/", 1)[-1], r.component[len(SH):].replace("ConstraintComponent", ""),
             r.value) for r in run.results}


def _validate(st, tmp_path, limits=None):
    return tt_shacl.validate_graph(st, G, SHAPES, [ONTO], limits or shacl.Limits(), str(tmp_path / "tt"), EXE)


@needs_tt
@pytest.mark.parametrize("skolem", [False, True])
def test_core_and_sparql_constraints(tmp_path, skolem):
    run = _validate(_store(tmp_path, skolem), tmp_path)
    res = _results(run)
    bad, good = "<http://ex/bad>", "<http://ex/good>"
    expected = {
        (bad, "Name", "MaxCount", None),
        ("<http://ex/noname>", "Name", "MinCount", None),
        (bad, "Length", "Datatype", '"12"^^<http://www.w3.org/2001/XMLSchema#integer>'),
        (bad, "Length", "MaxInclusive", '"5000.0"^^<http://www.w3.org/2001/XMLSchema#decimal>'),  # as loaded
        (bad, "Length", "Datatype", '"5000.0"^^<http://www.w3.org/2001/XMLSchema#decimal>'),
        (bad, "Kind", "Class", "<http://ex/Nope>"),
        (bad, "Kind", "Class", '"x"'),
        (bad, "Kind", "NodeKind", '"x"'),
        (bad, "Code", "Pattern", '"be1234567"'),
        (bad, "Code", "MaxLength", '"be1234567"'),
        (bad, "Label", "UniqueLang", None),
        (bad, "Prev", "Disjoint", good),
        (good, "Next", "MaxCount", None),  # ex:bad and ex:other both point to it (inverse path)
        (bad, "Parts", "QualifiedMaxCount", None),
        # the focus node is the value of a constraint that binds no ?value
        (bad, "PointShape", "SPARQL", bad),
        ("<http://ex/noname>", "PointShape", "SPARQL", "<http://ex/noname>"),
        ("<http://ex/other>", "UntypedShape", "NodeKind", "<http://ex/other>"),  # SPARQL target
        ("<http://ex/c1>", "ClosedShape", "Closed", '"1"^^<http://www.w3.org/2001/XMLSchema#integer>'),
    }
    assert res == expected
    assert not run.unsupported
    msgs = {r.message for r in run.results if r.focus == bad and r.component.endswith("SPARQLConstraintComponent")}
    assert msgs == {"http://ex/bad links to itself", "No comment"}  # {$this} filled in
    assert run.totals[shacl.WARNING] == 3 and run.totals[shacl.INFO] == 1
    nxt = next(r for r in run.results if r.shape.endswith("/Next"))
    assert nxt.path == "^<http://ex/prev>" and nxt.path_ttl == "[ sh:inversePath <http://ex/prev> ]"


def test_run_fingerprint_of_the_default_settings_stays_the_same():
    """A server validates every dataset again when this value changes (46 minutes for all of PROD):
    change it only together with TT_CHECK_VERSION, when the results change."""
    q = config.Quality()
    assert quality.run_fingerprint(q, "abc", "g1 1") == "318f1e6982f1bd6d91c05e6ffdaa7bc49f5db1785954bb2c4b82bd5f6a647d0a"
    assert quality.run_fingerprint(replace(q, exclude_shapes=[]), "abc") == "83e2cc523c64e54422a45413de6d057fdaedb51c42d474bd6dc8a0fa854ffc33"


def test_run_fingerprint_follows_exclusions_and_vocabularies():
    def fp(*excluded, shapes="abc", vocab=""):
        return quality.run_fingerprint(config.Quality(exclude_shapes=list(excluded)), shapes, vocab)
    assert fp("x", shapes=None) is None
    assert fp("x", "y") == fp("y", "x")
    assert len({fp(), fp("x"), fp("x", "y"), fp(shapes="abd"), fp(vocab="g1 1"), fp(vocab="g1 2")}) == 6


@needs_tt
def test_derived_datatypes_are_kept(tmp_path):
    """The TripleTrail store keeps xsd:unsignedInt and xsd:dateTimeStamp as loaded (Oxigraph
    stored them as xsd:integer and xsd:dateTime): sh:datatype checks the datatype as written."""
    ttl = """
@prefix ex: <http://ex/> . @prefix sh: <http://www.w3.org/ns/shacl#> . @prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
ex:S a sh:NodeShape ; sh:targetClass ex:T ; sh:property ex:U, ex:D .
ex:U a sh:PropertyShape ; sh:path ex:u ; sh:datatype xsd:unsignedInt .
ex:D a sh:PropertyShape ; sh:path ex:d ; sh:datatype xsd:dateTimeStamp .
"""
    data = """
@prefix ex: <http://ex/> . @prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
ex:ok a ex:T ; ex:u "0"^^xsd:unsignedInt ; ex:d "2026-08-02T22:00:00+00:00"^^xsd:dateTimeStamp .
ex:neg a ex:T ; ex:u "-1"^^xsd:integer ; ex:d "2026-08-02T22:00:00"^^xsd:dateTime .
ex:str a ex:T ; ex:u "5" ; ex:d "2026-08-02T22:00:00Z" .
"""
    st = ox.Store()
    st.load(ttl.encode(), format=ox.RdfFormat.TURTLE, to_graph=ox.NamedNode(SHAPES))
    st.load(data.encode(), format=ox.RdfFormat.TURTLE, to_graph=ox.NamedNode(G))
    assert {q.object.datatype.value.rsplit("#")[1] for q in st.quads_for_pattern(ox.NamedNode("http://ex/ok"), None, None)
            if isinstance(q.object, ox.Literal)} == {"unsignedInt", "dateTimeStamp"}
    res = {(r.focus, r.shape.rsplit("/", 1)[-1]) for r in _validate(st, tmp_path).results}
    assert res == {("<http://ex/neg>", "U"), ("<http://ex/neg>", "D"), ("<http://ex/str>", "U"),
                   ("<http://ex/str>", "D")}


@needs_tt
def test_report_is_a_standard_validation_report(tmp_path):
    run = _validate(_store(tmp_path), tmp_path)
    ttl = shacl.report_turtle(run, report_iri="urn:x:report", created="2026-10-14T00:00:00Z", about="test")
    st = ox.Store()
    st.load(ttl.encode(), format=ox.RdfFormat.TURTLE)
    q = lambda s: st.query("PREFIX sh: <http://www.w3.org/ns/shacl#> " + s)  # noqa: E731
    assert bool(q("ASK { ?r a sh:ValidationReport ; sh:conforms false }"))
    assert len(list(q("SELECT ?x WHERE { ?r sh:result ?x . ?x a sh:ValidationResult ; sh:focusNode ?f ; "
                 "sh:resultSeverity ?s ; sh:sourceShape ?sh ; sh:sourceConstraintComponent ?c }"))) == len(run.results)
    assert bool(q("ASK { ?x sh:resultPath [ sh:inversePath <http://ex/prev> ] }"))
    clean = shacl.Run(graph=G)
    assert "sh:conforms true" in shacl.report_turtle(clean, report_iri="urn:x", created="2026-10-14T00:00:00Z")


def test_shapes_turtle_restores_blank_nodes(tmp_path):
    st = _store(tmp_path, skolem_shapes=True)
    ttl = quality.shapes_turtle(st, SHAPES).decode()
    assert "urn:atlas:bnode" not in ttl
    g = ox.Store()
    g.load(ttl.encode(), format=ox.RdfFormat.TURTLE)
    assert bool(g.query("PREFIX sh: <http://www.w3.org/ns/shacl#> ASK { <http://ex/Next> sh:path [ sh:inversePath <http://ex/prev> ] }"))
    assert quality.shapes_fingerprint(st, SHAPES) == quality.shapes_fingerprint(st, SHAPES)
    assert quality.shapes_fingerprint(st, "http://ex/none") is None
