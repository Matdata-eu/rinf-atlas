"""2.0 vehicle check (api/app2/compat2.py): the repo's rules over a small network in a real TripleTrail.

S1 has track T1 (standard gauge, 25 kV, ETCS level 2, a tunnel, two load capability rows,
160 km/h) and, by era:hasPart, T2 (standard gauge, not electrified); S2 has T3 (Iberian gauge,
no ETCS, class B PZB); S3 has no track. Operational point OP1 has sidings Y1 (standard gauge)
and, by era:hasPart, Y2 (Iberian); OP2 has none.
"""
import importlib
import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
BIN = shutil.which("tripletrail")
pytestmark = pytest.mark.skipif(BIN is None, reason="the tripletrail command is not installed")
REPO = Path(__file__).resolve().parents[2]
ATLAS = "https://rinf-atlas.matdata.eu/ns#"
ERA = "http://data.europa.eu/949/"
C = ERA + "concepts/"
G = f"{ERA}graph/0082"
STD, IBERIAN = C + "nominal-track-gauges/30", C + "nominal-track-gauges/70"
AC25, NONE = C + "energy-supply-systems/AC25", C + "contact-line-systems/40"
FIRE_B = C + "rolling-stock-fire/eratv/20"
L2, LN = C + "etcs-levels/30", C + "etcs-levels/10"
PZB, KVB = C + "train-protection-legacy-systems/01", C + "train-protection-legacy-systems/02"
ESC_A, ESC_B = C + "etcs-system-compatibilities/248", C + "etcs-system-compatibilities/269"
ESC_UNDEF = C + "etcs-system-compatibilities/10"
RSC_V, RSC_D = C + "radio-system-compatibilities-voice/20", C + "radio-system-compatibilities-data/20"
RSC_V_UNDEF = C + "radio-system-compatibilities-voice/10"
RADIO_B = C + "legacy-radio-systems/26"
T1_RANGE, T2_RANGE, TRX = C + "temperature-ranges/10", C + "temperature-ranges/20", C + "temperature-ranges/40"


def _defs() -> dict:
    from atlas.defs import defs
    from atlas.shapes import load_shapes
    return json.loads(json.dumps(defs(load_shapes(REPO / "shapes")), default=str))


def _update(base, ds, q):
    httpx.post(f"{base}/{ds}/update", content=q.encode(),
               headers={"Content-Type": "application/sparql-update"}).raise_for_status()


