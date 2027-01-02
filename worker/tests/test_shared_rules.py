"""The vehicle compatibility rules are RINF Routing's shared rules (rinf-atlas#176).

shapes/compatibility.ttl is generated from the vendored third_party/rinf-routing/rules.ttl and
Atlas's overlay (python -m atlas.shared_rules). These tests fail when the file is out of date or
when rules.ttl uses an rr: term Atlas's evaluator cannot do and shared_rules.NOT_TAKEN does not
name it (it would be left out silently, rinf-atlas#278).
"""

import re
from pathlib import Path

import pytest
from atlas import shared_rules
from atlas.shapes import ShapeError, load_shapes

ROOT = Path(__file__).resolve().parents[2]
VENDOR = ROOT / "third_party" / "rinf-routing"


def test_the_generated_rules_are_up_to_date():
    assert (ROOT / "shapes" / "compatibility.ttl").read_text() == shared_rules.generate(ROOT / "shapes", VENDOR), \
        "shapes/compatibility.ttl is out of date: run python -m atlas.shared_rules"


WHOLE = {k for k, v in shared_rules.NOT_TAKEN.items() if isinstance(v, str)}


def test_what_atlas_leaves_out_of_the_shared_rules_is_listed_with_a_reason():
    """Both ways: nothing is left out without a reason, and no reason stays after the term is read."""
    gaps = shared_rules.gaps((VENDOR / "rules.ttl").read_text())
    listed = {k: v for k, v in shared_rules.NOT_TAKEN.items() if k not in WHOLE}
    assert {k: set(v) for k, v in gaps.items() if k not in WHOLE} == {k: set(v) for k, v in listed.items()}
    assert all(reason for v in listed.values() for reason in v.values())


def test_a_rule_atlas_leaves_out_is_a_rule_of_the_shared_file():
    rr = shared_rules._Rules((VENDOR / "rules.ttl").read_text())
    shared = {rr.key_of(n) for n in rr.rules()}
    taken = {r.key for r in load_shapes(ROOT / "shapes").compat.rules}
    assert WHOLE <= shared
    assert shared - taken == WHOLE


def test_check_mode_reports_an_outdated_file(tmp_path, capsys):
    import shutil

    shutil.copytree(ROOT / "shapes", tmp_path / "shapes")
    assert shared_rules.main(["--shapes", str(tmp_path / "shapes"), "--vendor", str(VENDOR), "--check"]) == 0
    (tmp_path / "shapes" / "compatibility.ttl").write_text("# edited by hand\n")
    assert shared_rules.main(["--shapes", str(tmp_path / "shapes"), "--vendor", str(VENDOR), "--check"]) == 1
    assert shared_rules.main(["--shapes", str(tmp_path / "shapes"), "--vendor", str(VENDOR)]) == 0
    assert shared_rules.main(["--shapes", str(tmp_path / "shapes"), "--vendor", str(VENDOR), "--check"]) == 0


def test_an_rr_term_nobody_maps_is_a_gap():
    """rinf-atlas#197: a term rules.ttl gains later is listed, not left out without a word."""
    rules = (VENDOR / "rules.ttl").read_text().replace(
        "rr:responseDefault 2.0 ;", "rr:responseDefault 2.0 ; rr:somethingNew true ;", 1)
    assert shared_rules.gaps(rules)["brakingDeceleration"] == ["brakingDistance/somethingNew"]
    # and so is one on the rule itself, or a known term in a place where nobody reads it
    rules = (VENDOR / "rules.ttl").read_text().replace(
        "rr:responseDefault 2.0 ;", "rr:responseDefault 2.0 ; rr:capPath era:gradient ;", 1)
    assert shared_rules.gaps(rules)["brakingDeceleration"] == ["brakingDistance/capPath"]


def test_vendored_version_is_pinned():
    line = (VENDOR / "VERSION").read_text().strip()
    assert re.fullmatch(r"Matdata-eu/rinf-routing-rules v\d+\.\d+\.\d+ rules/rules\.ttl", line)


def test_a_path_no_facet_has_is_an_error():
    own = load_shapes(ROOT / "shapes")
    rules = (VENDOR / "rules.ttl").read_text().replace(
        "compat:edgePath era:wheelSetGauge", "compat:edgePath <http://example.org/nowhere>", 1
    )
    with pytest.raises(ShapeError, match="no indexed facet"):
        shared_rules.compat_turtle(rules, own, (VENDOR / "compatibility-overlay.ttl").read_text())


def test_same_iri_maps_vehicle_paths_and_option_values():
    ttl = (ROOT / "shapes" / "compatibility.ttl").read_text()
    assert "http://w3id.org/rinf-routing/ns#BrakeService" not in ttl
    assert "<https://rinf-atlas.matdata.eu/ns#massPerMetre>" in ttl
    assert "<https://rinf-atlas.matdata.eu/ns#brakeResponseTime>" in ttl


def test_literals_with_newlines_and_quotes_stay_one_turtle_literal():
    import tripletrail as ox

    text = 'two\nlines, a "quote" and \\ a backslash'
    st = ox.Store()
    st.load(f"<urn:a> <urn:p> {shared_rules._lit(text)} .".encode(), format=ox.RdfFormat.TURTLE)
    assert [q.object.value for q in st] == [text]


