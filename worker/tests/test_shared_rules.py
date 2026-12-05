"""The vehicle compatibility rules are RINF Routing's shared rules (rinf-atlas#176).

shapes/compatibility.ttl is generated from the vendored third_party/rinf-routing/rules.ttl and
Atlas's overlay (python -m atlas.shared_rules). These tests fail when the file is out of date or
when rules.ttl uses an rr: term Atlas's evaluator cannot do (it would be left out silently).
"""

from pathlib import Path

import pytest
from atlas import shared_rules
from atlas.shapes import ShapeError, load_shapes

ROOT = Path(__file__).resolve().parents[2]
VENDOR = ROOT / "third_party" / "rinf-routing"


def test_the_generated_rules_are_up_to_date():
    assert (ROOT / "shapes" / "compatibility.ttl").read_text() == shared_rules.generate(ROOT / "shapes", VENDOR), \
        "shapes/compatibility.ttl is out of date: run python -m atlas.shared_rules"


def test_atlas_evaluates_every_rr_term_of_the_shared_rules():
    assert shared_rules.gaps((VENDOR / "rules.ttl").read_text()) == {}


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
    assert shared_rules.gaps(rules) == {"brakingDeceleration": ["somethingNew"]}
    # terms only the planner reads are no gap
    assert not set(shared_rules.gaps((VENDOR / "rules.ttl").read_text()))


def test_vendored_version_is_pinned():
    line = (VENDOR / "VERSION").read_text().strip()
    assert line.startswith("Matdata-eu/rinf-routing ") and line.endswith(" rules/rules.ttl")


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
    assert rules["gaugingProfile"].also_fits == {g + "40": [g + "10"], g + "10": [g + "20"], g + "20": [g + "30"]}