LC, TD = C + "load-capability-line-categories/", C + "train-detection/"
DATA = f"""PREFIX era: <{ERA}> PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
INSERT DATA {{ GRAPH <{G}> {{
  <http://ex/S1> a era:SectionOfLine . <http://ex/S2> a era:SectionOfLine . <http://ex/S3> a era:SectionOfLine .
  <http://ex/T1> a era:RunningTrack ; era:isPartOf <http://ex/S1> ; era:wheelSetGauge <{STD}> ;
     era:maximumPermittedSpeed 160 ; era:etcs [ era:etcsLevelType <{L2}> ; era:etcsSystemCompatibility <{ESC_A}> ] ;
     era:voiceRadioCompatible <{RSC_V}> ; era:dataRadioCompatible <{RSC_D}> ;
     era:trainDetectionSystem [ era:trainDetectionSystemType <{C}train-detection/20> ] ;
     era:minimumHorizontalRadius 300 ; era:temperatureRange <{T1_RANGE}> ; era:automaticDroppingDeviceRequired true ;
     era:gradientProfile "+1.0(0.745), -12.5(144.676)" ;
     era:contactLineSystem [ era:energySupplySystem <{AC25}> ; era:minimumContactWireHeight 5.0 ;
                             era:maxCurrentStandstillPantograph 80 ] ;
     era:permittedContactForce "60-90" ; era:hasHotAxleBoxDetector true ; era:hasSevereWeatherConditions true ;
     era:tracksideHabd [ era:hotAxleBoxDetectorTSICompliant false ] ;
     era:trackLoadCapability [ era:loadCapabilityLineCategory <{C}load-capability-line-categories/D4> ; era:loadCapabilitySpeed 100 ] ,
                             [ era:loadCapabilityLineCategory <{C}load-capability-line-categories/C2> ; era:loadCapabilitySpeed 160 ] .
  <http://ex/X1> a era:Tunnel ; era:isPartOf <http://ex/T1> ; era:rollingStockFireCategory <{C}rolling-stock-fire/30> .
  <http://ex/S1> era:hasPart <http://ex/T2> .
  <http://ex/T2> a era:RunningTrack ; era:wheelSetGauge <{STD}> ; era:voiceRadioCompatible <{RSC_V_UNDEF}> ;
     era:minimumHorizontalRadius 0 .
  <http://ex/T1> era:trackDirection <{C}track-running-directions/10> .
  <http://ex/OP1> a era:OperationalPoint . <http://ex/OP2> a era:OperationalPoint .
  <http://ex/Y1> a era:Siding ; era:isPartOf <http://ex/OP1> ; era:wheelSetGauge <{STD}> .
  <http://ex/OP1> era:hasPart <http://ex/Y2> . <http://ex/Y2> a era:Siding ; era:wheelSetGauge <{IBERIAN}> .
  <http://ex/T3> a era:RunningTrack ; era:isPartOf <http://ex/S2> ; era:wheelSetGauge <{IBERIAN}> ;
     era:notApplicable era:etcs ; era:protectionLegacySystem <{PZB}> ; era:legacyRadioSystem <{RADIO_B}> ;
     era:trainDetectionSystem [ era:trainDetectionSystemType <{TD}10> ] , [ era:trainDetectionSystemType <{TD}N> ] .
}}
  GRAPH <{ERA}graph/vocab> {{
  <{LC}40> skos:inScheme <{LC}LoadCapabilityLineCategories> ; skos:notation "C2" .
  <{LC}90> skos:inScheme <{LC}LoadCapabilityLineCategories> ; skos:notation "D4" .
  <{TD}10> skos:inScheme <{TD}TrainDetectionSystems> . <{TD}20> skos:inScheme <{TD}TrainDetectionSystems> .
  <{TD}eratv/axle-counters> skos:inScheme <{TD}TrainDetectionSystems> .
}} }}"""


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([BIN, "serve", "--bind", f"127.0.0.1:{port}", "--location", str(tmp_path_factory.mktemp("tt")),
                          "--dataset", "prod", "--dataset", "atlas", "--union-default-graph", "prod"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/$/ready").json().get("ready"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    _update(base, "atlas", f"""PREFIX atlas: <{ATLAS}> INSERT DATA {{
  <urn:atlas:prod:dataset:x> a <http://www.w3.org/ns/dcat#Dataset> ; atlas:env "prod" ; atlas:graph <{G}> ;
     atlas:kind "provider" ; atlas:status "loaded" ; atlas:provider "CFL" ; atlas:fingerprint "a|b|1" .
  <urn:atlas:prod:setting:d> a atlas:Setting ; atlas:env "prod" ; atlas:key "defs" ; atlas:value {json.dumps(json.dumps(_defs()))} . }}""")
    _update(base, "prod", DATA)
    mp = pytest.MonkeyPatch()
    mp.setenv("ATLAS_TRIPLETRAIL_URL", base)
    mp.setenv("ATLAS_CONFIG", str(REPO / "config" / "environments.yaml"))
    mp.setenv("ATLAS_SHAPES", str(REPO / "shapes"))
    mp.setenv("ATLAS_LAYERS", str(tmp_path_factory.mktemp("cfg") / "none.yaml"))
    mp.setenv("ATLAS_ENVS", "prod")
    import app2.main as m
    from fastapi.testclient import TestClient
    m = importlib.reload(m)
    with TestClient(m.app) as c:
        yield c
    mp.undo()
    p.terminate()
    p.wait(10)


def check(client, profile) -> dict:
    r = client.post("/api/compatibility", json={"env": "prod", "profile": profile})
    assert r.status_code == 200, r.text
    j = r.json()
    return {c: sorted(j[c]) for c in ("green", "yellow", "red") + (("orange",) if j["orange"] else ())}


def test_index(client):
    x = client.get("/api/compatibility/index", params={"env": "prod"}).json()
    assert x["sections"] == 3 and x["tracks"]["running-track"] == 3 and x["linked"] == {"tunnel": 1}
    assert x["section_links"] == 3  # by era:isPartOf and by ^era:hasPart
    assert (x["operational_points"], x["op_links"]) == (1, 2)  # OP1's sidings, both ways too


def test_gauge(client):
    # a section is as good as its best track; a section without tracks is unknown
    assert check(client, {"wheelSetGauge": [STD]}) == {
        "green": ["http://ex/S1"], "yellow": ["http://ex/S3"], "red": ["http://ex/S2"]}
    assert check(client, {"wheelSetGauge": [IBERIAN]}) == {
        "green": ["http://ex/S2"], "yellow": ["http://ex/S3"], "red": ["http://ex/S1"]}


def test_contact_line(client):
    # T1 is 25 kV, T2 and T3 state no contact line data: S1 green through T1
    assert check(client, {"energySupplySystem": [AC25]})["green"] == ["http://ex/S1"]
    # a contact wire of at least 5.2 m: T1 fails; missing contact line data is unknown, not "none"
    # (the shared rules: only contact-line-systems/40 says not electrified)
    assert check(client, {"minimumContactWireHeight": 5.2}) == {
        "green": [], "yellow": ["http://ex/S1", "http://ex/S2", "http://ex/S3"], "red": []}
    # a bi-mode vehicle can run without one: every track is compatible
    assert "http://ex/S1" in check(client, {"energySupplySystem": [AC25, NONE], "minimumContactWireHeight": 5.2})["green"]


def test_linked_tunnel(client):
    # T1's tunnel allows fire category B; T2 has no tunnel, so S1 is green either way
    assert check(client, {"fireCategory": [FIRE_B]})["green"] == ["http://ex/S1", "http://ex/S2"]


def test_train_protection_alternatives(client):
    # ETCS and class B are alternatives: a vehicle with level 2 and PZB runs on T1 (level 2,
    # no class B) and on T3 (no ETCS, PZB only)
    both = {"etcsLevel": [L2], "protectionLegacySystem": [PZB]}
    assert check(client, both) == {"green": ["http://ex/S1", "http://ex/S2"], "yellow": ["http://ex/S3"], "red": []}
    # with level 2 only, T3 (ETCS not applicable: level N) is not compatible
    assert check(client, {"etcsLevel": [L2]})["red"] == ["http://ex/S2"]
    # with PZB only, T1 and T2 have no class B: unknown
    assert check(client, {"protectionLegacySystem": [PZB]}) == {
        "green": ["http://ex/S2"], "yellow": ["http://ex/S1", "http://ex/S3"], "red": []}
    # level 2 and KVB: T3 has neither
    assert check(client, {"etcsLevel": [L2], "protectionLegacySystem": [KVB]})["red"] == ["http://ex/S2"]
    # "No ETCS installed" is no alternative: it passes T3 (no ETCS), which still needs PZB; on S1
    # T1 requires ETCS and T2 has no data
    assert check(client, {"etcsLevel": [LN], "protectionLegacySystem": [KVB]}) == {
        "green": [], "yellow": ["http://ex/S1", "http://ex/S3"], "red": ["http://ex/S2"]}
    assert check(client, {"etcsLevel": [LN], "protectionLegacySystem": [PZB]})["green"] == ["http://ex/S2"]


def test_explain_alternative(client):
    both = {"etcsLevel": [L2], "protectionLegacySystem": [PZB]}
    e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S2", "profile": both}).json()
    assert e["status"] == "green"
    (t3,) = e["tracks"]
    by = {x["key"]: x for x in t3["results"]}
    assert t3["status"] == "green" and by["protectionLegacySystem"]["result"] == "ok"
    etcs = by["etcsLevel"]
    assert (etcs["result"], etcs["own_result"], etcs["alternative"]) == ("ok", "fail", "protectionLegacySystem")
    assert etcs["note"] == "Not needed: compatible through Class B train protection"


def test_values_outside_the_code_lists(client):
    # S2's track T3 has track circuits and the undefined train-detection/N: N counts as no value
    td = TD + "10"
    assert "http://ex/S2" in check(client, {"trainDetectionSystemType": [td]})["green"]
    # ERATV's "axle counters" is RINF's wheel detector
    assert "http://ex/S1" in check(client, {"trainDetectionSystemType": [TD + "eratv/axle-counters"]})["green"]
    assert "http://ex/S1" in check(client, {"trainDetectionSystemType": [td]})["yellow"]
    rules = {x["key"]: x for x in client.get("/api/compatibility/rules", params={"env": "prod"}).json()["rules"]}
    offered = [v["value"] for v in rules["trainDetectionSystemType"]["values"]]
    assert TD + "N" not in offered and TD + "eratv/axle-counters" not in offered and td in offered
    # T1's load capability load-capability-line-categories/D4 and /C2 count as /90 and /40
    rules_lc = [v["value"] for v in rules["lineCategory"]["values"]]
    assert LC + "90" in rules_lc and LC + "D4" not in rules_lc


def test_values_the_rules_name_are_kept(monkeypatch):
    # etcs-levels/10 ("no ETCS") is in no code list, but the ETCS rule compares it (its
    # atlas:withoutValue): it stays, where etcs-levels/40 counts as no value
    from app2 import compat2 as c2
    monkeypatch.setattr(c2.m, "select", lambda env, q: [{"c": {"value": L2}, "n": {"value": "2"}}])
    keep = c2._named(_defs()["compat"]["rules"])
    assert LN in keep and TD + "20" in keep
    out = {"t1": {"etcs.etcsLevelType": [LN, C + "etcs-levels/40"]}, "t2": {"etcs.etcsLevelType": [C + "etcs-levels/40"]}}
    c2._code_list_values("prod", out, keep)
    assert out == {"t1": {"etcs.etcsLevelType": [LN]}, "t2": {}}


def test_etcs_counts_with_its_system_compatibility(client):
    # T1 is level 2 with ESC A: a level 2 vehicle without that ESC is not compatible with it
    # (S1 stays yellow through T2, which has no ETCS data)
    assert check(client, {"etcsLevel": [L2], "etcsSystemCompatibility": [ESC_A]})["green"] == ["http://ex/S1"]
    e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1", "profile": {
        "etcsLevel": [L2], "etcsSystemCompatibility": [ESC_B]}}).json()
    t1 = next(t for t in e["tracks"] if t["iri"] == "http://ex/T1")
    assert t1["status"] == "red" and {x["key"]: x["result"] for x in t1["results"]} == {
        "etcsLevel": "ok", "etcsSystemCompatibility": "fail"}
    # ... unless class B does it (T3 has PZB): the ESC is part of the ETCS alternative only
    both = {"etcsLevel": [L2], "etcsSystemCompatibility": [ESC_B], "protectionLegacySystem": [PZB]}
    assert check(client, both) == {"green": ["http://ex/S2"], "yellow": ["http://ex/S1", "http://ex/S3"], "red": []}
    e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S2", "profile": both}).json()
    by = {x["key"]: x for x in e["tracks"][0]["results"]}
    assert by["etcsSystemCompatibility"]["alternative"] == "protectionLegacySystem"
    assert by["etcsSystemCompatibility"]["note"] == "Not needed: compatible through Class B train protection"


def test_radio_alternatives_and_undefined_values(client):
    gsmr = {"voiceRadioCompatible": [RSC_V], "dataRadioCompatible": [RSC_D]}
    # T1 has both RSC; T2 says voice RSC "Not Defined" (no value: unknown); T3 has a class B radio only
    assert check(client, gsmr) == {"green": ["http://ex/S1"], "yellow": ["http://ex/S2", "http://ex/S3"], "red": []}
    assert check(client, {**gsmr, "legacyRadioSystem": [RADIO_B]})["green"] == ["http://ex/S1", "http://ex/S2"]
    e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1",
                                                        "profile": {"voiceRadioCompatible": [RSC_V]}}).json()
    t2 = next(t for t in e["tracks"] if t["iri"] == "http://ex/T2")
    (v,) = t2["results"]
    assert v["result"] == "unknown" and v["note"] == "Not defined by the infrastructure manager: counts as no value"
    # "Not Defined" is no choice for a vehicle
    rules = {r["key"]: r for r in client.get("/api/compatibility/rules", params={"env": "prod"}).json()["rules"]}
    assert RSC_V_UNDEF not in [x["value"] for x in rules["voiceRadioCompatible"]["values"]]
    assert rules["etcsLevel"]["all_of"] == "etcs" and rules["voiceRadioCompatible"]["any_of"] == "radio"
    topics = [s["topic"] for s in rules["etcsSystemCompatibility"]["explanation"]["steps"]]
    assert "together" in topics and "alternative" in topics and "unknown" in topics


def test_curve_radius_temperature_and_dropping_device(client):
    def t1(profile):
        e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1", "profile": profile}).json()
        return {t["iri"]: {x["key"]: x for x in t["results"]} for t in e["tracks"]}
    # T1's tightest curve is 300 m; T2 gives 0, which says nothing (unknown)
    assert check(client, {"minimumHorizontalRadius": 250})["green"] == ["http://ex/S1"]
    r = t1({"minimumHorizontalRadius": 400})
    assert r["http://ex/T1"]["minimumHorizontalRadius"]["result"] == "fail"
    assert r["http://ex/T2"]["minimumHorizontalRadius"]["result"] == "unknown"
    # a T2 vehicle is not made for T1's range; a TRX vehicle covers every range
    # derogable (rinf-atlas#163): an exceptional transport request, compatible with conditions
    tr = t1({"temperatureRange": [T2_RANGE]})["http://ex/T1"]["temperatureRange"]
    assert tr["result"] == "conditions" and tr["derogable"] is True and "exceptional transport" in tr["condition"]
    assert check(client, {"temperatureRange": [TRX]})["green"] == ["http://ex/S1"]
    # T1 requires an automatic dropping device
    # operational (rinf-atlas#163): the railway undertaking handles it, compatible with conditions
    dd = t1({"automaticDroppingDevice": [False]})["http://ex/T1"]["automaticDroppingDevice"]
    assert dd["result"] == "conditions" and dd["category"] == "operational" and "operational condition" in dd["condition"]
    e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1",
                                                        "profile": {"automaticDroppingDevice": [False]}}).json()
    assert {t["iri"]: t["status"] for t in e["tracks"]}["http://ex/T1"] == "orange"
    # a section takes its best track (T2 has no range: unknown), and the answer has the colour
    j = client.post("/api/compatibility", json={"env": "prod", "profile": {"temperatureRange": [T2_RANGE]}}).json()
    assert j["orange"] == [] and j["counts"]["orange"] == 0 and "http://ex/S1" in j["yellow"]
    assert check(client, {"automaticDroppingDevice": [True]})["green"] == ["http://ex/S1", "http://ex/S2"]


def test_bad_profile(client):
    r = client.post("/api/compatibility", json={"env": "prod", "profile": {"minimumContactWireHeight": "high"}})
    assert r.status_code == 400
    r = client.post("/api/compatibility", json={"env": "prod", "profile": {"maxSpeed": 100}})
    assert r.status_code == 400  # only an input: nothing to check


def test_explain(client):
    r = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1",
                                                         "profile": {"minimumContactWireHeight": 5.2, "wheelSetGauge": [STD]}})
    assert r.status_code == 200, r.text
    e = r.json()
    assert (e["iri"], e["status"]) == ("http://ex/S1", "yellow")
    by = {t["iri"]: {x["key"]: x for x in t["results"]} for t in e["tracks"]}
    assert set(by) == {"http://ex/T1", "http://ex/T2"}
    t1 = by["http://ex/T1"]["minimumContactWireHeight"]
    assert t1["result"] == "fail" and [v["value"] for v in t1["values"]] == [5]
    t2 = by["http://ex/T2"]["minimumContactWireHeight"]
    assert t2["result"] == "unknown"  # T2 states no contact line data
    assert by["http://ex/T2"]["wheelSetGauge"]["result"] == "ok"
    # T1 allows 160 km/h: a 200 km/h train is checked against the C2 row there
    lc = LC + "40"  # the data's load-capability-line-categories/C2 is outside the code list: C2 is /40
    e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1",
                                                        "profile": {"lineCategory": [lc], "maxSpeed": 200}}).json()
    t1 = {x["key"]: x for t in e["tracks"] if t["iri"] == "http://ex/T1" for x in t["results"]}["lineCategory"]
    assert t1["result"] == "ok"
    assert t1["note"] == "The rows for a speed of 160 (the track's maximum permitted speed) apply"
    assert client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/none",
                                                           "profile": {"wheelSetGauge": [STD]}}).status_code == 404


def test_rules(client):
    r = client.get("/api/compatibility/rules", params={"env": "prod"}).json()
    rules = {x["key"]: x for x in r["rules"]}
    gauge = {v["value"]: v["count"] for v in rules["wheelSetGauge"]["values"]}
    assert gauge[STD] == 3 and gauge[IBERIAN] == 2  # with the sidings of OP1
    energy = rules["energySupplySystem"]["values"]
    assert energy[0]["value"] == NONE and energy[0]["count"] == 4  # tracks without a contact line
    assert rules["minimumContactWireHeight"]["range"] == {"min": 5.0, "max": 5.0, "count": 1}
    assert all(x["explanation"] for x in r["rules"])
    assert rules["etcsLevel"]["any_of"] == rules["protectionLegacySystem"]["any_of"] == "trainProtection"
    assert any(s["topic"] == "alternative" for s in rules["etcsLevel"]["explanation"]["steps"])


def test_combine(client):
    train = {"vehicles": [{"values": {"wheelSetGauge": [STD], "maxSpeed": 160}},
                          {"values": {"wheelSetGauge": [STD], "maxSpeed": 120}}]}
    r = client.post("/api/compatibility/combine", json={"train": train}).json()
    assert r["profile"]["maxSpeed"] == 120
    j = client.post("/api/compatibility", json={"env": "prod", "train": train}).json()
    assert j["profile"]["maxSpeed"] == 120 and j["green"] == ["http://ex/S1"]


def test_entered_stopping_distance():
    """rinf-routing#349 (architect): the operator's own stopping distance and the speed it is from
    come before the declared one, with its conditions, and count only where the train runs at
    that speed or slower; one value alone is refused."""
    from app import compat as cx
    from app2 import compat2 as c2
    rules = _defs()["compat"]["rules"]
    by = {r["key"]: r for r in rules}
    assert by["brakingDeceleration"]["braking"]["stopping_from"] == "stoppingDistance"
    assert by["brakingDeceleration"]["braking"]["stopping_speed_from"] == "stoppingDistanceSpeed"

    def run(profile, facets):
        checks, _ = c2.compile_profile(rules, profile)
        # the rule's own result: a fail stays a fail here, whatever its category
        return {c.key: c.run(c2.Feat(facets, {}, {}))[0] for c in checks}["brakingDeceleration"]

    f = {"maximumBrakingDistance": [1000], "maximumPermittedSpeed": [160]}
    at = {"maxSpeed": 160, "emergencyStoppingDistance": 950}
    assert run({**at, "stoppingDistance": 1100, "stoppingDistanceSpeed": 160}, f) == cx.FAIL
    assert run({**at, "stoppingDistance": 900, "stoppingDistanceSpeed": 200}, f) == cx.OK
    assert run({**at, "stoppingDistance": 500, "stoppingDistanceSpeed": 100}, f) == cx.UNKNOWN
    with pytest.raises(cx.ProfileError, match="needs both"):
        run({**at, "stoppingDistance": 900}, f)
    note = cx.check_note(by["brakingDeceleration"], {"facets": f},
                         {**at, "stoppingDistance": 500, "stoppingDistanceSpeed": 100}, [1000], 1, by)
    assert "Entered stopping distance from 100 km/h: 500 m" in note and "runs up to 160 km/h" in note


# ---------- the evaluator on its own (compile_profile) ----------
def _run(profile, facets, section=None, linked=None):
    from app2 import compat2 as c2
    rules = _defs()["compat"]["rules"]
    checks, _ = c2.compile_profile(rules, profile)
    x = c2.Feat(facets, section or {}, linked or {})
    # the rule's own result: a failure stays a failure here, whatever its category
    return {c.key: c2.OK if c.bypass else c.run(x)[0] for c in checks}


def test_a_failure_by_category():
    """rinf-atlas#163: only a failed technical rule that is not derogable makes a track not
    compatible; an operational or derogable one leaves it compatible with conditions, between
    unknown and not compatible."""
    from app2 import compat2 as c2
    rules = {r["key"]: r for r in _defs()["compat"]["rules"]}
    assert rules["wheelSetGauge"]["category"] == "technical" and not rules["wheelSetGauge"]["derogable"]
    assert rules["gaugingProfile"]["derogable"] and rules["quiet"]["category"] == "operational"
    checks, _ = c2.compile_profile(list(rules.values()), {"quiet": False, "wheelSetGauge": [STD]})
    by = {c.key: c for c in checks}
    assert c2.effective(by["quiet"], c2.FAIL) == c2.CONDITIONS
    assert c2.effective(by["wheelSetGauge"], c2.FAIL) == c2.FAIL
    assert c2.combined(checks, [c2.CONDITIONS, c2.UNKNOWN]) == c2.CONDITIONS
    assert c2.combined(checks, [c2.CONDITIONS, c2.FAIL]) == c2.FAIL
    assert c2.combined(checks, [c2.OK, c2.UNKNOWN]) == c2.UNKNOWN


def test_record_row_at_the_vehicle_speed():
    from app2.compat2 import Rec
    rows = [Rec(speed=120, number=2, distance=20), Rec(speed=200, number=1, distance=200)]
    f = {"trackRaisedPantographsDistanceAndSpeed": rows}
    assert _run({"raisedPantographs": 2, "maxSpeed": 100}, f) == {"raisedPantographs": 0}
    assert _run({"raisedPantographs": 2, "maxSpeed": 160}, f) == {"raisedPantographs": 2}  # the 200 row: 1
    assert _run({"raisedPantographs": 1, "maxSpeed": 250}, f) == {"raisedPantographs": 1}  # no row covers it
    assert _run({"raisedPantographs": 2}, f) == {"raisedPantographs": 1}  # some rows allow it


def test_rows_are_selected_at_the_track_speed_when_lower():
    from app2.compat2 import Rec
    rows = [Rec(speed=120, number=2, distance=20), Rec(speed=200, number=1, distance=200)]
    f = {"trackRaisedPantographsDistanceAndSpeed": rows}
    # a 200 km/h train runs at most 110 here: the 120 row applies, not the 200 one
    assert _run({"raisedPantographs": 2, "maxSpeed": 200}, {**f, "maximumPermittedSpeed": [110]}) == {"raisedPantographs": 0}
    assert _run({"raisedPantographs": 2, "maxSpeed": 200}, f) == {"raisedPantographs": 2}
    # a track without a speed takes its section's
    assert _run({"raisedPantographs": 2, "maxSpeed": 200}, f, {"maximumPermittedSpeed": [110]}) == {"raisedPantographs": 0}
    d4 = C + "load-capability-line-categories/90"  # D4: 22.5 t, 8.0 t/m
    lc = {"trackLoadCapability": [Rec(category=d4, speed=110)], "trackLoadCapability.loadCapabilityLineCategory": [d4]}
    profile = {"lineCategory": [d4], "axleLoad": 22.5, "massPerMetre": 8.0, "maxSpeed": 160}
    assert _run(profile, {**lc, "maximumPermittedSpeed": [110]}) == {"lineCategory": 0, "axleLoad": 0, "massPerMetre": 0}


def test_compatible_up_to_a_slower_row():
    from app2 import compat2 as c2
    from app2.compat2 import Rec
    f = {"trackRaisedPantographsDistanceAndSpeed": [Rec(speed=160, number=2, distance=150), Rec(speed=100, number=3, distance=100)]}
    # no row reaches 200: a slower one allows 2 pantographs, so it runs there slower (unknown)
    assert _run({"raisedPantographs": 2, "maxSpeed": 200}, f) == {"raisedPantographs": 1}
    assert _run({"raisedPantographs": 3, "maxSpeed": 200}, f) == {"raisedPantographs": 1}
    # no slower row allows 4 either: not compatible
    assert _run({"raisedPantographs": 4, "maxSpeed": 200}, f) == {"raisedPantographs": 2}
    rules = _defs()["compat"]["rules"]
    (ch,), _ = c2.compile_profile(rules, {"raisedPantographs": 3, "maxSpeed": 200})
    x = c2.Feat({**f, "maximumPermittedSpeed": [180]})
    assert ch.note(x) == "Compatible up to 100: no row covers a speed of 180 (the track's maximum permitted speed)"
    (ch,), _ = c2.compile_profile(rules, {"raisedPantographs": 2, "maxSpeed": 140})
    assert ch.note(x) == "The row for a speed up to 160 applies (at 140)"
    d4, c2_ = C + "load-capability-line-categories/90", C + "load-capability-line-categories/40"  # D4, C2
    lc = {"trackLoadCapability": [Rec(category=d4, speed=100), Rec(category=c2_, speed=160)],
          "trackLoadCapability.loadCapabilityLineCategory": [d4, c2_]}
    assert _run({"lineCategory": [d4], "maxSpeed": 200}, lc) == {"lineCategory": 1}  # D4 up to 100
    assert _run({"axleLoad": 25.0, "maxSpeed": 200}, lc) == {"axleLoad": 2}  # no category allows 25 t
    assert _run({"lineCategory": [d4], "maxSpeed": 120}, lc) == {"lineCategory": 2}  # C2 at 120
    # a track without rows has none to name, also when its speed caps the vehicle's
    (ch,), _ = c2.compile_profile(rules, {"lineCategory": [d4], "maxSpeed": 160})
    assert ch.note(c2.Feat({"maximumPermittedSpeed": [110]})) is None
    assert ch.note(c2.Feat({**lc, "maximumPermittedSpeed": [110]})) == "The rows for a speed of 110 (the track's maximum permitted speed) apply"


def test_braking_distance():
    f = {"maximumBrakingDistance": [1000], "maximumPermittedSpeed": [160]}
    now = {"brakeResponseTime": 0}
    assert _run({"brakingDeceleration": 1.0, **now}, f) == {"brakingDeceleration": 0}  # 988 m
    assert _run({"brakingDeceleration": 0.9, **now}, f) == {"brakingDeceleration": 2}  # 1097 m
    # the train keeps its speed while the brakes apply: 2 s when not filled in (+89 m)
    assert _run({"brakingDeceleration": 1.0}, f) == {"brakingDeceleration": 2}  # 1077 m
    assert _run({"brakingDeceleration": 1.1, "brakeResponseTime": 1}, f) == {"brakingDeceleration": 0}  # 942 m
    assert _run({"brakingDeceleration": 0.9, "maxSpeed": 120}, f) == {"brakingDeceleration": 0}
    # more braking requirements: a specific check where it would pass; a failing train still fails
    more = {**f, "hasAdditionalBrakingInformation": [True]}
    assert _run({"brakingDeceleration": 0.9, "maxSpeed": 120}, more) == {"brakingDeceleration": 1}
    assert _run({"brakingDeceleration": 0.9}, more) == {"brakingDeceleration": 2}
    assert _run({"brakingDeceleration": 0.9, "maxSpeed": 120},
                {**f, "hasAdditionalBrakingInformation": [False]}) == {"brakingDeceleration": 0}
    # the note: an estimate, and the speed at which the train meets the distance
    from app import compat as cx
    rules = {r["key"]: r for r in _defs()["compat"]["rules"]}
    note = cx.check_note(rules["brakingDeceleration"], {"facets": f}, {"brakingDeceleration": 1.0}, [1000], 2, rules)
    assert note == ("Estimated braking distance from 160 km/h at a mean deceleration of 1 m/s²: 1077 m (2 s response time); "
                    "the track allows 1000 m, met up to 154 km/h")
    assert cx.braking_distance(cx.braking_speed(1000, 1.0, 2), 1.0, 2) == pytest.approx(1000)
    note = cx.check_note(rules["brakingDeceleration"], {"facets": f}, {"brakingDeceleration": 1.2}, [1000], 0, rules)
    assert note.endswith(": compatible on this estimate")


def test_declared_stopping_distance():
    """rinf-routing#316 (architect): the declared emergency stopping distance, one point at the
    train's maximum speed, comes before the mean deceleration; mirrors RINF Routing's evaluator.
    The rules here get atlas:declaredFrom by hand until rules.ttl is re-pinned (#197)."""
    import copy

    from app import compat as cx
    from app2 import compat2 as c2
    rules = _defs()["compat"]["rules"]
    by = {r["key"]: r for r in rules}
    decl = copy.deepcopy(by["brakeResponseTime"])
    decl.update(key="emergencyStoppingDistance", label="Declared emergency stopping distance")
    by["brakingDeceleration"]["braking"]["declared_from"] = "emergencyStoppingDistance"
    rules = [*rules, decl]
    by["emergencyStoppingDistance"] = decl

    def run(profile, facets):
        checks, _ = c2.compile_profile(rules, profile)
        # the rule's own result: braking is operational (#163), so a failure shows as orange
        return {c.key: c.run(c2.Feat(facets, {}, {}))[0] for c in checks}["brakingDeceleration"]

    f = {"maximumBrakingDistance": [1000], "maximumPermittedSpeed": [160]}
    at = {"maxSpeed": 160, "brakingDeceleration": 0.5}
    assert run({**at, "emergencyStoppingDistance": 950}, f) == cx.OK  # 0.5 m/s² alone would fail
    assert run({**at, "brakingDeceleration": 2, "emergencyStoppingDistance": 1100}, f) == cx.FAIL
    slow = {"maximumBrakingDistance": [1000], "maximumPermittedSpeed": [120]}
    fast = {"maxSpeed": 200, "emergencyStoppingDistance": 950}
    assert run(fast, slow) == cx.OK  # from a lower speed: shorter
    assert run(fast, {**slow, "maximumBrakingDistance": [500]}) == cx.UNKNOWN  # a fail is not proven
    grad = {**f, "gradientProfile": ["-10.0(+1.0)"]}
    assert run({"maxSpeed": 160, "emergencyStoppingDistance": 800}, grad) == cx.OK
    assert run({"maxSpeed": 160, "emergencyStoppingDistance": 990}, grad) == cx.UNKNOWN
    # without the maximum speed: the deceleration, as before
    assert run({"brakingDeceleration": 1.0, "emergencyStoppingDistance": 950}, f) == cx.FAIL
    note = cx.check_note(by["brakingDeceleration"], {"facets": slow}, fast, [500], 1, by)
    assert "the stopping distance is not given for that speed" in note
    assert cx.check_note(by["brakingDeceleration"], {"facets": f}, {**at, "emergencyStoppingDistance": 950}, [1000], 0, by) \
        == "Declared emergency stopping distance from 160 km/h: 950 m: compatible"


def test_axle_load_without_mass_per_metre_is_an_estimate():
    """rr:estimateWithout (rinf-atlas#166): the detail says the result is an estimate."""
    from app2 import compat2 as c2
    rules = _defs()["compat"]["rules"]
    est = c2._with_estimate(c2.PyCheck("axleLoad", "track", lambda x: (c2.OK, None)), "Only an estimate.")
    assert est.note(c2.Feat({})) == "Only an estimate."
    by = {r["key"]: r for r in rules}
    assert by["axleLoad"]["estimate_without"] == "massPerMetre" and "only an estimate" in by["axleLoad"]["estimate_note"]
    assert by["brakingDeceleration"]["braking"]["declared_from"] == "emergencyStoppingDistance"


def test_requires_and_line_category():
    assert _run({"quiet": False}, {"isQuietRoute": [True]}) == {"quiet": 2}
    assert _run({"quiet": True}, {"isQuietRoute": [True]}) == {"quiet": 0}
    assert _run({"quiet": False}, {}) == {"quiet": 1}


def test_a_facet_read_only_through_implied_values_is_read_for_those_values(client):
    # era:notApplicable names every property a track lacks (5.3 million values on all of PROD);
    # the rules only ask whether it names etcs, redLightsRequired or rollingStockFireCategory.
    from app2 import compat2
    rules = [{"key": "a", "facets": ["etcs"], "applies_to": "track",
              "implied": [{"facet": "notApplicable", "when": "http://ex/etcs", "value": "x"}]},
             {"key": "b", "facets": ["fire"], "applies_to": "track",
              "implied": [{"facet": "notApplicable", "when": "http://ex/fire", "value": "y"},
                          {"facet": "fire", "when": "http://ex/z", "value": "w"}]}]
    only = compat2._implied_only(rules, {r["key"]: r for r in rules})
    assert only == {"notApplicable": {"http://ex/etcs", "http://ex/fire"}}  # `fire` is read itself


def test_rules_are_counted_once_per_index(client):
    first = client.get("/api/compatibility/rules", params={"env": "prod"}).json()
    from app2 import compat2
    idx = compat2.index("prod")
    assert idx.distinct  # the features each kind of rule counts, kept on the index
    assert client.get("/api/compatibility/rules", params={"env": "prod"}).json() == first


def test_changed_data_is_read_in_the_background(client, monkeypatch):
    # after a data change the index read before answers at once; the new one is read meanwhile
    import threading

    from app2 import compat2
    old = compat2.index("prod")
    started, release = threading.Event(), threading.Event()
    build = compat2._build

    def slow(env, version):
        started.set()
        release.wait(10)
        return build(env, version)
    monkeypatch.setattr(compat2, "_build", slow)
    monkeypatch.setattr(compat2, "_version", lambda env: old.version + "|changed")
    assert compat2.index("prod") is old
    assert started.wait(5)
    assert check(client, {"wheelSetGauge": [STD]})["green"] == ["http://ex/S1"]  # still answers
    release.set()
    for _ in range(100):
        if compat2._indexes["prod"].version.endswith("|changed"):
            break
        time.sleep(0.05)
    new = compat2.index("prod")
    assert new is not old and new.version == old.version + "|changed"
    assert new.combos_of == old.combos_of
    compat2._indexes.pop("prod")  # the next test reads the index of the real version again


def test_a_vehicle_fits_larger_gauging_profiles():
    """atlas:alsoFits (rr:alsoFits in rinf-routing): G1 ⊂ GA ⊂ GB ⊂ GC, transitively."""
    from app import compat as cx
    g1, ga, gb, gc = (C + f"gaugings/{n}" for n in (40, 10, 20, 30))
    assert _run({"gaugingProfile": [ga]}, {"gaugingProfile": [gc]}) == {"gaugingProfile": 0}
    assert _run({"gaugingProfile": [g1]}, {"gaugingProfile": [gb]}) == {"gaugingProfile": 0}
    assert _run({"gaugingProfile": [gc]}, {"gaugingProfile": [ga]}) == {"gaugingProfile": 2}
    # a train: each vehicle's profiles are widened before they are intersected
    rules = _defs()["compat"]["rules"]
    train = cx.Train.model_validate({"vehicles": [{"values": {"gaugingProfile": [ga]}},
                                                  {"values": {"gaugingProfile": [gb]}}]})
    profile, _ = cx.combine(rules, train)
    # every profile that both fit: not the smaller ones, and the national ones that GB fits too
    assert {gb, gc} <= set(profile["gaugingProfile"]) and not {g1, ga} & set(profile["gaugingProfile"])
    rule = next(r for r in rules if r["key"] == "gaugingProfile")
    steps = cx.explain_rule(rule, {r["key"]: r for r in rules}, ["track"], "section")["steps"]
    text = next(s["text"] for s in steps if s["topic"] == "alsoFits")
    assert "A vehicle with \u201c10\u201d also fits \u201c20\u201d" in text and "\u201c30\u201d" in text


def test_a_saved_profile_with_an_old_value_still_runs():
    """#188: saved profiles keep Atlas's old safe consist length values (atlas:valueAlias)."""
    from app import compat as cx
    old = "https://rinf-atlas.matdata.eu/ns#SafeConsistLengthSil2"
    scl = "http://data.europa.eu/949/concepts/safe-consist-length/"
    f = {"safeConsistLengthInformationNecessary": [scl + "02"]}
    assert _run({"safeConsistLength": [old]}, f) == _run({"safeConsistLength": [scl + "02"]}, f)
    assert _run({"safeConsistLength": [old]}, {"safeConsistLengthInformationNecessary": [scl + "04"]}) \
        == {"safeConsistLength": 2}
    rules = _defs()["compat"]["rules"]
    train = cx.Train.model_validate({"vehicles": [{"values": {"safeConsistLength": [old]}}]})
    assert cx.combine(rules, train)[0]["safeConsistLength"] == [scl + "02"]


def test_a_specific_check_turns_a_pass_into_unknown():
    """rr:checkPath in rinf-routing (atlas:checkFacet, #183): structure check locations, gauging
    check points, train detection specific checks; a fail stays a fail."""
    from app import compat as cx
    ga, gc = C + "gaugings/10", C + "gaugings/30"
    assert _run({"gaugingProfile": [gc]}, {"gaugingProfile": [gc], "gaugingCheckLocation": ["223.224"]}) == \
        {"gaugingProfile": 1}
    assert _run({"gaugingProfile": [gc]}, {"gaugingProfile": [ga], "gaugingCheckLocation": ["223.224"]}) == \
        {"gaugingProfile": 2}
    tds = "trainDetectionSystem.trainDetectionSystemSpecificCheck"
    na = "http://data.europa.eu/949/concepts/train-detection-specific-checks/NotApplicable"
    tc = C + "train-detection/10"
    assert _run({"trainDetectionSystemType": [tc]}, {"trainDetectionSystem.trainDetectionSystemType": [tc],
                                                      tds: [na]}) == {"trainDetectionSystemType": 0}
    rules = {r["key"]: r for r in _defs()["compat"]["rules"]}
    row = {"facets": {"gaugingProfile": [gc], "gaugingCheckLocation": ["223.224", "224.100"]}}
    note = cx.check_note(rules["gaugingProfile"], row, {"gaugingProfile": [gc]}, [gc], 1, rules)
    assert note.startswith("Specific check needed") and "(223.224 and 224.100)" in note
    steps = cx.explain_rule(rules["gaugingProfile"], rules, ["track"], "section")["steps"]
    assert "needs a specific check" in next(s["text"] for s in steps if s["topic"] == "check")


def test_a_section_where_only_some_tracks_pass(client):
    """rinf-atlas#165: S1 is green through T1, but T2 has no contact line. The section keeps its
    best track's colour and says that only some tracks have it, and the colour of the worst (unknown
    since the shared rules: a track without a value is unknown, #196)."""
    j = client.post("/api/compatibility", json={"env": "prod", "profile": {"energySupplySystem": [AC25]}}).json()
    assert "http://ex/S1" in j["green"]
    assert j["some_tracks"] == {"yellow": ["http://ex/S1"]} and j["some_tracks_count"] == 1
    e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1",
                                                        "profile": {"energySupplySystem": [AC25]}}).json()
    assert e["status"] == "green"
    assert e["some_tracks"] == {"worst": "yellow", "tracks": 2, "with_status": 1}
    # the same gauge on both tracks: every track has the section's status
    j = client.post("/api/compatibility", json={"env": "prod", "profile": {"wheelSetGauge": [STD]}}).json()
    assert j["some_tracks"] == {} and j["some_tracks_count"] == 0
    e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1",
                                                        "profile": {"wheelSetGauge": [STD]}}).json()
    assert "some_tracks" not in e


