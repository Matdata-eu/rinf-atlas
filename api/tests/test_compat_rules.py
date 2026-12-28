"""The evaluator of the vehicle check (app2.compat2.compile_profile) on small rules, a track's values
in and a result out. No server: test_app2_compat.py has the api and more cases of the repo's rules."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app2.main  # noqa: E402,F401  (compat2 is imported by main)
from app import compat as cx  # noqa: E402
from app2 import compat2 as c2  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
ATLAS = "https://rinf-atlas.matdata.eu/ns#"
OK, UNKNOWN, FAIL = c2.OK, c2.UNKNOWN, c2.FAIL


def checks_of(rules, profile) -> dict[str, c2.PyCheck]:
    return {c.key: c for c in c2.compile_profile(rules, profile)[0]}


def judge(rules, profile, facets, section=None, linked=None) -> dict[str, int]:
    """The result per rule that counts for a track with these values."""
    x = c2.Feat(facets, section or {}, linked or {})
    return {k: c2.effective(c, c.run(x)[0]) for k, c in checks_of(rules, profile).items()}


def rule(key, constraint, *facets, kind="terms", applies_to="track", **more) -> dict:
    return {"key": key, "constraint": constraint, "facets": list(facets), "applies_to": applies_to, "kind": kind, **more}


# ---------- one rule per constraint ----------
RULES = [rule("g", "hasValue", "gauge"), rule("d", "in", "a", "b"), rule("x", "hasValue", "flag", kind="boolean"),
         rule("l", "minInclusive", "len", kind="number", applies_to="section")]


def test_empty_values_are_not_checked():
    checks, ignored = c2.compile_profile(RULES, {"g": [], "l": None, "d": "", "zzz": 1})
    assert checks == [] and ignored == ["zzz"]


def test_has_value_needs_one_of_the_vehicles_values():
    p = {"g": ["http://g/1435", "http://g/1520"]}
    assert judge(RULES, p, {"gauge": ["http://g/1435"]}) == {"g": OK}
    assert judge(RULES, p, {"gauge": ["http://g/1668", "http://g/1520"]}) == {"g": OK}
    assert judge(RULES, p, {"gauge": ["http://g/1668"]}) == {"g": FAIL}
    assert judge(RULES, p, {}) == {"g": UNKNOWN}


def test_has_value_compares_booleans():
    assert judge(RULES, {"x": [True]}, {"flag": [True]}) == {"x": OK}
    assert judge(RULES, {"x": [True]}, {"flag": [False]}) == {"x": FAIL}
    assert judge(RULES, {"x": [False]}, {"flag": [False]}) == {"x": OK}
    assert judge(RULES, {"x": [True]}, {"flag": ["true", 1]}) == {"x": FAIL}  # no text and no number


def test_in_needs_every_value_of_all_its_facets():
    p = {"d": ["u", "v"]}
    assert judge(RULES, p, {"a": ["u"], "b": ["v"]}) == {"d": OK}
    assert judge(RULES, p, {"a": ["u"], "b": ["w"]}) == {"d": FAIL}
    assert judge(RULES, p, {"b": ["v"]}) == {"d": OK}
    assert judge(RULES, p, {}) == {"d": UNKNOWN}


@pytest.mark.parametrize(("constraint", "below", "equal", "above"), [
    ("minInclusive", FAIL, OK, OK), ("maxInclusive", OK, OK, FAIL),
    ("minExclusive", FAIL, FAIL, OK), ("maxExclusive", OK, FAIL, FAIL)])
def test_numbers(constraint, below, equal, above):
    r = [rule("l", constraint, "len", kind="number", applies_to="section")]
    assert [judge(r, {"l": 400}, {"len": [n]})["l"] for n in (399, 400, 401)] == [below, equal, above]
    # every value counts, and one that is no number is none
    assert judge(r, {"l": 400}, {"len": [399, 401]}) == {"l": FAIL}
    assert judge(r, {"l": 400}, {"len": ["long"]}) == judge(r, {"l": 400}, {}) == {"l": UNKNOWN}


@pytest.mark.parametrize("profile", [{"l": "abc"}, {"l": [1, 2]}, {"l": True}, {"g": [1]}, {"x": ["yes"]}])
def test_bad_profile_values(profile):
    with pytest.raises(cx.ProfileError):
        c2.compile_profile(RULES, profile)


# ---------- the contact line: a system that can be absent ----------
NONE = "http://none"
ELEC = [rule("e", "hasValue", "es", when_missing="incompatible", none_value=NONE, missing_reason="No contact line"),
        rule("h", "maxInclusive", "height", kind="number", when_missing="incompatible", none_from="e",
             missing_reason="No contact line"),
        rule("g", "hasValue", "gauge", section_facets=["gauge"])]


def test_missing_value_is_incompatible_for_an_electric_vehicle():
    p = {"e": ["http://ac25"], "h": 6.5}
    assert not any(c.bypass for c in checks_of(ELEC, p).values())
    assert judge(ELEC, p, {}) == {"e": FAIL, "h": FAIL}
    # the wire height fails only where there is no contact line, unknown elsewhere
    assert judge(ELEC, p, {"es": ["http://ac25"]}) == {"e": OK, "h": UNKNOWN}
    assert judge(ELEC, p, {"es": ["http://dc3"], "height": [6.6]}) == {"e": FAIL, "h": FAIL}
    # also without an energy supply of the vehicle
    assert judge(ELEC, {"h": 6.5}, {}) == {"h": FAIL}
    assert judge(ELEC, {"h": 6.5}, {"es": ["http://dc3"]}) == {"h": UNKNOWN}


@pytest.mark.parametrize("facets", [{}, {"es": ["http://ac25"]}, {"es": ["http://dc3"], "height": [6.6]}, {"es": [NONE]}])
def test_bi_mode_vehicle_is_compatible_with_any_track(facets):
    """With "not electrified" the vehicle can run without the contact line, so a supply, pantograph
    or wire height that does not match (or is missing) never makes it fail."""
    p = {"e": ["http://ac25", NONE], "h": 6.5, "g": ["http://g/1435"]}
    assert judge(ELEC, p, {**facets, "gauge": ["http://g/1668"]}) == {"e": OK, "h": OK, "g": FAIL}
    assert judge(ELEC, {"e": [NONE]}, facets) == {"e": OK}


def test_bi_mode_vehicle_keeps_the_comparison_for_the_detail():
    checks = checks_of(ELEC, {"e": ["http://ac25", NONE], "h": 6.5, "g": ["http://g/1435"]})
    assert (checks["e"].bypass, checks["h"].bypass, checks["g"].bypass) == (True, True, False)

    def raw(key, facets):
        return checks[key].run(c2.Feat(facets))[0]
    assert raw("e", {"es": ["http://dc3"]}) == FAIL and raw("e", {"es": ["http://ac25"]}) == OK
    assert raw("e", {"es": [NONE]}) == FAIL  # "not electrified" is not matched against the track's supply
    assert raw("e", {}) == raw("h", {}) == OK  # no contact line is fine
    assert raw("h", {"es": ["http://dc3"]}) == UNKNOWN


def test_a_missing_value_is_unknown_and_falls_back_to_the_section():
    p = {"g": ["http://g/1435"]}
    assert judge(ELEC, p, {}) == {"g": UNKNOWN}
    assert judge(ELEC, p, {}, section={"gauge": ["http://g/1435"]}) == {"g": OK}
    assert judge(ELEC, p, {}, section={"gauge": ["http://g/1668"]}) == {"g": FAIL}
    assert judge(ELEC, p, {"gauge": ["http://g/1435"]}, section={"gauge": ["http://g/1668"]}) == {"g": OK}  # its own first
    assert judge(RULES, p, {}, section={"gauge": ["http://g/1435"]}) == {"g": UNKNOWN}  # not a section facet there


# ---------- ETCS: a vehicle without the system ----------
ETCS = [rule("l", "hasValue", "lvl", without_value="http://N", without_matches=["http://N", "http://L0", "http://NTC"])]


@pytest.mark.parametrize(("vehicle", "runs_on"), [
    (["http://N"], {"N", "L0", "NTC"}), (["http://L1", "http://N"], {"N", "L0", "NTC", "L1"}), (["http://L2"], {"L2"})])
def test_vehicle_without_etcs_matches_tracks_that_do_not_require_it(vehicle, runs_on):
    ok = {t for t in ("N", "L0", "NTC", "L1", "L2") if judge(ETCS, {"l": vehicle}, {"lvl": [f"http://{t}"]}) == {"l": OK}}
    assert ok == runs_on
    assert judge(ETCS, {"l": vehicle}, {}) == {"l": UNKNOWN}
    assert not checks_of(ETCS, {"l": vehicle})["l"].bypass


@pytest.mark.parametrize("value", ["http://N", True])  # a literal can be implied as well
def test_implied_value_counts_with_the_tracks_own(value):
    r = [rule("l", "hasValue", "lvl", kind="boolean" if value is True else "terms",
              implied=[{"facet": "na", "when": "http://etcs", "value": value}])]
    assert judge(r, {"l": [value]}, {"na": ["http://etcs"]}) == {"l": OK}
    assert judge(r, {"l": [value]}, {"na": ["http://etcs"], "lvl": ["http://L2"]}) == {"l": OK}
    assert judge(r, {"l": [value]}, {"na": ["http://other"]}) == {"l": UNKNOWN}
    assert judge(r, {"l": [value]}, {"na": ["http://other"], "lvl": ["http://L2"]}) == {"l": FAIL}


# ---------- line categories ----------
LOAD = [rule(k, "minInclusive", "cat", kind="number", term_values=tv) for k, tv in
        (("axle", {"http://C2": 20.0, "http://D2": 22.5, "http://C4": 20.0}),
         ("mass", {"http://C2": 6.4, "http://D2": 6.4, "http://C4": 8.0}))]


def test_axle_load_picks_the_categories_that_allow_it():
    p = {"axle": 21}
    assert judge(LOAD, p, {"cat": ["http://D2"]}) == {"axle": OK}
    assert judge(LOAD, p, {"cat": ["http://C2"]}) == judge(LOAD, p, {"cat": ["http://C4"]}) == {"axle": FAIL}
    assert judge(LOAD, p, {"cat": ["http://C2", "http://D2"]}) == {"axle": OK}
    assert judge(LOAD, p, {"cat": ["http://Z9"]}) == judge(LOAD, p, {}) == {"axle": UNKNOWN}  # not listed; none


def test_one_category_must_allow_both_axle_load_and_mass_per_metre():
    def runs(axle, mass, *cats):
        return judge(LOAD, {"axle": axle, "mass": mass}, {"cat": [f"http://{c}" for c in cats]})
    assert runs(20, 7.0, "C4") == {"axle": OK, "mass": OK}
    assert runs(20, 7.0, "C2") == runs(20, 7.0, "D2") == {"axle": FAIL, "mass": FAIL}
    # D2 allows 22.5 t and C4 allows 8 t/m, but no category allows both
    assert runs(22.5, 8.0, "D2", "C4") == {"axle": FAIL, "mass": FAIL}


# ---------- the repo's rules for a train ----------
@pytest.fixture(scope="module")
def rules() -> list[dict]:
    from atlas.shapes import load_shapes
    return [vars(r) for r in load_shapes(REPO / "shapes").compat.rules]


def test_every_filled_characteristic_is_checked_and_inputs_are_not(rules):
    checks, ignored = c2.compile_profile(rules, {
        "maxSpeed": 140, "raisedPantographs": 2, "pantographSpacing": 20, "brakingDeceleration": 0.7,
        "maxDeceleration": 1.1, "trainIntegrity": [False], "currentLimitation": [True], "redTailLights": [False],
        "quiet": [False], "axleLoad": 21,
        "magneticBrake": [ATLAS + "BrakeService"], "safeConsistLength": [ATLAS + "SafeConsistLengthNone"]})
    assert not ignored
    # maxSpeed and pantographSpacing are only read by other rules
    assert sorted(c.key for c in checks) == sorted([
        "raisedPantographs", "brakingDeceleration", "maxDeceleration", "trainIntegrity", "currentLimitation",
        "redTailLights", "quiet", "axleLoad", "magneticBrake", "safeConsistLength"])
    for c in checks:
        assert c.run(c2.Feat({}))[0] in (OK, UNKNOWN)  # nothing known about the track: never a failure


def test_fire_category_compares_the_tracks_tunnels(rules):
    r = next(r for r in rules if r["key"] == "fireCategory")
    option = next(o for o in r["options"] if o["label"] == "Category A")
    allowed = option["matches"][0]
    refused = next(m for o in r["options"] for m in o["matches"] if m not in option["matches"])

    def runs(*tunnels, facets=None):
        return judge([r], {"fireCategory": [option["value"]]}, facets or {},
                     linked={"tunnel": [{r["facets"][0]: t} for t in tunnels]})["fireCategory"]
    assert runs() == OK  # no tunnel, nothing to comply with
    assert runs([]) == UNKNOWN and runs([allowed]) == OK
    assert runs([refused]) == runs([allowed], [refused]) == c2.CONDITIONS  # one tunnel is enough; derogable
    assert runs(facets={r["facets"][0]: [refused]}) == OK  # the track's own value is not a tunnel's


def test_a_train_that_has_it_runs_where_it_is_required(rules):
    r = [x for x in rules if x["key"] == "trainIntegrity"]
    facet = r[0]["facets"][0]

    def raw(has, *vals):
        return checks_of(r, {"trainIntegrity": [has]})["trainIntegrity"].run(c2.Feat({facet: list(vals)}))[0]
    assert [raw(True, False), raw(True), raw(False, False)] == [OK, OK, OK]
    with pytest.raises(cx.ProfileError):
        c2.compile_profile(rules, {"trainIntegrity": ["yes"]})


def test_options_of_the_magnetic_brake(rules):
    r = next(x for x in rules if x["key"] == "magneticBrake")
    facet = r["facets"][0]

    def raw(option, *vals):
        return checks_of([r], {"magneticBrake": [ATLAS + option]})["magneticBrake"].run(c2.Feat({facet: list(vals)}))[0]
    ok, maybe = cx.option_sets(r, [ATLAS + "BrakeService"])
    never = next(m for o in r["options"] for m in o["matches"] + o["maybe"] if m not in ok + maybe)
    assert [raw("BrakeService", v) for v in (ok[0], maybe[0], never)] == [OK, UNKNOWN, FAIL]
    assert [raw("BrakeNotFitted", v) for v in (ok[0], maybe[0], never)] == [OK, OK, OK]  # whatever the track allows
    assert raw("BrakeNotFitted") == OK and raw("BrakeService") == UNKNOWN


def test_options_of_which_one_value_must_suit():
    r = [rule("t", "hasValue", "zone", options=[{"value": "T1", "matches": ["a"], "maybe": ["b"], "any": False}])]
    assert [judge(r, {"t": ["T1"]}, {"zone": z})["t"] for z in (["a", "c"], ["b", "c"], ["c"], [])] == [OK, UNKNOWN, FAIL, UNKNOWN]


def test_options_that_every_value_must_suit():
    r = [rule("t", "in", "zone", options=[{"value": "T1", "matches": ["a"], "maybe": ["b"], "any": False},
                                          {"value": "T2", "matches": ["c"], "maybe": [], "any": False}])]
    assert [judge(r, {"t": ["T1"]}, {"zone": z})["t"] for z in (["a"], ["a", "b"], ["a", "c"], [])] == [OK, UNKNOWN, FAIL, UNKNOWN]


def test_records_without_a_speed_of_the_train_must_all_allow_it(rules):
    r = [x for x in rules if x["key"] == "raisedPantographs"]
    rows = {n: {"speed": 100 + n, "number": n} for n in (1, 3, 4)}

    def runs(*numbers):
        return judge(r, {"raisedPantographs": 3}, {r[0]["facets"][0]: [rows[n] for n in numbers]})["raisedPantographs"]
    # an operational rule: a failure is compatible with conditions
    assert [runs(3, 4), runs(1, 4), runs(1), runs()] == [OK, UNKNOWN, c2.CONDITIONS, UNKNOWN]


def test_braking_runs_at_the_lower_of_both_speeds(rules):
    r = [x for x in rules if x["key"] in ("brakingDeceleration", "maxSpeed", "brakeResponseTime")]

    def raw(speed, track):
        p = {"brakingDeceleration": 0.7, "maxSpeed": speed, "brakeResponseTime": 0}
        return checks_of(r, p)["brakingDeceleration"].run(c2.Feat({"maximumBrakingDistance": [1000], "maximumPermittedSpeed": track}))[0]
    # at 0.7 m/s² 1,000 m is enough up to 134 km/h
    assert [raw(160, [120]), raw(120, [160]), raw(160, [160])] == [OK, OK, FAIL]
    assert raw(160, []) == FAIL and raw(120, []) == OK  # the track's speed is not known: the vehicle's
    with pytest.raises(cx.ProfileError, match="more than 0"):
        c2.compile_profile(rules, {"brakingDeceleration": 0})
