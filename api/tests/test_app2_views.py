"""2.0 scorecard (api/app2/views2.py): TripleTrail parameters and the counting of its facet answers."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app2.main  # noqa: E402,F401  (views2 is imported by main)
from app.query import QueryState  # noqa: E402
from app2 import views2 as v2  # noqa: E402

NS = "https://rinf-atlas.matdata.eu/ns#"


def test_params_skip_the_group_filter(monkeypatch):
    monkeypatch.setattr(v2.m, "defs", lambda env: {"facets": []})
    st = QueryState(env="prod", filters={"corridor": ["c9"], "section-of-line/lengthOfSectionOfLine": {"min": 2},
                                         "quality": ["http://www.w3.org/ns/shacl#Violation"]},
                    graphs=["g"], q="lux", bbox=[1, 2, 3, 4])
    p = v2.tt_params(st, ["section-of-line"], skip="corridor")
    assert ("corridor", "c9") not in p
    assert ("collection", "section-of-line") in p and ("section-of-line.lengthOfSectionOfLine.min", "2.0") in p
    assert ("quality", "violation") in p and ("graph", "g") in p and ("q", "lux") in p
    assert ("bbox", "1.0,2.0,3.0,4.0") in p and ("measure", "length") in p


def test_params_keep_what_is_valid_today_by_default(monkeypatch):
    defs = {"facets": [{"key": "validity", "class": "*"}]}
    monkeypatch.setattr(v2.m, "defs", lambda env: defs)

    def params(**kw):
        return [x for x in v2.tt_params(QueryState(env="prod", **kw), ["tunnel"]) if x[0].startswith("validity")]
    assert params() == [("validity.missing", "true")]
    assert params(validity="not_yet") == [("validity", NS + "NotValidYet")]
    assert params(validity="no_longer") == [("validity", NS + "NoLongerValid")]
    assert params(validity="all") == []
    defs["facets"] = []  # shapes without the facet yet: nothing is left out
    assert params() == []


def _resp(features, values, km=False):
    vals = [{"value": NS + k, "count": n, **({"km": n * 1.5} if km else {})} for k, n in values.items()]
    return {"collections": [{"collection": "section-of-line", "features": features, **({"km": features * 1.5} if km else {}),
                             "facets": [{"key": "tent.all", "values": vals}]}]}


def test_cells_count_not_applicable_and_no_km():
    out, n, km = v2.cells(_resp(10, {"Meets": 4, "DoesNotMeet": 3, "NoData": 1}), ["tent.all"])
    c = out["tent.all"]
    assert (n, km) == (10, None)
    assert {k: x["count"] for k, x in c.items()} == {"meets": 4, "fails": 3, "no_data": 1, "not_applicable": 2}
    assert all(x["km"] is None for x in c.values())


def test_cells_with_lengths():
    out, n, km = v2.cells(_resp(10, {"Meets": 4}, km=True), ["tent.all"])
    assert (n, km) == (10, 15.0)
    assert out["tent.all"]["meets"]["km"] == 6.0 and out["tent.all"]["not_applicable"]["km"] == 9.0


def test_scorecard_has_a_row_for_the_features_without_a_group_value(monkeypatch):
    # As 1.x: the sections without a corridor get their own row, last (`corridor.missing=true`).
    from app2 import main as m
    view = {"key": "corridors", "group_by": "corridor", "section_class": "section-of-line",
            "summary_key": None, "checks": [{"key": "tent.all"}]}
    monkeypatch.setattr(m, "_env", lambda env: None)
    monkeypatch.setattr(m, "defs", lambda env: {"views": [view]})
    asked = []

    def facets(env, params):
        asked.append(params)
        if ("corridor.missing", "true") in params:
            return _resp(5, {"NoData": 5}, km=True)
        r = _resp(3, {"Meets": 3}, km=True)
        if not any(k == "corridor" for k, _ in params):
            r = _resp(8, {"Meets": 3, "NoData": 5}, km=True)
            r["collections"][0]["facets"].append({"key": "corridor", "values": [{"value": "c9", "label": "09", "count": 3}]})
        return r

    monkeypatch.setattr(v2, "tt_facets", facets)
    out = v2.scorecard(v2.ScorecardRequest(env="prod", view="corridors"))
    assert [(g["value"], g["count"], g["km"]) for g in out["groups"]] == [("c9", 3, 4.5), (None, 5, 7.5)]
    assert out["groups"][1]["checks"]["tent.all"]["no_data"]["count"] == 5
    assert len(asked) == 3