def test_operational_points_from_their_tracks(client):
    """rinf-atlas#165: an operational point takes the best of its tracks and sidings (OP1: Y1
    standard gauge, Y2 Iberian), says when only some fit, and is null without indexed tracks."""
    def points(profile):
        r = client.post("/api/compatibility/points", json={"env": "prod", "profile": profile,
                                                           "iris": ["http://ex/OP1", "http://ex/OP2"]})
        assert r.status_code == 200, r.text
        return r.json()["points"]
    assert points({"wheelSetGauge": [STD]}) == {
        "http://ex/OP1": {"status": "green", "tracks": 2, "worst": "red"}, "http://ex/OP2": None}
    assert points({"wheelSetGauge": [C + "nominal-track-gauges/10"]})["http://ex/OP1"] == {"status": "red", "tracks": 2}
    # the section response does not list points: the map asks for those it shows (rinf-atlas#202)
    assert "points" not in client.post("/api/compatibility", json={"env": "prod", "profile": {"wheelSetGauge": [STD]}}).json()
    # the sidings are not part of a section: S1 to S3 keep their colours
    assert check(client, {"wheelSetGauge": [STD]})["green"] == ["http://ex/S1"]


def test_explain_names_the_direction_of_a_track(client):
    e = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1",
                                                        "profile": {"wheelSetGauge": [STD]}}).json()
    by = {t["iri"]: t for t in e["tracks"]}
    assert by["http://ex/T1"]["direction"] == "10"  # no label in the test data: the code
    assert by["http://ex/T2"]["direction"] is None


