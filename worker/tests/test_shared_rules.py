"""RINF Routing's rule file as Atlas's compatibility rules (rinf-atlas#176): the parity gate.

The rules generated from the vendored third_party/rinf-routing/rules.ttl (with the overlay)
must equal Atlas's own shapes/compatibility.ttl, except for the differences listed in EXPECTED,
each one agreed with the architect. A new difference fails this test: either the shared rule
changed (review it, then list it here) or the overlay misses a mapping.
"""
import dataclasses
import shutil
from pathlib import Path

import pytest
from atlas import shared_rules
from atlas.shapes import ShapeError, load_shapes

ROOT = Path(__file__).resolve().parents[2]
VENDOR = ROOT / "third_party" / "rinf-routing"
SKIP = {"source", "infra", "comment", "label"}  # wording is RINF Routing's
CL40 = "http://data.europa.eu/949/concepts/contact-line-systems/40"

# (characteristic, field): (Atlas today, shared) -- why
EXPECTED = {
    # Decision 1: Atlas adopts rinf-routing#142. Missing contact line data is unknown; a track
    # stating "not electrified" (/40) makes the contact line rules not applicable, and the power
    # supply rule still fails an electric-only train there (through the implied /40 value).
    ("energySupplySystem", "when_missing"): ("incompatible", "unknown"),
    ("energySupplySystem", "missing_reason"): ("No contact line", None),
    ("energySupplySystem", "implied"): (
        [],
        [{"facet": "contactLineSystem.contactLineSystemType", "when": CL40, "value": CL40}],
    ),
    ("pantographHead", "when_missing"): ("incompatible", "unknown"),
    ("maximumContactWireHeight", "when_missing"): ("incompatible", "unknown"),
    ("minimumContactWireHeight", "when_missing"): ("incompatible", "unknown"),
    ("maxTrainCurrent", "when_missing"): ("incompatible", "unknown"),
    ("regenerativeBrake", "missing_reason"): (None, "No contact line"),
    # Atlas gains: a vehicle stating "no class B system" (/00) makes the class B rule not applicable
    ("protectionLegacySystem", "none_value"): (None, "http://data.europa.eu/949/concepts/train-protection-legacy-systems/00"),
    # Atlas only, until rules.ttl has a response time (rinf-atlas#178): the braking distance reads
    # the vehicle's brakeResponseTime, else 2 s; the shared rule has no response time yet.
    ("brakingDeceleration", "braking.response_from"): ("brakeResponseTime", None),
    ("brakingDeceleration", "braking.response_default"): (2.0, 0.0),
}

# Characteristics Atlas has that rules.ttl does not have yet (rinf-atlas#178: the braking rule's
# response time input). Remove an entry once rules.ttl gains the term and the pin moves.
ATLAS_ONLY = {"brakeResponseTime"}


@pytest.fixture(scope="module")
def both(tmp_path_factory):
    own = load_shapes(ROOT / "shapes")
    tmp = tmp_path_factory.mktemp("shapes")
    shutil.copytree(ROOT / "shapes", tmp / "shapes")
    ttl = shared_rules.compat_turtle(
        (VENDOR / "rules.ttl").read_text(), own, (VENDOR / "compatibility-overlay.ttl").read_text()
    )
    (tmp / "shapes" / "compatibility.ttl").write_text(ttl)
    shared = load_shapes(tmp / "shapes")
    return {r.key: r for r in own.compat.rules}, {r.key: r for r in shared.compat.rules}


def test_same_characteristics(both):
    own, shared = both
    assert set(own) - set(shared) == ATLAS_ONLY
    assert set(shared) <= set(own)


def test_only_the_agreed_differences(both):
    own, shared = both
    found = {}
    for key in shared:
        a, b = dataclasses.asdict(own[key]), dataclasses.asdict(shared[key])
        for f in a:
            if f in SKIP or a[f] == b[f]:
                continue
            if isinstance(a[f], dict) and isinstance(b[f], dict):  # name the differing fields
                for g in a[f].keys() | b[f].keys():
                    if a[f].get(g) != b[f].get(g):
                        found[(key, f"{f}.{g}")] = (a[f].get(g), b[f].get(g))
            else:
                found[(key, f)] = (a[f], b[f])
    assert found == EXPECTED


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
    own = load_shapes(ROOT / "shapes")
    ttl = shared_rules.compat_turtle(
        (VENDOR / "rules.ttl").read_text(), own, (VENDOR / "compatibility-overlay.ttl").read_text()
    )
    assert "http://w3id.org/rinf-routing/ns#BrakeService" not in ttl
    assert "<https://rinf-atlas.matdata.eu/ns#maximumDeceleration>" in ttl


def test_literals_with_newlines_and_quotes_stay_one_turtle_literal():
    import tripletrail as ox

    text = 'two\nlines, a "quote" and \\ a backslash'
    st = ox.Store()
    st.load(f"<urn:a> <urn:p> {shared_rules._lit(text)} .".encode(), format=ox.RdfFormat.TURTLE)
    assert [q.object.value for q in st] == [text]


def test_also_fits_is_mapped(both):
    """rr:alsoFits (rinf-routing#229) arrives as atlas:alsoFits, so a GA vehicle passes on a GC line."""
    _, shared = both
    g = "http://data.europa.eu/949/concepts/gaugings/"
    assert shared["gaugingProfile"].also_fits == {g + "40": [g + "10"], g + "10": [g + "20"], g + "20": [g + "30"]}
