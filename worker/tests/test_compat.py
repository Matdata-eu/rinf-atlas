"""Vehicle compatibility: how the rules are read from the shapes. api/tests/test_compat_rules.py evaluates them."""
from pathlib import Path

import pytest
from atlas.shapes import ShapeError, load_shapes

ROOT = Path(__file__).resolve().parents[2]

ERA = "http://data.europa.eu/949/"
BASE = """
PREFIX atlas: <https://rinf-atlas.matdata.eu/ns#>
PREFIX sh: <http://www.w3.org/ns/shacl#>
PREFIX ex: <http://ex/>
ex:t a sh:NodeShape ; atlas:key "track" ; sh:targetClass ex:Track ;
  sh:property [ sh:path ex:gauge ; atlas:facet "gauge" ] ;
  sh:property [ sh:path ex:len ; atlas:facet "len" ; atlas:kind "range" ] .
ex:s a sh:NodeShape ; atlas:key "sol" ; sh:targetClass ex:Sol .
"""


def test_repo_rules_compile():
    cp = load_shapes(ROOT / "shapes").compat
    assert cp is not None and cp.section_class == "section-of-line"
    assert "running-track" in cp.track_classes
    rules = {r.key: r for r in cp.rules}
    assert rules["wheelSetGauge"].path == [ERA + "wheelSetGauge"]
    assert rules["pantographHead"].facets == ["otherPantographHead", "tsiPantographHead"]
    assert rules["pantographHead"].path == [ERA + "configDependentParameter", ERA + "vehiclePantographHead"]
    assert rules["trainLength"].kind == "number" and rules["trainLength"].constraint == "minInclusive"
    assert rules["trainDetectionSystemType"].constraint == "in"
    # missing contact line data is unknown; a track stating not electrified (/40) is no contact line
    # for an electric vehicle, unless it is bi-mode
    es = rules["energySupplySystem"]
    assert es.when_missing == "unknown" and es.none_value == ERA + "concepts/contact-line-systems/40"
    for k in ("pantographHead", "maximumContactWireHeight", "minimumContactWireHeight", "maxTrainCurrent"):
        assert rules[k].when_missing == "unknown" and rules[k].none_from == "energySupplySystem"
        assert rules[k].missing_reason == "No contact line"
    assert rules["wheelSetGauge"].when_missing == "unknown"
    # no ETCS on board: runs on N, level 0 and NTC tracks only
    et = rules["etcsLevel"]
    lv = ERA + "concepts/etcs-levels/"
    assert et.without_value == lv + "10" and et.without_label == "No ETCS installed"
    assert et.without_matches == [lv + "10", lv + "50", lv + "60"]
    # ETCS and class B train protection are alternatives
    assert et.any_of == rules["protectionLegacySystem"].any_of == "trainProtection"
    # ETCS is one alternative of two rules: the level and the ETCS system compatibility
    esc = rules["etcsSystemCompatibility"]
    assert esc.any_of == "trainProtection" and et.all_of == esc.all_of == "etcs"
    assert rules["protectionLegacySystem"].all_of is None
    assert esc.unknown_values == [ERA + "concepts/etcs-system-compatibilities/10"]
    # GSM-R (voice and data RSC) or a class B radio
    assert {k for k, r in rules.items() if r.any_of == "radio"} == {
        "voiceRadioCompatible", "dataRadioCompatible", "legacyRadioSystem"}
    assert rules["voiceRadioCompatible"].all_of == rules["dataRadioCompatible"].all_of == "gsmr"
    # TSI OPE Appendix D1 checks (#162)
    assert rules["minimumHorizontalRadius"].constraint == "minInclusive"
    assert rules["minimumHorizontalRadius"].unknown_values == [0]
    assert rules["automaticDroppingDevice"].constraint == "requires"
    tr = rules["temperatureRange"]
    assert [o["value"] for o in tr.options][-1] == ERA + "concepts/temperature-ranges/40"
    assert len(tr.options[-1]["matches"]) == 4
    # T3 (-25 to +45 °C) covers T1 (-25 to +40 °C); T2 (-40 to +35 °C) does not
    covers = {o["value"].rsplit("/", 1)[1]: sorted(m.rsplit("/", 1)[1] for m in o["matches"]) for o in tr.options}
    assert covers == {"10": ["10"], "20": ["20"], "30": ["10", "30"], "40": ["10", "20", "30", "40"]}
    assert all(r.any_of is None for k, r in rules.items() if k not in (
        "etcsLevel", "etcsSystemCompatibility", "protectionLegacySystem",
        "voiceRadioCompatible", "dataRadioCompatible", "legacyRadioSystem"))