def test_a_brake_failure_is_technical_unless_the_train_can_switch_it_off():
    """rr:technicalUnless in rinf-routing (atlas:technicalUnless, #184)."""
    from app import compat as cx
    rules = _defs()["compat"]["rules"]
    by_key = {r["key"]: r for r in rules}
    mb = "http://data.europa.eu/949/concepts/magnetic-braking/"
    f = {"magneticBraking": [mb + "50"]}
    service = [ATLAS + "BrakeService"]
    assert _run({"magneticBrake": service, "magneticBrakePrevention": [False]}, f) == {"magneticBrake": 2}
    with pytest.raises(cx.ProfileError, match="true or false"):
        _run({"magneticBrake": service, "magneticBrakePrevention": 1}, f)
    note = lambda p: cx.check_note(by_key["magneticBrake"], {"facets": f}, p, [mb + "50"], 2, by_key)  # noqa: E731
    assert note({"magneticBrake": service, "magneticBrakePrevention": [False]}).startswith("Technical")
    assert note({"magneticBrake": service, "magneticBrakePrevention": [True]}).startswith("Operational")
    assert note({"magneticBrake": service}).startswith("Brake isolation not stated")
    # only the vehicles fitted with the brake count for the input
    train = cx.Train.model_validate({"vehicles": [
        {"values": {"magneticBrake": [ATLAS + "BrakeNotFitted"], "magneticBrakePrevention": [False]}},
        {"values": {"magneticBrake": service, "magneticBrakePrevention": [True]}}]})
    assert cx.combine(rules, train)[0]["magneticBrakePrevention"] == [True]
    steps = cx.explain_rule(by_key["magneticBrake"], by_key, ["track"], "section")["steps"]
    assert any(s["topic"] == "technical" for s in steps)
    # with #163 the input decides the category: "cannot switch it off" fails technically (red)
    from app2 import compat2 as c2
    cat = lambda p: next(c for c in c2.compile_profile(rules, p)[0] if c.key == "magneticBrake").category  # noqa: E731
    assert cat({"magneticBrake": service, "magneticBrakePrevention": [True]}) == "operational"
    assert cat({"magneticBrake": service, "magneticBrakePrevention": [False]}) == "technical"
    assert cat({"magneticBrake": service}) == "operational"  # not stated: the rule's own category


