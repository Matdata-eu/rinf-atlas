"""Which elements are not valid today (atlas.validity, rinf-atlas#272)."""
from datetime import UTC, date, datetime

import httpx
import pytest
from atlas import era, ingest, validity
from atlas.tt_store import TripleTrail
from atlas.validity import NO_LONGER, NOT_YET
from test_ingest2 import G1, Cfg, Env, _count, needs_tt, server, st  # noqa: F401  (fixtures)

NOW = datetime(2026, 12, 24, 10, tzinfo=UTC)
D = date.fromisoformat


@pytest.mark.parametrize("periods, want", [
    ([], None),
    ([(None, None)], None),
    ([(D("2026-12-24"), None)], None),  # from today
    ([(D("2026-12-25"), None)], NOT_YET),
    ([(None, D("2026-12-24"))], None),  # an end date is the last valid day
    ([(None, D("2026-12-23"))], NO_LONGER),
    ([(D("2020-01-01"), D("2025-01-01")), (D("2026-01-01"), None)], None),  # any current period counts
    ([(D("2020-01-01"), D("2025-01-01")), (D("2027-01-01"), None)], NOT_YET),
    ([(datetime(2026, 12, 24, 11, tzinfo=UTC), None)], NOT_YET),
    ([(None, datetime(2026, 12, 24, 9, tzinfo=UTC))], NO_LONGER),
])
def test_status(periods, want):
    assert validity.status(periods, NOW) == want


def test_a_date_goes_before_a_date_time_and_may_have_a_time_zone():
    # local midnight written in UTC is the day before the date it stands for
    assert validity._side("2026-12-25+01:00", "2026-12-24T23:00:00Z") == D("2026-12-25")
    assert validity._side("", "2026-12-24T23:00:00Z") == datetime(2026, 12, 24, 23, tzinfo=UTC)
    assert validity._side("nonsense", "") is None


DATA = """PREFIX era: <http://data.europa.eu/949/> PREFIX time: <http://www.w3.org/2006/time#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#> INSERT DATA { GRAPH <%s> {
  <http://ex/now> era:validity [ time:hasBeginning [ time:inXSDDate "2020-01-01"^^xsd:date ] ; time:hasEnd [ time:inXSDDate "2026-12-31"^^xsd:date ] ] .
  <http://ex/next> era:validity [ time:hasBeginning [ time:inXSDDate "2027-01-01"^^xsd:date ] ] .
  <http://ex/old> era:validity [ time:hasEnd [ time:inXSDDate "2025-12-31"^^xsd:date ] ] .
  <http://ex/none> a era:Tunnel } }""" % G1


def _graph(tt):
    return dict(tt.select_csv(f"SELECT ?f ?s WHERE {{ GRAPH <{validity.GRAPH}> {{ ?f <{validity.PROPERTY}> ?s }} }}"))


@needs_tt
@pytest.mark.parametrize("max_update", [validity.MAX_UPDATE, 0])  # by update, and as a whole graph
def test_refresh_follows_the_day_and_the_data(server, st, tmp_path, monkeypatch, max_update):  # noqa: F811
    monkeypatch.setattr(validity, "MAX_UPDATE", max_update)
    tt = TripleTrail(server, "prod")
    tt.update("DROP ALL")
    tt.update(DATA)
    st.set_dataset("prod", G1, kind="provider", status="loaded", fingerprint="1")
    assert validity.refresh(tt, st, "prod", tmp_path, NOW)
    assert _graph(tt) == {"http://ex/next": NOT_YET, "http://ex/old": NO_LONGER}
    assert not validity.refresh(tt, st, "prod", tmp_path, NOW)  # same day, same data
    assert validity.refresh(tt, st, "prod", tmp_path, datetime(2027, 1, 1, 0, 5, tzinfo=UTC))
    assert _graph(tt) == {"http://ex/now": NO_LONGER, "http://ex/old": NO_LONGER}
    tt.update("DELETE WHERE { GRAPH <%s> { <http://ex/old> ?p ?o } }" % G1)
    st.set_dataset("prod", G1, fingerprint="2")
    assert validity.refresh(tt, st, "prod", tmp_path, datetime(2027, 1, 1, 0, 6, tzinfo=UTC))
    assert _graph(tt) == {"http://ex/now": NO_LONGER}
    assert not list(tmp_path.glob("validity-*"))


@needs_tt
def test_a_failure_does_not_fail_the_load(server, st, tmp_path, monkeypatch):  # noqa: F811
    TripleTrail(server, "prod").update("DROP ALL")
    monkeypatch.setattr(validity, "find", lambda *a: 1 / 0)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    data = tmp_path / "data.nt"
    data.write_text('<http://ex/a> <http://ex/p> "1" .\n')
    ing.load_file(Env(), G1, data)
    assert _count(server, G1) == 1


@needs_tt
def test_a_new_day_counts_while_era_is_down(server, st, tmp_path, monkeypatch):  # noqa: F811
    tt = TripleTrail(server, "prod")
    tt.update("DROP ALL")
    tt.update(DATA)
    st.set_dataset("prod", G1, kind="provider", status="loaded", fingerprint="1")
    validity.refresh(tt, st, "prod", tmp_path, NOW)

    class NewYear(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 1, 1, 0, 5, tzinfo=UTC)

    def down(env):
        raise httpx.ConnectError("ERA down")
    monkeypatch.setattr(validity, "datetime", NewYear)
    monkeypatch.setattr(era, "list_graphs", down)
    ing = ingest.Ingest(Cfg(tmp_dir=tmp_path), st, client_for=lambda env: TripleTrail(server, env.key))
    with pytest.raises(httpx.ConnectError):
        ing.sync(Env())
    assert _graph(tt) == {"http://ex/now": NO_LONGER, "http://ex/old": NO_LONGER}
