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
ATLAS = "https://rinf-atlas.matdata.eu/ns#"
SCL = "http://data.europa.eu/949/concepts/safe-consist-length/"
ETCS_NONE = [("etcs.etcsLevelType", "http://data.europa.eu/949/concepts/etcs-levels/" + c) for c in ("10", "20", "50", "60")]
ETCS_NONE.append(("notApplicable", "http://data.europa.eu/949/etcs"))


def _imp(facet_when, value):
    return {"facet": facet_when[0], "when": facet_when[1], "value": value}


def _scl(label, value, order, *codes):
    return {"any": False, "label": label, "matches": [SCL + c for c in codes], "maybe": [], "order": order,
            "path_value": None, "value": value}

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
    # rules.ttl moved ahead of Atlas's own shapes; Atlas takes these over when it reads the
    # shared file at run time (rinf-atlas#176). Vehicle paths are ERA's properties (#157); saved
    # profiles under the old IRIs need a migration then.
    ("brakingDeceleration", "path"): (
        ["http://data.europa.eu/949/maximumAverageDeceleration"],
        ["http://w3id.org/rinf-routing/ns#meanBrakingDeceleration"],
    ),
    ("maxDeceleration", "path"): (
        ["https://rinf-atlas.matdata.eu/ns#maximumDeceleration"], ["http://data.europa.eu/949/maximumAverageDeceleration"]
    ),
    ("minWheelDiameter", "path"): (
        ["http://data.europa.eu/949/minWheelDiameter"], ["http://data.europa.eu/949/minInServiceWheelDiameter"]
    ),
    ("currentLimitation", "path"): (
        ["https://rinf-atlas.matdata.eu/ns#currentLimitation"], ["http://data.europa.eu/949/hasCurrentLimitation"]
    ),
    ("safeConsistLength", "path"): (
        ["https://rinf-atlas.matdata.eu/ns#safeConsistLength"],
        ["http://data.europa.eu/949/safeConsistLengthInformationNecessary"],
    ),
    ("safeConsistLength", "options"): (
        [_scl("Not available", ATLAS + "SafeConsistLengthNone", 1, "00"),
         _scl("SIL 2", ATLAS + "SafeConsistLengthSil2", 2, "00", "02"),
         _scl("SIL 4", ATLAS + "SafeConsistLengthSil4", 3, "00", "02", "04")],
        [_scl("Not available", SCL + "00", 1, "00"),
         _scl("SIL 2", SCL + "02", 2, "00", "02"),
         _scl("SIL 4", SCL + "04", 3, "00", "02", "04")],
    ),
    # #159: current limitation is not applicable without a contact line; 0 A says nothing
    ("currentLimitation", "none_from"): (None, "energySupplySystem"),
    ("currentLimitation", "missing_reason"): (None, "No contact line"),
    ("maxTrainCurrent", "unknown_values"): ([], [0]),
    # #158: ETCS level N, 0, NTC or "ETCS not applicable" imply no train integrity confirmation
    # and no safe consist length requirement
    ("trainIntegrity", "implied"): ([], [_imp(f, False) for f in ETCS_NONE]),
    ("safeConsistLength", "implied"): ([], [_imp(f, SCL + "00") for f in ETCS_NONE]),
    # #161: no freight length limit in RINF does not limit a freight train
    ("trainLength", "missing_reason"): (None, "RINF publishes no freight length limit here"),
    # #164: the braking distance's caveat became a specific check (rr:checkPath, see GAPS)
    ("brakingDeceleration", "braking.caveat_facets"): (["hasAdditionalBrakingInformation"], []),
    # The longest response time of the train's vehicles counts (Atlas: the shortest, by default)
    ("brakeResponseTime", "combine_by"): (None, "max"),
}

# Characteristics rules.ttl has that Atlas does not have yet: the brake prevention inputs (#156)
# and the contact strip material (#162). The train's service input is in GAPS.
SHARED_ONLY = {"contactStripMaterial", "eddyCurrentBrakePrevention", "magneticBrakePrevention", "regenerativeBrakePrevention"}