def test_contact_strip_material():
    """#187: the contact line must permit one of the vehicle's strips; ERATV's wording counts as RINF's code."""
    csm = C + "contact-strip-materials/"
    f = {"contactStripMaterial": [csm + "20", csm + "60"]}
    assert _run({"contactStripMaterial": [csm + "eratv/plain-carbon"]}, f) == {"contactStripMaterial": 0}
    assert _run({"contactStripMaterial": [csm + "10"]}, f) == {"contactStripMaterial": 2}


def test_the_steepest_gradient_lowers_the_deceleration():
    """rr:gradientPath in rinf-routing (atlas:gradientFacet, #186): a - g·i/1000, either sign."""
    from app import compat as cx
    assert cx.gradients(["+3.0(0.001), -12.5(+144.676)", 4]) == [3.0, 12.5, 4.0]
    f = {"maximumBrakingDistance": [1000], "maximumPermittedSpeed": [160]}
    now = {"brakingDeceleration": 1.0, "brakeResponseTime": 0}
    assert _run(now, f) == {"brakingDeceleration": 0}  # 988 m
    steep = {**f, "gradientProfile": ["+1.0(0.745), -12.5(144.676)"]}  # 1.0 - 0.123 m/s²: 1127 m
    assert _run(now, steep) == {"brakingDeceleration": 2}
    assert _run({**now, "brakingDeceleration": 0.1}, steep) == {"brakingDeceleration": 2}  # does not stop
    rules = {r["key"]: r for r in _defs()["compat"]["rules"]}
    note = cx.check_note(rules["brakingDeceleration"], {"facets": steep}, now, [1000], 2, rules)
    assert "12.5 mm/m gradient" in note
    note = cx.check_note(rules["brakingDeceleration"], {"facets": steep}, {**now, "brakingDeceleration": 0.1}, [1000], 2, rules)
    assert note == "On a 12.5 mm/m gradient the train's deceleration does not stop it"