def test_repo_rules_say_what_a_failure_means():
    """rinf-atlas#163: operational rules and derogable technical ones leave a vehicle compatible
    with conditions; the rest are technical (default) and not derogable."""
    rules = {r.key: r for r in load_shapes(ROOT / "shapes").compat.rules}
    assert rules["quiet"].category == "operational" and not rules["quiet"].derogable
    assert rules["gaugingProfile"].category == "technical" and rules["gaugingProfile"].derogable
    assert rules["wheelSetGauge"].category == "technical" and not rules["wheelSetGauge"].derogable


def test_repo_rule_facets_are_indexed_on_every_track_class():
    shapes = load_shapes(ROOT / "shapes")
    by_key = {c.key: c for c in shapes.classes}
    assert set(shapes.compat.track_classes) >= {"running-track", "track", "siding"}
    for r in shapes.compat.rules:
        if r.applies_to != "track":
            continue
        if r.linked_class:  # compared with the features linked to the track (tunnels)
            keys = {f.key for f in shapes.all_facets(by_key[r.linked_class])}
            assert set(r.facets) <= keys, f"{r.key}: {r.linked_class} does not index {r.facets}"
            continue
        for c in shapes.compat.track_classes:
            keys = {f.key for f in shapes.all_facets(by_key[c])}
            assert set(r.facets) <= keys, f"{r.key}: {c} does not index {r.facets}"


def _write(tmp_path, rules: str):
    (tmp_path / "x.ttl").write_text(BASE + """
ex:c a sh:NodeShape ; atlas:compatibility true ; atlas:trackClass "track" ; atlas:sectionClass "sol" ;
""" + rules)
    return load_shapes(tmp_path)


def test_rule_on_unknown_facet_is_an_error(tmp_path):
    with pytest.raises(ShapeError, match="not defined"):
        _write(tmp_path, 'sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "nope" ; '
                         'atlas:constraint sh:hasValue ] .')


def test_numeric_constraint_needs_range_facet(tmp_path):
    with pytest.raises(ShapeError, match="does not fit"):
        _write(tmp_path, 'sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "gauge" ; '
                         'atlas:constraint sh:minInclusive ] .')


def test_rules_from_shapes(tmp_path):
    cp = _write(tmp_path, """
  sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "gauge" ; atlas:constraint sh:in ; sh:order 2 ] ;
  sh:property [ sh:path ( ex:a ex:b ) ; atlas:characteristic "l" ; atlas:compareTo "len" ;
                atlas:constraint sh:maxInclusive ; sh:order 1 ] .""").compat
    assert [r.key for r in cp.rules] == ["l", "g"]
    assert cp.rules[0].path == ["http://ex/a", "http://ex/b"] and cp.rules[0].kind == "number"


def test_when_missing_must_be_known(tmp_path):
    with pytest.raises(ShapeError, match="whenMissing"):
        _write(tmp_path, 'sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "gauge" ; '
                         'atlas:constraint sh:hasValue ; atlas:whenMissing atlas:Sometimes ] .')


def test_none_from_must_name_a_rule_with_a_none_value(tmp_path):
    with pytest.raises(ShapeError, match="noneFrom"):
        _write(tmp_path, 'sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "gauge" ; '
                         'atlas:constraint sh:hasValue ; atlas:noneFrom "zzz" ] .')