def test_also_fits_is_mapped():
    """rr:alsoFits (rinf-routing#229) arrives as atlas:alsoFits, so a GA vehicle passes on a GC line."""
    rules = {r.key: r for r in load_shapes(ROOT / "shapes").compat.rules}
    g = "http://data.europa.eu/949/concepts/gaugings/"
    fits = rules["gaugingProfile"].also_fits
    assert g + "10" in fits[g + "40"] and g + "20" in fits[g + "10"] and g + "30" in fits[g + "20"]
    assert g + "20" not in fits.get(g + "30", [])
    # one value can fit several (rinf-atlas#278)
    assert len(fits[g + "20"]) > 1


def test_class_b_none_is_about_the_track():
    """rinf-atlas#278: "None" says that the track asks for no class B system. It is no system that
    a vehicle has, and does not make a vehicle fit every track."""
    r = {r.key: r for r in load_shapes(ROOT / "shapes").compat.rules}["protectionLegacySystem"]
    c = "http://data.europa.eu/949/concepts/"
    assert r.none_value is None and r.track_none_reason
    assert r.track_none_values == [c + "other-protection-control-warning/100", c + "train-protection-legacy-systems/00"]
    assert all(isinstance(v, list) and v for v in r.aliases.values())


def test_the_terms_that_make_atlas_less_strict_are_taken_over():
    """rinf-atlas#363: what the shared rules call compatible or maybe is not "not compatible" in Atlas."""
    rules = {r.key: r for r in load_shapes(ROOT / "shapes").compat.rules}
    b = "http://data.europa.eu/949/concepts/train-protection-legacy-systems/"
    country = "http://publications.europa.eu/resource/authority/country/"
    class_b = rules["protectionLegacySystem"]
    assert class_b.fits_in_country == [{"value": b + "56", "fits": [b + "53"], "facet": "country",
                                        "countries": [country + c for c in ("HRV", "ROU", "SVN")]}]
    assert b + "56" in class_b.may_match[b + "eratv/PZB"] and "{edge}" in class_b.maybe_message
    assert rules["contactStripMaterial"].may_match and rules["contactStripMaterial"].maybe_message
    number, spacing = rules["raisedPantographs"].record["fields"]
    assert (number["no_limit_for"], spacing["no_limit_for"]) == (1, None)
    assert rules["raisedPantographs"].record["select"]["unknown_values"] == [0]
    assert rules["lineCategory"].record_filter["select"]["unknown_values"] == [0]
    assert rules["axleLoad"].not_applicable_rule == "lineCategory" and rules["axleLoad"].not_applicable_reason
    assert rules["axleLoad"].not_applicable_when == []


@pytest.mark.parametrize("term, broken, message", [
    ("rr:matches false ; rr:maybe true ]", "rr:matches abm:Onboard ; rr:maybe true ]", "are true or false on a yes/no"),
    ("rr:checkPath era:permittedContactForce ;", "", "need atlas:checkFacet"),
    ("rr:messageWhenMaybe", "rdfs:seeAlso", "atlas:messageWhenMaybe go together"),
    ("[ rr:rule rule:lineCategory ]", "[ rr:rule rule:axleLoad ]", "must name another rule"),
])
def test_a_term_that_is_not_complete_is_an_error(tmp_path, term, broken, message):
    import shutil

    shutil.copytree(ROOT / "shapes", tmp_path / "shapes")
    shutil.copytree(VENDOR, tmp_path / "vendor")
    rules = tmp_path / "vendor" / "rules.ttl"
    assert term in rules.read_text()
    rules.write_text(rules.read_text().replace(term, broken))
    with pytest.raises(ShapeError, match=message):
        (tmp_path / "shapes" / "compatibility.ttl").write_text(
            shared_rules.generate(tmp_path / "shapes", tmp_path / "vendor"))
        load_shapes(tmp_path / "shapes")


def test_checks_that_rinf_gives_as_text_or_of_a_detector():
    """rinf-atlas#364: rr:checkOnly, rr:checkWhere and rr:noCheck, and yes/no values of an option."""
    shapes = load_shapes(ROOT / "shapes")
    rules = {r.key: r for r in shapes.compat.rules}
    force, hot = rules["contactForce"], rules["hotAxleBox"]
    assert (force.constraint, force.kind, force.combine_by) == ("checkOnly", "number", "max")
    assert force.check["ignore"] == ["N/A", "NOT APPLICABLE"] and force.check["only"] == []
    assert hot.kind == "terms" and hot.check["only"] == [False] and hot.maybe_message
    assert [(o["any"], o["no_check"], o["matches"], o["maybe"]) for o in hot.options] == [
        (True, True, [], []), (True, True, [], []), (True, False, [], []), (False, False, [False], [True])]
    # every class of track has the facets, whichever its own shape lists
    by_key = {c.key: c for c in shapes.classes}
    for c in shapes.compat.track_classes:
        keys = {f.key for f in shapes.all_facets(by_key[c])}
        assert {*force.facets, *hot.facets, *hot.check["facets"], *rules["standstillCurrent"].facets} <= keys