def test_the_index_keeps_the_steepest_gradient(client):
    from app2 import compat2 as c2
    idx = c2.index("prod")
    t1 = next(fs for cls in idx.track.values() for iri, fs in cls.items() if iri == "http://ex/T1")
    assert t1["gradientProfile"] == [12.5]


def test_the_freight_length_does_not_concern_a_passenger_train():
    """rr:notApplicableWhen / rr:whenMissing rr:NotApplicable in rinf-routing (#185)."""
    from app import compat as cx
    p, fr = ATLAS + "PassengerService", ATLAS + "FreightService"
    f = {"maxPermittedTrainLength": [500]}
    assert _run({"trainLength": 600}, f) == {"trainLength": 2}
    assert _run({"trainLength": 600, "service": [fr]}, f) == {"trainLength": 2}
    assert _run({"trainLength": 600, "service": [p]}, f) == {"trainLength": 0}
    assert _run({"trainLength": 600}, {}) == {"trainLength": 0}  # no freight length limit here
    with pytest.raises(cx.ProfileError, match="not one of the options"):
        _run({"trainLength": 600, "service": [ATLAS + "Other"]}, f)
    rules = {r["key"]: r for r in _defs()["compat"]["rules"]}
    steps = cx.explain_rule(rules["trainLength"], rules, ["track"], "section")["steps"]
    assert any(s["topic"] == "notApplicable" and "Passenger" in s["text"] for s in steps)
    # the service is entered for the whole train
    train = cx.Train.model_validate({"vehicles": [{"values": {"trainLength": 300}}], "values": {"service": [p]}})
    assert cx.combine(list(rules.values()), train)[0]["service"] == [p]


def test_only_what_is_valid_today_is_checked(client, monkeypatch):
    """rinf-atlas#272: S2 is not valid yet and T1 (a track of S1) no longer is."""
    from app2 import compat2
    outside = {"http://ex/S2": "not_yet", "http://ex/T1": "no_longer"}
    monkeypatch.setattr(compat2.validity2, "outside", lambda env: outside)
    ix = compat2._build("prod", "outside")
    monkeypatch.setattr(compat2, "index", lambda env: ix)

    def sections(**kw):
        j = client.post("/api/compatibility", json={"env": "prod", "profile": {"wheelSetGauge": [STD]}, **kw}).json()
        return sorted(s for c in ("green", "yellow", "orange", "red") for s in j[c])
    assert sections() == ["http://ex/S1", "http://ex/S3"]
    assert sections(validity="not_yet") == ["http://ex/S2"]
    assert sections(validity="all") == ["http://ex/S1", "http://ex/S2", "http://ex/S3"]
    assert ix.tracks_of["http://ex/S1"] == [("running-track", "http://ex/T2")]
    # T3 has no period of its own, so it counts for S2 whatever S2's period is
    assert [t for _, t in ix.tracks_of["http://ex/S2"]] == ["http://ex/T3"]


NONE_B, NONE_O = C + "train-protection-legacy-systems/00", C + "other-protection-control-warning/100"
L1 = C + "etcs-levels/20"


def _protection(profile, class_b, levels):
    """(result, note of the class B rule) for a track with these class B systems and ETCS levels."""
    from app2 import compat2 as c2
    checks, _ = c2.compile_profile(_defs()["compat"]["rules"], profile)
    x = c2.Feat({"protectionLegacySystem": class_b, "etcs.etcsLevelType": levels}, {}, {})
    results = [c.run(x)[0] for c in checks]
    note = next((c.note(x) for c in checks if c.key == "protectionLegacySystem" and c.note), None)
    return c2.combined(checks, results), note


@pytest.mark.parametrize("none", [NONE_B, NONE_O])  # "None" is in two of ERA's code lists
def test_a_track_that_says_it_has_no_class_b_system(none):
    """rinf-atlas#278, decision 0002: "None" is not a system that the vehicle must have. With no ETCS
    on the track either it asks for no train protection; else the ETCS rules decide."""
    from app2.compat2 import FAIL, OK, UNKNOWN
    both, pzb = {"etcsLevel": [L1, L2], "protectionLegacySystem": [PZB]}, {"protectionLegacySystem": [PZB]}
    without = {"etcsLevel": [LN], "protectionLegacySystem": [PZB]}  # "No ETCS installed"
    nothing = {"protectionLegacySystem": [none]}

    def res(profile, class_b, levels):
        return _protection(profile, class_b, levels)[0]
    # a real system next to "None": compared on that system
    assert [res(p, [none, PZB], [LN]) for p in (both, pzb, without, nothing)] == [OK, OK, OK, FAIL]
    assert [res(p, [none, KVB], [LN]) for p in (both, pzb, without, nothing)] == [FAIL] * 4
    # only "None", and no ETCS: any vehicle
    for level in ("10", "50", "60"):
        assert [res(p, [none], [C + f"etcs-levels/{level}"]) for p in (both, pzb, without, nothing)] == [OK] * 4
    # only "None", and ETCS: the ETCS rules decide, unknown without an ETCS level of the vehicle
    assert [res(p, [none], [L2]) for p in (both, pzb, without, nothing)] == [OK, UNKNOWN, FAIL, UNKNOWN]
    assert res({**both, "etcsLevel": [L1]}, [none], [L2]) == FAIL
    # only "None", and no ETCS level given
    assert [res(p, [none], []) for p in (both, pzb, without, nothing)] == [UNKNOWN] * 4
    # the track says nothing about class B: as before
    assert [res(p, [], [L2]) for p in (both, pzb, without)] == [OK, UNKNOWN, FAIL]
    assert [res(p, [], [LN]) for p in (both, pzb, without, nothing)] == [UNKNOWN] * 4


def test_a_vehicle_with_only_an_etcs_compatibility_is_not_known_to_have_etcs():
    from app2.compat2 import UNKNOWN
    profile = {"etcsSystemCompatibility": [ESC_A], "protectionLegacySystem": [PZB]}
    result, note = _protection(profile, [NONE_B], [L2])
    assert result == UNKNOWN and note.endswith("fill in ETCS level on board")


def test_the_reason_of_a_track_without_class_b():
    both = {"etcsLevel": [L2], "protectionLegacySystem": [PZB]}
    assert _protection(both, [NONE_B], [LN])[1] == "The track has no class B train protection, so it asks for none in the cab"
    assert _protection(both, [NONE_B, KVB], [LN])[1] is None