def test_rule_facets_are_indexed_on_every_track_class(tmp_path):
    (tmp_path / "y.ttl").write_text("""
PREFIX atlas: <https://rinf-atlas.matdata.eu/ns#>
PREFIX sh: <http://www.w3.org/ns/shacl#>
PREFIX ex: <http://ex/>
ex:t2 a sh:NodeShape ; atlas:key "siding" ; sh:targetClass ex:Siding .
""")
    shapes = _write(tmp_path, 'atlas:trackClass "siding" ; sh:property [ sh:path ex:g ; atlas:characteristic "g" ; '
                              'atlas:compareTo "gauge" ; atlas:constraint sh:hasValue ] .')
    siding = next(c for c in shapes.classes if c.key == "siding")
    assert [f.key for f in siding.facets] == ["gauge"] and siding.facets[0].path == "<http://ex/gauge>"


def test_without_value_needs_matches(tmp_path):
    with pytest.raises(ShapeError, match="withoutValue"):
        _write(tmp_path, 'sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "gauge" ; '
                         'atlas:constraint sh:hasValue ; atlas:withoutValue ex:none ] .')


def test_all_of_needs_any_of_and_two_alternatives(tmp_path):
    with pytest.raises(ShapeError, match="allOf needs atlas:anyOf"):
        _write(tmp_path, 'sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "gauge" ; '
                         'atlas:constraint sh:hasValue ; atlas:allOf "x" ] .')
    # two rules, one alternative: nothing to choose from
    with pytest.raises(ShapeError, match="two alternatives"):
        _write(tmp_path, 'sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "gauge" ; '
                         'atlas:constraint sh:hasValue ; atlas:anyOf "x" ; atlas:allOf "a" ] ; '
                         'sh:property [ sh:path ex:h ; atlas:characteristic "h" ; atlas:compareTo "gauge" ; '
                         'atlas:constraint sh:hasValue ; atlas:anyOf "x" ; atlas:allOf "a" ] .')


def test_any_of_needs_two_rules(tmp_path):
    with pytest.raises(ShapeError, match="anyOf"):
        _write(tmp_path, 'sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "gauge" ; '
                         'atlas:constraint sh:hasValue ; atlas:anyOf "x" ] .')


def test_repo_axle_load_and_mass_per_metre_rules():
    rules = {r.key: r for r in load_shapes(ROOT / "shapes").compat.rules}
    lc = ERA + "concepts/load-capability-line-categories/"
    al, mm = rules["axleLoad"], rules["massPerMetre"]
    assert al.kind == mm.kind == "number" and al.constraint == mm.constraint == "minInclusive"
    assert al.facets == mm.facets == ["trackLoadCapability.loadCapabilityLineCategory"]
    assert al.term_values[lc + "90"] == 22.5 and mm.term_values[lc + "90"] == 8.0  # D4
    assert al.term_values[lc + "120"] == 25.0 and mm.term_values[lc + "120"] == 8.8  # E5
    assert al.path_factor == 1000 and mm.path_factor is None


def test_term_values_need_a_numeric_constraint(tmp_path):
    with pytest.raises(ShapeError, match="termValue"):
        _write(tmp_path, 'sh:property [ sh:path ex:g ; atlas:characteristic "g" ; atlas:compareTo "gauge" ; '
                         'atlas:constraint sh:hasValue ; atlas:termValue [ atlas:term ex:a ; atlas:value 1 ] ] .')


def test_repo_etcs_not_applicable_counts_as_no_etcs():
    shapes = load_shapes(ROOT / "shapes")
    et = next(r for r in shapes.compat.rules if r.key == "etcsLevel")
    assert et.implied == [{"facet": "notApplicable", "when": ERA + "etcs",
                           "value": ERA + "concepts/etcs-levels/10"}]
    # indexed on every track class, also where the class's own shape does not list it
    for c in shapes.classes:
        if c.key in shapes.compat.track_classes:
            assert any(f.key == "notApplicable" for f in shapes.all_facets(c)), c.key


def test_defs_carry_record_fields_for_the_2_0_vehicle_check():
    from atlas.defs import defs
    d = defs(load_shapes(ROOT / "shapes"))
    rec = next(f for f in d["facets"] if f["key"] == "trackLoadCapability" and f["class"] == "running-track")
    assert {x["name"] for x in rec["fields"]} == {"category", "speed"}
    assert all(f["fields"] is None for f in d["facets"] if f["kind"] != "record")