# rr: terms Atlas's evaluator cannot do yet, left out of the generated shape (shared_rules.gaps).
# Each needs Atlas code before Atlas reads rules.ttl at run time (rinf-atlas#176).
GAPS = {
    "axleLoad": ["checkMessage", "checkPath"],
    "brakingDeceleration": ["checkIgnore", "checkMessage", "checkPath", "gradientPath"],
    "eddyCurrentBrake": ["technicalUnless"],
    "gaugingProfile": ["checkMessage", "checkPath"],
    "lineCategory": ["checkMessage", "checkPath"],
    "magneticBrake": ["technicalUnless"],
    "massPerMetre": ["checkMessage", "checkPath"],
    "regenerativeBrake": ["technicalUnless"],
    "service": ["input with choices"],
    "trainDetectionSystemType": ["checkIgnore", "checkMessage", "checkPath"],
    "trainLength": ["notApplicableReason", "notApplicableWhen", "whenMissing"],
}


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
    assert set(own) - set(shared) == set()
    assert set(shared) - set(own) == SHARED_ONLY


def test_only_the_agreed_differences(both):
    own, shared = both
    found = {}
    for key in shared.keys() & own.keys():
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
    assert "<https://rinf-atlas.matdata.eu/ns#massPerMetre>" in ttl
    assert "<https://rinf-atlas.matdata.eu/ns#brakeResponseTime>" in ttl


def test_gaps_are_listed():
    """Every rr: term Atlas cannot evaluate yet is named, so none is dropped without a trace."""
    assert shared_rules.gaps((VENDOR / "rules.ttl").read_text()) == GAPS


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


def test_shapes_with_shared_rules_loads_and_is_reused(tmp_path):
    """ATLAS_SHARED_RULES (rinf-atlas#176): a copy of shapes/ whose compatibility.ttl comes from
    the vendored rules.ttl; the same inputs give the same copy, built once."""
    out = shared_rules.shapes_with_shared_rules(ROOT / "shapes", VENDOR, tmp_path)
    assert (out / "compatibility.ttl").read_text() != (ROOT / "shapes" / "compatibility.ttl").read_text()
    keys = {r.key for r in load_shapes(out).compat.rules}
    assert SHARED_ONLY <= keys and "service" not in keys
    before = (out / "compatibility.ttl").stat().st_mtime_ns
    assert shared_rules.shapes_with_shared_rules(ROOT / "shapes", VENDOR, tmp_path) == out
    assert (out / "compatibility.ttl").stat().st_mtime_ns == before
    assert [p.name for p in tmp_path.iterdir()] == [out.name]


def test_shared_rules_setting(monkeypatch):
    from atlas import config

    monkeypatch.setenv("ATLAS_CONFIG", str(ROOT / "config" / "environments.yaml"))
    settings = getattr(config.settings, "__wrapped__", config.settings)  # uncached
    monkeypatch.delenv("ATLAS_SHARED_RULES", raising=False)
    assert settings().shared_rules is None
    monkeypatch.setenv("ATLAS_SHARED_RULES", str(VENDOR))
    assert settings().shared_rules == VENDOR


def test_ingest_installs_the_shared_rules_when_set(tmp_path):
    from types import SimpleNamespace

    from atlas.ingest import Ingest

    off = SimpleNamespace(cfg=SimpleNamespace(shapes_dir=ROOT / "shapes", tmp_dir=tmp_path, shared_rules=None))
    assert Ingest.shapes_dir(off) == ROOT / "shapes"
    on = SimpleNamespace(cfg=SimpleNamespace(shapes_dir=ROOT / "shapes", tmp_dir=tmp_path / "t", shared_rules=VENDOR))
    out = Ingest.shapes_dir(on)
    assert out.parent == tmp_path / "t" and "contactStripMaterial" in {r.key for r in load_shapes(out).compat.rules}