def test_a_row_with_speed_0_never_makes_a_track_compatible():
    """RINF has a speed of 0 where none is given (atlas:unknownValue in atlas:selectBy). Such a row can make
    a track unknown, never compatible: the shared rules let it pass when the track has no other row
    (rinf-atlas#363)."""
    from app2.compat2 import FAIL, OK, UNKNOWN, Rec
    c2_, d4 = C + "load-capability-line-categories/40", C + "load-capability-line-categories/90"  # 20 t, 22.5 t

    def load(profile, *rows):
        return _run(profile, {"trackLoadCapability": [Rec(category=k, speed=s) for k, s in rows],
                              "trackLoadCapability.loadCapabilityLineCategory": sorted({k for k, _ in rows})})
    heavy = {"lineCategory": [d4], "axleLoad": 22.5, "massPerMetre": 8.0}
    keys = ("lineCategory", "axleLoad", "massPerMetre")
    # the row at the train's speed allows it: the row without a speed changes nothing
    assert load({**heavy, "maxSpeed": 100}, (d4, 120), (c2_, 0)) == dict.fromkeys(keys, OK)
    # only the row without a speed allows it: whether that holds at the train's speed is unknown
    assert load({**heavy, "maxSpeed": 100}, (c2_, 120), (d4, 0)) == dict.fromkeys(keys, UNKNOWN)
    assert load({**heavy, "maxSpeed": 100}, (c2_, 120), (c2_, 0)) == {
        "lineCategory": FAIL, "axleLoad": OK, "massPerMetre": FAIL}
    assert load({**heavy, "maxSpeed": 140}, (c2_, 120), (d4, 0)) == dict.fromkeys(keys, UNKNOWN)
    # no other row: the shared rules give a result for the line category, so the axle load is not asked
    assert load({**heavy, "maxSpeed": 100}, (d4, 0)) == {"lineCategory": UNKNOWN, "axleLoad": OK, "massPerMetre": UNKNOWN}
    assert load({**heavy, "maxSpeed": 100}, (c2_, 0)) == {"lineCategory": FAIL, "axleLoad": OK, "massPerMetre": FAIL}

    def pantographs(*rows):
        return _run({"raisedPantographs": 2, "pantographSpacing": 20, "maxSpeed": 100},
                    {"trackRaisedPantographsDistanceAndSpeed": [Rec(speed=s, number=n, distance=d) for s, n, d in rows]}
                    )["raisedPantographs"]
    assert pantographs((130, 2, 8), (0, 2, 35)) == OK
    assert pantographs((130, 1, 8), (0, 2, 35)) == FAIL  # 20 m apart, where the row without a speed asks 35
    assert pantographs((130, 1, 8), (0, 2, 8)) == UNKNOWN
    assert pantographs((0, 2, 8)) == UNKNOWN


def _noted(profile, key, facets):
    """The result and the note of one rule of a profile, on a track with these facets."""
    from app2 import compat2 as c2
    checks, _ = c2.compile_profile(_defs()["compat"]["rules"], profile)
    c = next(c for c in checks if c.key == key)
    x = c2.Feat(facets)
    return c.run(x)[0], c.note(x) if c.note else None


INDUSI, PZB_ANY = C + "train-protection-legacy-systems/53", C + "train-protection-legacy-systems/eratv/PZB"
PZB90 = C + "train-protection-legacy-systems/56"
COUNTRY = "http://publications.europa.eu/resource/authority/country/"


def test_a_class_b_system_that_may_match_is_unknown():
    """rr:mayMatch (rinf-atlas#363): PZB is the family of PZB 90, and does not say which version."""
    from app2.compat2 import FAIL, OK, UNKNOWN
    track = lambda *v: {"protectionLegacySystem": list(v)}  # noqa: E731
    profile = {"protectionLegacySystem": [PZB_ANY]}
    result, note = _noted(profile, "protectionLegacySystem", track(PZB90))
    assert result == UNKNOWN
    assert note == (f"The track uses <{PZB90}> and the leading cab has <{PZB_ANY}>: the same family of systems, but the "
                    "vehicle's value does not say enough to be sure that it works here.")
    assert _noted(profile, "protectionLegacySystem", track(KVB)) == (FAIL, None)
    assert _noted(profile, "protectionLegacySystem", {})[0] == UNKNOWN
    # another system of the vehicle fits: nothing is in doubt
    assert _noted({"protectionLegacySystem": [PZB_ANY, KVB]}, "protectionLegacySystem", track(KVB, PZB90)) == (OK, None)


def test_a_class_b_system_that_fits_in_some_countries():
    """rr:fitsInCountry: PZB 90 runs on INDUSI I60 in Croatia, Romania and Slovenia, one way only."""
    from app2.compat2 import FAIL, OK
    def on(vehicle, track, *countries):
        return _noted({"protectionLegacySystem": [vehicle]}, "protectionLegacySystem",
                      {"protectionLegacySystem": [track], "country": [COUNTRY + c for c in countries]})
    assert on(PZB90, INDUSI, "ROU") == (OK, f"The vehicle's system also runs on <{INDUSI}> in <{COUNTRY}ROU>")
    assert on(PZB90, INDUSI, "ITA")[0] == FAIL
    assert on(PZB90, INDUSI)[0] == FAIL  # as if the rule did not say it
    assert on(INDUSI, PZB90, "ROU")[0] == FAIL


def test_the_country_is_read_for_the_countries_a_rule_names_only():
    from app2 import compat2 as c2
    rules = _defs()["compat"]["rules"]
    by_key = {r["key"]: r for r in rules}
    assert "country" in c2._rule_keys(by_key["protectionLegacySystem"], by_key)
    assert c2._implied_only(rules, by_key)["country"] == {COUNTRY + c for c in ("HRV", "ROU", "SVN")}


def test_a_contact_strip_the_tsi_permits_is_unknown():
    from app2.compat2 import FAIL, OK, UNKNOWN
    copper, plain, additive = (f"{C}contact-strip-materials/{n}" for n in (10, 20, 60))
    on = lambda own, *track: _noted({"contactStripMaterial": [own]}, "contactStripMaterial",  # noqa: E731
                                    {"contactStripMaterial": list(track)})
    result, note = on(plain, additive)
    assert result == UNKNOWN and note.startswith(f"RINF lists only <{additive}> here, not <{plain}>. The TSI permits")
    assert on(plain, plain, additive) == (OK, None)
    assert on(copper, additive)[0] == FAIL
    # ERATV's name for the same material
    assert on(C + "contact-strip-materials/eratv/plain-carbon", additive)[0] == UNKNOWN


def test_a_limit_for_two_raised_pantographs_says_nothing_about_one():
    """rr:noLimitFor, with the cases of the shared rules' own tests."""
    from app2.compat2 import FAIL, OK, UNKNOWN, Rec

    def on(profile, *rows):
        return _noted(profile, "raisedPantographs", {"trackRaisedPantographsDistanceAndSpeed": [
            Rec(speed=s, number=n, distance=d) for s, n, d in rows]})
    one = {"raisedPantographs": 1, "maxSpeed": 160}
    result, note = on(one, (130, 2, 8), (0, 2, 35))  # Belgium
    assert result == OK and "more than 1" in note
    assert on({**one, "maxSpeed": 230}, (250, 1, 0), (160, 2, 16))[0] == OK  # Austria
    # a limit for one stands: Atlas says up to which speed, and the limit for two does not lift it
    result, note = on(one, (100, 1, 0), (80, 2, 35))
    assert result == UNKNOWN and note.startswith("Compatible up to 100")
    # two raised pantographs are limited as before, and without a value nothing is known
    assert on({**one, "raisedPantographs": 2, "pantographSpacing": 5}, (160, 2, 8))[0] == FAIL
    assert on(one)[0] == UNKNOWN


def test_a_line_category_fits_on_every_higher_one():
    """One of the track's categories is at least the train's, in axle load and in mass per metre."""
    from app2.compat2 import FAIL, OK, UNKNOWN
    c2, c4, d2, d4 = (f"{C}load-capability-line-categories/{n}" for n in (40, 60, 70, 90))
    on = lambda own, *track: _noted({"lineCategory": [own]}, "lineCategory",  # noqa: E731
                                    {"trackLoadCapability.loadCapabilityLineCategory": list(track)})[0]
    assert on(c2, d4) == on(c2, d2) == on(c2, c4) == on(d2, d4) == on(d2, d2) == OK
    assert on(d4, d2) == FAIL
    assert on(c4, d2) == FAIL  # more axle load, but less mass per metre
    assert on(c2) == UNKNOWN


def test_the_axle_load_is_not_asked_where_the_line_category_is_judged():
    """rr:notApplicableWhen with a rule: the line category holds the axle load and the mass per metre."""
    from app2.compat2 import FAIL, OK, UNKNOWN
    d2, d4 = C + "load-capability-line-categories/70", C + "load-capability-line-categories/90"
    on = lambda profile, *v: {k: _noted(profile, k, {"trackLoadCapability.loadCapabilityLineCategory": list(v)})  # noqa: E731
                              for k in profile}
    heavy = {"lineCategory": [d2], "axleLoad": 23, "massPerMetre": 6.4}
    got = on(heavy, d4)
    assert got["lineCategory"][0] == OK and got["axleLoad"] == (OK, "The train's line category is checked instead")
    assert got["massPerMetre"][0] == OK  # on its own: no category allows 23 t
    # without a mass per metre the axle load is an estimate, but not where it is not asked
    est = on({"lineCategory": [d2], "axleLoad": 23}, d4)["axleLoad"]
    assert est == (OK, "The train's line category is checked instead")
    # no line category filled in, or none on the track: the axle load is asked
    assert on({"axleLoad": 23}, d4)["axleLoad"][0] == FAIL
    assert on(heavy)["axleLoad"][0] == UNKNOWN


def test_a_value_that_stands_for_several_matches_any_of_them():
    from app import compat as cx
    rule = {"aliases": {"a": ["b", "c"], "d": "e"}}
    assert [cx.stands_for(rule, x) for x in ("a", "d", "f")] == [["b", "c"], ["e"], ["f"]]


STANDSTILL = "contactLineSystem.maxCurrentStandstillPantograph"
HABD, HABD_TSI = "hasHotAxleBoxDetector", "tracksideHabd.hotAxleBoxDetectorTSICompliant"
ABM = C + "axle-monitoring/eratv/"
ONBOARD, TRACKSIDE, SPECIFIC = ABM + "Onboard", ABM + "Trackside", ABM + "SpecificCase"
SLOW = ABM + "Not_applicable_due_to_low_travelling_speed_acc_to_iDeBo_Assessment"


@pytest.mark.parametrize(("facets", "want"), [
    ({STANDSTILL: [200]}, 0), ({STANDSTILL: [150]}, 0), ({STANDSTILL: [80]}, 2), ({STANDSTILL: [200, 80]}, 2),
    ({"contactLineSystem.energySupplySystem": [AC25]}, 1), ({}, 1)])
def test_current_at_standstill(facets, want):
    """rinf-atlas#364: what each raised pantograph draws, against what the contact line allows."""
    assert _run({"standstillCurrent": 150}, facets) == {"standstillCurrent": want}
    # a bi-mode train does not need the contact line
    assert _run({"standstillCurrent": 150, "energySupplySystem": [AC25, NONE]}, facets)["standstillCurrent"] == 0


@pytest.mark.parametrize(("facets", "want", "note"), [
    ({"permittedContactForce": ["N/A"]}, 0, None), ({"permittedContactForce": ["NOT APPLICABLE"]}, 0, None),
    ({"permittedContactForce": ["60 N < Fm < 90 N"]}, 1, "contact force of 60 N < Fm < 90 N, which RINF gives as text"),
    ({"permittedContactForce": ["N/A", "110"]}, 1, "contact force of 110,"), ({}, 1, None)])
def test_a_contact_force_as_text_is_never_compared(facets, want, note):
    """The track's value is text: it asks for a specific check, whatever the vehicle's number, and never fails."""
    for force in (1, 90, 5000):
        raw, why = _noted({"contactForce": force}, "contactForce", facets)
        assert raw == want and (note in why if note else not why)
    assert _run({"contactForce": 90, "energySupplySystem": [AC25, NONE]}, facets)["contactForce"] == 0


@pytest.mark.parametrize(("picked", "facets", "want", "note"), [
    ([TRACKSIDE], {HABD: [True], HABD_TSI: [True]}, 0, None),
    ([TRACKSIDE], {HABD: [True], HABD_TSI: [False]}, 1, "detector that is not TSI compliant"),
    ([TRACKSIDE], {HABD: [True], HABD_TSI: [True, False]}, 1, "detector that is not TSI compliant"),
    ([ONBOARD], {HABD: [True], HABD_TSI: [False]}, 0, None),
    ([SLOW], {HABD: [True], HABD_TSI: [False]}, 0, None),
    ([ONBOARD, TRACKSIDE], {HABD: [True], HABD_TSI: [False]}, 1, "detector that is not TSI compliant"),  # a train of both
    ([SPECIFIC], {HABD: [True]}, 1, "axle bearing monitoring is a specific case"),
    ([ONBOARD, SPECIFIC], {HABD: [True]}, 1, "axle bearing monitoring is a specific case"),
    ([SPECIFIC], {HABD: [False]}, 0, None),
    ([SPECIFIC], {}, 1, None)])
def test_hot_axle_box_detection(picked, facets, want, note):
    """It never fails: a detector that is not TSI compliant or a specific case asks for a check."""
    from app import compat as cx
    raw, why = _noted({"hotAxleBox": picked}, "hotAxleBox", facets)
    rules = {r["key"]: r for r in _defs()["compat"]["rules"]}
    why = why or cx.check_note(rules["hotAxleBox"], {"facets": facets}, {"hotAxleBox": picked}, facets.get(HABD, []), raw, rules)
    assert raw == want and (note in why if note else not why)


def test_a_new_rule_left_empty_is_not_checked():
    """A profile saved before the rules existed, or a field left empty, changes nothing."""
    facets = {"wheelSetGauge": [STD], STANDSTILL: [1], "permittedContactForce": ["110"], HABD: [True], HABD_TSI: [False]}
    for empty in ({}, {"standstillCurrent": None, "contactForce": "", "hotAxleBox": []}):
        assert _run({"wheelSetGauge": [STD], **empty}, facets) == {"wheelSetGauge": 0}


def test_the_new_rules_on_the_network(client):
    got = client.post("/api/compatibility", json={"env": "prod", "profile": {"standstillCurrent": 100}}).json()
    # T1 allows 80 A (orange: on request), T2 and T3 do not say
    assert got["counts"] == {"green": 0, "yellow": 3, "orange": 0, "red": 0}
    assert got["some_tracks"] == {"orange": ["http://ex/S1"]}
    x = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1", "profile": {
        "standstillCurrent": 80, "contactForce": 70, "hotAxleBox": [TRACKSIDE]}}).json()
    res = {r["key"]: r for r in next(t for t in x["tracks"] if t["iri"] == "http://ex/T1")["results"]}
    assert res["standstillCurrent"]["result"] == "ok"
    assert res["contactForce"]["result"] == "unknown" and "60-90" in res["contactForce"]["note"]
    assert res["hotAxleBox"]["result"] == "unknown" and "TSI compliant" in res["hotAxleBox"]["note"]
    rules = {r["key"]: r for r in client.get("/api/compatibility/rules", params={"env": "prod"}).json()["rules"]}
    assert rules["standstillCurrent"]["range"] == {"min": 80.0, "max": 80.0, "count": 1}
    assert {o["label"]: o["count"] for o in rules["hotAxleBox"]["options"]} == {
        "On-board monitoring": 1, "Not applicable, low speed": 1, "Detectable by trackside detectors": 1, "Specific case": 0}
    said = {k: " ".join(s["text"] for s in rules[k]["explanation"]["steps"]) for k in ("contactForce", "hotAxleBox")}
    assert "as text" in said["contactForce"] and "other than “N/A” or “NOT APPLICABLE”" in said["contactForce"]
    assert "“Specific case” is compatible with “No”, unknown with “Yes”" in said["hotAxleBox"]
    assert "never makes it not compatible" in said["hotAxleBox"] and "the value “No” for" in said["hotAxleBox"]
    for k, derogable in (("standstillCurrent", True), ("contactForce", False), ("hotAxleBox", False)):
        assert ("category" in [s["topic"] for s in rules[k]["explanation"]["steps"]]) is derogable  # cannot fail
    assert "Not for a vehicle with “On-board monitoring” or “Not applicable, low speed”" in said["hotAxleBox"]


def test_a_train_takes_the_most_demanding_vehicle_for_the_new_rules():
    from app import compat as cx
    rules = _defs()["compat"]["rules"]
    v = lambda roles, **values: {"roles": roles, "values": values}  # noqa: E731
    train = cx.Train(vehicles=[v(["leading", "pantograph"], standstillCurrent=80, contactForce=70, hotAxleBox=[ONBOARD]),
                               v(["pantograph"], standstillCurrent=150, contactForce=120, hotAxleBox=[TRACKSIDE]),
                               v([], standstillCurrent=900, contactForce=900, hotAxleBox=[ONBOARD])])
    profile, _ = cx.combine(rules, train)
    assert (profile["standstillCurrent"], profile["contactForce"]) == (150, 120)  # those with a pantograph raised
    assert profile["hotAxleBox"] == [ONBOARD, TRACKSIDE]


SEVERE, ICE = "hasSevereWeatherConditions", C + "ice-conditions/"


@pytest.mark.parametrize(("picked", "values", "want"), [
    (["Severe"], [True], 0), (["Severe"], [False], 0),
    (["Nominal"], [True], 2), (["S3"], [True], 2), (["Nominal"], [False], 0), (["S2"], [False], 0),
    (["Nominal"], [True, False], 2),  # one part of the track with severe conditions is enough
    (["Severe", "S1"], [True], 2), (["Severe", "S1"], [False], 0),  # a train with one nominal vehicle
    (["Nominal"], None, 1), (["Severe"], None, 0)])
def test_snow_ice_and_hail(picked, values, want):
    """rinf-atlas#213: a track with severe conditions needs vehicles that are all designed for them."""
    facets = {} if values is None else {SEVERE: values}
    assert _run({"snowIceHail": [ICE + x for x in picked]}, facets) == {"snowIceHail": want}
    assert _run({"snowIceHail": []}, facets) == {}  # left empty: not checked


def test_snow_ice_and_hail_on_the_network(client):
    got = client.post("/api/compatibility", json={"env": "prod", "profile": {"snowIceHail": [ICE + "Nominal"]}}).json()
    # T1 has severe conditions: on request, so never red; T2 and T3 do not say
    assert got["counts"] == {"green": 0, "yellow": 3, "orange": 0, "red": 0}
    assert got["some_tracks"] == {"orange": ["http://ex/S1"]}
    x = client.post("/api/compatibility/explain", json={"env": "prod", "iri": "http://ex/S1", "profile": {
        "snowIceHail": [ICE + "Nominal"]}}).json()
    res = {r["key"]: r for r in next(t for t in x["tracks"] if t["iri"] == "http://ex/T1")["results"]}
    assert res["snowIceHail"]["result"] == "conditions"
    rule = next(r for r in client.get("/api/compatibility/rules", params={"env": "prod"}).json()["rules"]
                if r["key"] == "snowIceHail")
    assert {o["label"]: o["count"] for o in rule["options"]} == {
        "Nominal": 0, "Nominal, S1": 0, "Nominal, S2": 0, "Nominal, S3": 0, "Severe": 1}
    said = " ".join(s["text"] for s in rule["explanation"]["steps"])
    assert "“Nominal” is compatible with “No”" in said and "“Severe” is compatible with every track" in said


def test_one_nominal_vehicle_decides_for_the_train():
    from app import compat as cx
    train = cx.Train(vehicles=[{"values": {"snowIceHail": [ICE + x]}} for x in ("Severe", "S1")])
    profile, _ = cx.combine(_defs()["compat"]["rules"], train)
    assert _run(profile, {SEVERE: [True]})["snowIceHail"] == 2
